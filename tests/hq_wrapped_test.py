"""Behavior tests for skills/hq-wrapped/scripts: redaction, the deck scanner,
company scoping, the Wrapped year, the private output folder and light history,
plus company scope with one company, Cursor folders, Grok dates, the team card,
deploy app ownership and access mode, owner confirmation, more redaction shapes
and company names that are ordinary words.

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

    # What the fake owner answers when a script asks for consent (None = no answer).
    answer = None
    ASKS = ("deploy_deck.py", "send_link.py", "share_card.py")

    def run_script(self, name, *args, **env):
        if name in self.ASKS:
            # consent.ask is replaced in-process: a test never opens a real dialog or reads the terminal.
            mod = name[:-3]
            code = ("import sys; sys.path.insert(0, %r)\nimport consent\n"
                    "def fake(title, lines, actions):\n"
                    "    print('ASKED: ' + ' | '.join(lines) + ' || ' + ' / '.join(actions))\n"
                    "    return %r\n"
                    "consent.ask = fake\nimport %s\nsys.exit(%s.main([%r] + %r))") % (SCRIPTS, self.answer, mod, mod, name, list(args))
            return subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=self.root, env=self.env(**env),
                                  capture_output=True, text=True, timeout=300)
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
            R + "/workspace/worktrees/rocket-app/feat-x": "company",   # worktree of a manifest repo
            R + "/workspace/worktrees/acme-site/feat-y": "company",    # worktree, slug prefix
            R + "/workspace/worktrees/globex-industries-api/z": "other",
            R + "/workspace/worktrees/unmapped-tool/z": "general",
            R: "general",
        }
        r = self.py("import json, sources\nprint(json.dumps({c: sources.classify({c}, '') for c in %r}))" % list(cases))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), cases)
        r = self.py("import sources\nprint(sources.classify({%r}, 'companies/globex-industries/a companies/globex-industries/b'))" % R)
        self.assertEqual(r.stdout.strip(), "other")
        r = self.py("import sources\nprint(sources.classify({%r}, 'see companies/acme/knowledge/x'))" % R)
        self.assertEqual(r.stdout.strip(), "company-text")   # counted, never quoted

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
        self.assertNotIn("lunch", tsv)                 # general session: not counted by default, never quoted
        self.assertNotIn("lunch", out["spicy.json"] + out["sample.txt"])
        self.assertNotIn("other company work", everything)
        self.assertNotIn("last year", everything)
        self.assertIn("codex this year please", tsv)
        self.assertNotIn("codex from last year", everything)
        for line in tsv.splitlines():
            self.assertTrue(line.startswith(f"{YEAR}-"), line)
        self.assertEqual(out["stats.json"]["total"], 2)   # acme Claude and one Codex; the general session is left out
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

    answer = "Deploy"

    def setUp(self):
        super().setUp()
        self.calls = os.path.join(self.tmp, "deploy-calls.txt")
        stub = os.path.join(self.root, ".claude", "skills", "project-summary", "scripts", "deploy-summary.sh")
        # Stub deploy script: records its arguments, the regate setting and the files it was handed.
        write(stub, "#!/bin/bash\n{ echo \"ARGS $2 $3 REGATE=$HQ_DEPLOY_SUMMARY_REGATE\"; ls \"$1\"; } >> %s\n"
                    "echo LIVE=https://example.test\necho MODE=${FAKE_MODE:-company}\n" % self.calls)
        os.chmod(stub, 0o755)
        # Fake hq CLI: whoami, deploy list/inspect/takedown from a state file; records every call.
        self.state = os.path.join(self.tmp, "hq-state.json")
        self.hq_calls = os.path.join(self.tmp, "hq-calls.txt")
        self.set_state(apps=[])
        write(os.path.join(self.bin, "hq"), "#!%s -I\n" % sys.executable + "\n".join([
            "import json, sys",
            "a = sys.argv[1:]",
            "open(%r, 'a').write(' '.join(a) + '\\n')" % self.hq_calls,
            "st = json.load(open(%r))" % self.state,
            "if a[:1] == ['whoami']: print(json.dumps({'sub': st['me']})); sys.exit(0)",
            "if a[:2] == ['deploy', 'list']: print(json.dumps({'apps': [x for x in st['apps'] if a[2] in x['name']]})); sys.exit(0)",
            "if a[:2] == ['deploy', 'inspect']: print(json.dumps({'accessMode': st.get('final', 'company')})); sys.exit(0)",
            "if a[:2] == ['deploy', 'takedown']: sys.exit(0)",
            "if a[:2] in (['dm', 'send'], ['sync', 'push']): sys.exit(0)",
            "sys.exit(1)",
        ]) + "\n")
        os.chmod(os.path.join(self.bin, "hq"), 0o755)

    def set_state(self, **kw):
        st = dict(me="user-1", apps=[], final="company")
        st.update(kw)
        write(self.state, json.dumps(st))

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

    def app(self, owner="user-1", mode="company"):
        return dict(id="app-1", name="hq-wrapped-alex", ownerId=owner, accessMode=mode)

    def test_someone_elses_app_is_refused(self):
        self.set_state(apps=[self.app(owner="user-2", mode="public")])
        for extra in ((), ("--regate",)):
            r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme", *extra)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("belongs to someone else", r.stdout)
            self.assertFalse(self.deployed())

    def test_own_public_app_needs_regate(self):
        self.set_state(apps=[self.app(mode="public")])
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("is public", r.stdout)
        self.assertFalse(self.deployed())
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme", "--regate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("REGATE=1", read(self.calls))

    def test_every_deploy_asks_for_the_gate_back(self):
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARGS hq-wrapped-alex acme REGATE=1", read(self.calls))
        self.assertIn("deployed company-only", r.stdout)

    def test_final_mode_must_be_company(self):
        for mode_said, mode_read in (("public", "company"), ("company", "public")):
            os.path.exists(self.calls) and os.remove(self.calls)
            self.set_state(final=mode_read)
            r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme", FAKE_MODE=mode_said)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("not company", r.stdout)
            self.assertIn("deploy takedown hq-wrapped-alex --company acme", read(self.hq_calls))

    def test_cannot_check_owner_stops(self):
        write(self.state, "not json")
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(self.deployed())

    def test_app_name_is_unique_per_person(self):
        names = []
        for email in (j("alex", "@", "acme", ".test"), j("alex", "@", "other", ".test"), j("Alex", "@", "acme", ".test")):
            r = self.run_script("deploy_deck.py", "--app-name", email)
            self.assertEqual(r.returncode, 0, r.stderr)
            names.append(r.stdout.strip())
        self.assertRegex(names[0], r"^hq-wrapped-alex-[0-9a-f]{6}$")
        self.assertNotEqual(names[0], names[1])   # same first name, different person
        self.assertEqual(names[0], names[2])      # same person, any case
        self.assertNotIn("acme", names[0])        # the email domain is not in the name

    def test_bad_inputs_stop_before_deploy(self):
        d = self.deck_dir("<div>fine</div>")
        for args in ((d, "hq-wrapped-alex", "not-a-company"), (d, "Bad App!", "acme"),
                     (os.path.join(self.tmp, "nope"), "hq-wrapped-alex", "acme"), (d, "hq-wrapped-alex")):
            r = self.run_script("deploy_deck.py", *args)
            self.assertEqual(r.returncode, 2, f"{args}: {r.stdout}{r.stderr}")
        self.assertFalse(self.deployed())


# ----------------------------------------------------------------------------- company scope, Cursor, Grok, team card, deploy
def set_manifest(root, companies):
    """Rewrite the manifest with [(slug, name)] plus personal."""
    lines = ["companies:"]
    for slug, name in list(companies) + [("personal", "Personal")]:
        lines += [f"  {slug}:", f"    name: {name}", f"    cloud_uid: cmp_{slug.replace('-', '_').upper()}"]
    write(os.path.join(root, "companies", "manifest.yaml"), "\n".join(lines) + "\n")


PERSONAL = "help me write a letter about my landlord dispute with Bob Jones"


class SingleCompanyScope(Base):
    """With one company, a session outside HQ is not company work and is never quoted."""

    def setUp(self):
        super().setUp()
        set_manifest(self.root, [("acme", "Acme")])
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-side", "p1.jsonl"), claude_session(self.home + "/sideproject", [PERSONAL, "landlord Bob Jones again"]))
        write(os.path.join(P, "-acme", "a1.jsonl"), claude_session(self.root + "/companies/acme/projects/p", ["ship the onboarding flow today please"]))

    def test_outside_hq_session_is_not_counted_or_quoted(self):
        for s in ("stats.py", "voice.py", "mine.py"):
            r = self.run_script(s)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        everything = "".join(read(os.path.join(d, f)) for f in ("prompts.tsv", "sample.txt", "spicy.json", "voice.json", "allwords.json", "mine.json"))
        self.assertNotIn("landlord", everything.lower())
        self.assertNotIn("bob", everything.lower())
        self.assertIn("ship the onboarding flow", read(os.path.join(d, "prompts.tsv")))
        self.assertEqual(json.loads(read(os.path.join(d, "stats.json")))["total"], 1)
        src = json.loads(read(os.path.join(d, "mine.json")))["sources"]
        self.assertEqual(src.get("claude_general"), 1)
        self.assertEqual(src.get("claude_company"), 1)

    def test_text_rule_needs_a_folder_inside_hq(self):
        r = self.py("import json, sources\nprint(json.dumps([sources.classify({%r}, 'see companies/acme/x'), "
                    "sources.classify({%r}, 'see companies/acme/x'), sources.classify(set(), 'see companies/acme/x')]))"
                    % (self.home + "/sideproject", self.root))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["general", "company-text", "general"])

    def test_count_general_counts_but_never_quotes(self):
        for s in ("stats.py", "voice.py", "mine.py"):
            r = self.run_script(s, WRAPPED_COUNT_GENERAL="1")
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        self.assertEqual(json.loads(read(os.path.join(d, "stats.json")))["total"], 2)
        quotes = "".join(read(os.path.join(d, f)) for f in ("prompts.tsv", "sample.txt", "spicy.json", "voice.json", "allwords.json"))
        self.assertNotIn("landlord", quotes.lower())


def cursor_project(home, folder, sid, text, year=YEAR):
    """A Cursor agent transcript for a real folder, named the way Cursor names it."""
    enc = folder.lstrip("/").replace("/", "-").replace(".", "-")
    p = os.path.join(home, ".cursor", "projects", enc, "agent-transcripts", "t1", sid + ".jsonl")
    write(p, json.dumps(dict(role="user", message=dict(content=[dict(type="text", text="<user_query>" + text + "</user_query>")]))) + "\n")
    when = __import__("datetime").datetime(year, 3, 1, 12).timestamp()
    os.utime(p, (when, when))


class CursorFolders(Base):
    """A Cursor project for acme-labs is never read as acme; an ambiguous folder is never attributed."""

    def setUp(self):
        super().setUp()
        set_manifest(self.root, [("acme", "Acme"), ("acme-labs", "Acme Labs")])
        self.labs = os.path.join(self.root, "companies", "acme-labs", "projects", "site")
        os.makedirs(self.labs)
        cursor_project(self.home, self.labs, "lab001", "client hates the new pricing page, rewrite it")

    def sessions(self, company):
        r = self.py("import json, other_ais, sources\nss = other_ais.other_sessions()\n"
                    "print(json.dumps([[s['sid'], s['cwd'], s['scope']] for s in ss] + [dict(sources.STATS)]))", WRAPPED_COMPANY=company)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        return out[:-1], out[-1]

    def test_prefix_slug_is_another_company(self):
        got, stats = self.sessions("acme")
        self.assertEqual(got, [])
        self.assertEqual(stats.get("cursor_other_company"), 1)
        got, stats = self.sessions("acme-labs")
        self.assertEqual([g[2] for g in got], ["company"])
        self.assertEqual(os.path.realpath(got[0][1]), os.path.realpath(self.labs))
        r = self.run_script("mine.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("pricing page", read(os.path.join(self.root, "workspace", "hq-wrapped", "acme", "prompts.tsv")))

    def test_ambiguous_folder_is_never_attributed(self):
        os.makedirs(os.path.join(self.root, "companies", "acme", "labs", "projects", "site"))
        for co in ("acme", "acme-labs"):
            got, stats = self.sessions(co)
            self.assertEqual(got, [], co)
            self.assertEqual(stats.get("cursor_ambiguous_folder"), 1, co)


class GrokDates(Base):
    """Grok timestamps in seconds (what Grok writes) and milliseconds both land in the right year."""

    def grok(self, sid, ts):
        d = os.path.join(self.home, ".grok", "sessions", "x", sid)
        write(os.path.join(d, "chat_history.jsonl"), json.dumps(dict(type="user", prompt_index=0, content=[dict(type="text", text="grok prompt " + sid)])) + "\n")
        write(os.path.join(d, "updates.jsonl"), json.dumps(dict(timestamp=ts, params=dict(update=dict(sessionUpdate="user_message_chunk", _meta=dict(promptIndex=0))))) + "\n")
        write(os.path.join(d, "summary.json"), json.dumps(dict(info=dict(id=sid, cwd=self.root + "/companies/acme/projects/p"))))

    def test_seconds_and_milliseconds_are_kept(self):
        secs = int(__import__("datetime").datetime(YEAR, 3, 1, 12).timestamp())
        self.grok("gsecs1", secs)
        self.grok("gmils1", secs * 1000)
        self.grok("gold01", secs - 400 * 86400)  # the year before: dropped
        r = self.py("import json, other_ais, sources\nss = other_ais.other_sessions()\n"
                    "print(json.dumps([[s['sid'], str(s['prompts'][0][0].date())] for s in ss] + [dict(sources.STATS)]))")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(sorted(out[:-1]), [["gkgmils1", f"{YEAR}-03-01"], ["gkgsecs1", f"{YEAR}-03-01"]])
        self.assertEqual(out[-1].get("grok_company"), 2)
        self.assertEqual(out[-1].get("grok_other_year"), 1)


class TeamCardScope(Base):
    """Team card: top words, typos and openers come only from company sessions; no other-company or
    general counts; a card that fails the scan is not written."""

    def setUp(self):
        super().setUp()
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-acme", "a1.jsonl"), claude_session(self.root + "/companies/acme", ["rocketship launch checklist", "rocketship launch again"]))
        write(os.path.join(P, "-root", "b1.jsonl"), claude_session(self.root, ["zorblax landlord dispute zorblax", "zorblax landlord dispute again"]))
        write(os.path.join(P, "-glob", "c1.jsonl"), claude_session(self.root + "/companies/globex-industries", ["quuxcorp board deck numbers"]))

    def card(self, *extra, **env):
        for s in ("stats.py", "voice.py", "mine.py"):
            r = self.run_script(s, **env)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        return self.run_script("team_card.py", "--name", "Alex Doe", "--email", j("alex", "@", "example", ".org"), *extra, **env)

    def test_words_and_counts_are_company_only(self):
        r = self.card(WRAPPED_COUNT_GENERAL="1")  # general sessions counted, still never in words
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        card = json.loads(read(os.path.join(d, "team-card.json")))
        words = [w for w, _ in card["top_words"]]
        self.assertIn("rocketship", words)
        for word in ("zorblax", "landlord", "dispute", "quuxcorp"):
            self.assertNotIn(word, json.dumps(card))
        self.assertEqual(set(card["sources"]), {"company", "year", "sessions"})
        voice = read(os.path.join(d, "voice.json")) + read(os.path.join(d, "allwords.json"))
        self.assertNotIn("zorblax", voice)  # typos and openers too
        self.assertNotIn("landlord", voice)

    def test_personal_number_in_card_text_is_redacted(self):
        phone = j("(415) ", "555-", "0134")
        r = self.card("--persona-line", "call me at " + phone)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        card = read(os.path.join(self.root, "workspace", "hq-wrapped", "acme", "team-card.json"))
        self.assertNotIn("0134", card)
        self.assertIn("call me at [REDACTED]", card)

    def test_card_that_fails_the_scan_is_not_written(self):
        card = os.path.join(self.root, "workspace", "hq-wrapped", "acme", "team-card.json")
        self.assertEqual(self.card().returncode, 0)
        self.assertTrue(os.path.exists(card))
        r = self.card("--persona", "Globex Industries fan")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NOT WRITTEN", r.stdout)
        self.assertIn("card.persona: other-company", r.stdout)
        self.assertNotIn("Globex", r.stdout + r.stderr)
        self.assertFalse(os.path.exists(card))  # the earlier card is removed too


# More shapes for redaction and the scan. Built from pieces.
PW = j("Hunter2", "xyzzy")
NEW_SHAPES = {
    "pg-password": j("PG", "PASS", "WORD=", PW, " psql -h db"),
    "service-secret": j("MY_SERVICE", "_SEC", "RET=", PW),
    "mysql-p": j("mysql -uroot -", "p", PW, " prod"),
    "prose-password": j("my pass", "word is ", PW),
    "url-password": j("postgres://app:", PW, "@db.internal:5432/x"),
    "ssn": j("ssn 123-", "45-", "6789"),
    "card": j("card 4111 ", "1111 1111 ", "1111"),
    "phone": j("call me at (415) ", "555-", "0134"),
    "ipv4": j("ssh into 10.", "20.30.", "40"),
    "home-path": j("open /Us", "ers/jdoe/Documents/divorce.pdf"),
    "linux-home": j("cd /ho", "me/jdoe/notes"),
    "gitlab": j("gl", "pat-", "abcdEFGH1234ijklMNOP"),
    "huggingface": j("h", "f_", "abcdEFGHijklMNOPqrstUVWXyz012345"),
}
SECRET_PART = {"pg-password": PW, "service-secret": PW, "mysql-p": PW, "prose-password": PW, "url-password": PW,
               "ssn": "6789", "card": "4111 1111", "phone": "0134", "ipv4": "30.40", "home-path": "jdoe",
               "linux-home": "jdoe", "gitlab": "ijklMNOP", "huggingface": "qrstUVWX"}
STILL_SAFE = ["total_tokens: 1234", "outputTokens: 99", "passwordProtected: false", "v1.2.3 shipped",
              "call it on 2026-03-01 at 10:00", "1,234,567 tokens", "we are on /Users/Shared today"]


class NewRedactionShapes(Base):
    def test_each_new_shape_is_redacted_and_scanned(self):
        r = self.py("import json, sources\nd = json.loads(%r)\n"
                    "print(json.dumps({k: [sources.redact(v), sources.scan_text(v)] for k, v in d.items()}))" % json.dumps(NEW_SHAPES))
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for name, part in SECRET_PART.items():
            red, rules = got[name]
            self.assertIn("[REDACTED]", red, name)
            self.assertNotIn(part, red, name)
            self.assertTrue(rules, f"{name} not flagged by scan_text")

    def test_numbers_and_flags_are_not_secrets(self):
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % STILL_SAFE)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), STILL_SAFE):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)


class PlainWordCompanies(Base):
    """Other companies whose slug or name is an ordinary word are caught by the scan in plain text."""

    def setUp(self):
        super().setUp()
        set_manifest(self.root, [("acme", "Acme"), ("voyage", "Voyage"), ("ridge", "Ridge Partners")])

    def scan(self, body):
        d = os.path.join(self.tmp, "deck")
        shutil.rmtree(d, ignore_errors=True)
        write(os.path.join(d, "index.html"), "<!doctype html>\n<html><body>\n" + body + "\n</body></html>\n")
        return self.run_script("scan_deck.py", d)

    def test_plain_word_names_fail_the_scan(self):
        for line in ("Voyage wants the renewal at a discount", "the ridge team asked for a refund", "Ridge Partners called"):
            r = self.scan("<p>" + line + "</p>")
            self.assertEqual(r.returncode, 1, line + r.stdout)
            self.assertIn("other-company", r.stdout)
        r = self.scan("<p>make the acme button pop</p>")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_mixed_deck_fails_on_each_line(self):
        body = "\n".join([
            "<p>\"Voyage wants the renewal at a discount\"</p>",
            "<p>open " + j("/Us", "ers/jdoe/Documents/divorce.pdf") + "</p>",
            "<p>call me at " + j("(415) ", "555-", "0134") + "</p>",
            "<p>run with " + j("PG", "PASS", "WORD=", PW) + "</p>",
        ])
        r = self.scan(body)
        self.assertEqual(r.returncode, 1, r.stdout)
        for rule in ("other-company", "home-path", "phone", "secret-assignment"):
            self.assertIn(rule, r.stdout)
        self.assertNotIn(PW, r.stdout + r.stderr)
        self.assertNotIn("jdoe", r.stdout + r.stderr)

    def test_quotes_drop_plain_word_names(self):
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-acme", "a1.jsonl"), claude_session(self.root + "/companies/acme", [
            "Voyage wants the renewal at a discount lol", "ship the acme page lol amazing"]))
        r = self.run_script("mine.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_script("voice.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        quotes = read(os.path.join(d, "prompts.tsv")) + read(os.path.join(d, "spicy.json")) + read(os.path.join(d, "sample.txt"))
        self.assertIn("ship the acme page", quotes)
        self.assertNotIn("Voyage", quotes)


# ----------------------------------------------------------------------------- name matching, scope, owner confirmation
class PrefixCompanyWords(Base):
    """Bound to acme, "Acme Labs" and "acme-labs" in plain text are another company everywhere."""

    def setUp(self):
        super().setUp()
        set_manifest(self.root, [("acme", "Acme"), ("acme-labs", "Acme Labs")])

    def test_word_checks(self):
        texts = ["Acme Labs wants the pricing page redone", "acme-labs churn numbers", "acme launch day", "Acme shipped it"]
        r = self.py("import json, sources\nprint(json.dumps([[sources.mentions_other_company(t), sources.mentions_other_company(t, strict=True), "
                    "sources.clean(t)] for t in %r]))" % texts)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual([g[:2] for g in got], [[True, True], [True, True], [False, False], [False, False]])
        self.assertEqual([g[2] is None for g in got], [True, True, False, False])
        # Bound to acme-labs: its own name is not another company, but plain "Acme" is.
        r = self.py("import json, sources\nprint(json.dumps([sources.mentions_other_company(t, strict=True) for t in %r]))" % texts,
                    WRAPPED_COMPANY="acme-labs")
        self.assertEqual(json.loads(r.stdout), [False, False, True, True])

    def test_quotes_and_scan(self):
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-acme", "a1.jsonl"), claude_session(self.root + "/companies/acme/projects/p", [
            "Acme Labs wants the pricing page redone lol", "acme-labs churn numbers for the board lol", "ship the onboarding flow today lol"]))
        for s in ("voice.py", "mine.py"):
            r = self.run_script(s)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        quotes = "".join(read(os.path.join(d, f)) for f in ("prompts.tsv", "sample.txt", "spicy.json", "voice.json", "allwords.json"))
        self.assertIn("ship the onboarding flow", quotes)
        self.assertNotIn("pricing page", quotes)
        self.assertNotIn("churn", quotes)
        deck = os.path.join(self.tmp, "deck")
        write(os.path.join(deck, "index.html"), "<!doctype html>\n<html><body>\n<p>Acme Labs wants the pricing page redone</p>\n"
                                                "<p>acme-labs churn numbers</p>\n<p>acme launch day</p>\n</body></html>\n")
        r = self.run_script("scan_deck.py", deck)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("index.html:3: other-company", r.stdout)
        self.assertIn("index.html:4: other-company", r.stdout)
        self.assertNotIn("index.html:5:", r.stdout)


class WorktreeAndTextScope(Base):
    """Worktrees of a company repo are company work; HQ-root sessions that only name the company's folder count
    but are never quoted."""

    def test_worktree_quoted_and_root_text_counted(self):
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-wt", "w1.jsonl"), claude_session(self.root + "/workspace/worktrees/rocket-app/feat-x", ["add the pricing toggle"]))
        write(os.path.join(P, "-root", "r1.jsonl"), claude_session(self.root, ["update companies/acme/knowledge/faq.md with zorblax pricing"]))
        for s in ("stats.py", "voice.py", "mine.py"):
            r = self.run_script(s)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        self.assertEqual(json.loads(read(os.path.join(d, "stats.json")))["total"], 2)
        quotes = "".join(read(os.path.join(d, f)) for f in ("prompts.tsv", "sample.txt", "spicy.json", "voice.json", "allwords.json"))
        self.assertIn("add the pricing toggle", read(os.path.join(d, "prompts.tsv")))
        self.assertNotIn("zorblax", quotes)
        src = json.loads(read(os.path.join(d, "mine.json")))["sources"]
        self.assertEqual(src.get("claude_company-text"), 1)

    def test_general_count_is_reported(self):
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-side", "s1.jsonl"), claude_session(self.home + "/side", ["something personal"]))
        r = self.run_script("stats.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 session(s) outside this company's folders", r.stderr)
        self.assertIn("WRAPPED_COUNT_GENERAL=1", r.stderr)


class OwnerConsent(DeployGate):
    """Nothing is deployed, shared or sent without the owner's answer; old pages of the owner only."""

    def test_no_answer_means_no_deploy(self):
        self.answer = None
        for extra in ((), ("--regate",)):
            if extra:
                self.set_state(apps=[dict(id="a", name="hq-wrapped-alex", ownerId="user-1", accessMode="public")])
            r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme", *extra)
            self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
            self.assertIn("owner did not confirm", r.stdout)
            self.assertFalse(self.deployed())

    def test_regate_is_named_in_the_question(self):
        self.set_state(apps=[dict(id="a", name="hq-wrapped-alex", ownerId="user-1", accessMode="public")])
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), "hq-wrapped-alex", "acme", "--regate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("puts the company gate back on", r.stdout)

    def apps(self):
        return [dict(id="1", name="hq-wrapped-alex", ownerId="user-1", accessMode="company"),
                dict(id="2", name="hq-wrapped-sam", ownerId="user-2", accessMode="public"),
                dict(id="3", name="hq-wrapped-acme", ownerId="user-1", accessMode="company")]

    def test_old_pages_are_listed_and_only_own_taken_down(self):
        self.set_state(apps=self.apps())
        new = "hq-wrapped-alex-8542f3"
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), new, "acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("still up: hq-wrapped-alex.", r.stdout)
        self.assertIn("Deploy and take down old", r.stdout)
        self.assertNotIn("hq-wrapped-sam", r.stdout)       # someone else's app is never offered
        self.assertNotIn("hq-wrapped-acme", r.stdout)      # the team deck is not an old personal page
        self.assertNotIn("takedown", read(self.hq_calls))
        os.remove(self.hq_calls)
        self.answer = "Deploy and take down old"
        r = self.run_script("deploy_deck.py", self.deck_dir("<div>fine</div>"), new, "acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = read(self.hq_calls)
        self.assertIn("deploy takedown 1 --company acme", calls)   # by app id
        self.assertNotIn("hq-wrapped-sam", calls.replace("deploy list", ""))
        self.assertEqual(calls.count("takedown"), 1)

    def test_send_link_needs_the_owner(self):
        to = j("sam", "@", "example", ".test")
        self.answer = None
        r = self.run_script("send_link.py", to, "My Wrapped: https://example.test")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.hq_calls) and "dm send" in read(self.hq_calls))
        self.answer = "Send"
        r = self.run_script("send_link.py", to, "My Wrapped: https://example.test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Send this message to " + to, r.stdout)
        self.assertIn("dm send " + to, read(self.hq_calls))
        for bad in (("a@x.test,b@x.test", "hi"), ("#general", "hi")):
            self.assertEqual(self.run_script("send_link.py", *bad).returncode, 2)
        r = self.run_script("send_link.py", to, "see " + j("/Us", "ers/jdoe/x"))
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_share_card_needs_the_owner(self):
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, ".hq-wrapped"), "a").close()
        write(os.path.join(d, "team-card.json"), json.dumps(dict(company="acme", name="Alex", email=j("alex", "@", "example", ".org"),
                                                                 sessions=3, top_words=[["rocketship", 2]])))
        dst = os.path.join(self.root, "companies", "acme", "projects", "hq-wrapped", "team", "alex-example-org.json")
        self.answer = None
        r = self.run_script("share_card.py")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(dst))
        self.answer = "Share"
        r = self.run_script("share_card.py")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(dst))
        self.assertIn("sync push --company acme companies/acme/projects/hq-wrapped/team/alex-example-org.json", read(self.hq_calls))

    def test_no_one_to_ask_is_no(self):
        # No Mac dialog and no terminal (a new session has no controlling terminal): the answer is no.
        r = subprocess.run([sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0, %r)\nimport consent\n"
                            "consent._dialog = lambda *a: 'unavailable'\nprint(consent.ask('t', ['x'], ['Deploy']))" % SCRIPTS],
                           env=self.env(), capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, start_new_session=True)
        self.assertEqual(r.stdout.strip(), "None", r.stderr)
        self.assertIn("no one to ask", r.stderr)


