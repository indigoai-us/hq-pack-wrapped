"""Behavior tests for skills/hq-wrapped/scripts: redaction, the deck scanner,
company scoping, the Wrapped year, the private output folder and light history.

Run: python3 -I -B tests/hq_wrapped_test.py   (called by tests/run.sh)

Every key-shaped test value is built at runtime by joining short pieces, so this
file holds no literal that a secret scanner would flag. All companies, people
and repos here are invented."""
import json, os, shutil, stat, subprocess, sys, tempfile, unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "skills", "hq-wrapped", "scripts")
YEAR = 2025


def j(*parts):
    return "".join(parts)


# Fake secrets of the shapes the redactor must catch.
FAKE = {
    "stripe-live": j("sk", "_live_", "4eC39HqLyjWDarjtT1zdp7dc"),
    "stripe-restricted": j("rk", "_live_", "51Hx0aBcDeFgHiJkLmNoP"),
    "stripe-test": j("sk", "_test_", "4eC39HqLyjWDarjtT1zdp7dc"),
    "google": j("AI", "za", "Sy", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"),
    "npm": j("np", "m_", "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"),
    "github": j("gh", "p_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
    "github-pat": j("github", "_pat_", "11ABCDEFG0123456789_abcdefghijklmnop"),
    "slack": j("xo", "xb-", "123456789012-abcdefABCDEF"),
    "aws-id": j("AK", "IA", "QWERTYUIOPASDFGH"),
    "aws-secret": j("wJalrXUtnF", "EMI/K7MDENG/", "bPxRfiCYzz", "Q1w2E3r4"),
    "jwt": j("ey", "JhbGciOiJIUzI1NiJ9", ".", "ey", "JzdWIiOiIxMjM0NTY3ODkwIn0", ".", "SflKxwRJSMeKKF2QT4fw"),
    "pem": j("-----BEGIN ", "RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu\n-----END ", "RSA PRIVATE KEY-----"),
    "bearer": j("Bear", "er ", "abc123DEF456ghi789JKL"),
    "hex": j("deadbeef", "0123456789abcdef", "0123456789abcdef"),
    "base64": j("Zm9vYmFy", "QmF6UXV4", "MTIzNDU2", "Nzg5MGFi"),
    "uuid": "-".join([j("1b4e28ba"), "2fa1", "11d2", "883f", j("0016d3cca427")]),
    "email": j("pat.doe", "@", "example", ".org"),
    "openai": j("sk", "-proj-", "A1b2C3d4E5f6G7h8I9j0"),
}
PASSWORD_LINE = j("pass", "word: ", "hunter2", "Zebra")
SAFE_TEXT = [
    "make the button pop, then ship it",
    "look at companies/acme/projects/launch-plan/notes.md and fix the header",
    "why is the build failing on repos/private/acme-site again",
    "we spent 40 tokens on this? ok go",
]


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text)


def make_hq_root(base):
    root = os.path.join(base, "hq")
    write(os.path.join(root, "companies", "manifest.yaml"), "\n".join([
        "companies:",
        "  acme:",
        "    cloud_uid: cmp_ACME",
        "    name: Acme",
        "    repos:",
        "      - repos/private/rocket-app",
        "  globex-industries:",
        "    name: Globex Industries",
        "    repos: []",
        "  nouid-co:",
        "    name: Nouid Company",
        "",
    ]))
    write(os.path.join(root, ".hq", "config.json"), json.dumps({"activeCompany": "not-a-company"}))
    return root


def read(path):
    with open(path) as f:
        return f.read()


def jl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def claude_session(cwd, prompts, year=YEAR):
    rows = []
    for k, text in enumerate(prompts):
        t = f"{year}-03-0{k + 1}T15:0{k}:00Z"
        rows.append(dict(type="user", cwd=cwd, timestamp=t, entrypoint="cli", message=dict(role="user", content=text)))
        rows.append(dict(type="assistant", cwd=cwd, timestamp=t.replace(":00Z", ":30Z"), message=dict(
            model="claude-test", usage=dict(input_tokens=10, output_tokens=5), content=[dict(type="text", text="done")])))
    return jl(rows)


def codex_session(cwd, text, year):
    return jl([
        dict(type="session_meta", timestamp=f"{year}-05-01T10:00:00Z", payload=dict(cwd=cwd, originator="codex_cli_rs")),
        dict(type="response_item", timestamp=f"{year}-05-01T10:00:05Z",
             payload=dict(type="message", role="user", content=[dict(type="input_text", text=text)])),
        dict(type="event_msg", timestamp=f"{year}-05-01T10:00:09Z",
             payload=dict(type="token_count", info=dict(total_token_usage=dict(input_tokens=100, cached_input_tokens=0, output_tokens=7, total_tokens=107)))),
    ])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = make_hq_root(self.tmp)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.bin = os.path.join(self.tmp, "bin")
        # A fake hq that always fails, so the hq_features blocks land in "unavailable".
        write(os.path.join(self.bin, "hq"), "#!/bin/sh\necho 'not signed in' >&2\nexit 1\n")
        os.chmod(os.path.join(self.bin, "hq"), 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, **kw):
        e = {"HOME": self.home, "HQ_ROOT": self.root, "WRAPPED_COMPANY": "acme", "WRAPPED_YEAR": str(YEAR),
             "PATH": self.bin + ":/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        e.update(kw)
        return {k: v for k, v in e.items() if v is not None}

    def run_script(self, name, *args, **env):
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(SCRIPTS, name), *args], cwd=self.root,
                              env=self.env(**env), capture_output=True, text=True, timeout=300)

    def py(self, code, **env):
        return subprocess.run([sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0, %r)\n" % SCRIPTS + code],
                              cwd=self.root, env=self.env(**env), capture_output=True, text=True, timeout=120)