ROUND2 = {
    "numeric-password": j("PG", "PASS", "WORD=", "482913"),
    "db-pass": j("DB_PA", "SS=", PW),
    "bare-pass": j("export PA", "SS=", PW),
    "pw-is": j("the pw is ", PW),
    "password-s": j("my pass", "word's ", PW),
    "redis": j("redis-cli -h db -a ", PW),
    "sshpass": j("sshpass -p ", PW, " ssh box"),
    "curl-u": j("cu", "rl -", "u ad", "min", ":", PW, " https://x"),
    "ssn-nodash": j("ssn 123", "45", "6789"),
    "iban": j("GB82 WEST ", "1234 5698 ", "7654 32"),
    "file-url": j("file:///Us", "ers/jdoe/x.pdf"),
    "json-escaped": j("\\/Us", "ers\\/jdoe\\/x"),
}
ROUND2_PART = {"numeric-password": "482913", "db-pass": PW, "bare-pass": PW, "pw-is": PW, "password-s": PW, "redis": PW,
               "sshpass": PW, "curl-u": PW, "ssn-nodash": "6789", "iban": "5698", "file-url": "jdoe",
               "json-escaped": "jdoe"}
ROUND2_SAFE = ["bypass: true", "compass=north", "max_token: 5", "the pass rate is 90%", "passes: 12"]


class RedactionRound2(Base):
    def test_new_shapes(self):
        r = self.py("import json, sources\nd = json.loads(%r)\n"
                    "print(json.dumps({k: [sources.redact(v), sources.scan_text(v)] for k, v in d.items()}))" % json.dumps(ROUND2))
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for name, part in ROUND2_PART.items():
            red, rules = got[name]
            self.assertIn("[REDACTED]", red, name)
            self.assertNotIn(part, red, name)
            self.assertTrue(rules, f"{name} not flagged by scan_text")

    def test_still_safe(self):
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % ROUND2_SAFE)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), ROUND2_SAFE):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)


# ----------------------------------------------------------------------------- terminal confirmation, folders, prose
def _tty_in_pty(answer_fn, actions):
    """Run consent._tty in a pty child (its own terminal) and answer it. Returns the child's result."""
    import pty, re as _re, select, time
    pid, fd = pty.fork()
    if pid == 0:
        try:
            sys.path.insert(0, SCRIPTS)
            import consent
            r = consent._tty("t", ["one line"], actions)
            sys.stdout.write("\nRESULT=%s\n" % r)
            sys.stdout.flush()
        finally:
            os._exit(0)
    buf, sent, deadline = b"", False, time.time() + 30
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        if not sent and b"cancels:" in buf:
            code = _re.search(rb"type the code (\w+)", buf).group(1).decode()
            os.write(fd, (answer_fn(code) + "\n").encode())
            sent = True
    os.waitpid(pid, 0)
    os.close(fd)
    m = _re.search(rb"RESULT=([^\r\n]*)", buf)
    return m.group(1).decode() if m else None