class Redaction(Base):
    def test_every_key_shape_is_redacted_and_scanned(self):
        payload = json.dumps(dict(FAKE, password=PASSWORD_LINE))
        r = self.py("import json, sources\nd = json.loads(sys.stdin.read()) if False else json.loads(%r)\n"
                    "print(json.dumps({k: [sources.redact('x ' + v + ' y'), sources.scan_text(v)] for k, v in d.items()}))" % payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for name, value in FAKE.items():
            red, rules = got[name]
            self.assertIn("[REDACTED]", red, name)
            self.assertNotIn(value, red, name)
            for piece in value.replace("\n", " ").split():
                if len(piece) >= 12:
                    self.assertNotIn(piece, red, f"{name} leaks a piece")
            self.assertTrue(rules, f"{name} not flagged by scan_text")
        red, rules = got["password"]
        self.assertIn("[REDACTED]", red)
        self.assertNotIn(j("hunter2", "Zebra"), red)
        self.assertTrue(red.startswith("x pass"), red)  # key name kept, value hidden
        self.assertTrue(rules)

    def test_ordinary_text_is_left_alone(self):
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % SAFE_TEXT)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), SAFE_TEXT):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)


class ScanDeck(Base):
    def deck(self, body):
        p = os.path.join(self.tmp, "deck", "index.html")
        write(p, "<!doctype html>\n<html><body>\n<div>Alex, we read all 1,234 of your messages.</div>\n" + body + "\n</body></html>\n")
        return p

    def test_clean_deck_passes(self):
        r = self.run_script("scan_deck.py", self.deck("<div>make it pop</div>"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("clean", r.stdout)

    def test_template_passes(self):
        r = self.run_script("scan_deck.py", os.path.join(REPO, "skills", "hq-wrapped", "template"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_each_secret_fails_and_is_not_printed(self):
        for name, value in FAKE.items():
            p = self.deck('<div class="q">' + value + "</div>")
            r = self.run_script("scan_deck.py", p)
            self.assertEqual(r.returncode, 1, f"{name}: {r.stdout}{r.stderr}")
            self.assertIn("index.html:4:", r.stdout, name)
            for piece in value.replace("\n", " ").split():
                if len(piece) >= 8:
                    self.assertNotIn(piece, r.stdout + r.stderr, f"{name} printed")

    def test_password_value_fails(self):
        r = self.run_script("scan_deck.py", self.deck("<div>" + PASSWORD_LINE + "</div>"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("secret-assignment", r.stdout)

    def test_other_company_fails(self):
        r = self.run_script("scan_deck.py", self.deck("<div>Shipped the Globex Industries launch</div>"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("index.html:4: other-company", r.stdout)

    def test_missing_file_fails(self):
        r = self.run_script("scan_deck.py", os.path.join(self.tmp, "nope.html"))
        self.assertEqual(r.returncode, 2)


class Company(Base):
    def test_unknown_company_stops(self):
        r = self.run_script("stats.py", WRAPPED_COMPANY="not-listed")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is not in companies/manifest.yaml", r.stderr)

    def test_config_fallback_is_checked_against_manifest(self):
        r = self.run_script("stats.py", WRAPPED_COMPANY=None)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not-a-company", r.stderr)
        self.assertIn("is not in companies/manifest.yaml", r.stderr)

    def test_classify(self):
        R = self.root
        cases = {
            R + "/companies/acme/projects/x": "company",
            R + "/companies/globex-industries": "other",
            R + "/repos/private/rocket-app": "company",          # manifest repos list
            R + "/repos/private/acme-site": "company",           # slug prefix
            R + "/repos/private/globex-industries-api": "other", # another company's repo
            R + "/repos/private/unmapped-tool": "general",
            R: "general",
        }
        r = self.py("import json, sources\nprint(json.dumps({c: sources.classify({c}, '') for c in %r}))" % list(cases))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), cases)
        r = self.py("import sources\nprint(sources.classify({%r}, 'companies/globex-industries/a companies/globex-industries/b'))" % R)
        self.assertEqual(r.stdout.strip(), "other")
        r = self.py("import sources\nprint(sources.classify({%r}, 'see companies/acme/knowledge/x'))" % R)
        self.assertEqual(r.stdout.strip(), "company")

    def test_output_folder_is_private_and_per_company(self):
        r = self.py("import sources\nprint(sources.out_dir())", WRAPPED_OUT=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = r.stdout.strip()
        self.assertEqual(d, os.path.join(self.root, "workspace", "hq-wrapped", "acme"))
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(d)).st_mode), 0o700)


class Pipeline(Base):
    PIPE = ("stats.py", "voice.py", "mine.py", "hq_features.py")

    def run_all(self):
        out = {}
        for s in self.PIPE:
            r = self.run_script(s)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
            self.assertNotIn("Traceback", r.stderr, s)
        r = self.run_script("team_card.py", "--name", "Alex <b>Doe</b>", "--email", j("alex", "@", "example", ".org"),
                            "--persona", "The Tester", "--persona-line", "<img src=x onerror=alert(1)>")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        for f in ("stats.json", "voice.json", "mine.json", "hq.json", "team-card.json"):
            out[f] = json.loads(read(os.path.join(d, f)))
        for f in ("prompts.tsv", "spicy.json", "sample.txt"):
            out[f] = read(os.path.join(d, f))
        return out

    def test_empty_home(self):
        out = self.run_all()
        self.assertEqual(out["stats.json"]["total"], 0)
        self.assertEqual(out["voice.json"]["prompts"], 0)
        self.assertEqual(out["mine.json"]["sessions"], 0)
        self.assertEqual(out["prompts.tsv"], "")
        card = out["team-card.json"]
        self.assertNotIn("<", card["name"] + card["persona_line"])

    def test_tiny_home_scopes_quotes_and_year(self):
        P = os.path.join(self.home, ".claude", "projects")
        key = FAKE["stripe-live"]
        write(os.path.join(P, "-acme", "a1.jsonl"), claude_session(self.root + "/companies/acme", [
            "wow make the button pop " + key, "ok ship it, this is amazing, thanks", PASSWORD_LINE + " lol"]))
        write(os.path.join(P, "-root", "b1.jsonl"), claude_session(self.root, ["general musing about lunch plans lol amazing"]))
        write(os.path.join(P, "-globex", "c1.jsonl"), claude_session(self.root + "/repos/private/globex-industries-api", ["other company work lol"]))
        write(os.path.join(P, "-old", "d1.jsonl"), claude_session(self.root + "/companies/acme", ["last year prompt lol"], year=YEAR - 1))
        C = os.path.join(self.home, ".codex", "sessions")
        write(os.path.join(C, "x", "rollout-old-000001.jsonl"), codex_session(self.root + "/companies/acme", "codex from last year please", YEAR - 1))
        write(os.path.join(C, "x", "rollout-new-000002.jsonl"), codex_session(self.root + "/companies/acme", "codex this year please", YEAR))
        out = self.run_all()
        tsv = out["prompts.tsv"]
        everything = json.dumps(out)
        self.assertNotIn(key, everything)
        self.assertNotIn(j("hunter2", "Zebra"), everything)
        self.assertIn("make the button pop [REDACTED]", tsv)
        self.assertNotIn("lunch", tsv)                 # general session: counted, never quoted
        self.assertNotIn("lunch", out["spicy.json"] + out["sample.txt"])
        self.assertNotIn("other company work", everything)
        self.assertNotIn("last year", everything)
        self.assertIn("codex this year please", tsv)
        self.assertNotIn("codex from last year", everything)
        for line in tsv.splitlines():
            self.assertTrue(line.startswith(f"{YEAR}-"), line)
        self.assertEqual(out["stats.json"]["total"], 3)   # acme + general Claude, one Codex
        self.assertEqual(out["mine.json"]["codex_tokens"]["sessions"], 1)
        self.assertEqual(out["mine.json"]["sources"]["claude_other_company"], 1)
        self.assertEqual(out["mine.json"]["sources"]["claude_general"], 1)
        hq = out["hq.json"]
        self.assertIn("identity", hq["unavailable"])
        self.assertIn("meetings", hq["unavailable"])
        self.assertNotIn("meetings", hq)

    def test_company_without_cloud_uid_has_no_meetings_or_chats(self):
        r = self.run_script("hq_features.py", WRAPPED_COMPANY="nouid-co")
        self.assertEqual(r.returncode, 0, r.stderr)
        hq = json.loads(read(os.path.join(self.root, "workspace", "hq-wrapped", "nouid-co", "hq.json")))
        self.assertIn("cloud_uid", hq["unavailable"]["meetings"])
        self.assertIn("cloud_uid", hq["unavailable"]["chats"])



class DeployGate(Base):
    """deploy_deck.py must run the deck scan and only call the deploy script when it is clean."""

    def setUp(self):
        super().setUp()
        self.calls = os.path.join(self.tmp, "deploy-calls.txt")
        stub = os.path.join(self.root, ".claude", "skills", "project-summary", "scripts", "deploy-summary.sh")
        # Stub deploy script: records its arguments and the files it was handed.
        write(stub, "#!/bin/bash\n{ echo \"ARGS $2 $3\"; ls \"$1\"; } >> %s\necho LIVE=https://example.test\n" % self.calls)
        os.chmod(stub, 0o755)

    def deck_dir(self, body, extra=None):
        d = os.path.join(self.tmp, "decks", "hq-wrapped-alex")
        shutil.rmtree(d, ignore_errors=True)
        write(os.path.join(d, "index.html"), "<!doctype html>\n<html><body>\n" + body + "\n</body></html>\n")
        for name, text in (extra or {}).items():
            write(os.path.join(d, name), text)
        return d

    def deployed(self):
        return os.path.exists(self.calls)

    def test_clean_deck_is_deployed(self):
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>make it pop</div>"), "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LIVE=", r.stdout)
        calls = read(self.calls)
        self.assertIn("ARGS hq-wrapped-alex acme", calls)
        self.assertIn("index.html", calls)

    def test_secret_blocks_deploy_and_is_not_printed(self):
        for name, value in FAKE.items():
            r = self.run_script("deploy_deck.py", self.deck_dir('<div class="q">' + value + "</div>"), "hq-wrapped-alex", "acme")
            self.assertEqual(r.returncode, 1, f"{name}: {r.stdout}{r.stderr}")
            self.assertIn("NOT DEPLOYED", r.stdout, name)
            self.assertFalse(self.deployed(), f"{name}: deploy script ran")
            for piece in value.replace("\n", " ").split():
                if len(piece) >= 8:
                    self.assertNotIn(piece, r.stdout + r.stderr, f"{name} printed")

    def test_secret_in_a_second_file_blocks_deploy(self):
        d = self.deck_dir("<div>fine</div>", {"data/cards.json": json.dumps({"q": PASSWORD_LINE})})
        r = self.run_script("deploy_deck.py", d, "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(self.deployed())

    def test_other_company_blocks_deploy(self):
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>Shipped the Globex Industries launch</div>"), "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertFalse(self.deployed())

    def test_unscannable_file_blocks_deploy(self):
        d = self.deck_dir("<div>fine</div>", {"notes.xml": "<x>hidden</x>"})
        r = self.run_script("deploy_deck.py", d, "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("notes.xml", r.stdout)
        self.assertFalse(self.deployed())

    def test_fonts_are_allowed(self):
        d = self.deck_dir("<div>fine</div>")
        os.makedirs(os.path.join(d, "fonts"))
        with open(os.path.join(d, "fonts", "f.woff2"), "wb") as f:
            f.write(b"wOF2" + bytes(range(32)))
        r = self.run_script("deploy_deck.py", d, "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_text_renamed_as_image_blocks_deploy(self):
        d = self.deck_dir("<div>fine</div>", {"leak.png": PASSWORD_LINE})
        r = self.run_script("deploy_deck.py", d, "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("leak.png", r.stdout)
        self.assertFalse(self.deployed())

    def test_symlink_blocks_deploy(self):
        d = self.deck_dir("<div>fine</div>")
        outside = os.path.join(self.tmp, "outside.html")
        write(outside, "<div>" + PASSWORD_LINE + "</div>")
        os.symlink(outside, os.path.join(d, "linked.html"))
        r = self.run_script("deploy_deck.py", d, "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("linked.html", r.stdout)
        self.assertFalse(self.deployed())

    def test_other_company_target_is_refused(self):
        # Bound to acme, asked to deploy into another company's org: refused before anything else.
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "nouid-co")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("bound company", r.stderr)
        self.assertFalse(self.deployed())

    def test_bad_inputs_stop_before_deploy(self):
        d = self.deck_dir("<div>fine</div>")
        for args in ((d, "hq-wrapped-alex", "not-a-company"), (d, "Bad App!", "acme"),
                     (os.path.join(self.tmp, "nope"), "hq-wrapped-alex", "acme"), (d, "hq-wrapped-alex")):
            r = self.run_script("deploy_deck.py", *args)
            self.assertEqual(r.returncode, 2, f"{args}: {r.stdout}{r.stderr}")
        self.assertFalse(self.deployed())


class OutputFolder(Base):
    def test_existing_foreign_folder_is_refused(self):
        foreign = os.path.join(self.tmp, "someone-elses")
        write(os.path.join(foreign, "keep.txt"), "do not touch")
        os.chmod(foreign, 0o755)
        r = self.run_script("stats.py", WRAPPED_OUT=foreign)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not made by hq-wrapped", r.stdout + r.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(foreign).st_mode), 0o755)

    def test_mine_has_no_key_names(self):
        r = self.run_script("mine.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        mine = json.loads(read(os.path.join(self.root, "workspace", "hq-wrapped", "acme", "mine.json")))
        self.assertNotIn("secrets", mine)
        self.assertEqual(set(mine["secrets_used"]), {"distinct", "uses"})

if __name__ == "__main__":
    unittest.main(verbosity=2)