class TerminalConfirmation(unittest.TestCase):
    """The terminal path works on a real terminal: the right code chooses, anything else is no."""

    ACTIONS = ["Deploy", "Deploy and take down old"]

    def test_right_code_chooses(self):
        self.assertEqual(_tty_in_pty(lambda c: c + " 1", self.ACTIONS), "Deploy")
        self.assertEqual(_tty_in_pty(lambda c: c + " 2", self.ACTIONS), "Deploy and take down old")

    def test_anything_else_is_no(self):
        self.assertEqual(_tty_in_pty(lambda c: "ZZZZZZ 1", self.ACTIONS), "None")
        self.assertEqual(_tty_in_pty(lambda c: "", self.ACTIONS), "None")
        self.assertEqual(_tty_in_pty(lambda c: c + " 9", self.ACTIONS), "None")


class DialogAnswer(unittest.TestCase):
    """The dialog's answer is read by exact button name (no dialog is shown here)."""

    def parse(self, out, actions):
        sys.path.insert(0, SCRIPTS)
        import consent
        return consent.parse_dialog(out, actions)

    def test_exact_button(self):
        acts = ["Deploy", "Deploy and take down old"]
        self.assertEqual(self.parse("button returned:Deploy and take down old, gave up:false\n", acts), "Deploy and take down old")
        self.assertEqual(self.parse("button returned:Deploy, gave up:false\n", acts), "Deploy")
        self.assertIsNone(self.parse("button returned:Deploy, gave up:true\n", acts))
        self.assertIsNone(self.parse("button returned:Something else, gave up:false\n", acts))
        self.assertIsNone(self.parse("", acts))


class FoldersOutsideHq(Base):
    """Folder rules only count inside this HQ root."""

    def test_outside_hq_lookalike_folders_are_not_company(self):
        H = self.home
        cases = {
            H + "/side/workspace/worktrees/acme-notes/x": "general",
            H + "/side/repos/private/acme-site": "general",
            H + "/elsewhere/companies/acme/projects/p": "general",
            H + "/elsewhere/companies/globex-industries/p": "other",
            self.root + "/workspace/worktrees/acme-notes/x": "company",
        }
        r = self.py("import json, sources\nprint(json.dumps({c: sources.classify({c}, '') for c in %r}))" % list(cases))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), cases)

    def test_outside_hq_worktree_is_not_quoted(self):
        P = os.path.join(self.home, ".claude", "projects")
        write(os.path.join(P, "-side", "s1.jsonl"), claude_session(self.home + "/side/workspace/worktrees/acme-notes/x",
                                                                    ["letter to my landlord about the deposit"]))
        for s in ("voice.py", "mine.py"):
            r = self.run_script(s)
            self.assertEqual(r.returncode, 0, f"{s}: {r.stderr[-2000:]}")
        d = os.path.join(self.root, "workspace", "hq-wrapped", "acme")
        out = "".join(read(os.path.join(d, f)) for f in ("prompts.tsv", "sample.txt", "voice.json", "allwords.json"))
        self.assertNotIn("landlord", out)


ORDINARY = ["the password is wrong again", "my password is too short", "password was reset yesterday",
            "the pw is fine", "password is wrong.", "run it from ~/hq", "cd ~/Downloads", "about ~/2 hours",
            "version 1.2.3.4 shipped", "release 10.0.0.1 is out", "we upgraded to v2 today"]


class OrdinaryTextPasses(Base):
    def test_ordinary_lines_are_not_redacted_or_flagged(self):
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % ORDINARY)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), ORDINARY):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)

    def test_ordinary_deck_scans_clean(self):
        d = os.path.join(self.tmp, "deck")
        write(os.path.join(d, "index.html"), "<!doctype html>\n<html><body>\n" + "\n".join("<p>" + s + "</p>" for s in ORDINARY)
              + "\n</body></html>\n")
        r = self.run_script("scan_deck.py", d)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_value_like_password_is_still_redacted(self):
        for s in (j("the pass", "word is ", PW), j("password is ", "Tr0ub4dor"), j("pw is ", "correcthorsebattery")):
            r = self.py("import sources\nprint(sources.redact(%r))" % s)
            self.assertIn("[REDACTED]", r.stdout, s)
        r = self.py("import sources\nprint(sources.scan_text(%r))" % j("ssh into 10.", "20.30.", "40"))
        self.assertIn("ipv4", r.stdout)


WORD_PASSWORDS = ["sunshine", "dragon", "letmein", "qwerty", "football", "bluebird", "summer"]
PASSWORD_PROSE = ["password is wrong", "password was reset", "my password is required", "the password is wrong again",
                  "my password is too short", "the pw is fine", "password is wrong."]


class WordPasswords(Base):
    """A password that is an ordinary word is still redacted; words that describe a password are not."""

    def test_word_passwords_are_redacted_and_scanned(self):
        lines = []
        for w in WORD_PASSWORDS:
            lines += [j("my pass", "word is ", w), j("the wifi pass", "word is ", w), j("pw is ", w)]
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % lines)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), lines):
            word = s.rsplit(" ", 1)[1]
            self.assertNotIn(word, red, s)
            self.assertIn("[REDACTED]", red, s)
            self.assertIn("password-prose", rules, s)

    def test_prose_about_a_password_passes(self):
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % PASSWORD_PROSE)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), PASSWORD_PROSE):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)

    def test_deck_with_a_word_password_fails_the_scan(self):
        d = os.path.join(self.tmp, "deck")
        write(os.path.join(d, "index.html"), "<!doctype html>\n<html><body>\n<p>" + j("my pass", "word is ", "sunshine")
              + "</p>\n<p>password is wrong</p>\n</body></html>\n")
        r = self.run_script("scan_deck.py", d)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("index.html:3: password-prose", r.stdout)
        self.assertNotIn("index.html:4:", r.stdout)
        self.assertNotIn("sunshine", r.stdout + r.stderr)


PW_WORD = j("pass", "word")
# (text, value that must not survive). Lead-in words before the value are read past.
LEAD_IN_PASSWORDS = [
    (f"my {PW_WORD} is set to bluebird", "bluebird"),
    (f"{PW_WORD} is now sunshine", "sunshine"),
    (f"{PW_WORD} is still dragon", "dragon"),
    (f"{PW_WORD} was changed to letmein", "letmein"),
    (f"the {PW_WORD} is just qwerty", "qwerty"),
    (f"{PW_WORD} is the word bluebird", "bluebird"),
    (f"{PW_WORD} was reset to football", "football"),
    (f"new {PW_WORD} is: hunter", "hunter"),
    (f"the {PW_WORD} for the router is football", "football"),
    (f"{PW_WORD} for wifi: bluebird", "bluebird"),
]
PASSWORD_PROSE_MORE = [f"{PW_WORD} is case-sensitive", f"my {PW_WORD} is expired", f"forgot my {PW_WORD} lol",
                       f"{PW_WORD} is weak, fix it", f"{PW_WORD} is invalid.", f"{PW_WORD} is hashed with bcrypt",
                       f"the {PW_WORD} is in 1password", f"what is my {PW_WORD}", f"{PW_WORD} is set",
                       f"{PW_WORD} is still wrong", f"{PW_WORD} is now required"]


class LeadInPasswords(Base):
    """Words like "set to", "now", "just", "the word" or "for the router" before a password do not hide it."""

    def test_value_after_lead_in_words_is_redacted(self):
        texts = [t for t, _ in LEAD_IN_PASSWORDS]
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % texts)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), (text, value) in zip(json.loads(r.stdout), LEAD_IN_PASSWORDS):
            self.assertNotIn(value, red, text)
            self.assertIn("[REDACTED]", red, text)
            self.assertIn("password-prose", rules, text)

    def test_prose_still_passes(self):
        texts = PASSWORD_PROSE + PASSWORD_PROSE_MORE
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % texts)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), s in zip(json.loads(r.stdout), texts):
            self.assertEqual(red, s)
            self.assertEqual(rules, [], s)


PW_VALUE = j("Hunter", "2xyzzy")
# (text, values that must not survive). A second mention on the same line is checked too.
SAME_LINE_PASSWORDS = [
    (f"{PW_WORD} is wrong, the wifi {PW_WORD} is bluebird", ["bluebird"]),
    (f"my old {PW_WORD} was reset yesterday and the new {PW_WORD} is sunshine", ["sunshine"]),
    (f"db {PW_WORD}: {PW_VALUE}, admin {PW_WORD} is sunshine", [PW_VALUE, "sunshine"]),
    (f"{PW_WORD} for db is {PW_VALUE} and the admin {PW_WORD} is sunshine", [PW_VALUE, "sunshine"]),
    (f"{PW_WORD} is: [REDACTED] and pw is summer", ["summer"]),
    (f"{PW_WORD} is\nbluebird", ["bluebird"]),
]


class SameLinePasswords(Base):
    """Every "password is" on a line is checked, and the value may sit on the next line."""

    def test_every_mention_is_checked(self):
        texts = [t for t, _ in SAME_LINE_PASSWORDS]
        r = self.py("import json, sources\nprint(json.dumps([[sources.redact(s), sources.scan_text(s)] for s in %r]))" % texts)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (red, rules), (text, values) in zip(json.loads(r.stdout), SAME_LINE_PASSWORDS):
            for v in values:
                self.assertNotIn(v, red, text)
            self.assertIn("[REDACTED]", red, text)
            self.assertTrue(rules, text)

    def test_redacted_line_scans_clean(self):
        # After redaction nothing on the line is left for the scan to find.
        texts = [t for t, _ in SAME_LINE_PASSWORDS]
        r = self.py("import json, sources\nprint(json.dumps([sources.scan_text(sources.redact(s)) for s in %r]))" % texts)
        self.assertEqual(r.returncode, 0, r.stderr)
        for rules, text in zip(json.loads(r.stdout), texts):
            self.assertEqual(rules, [], text)

    def test_second_line_only_after_an_empty_lead(self):
        for s in (f"{PW_WORD} is wrong\nbluebird is my cat", f"{PW_WORD} is set\nsee you tomorrow"):
            r = self.py("import sources\nprint(repr(sources.redact(%r)))" % s)
            self.assertEqual(r.stdout.strip(), repr(s))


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
