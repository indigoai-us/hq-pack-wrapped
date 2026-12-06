"""Scan a built Wrapped deck and deploy it only when the scan is clean.

Usage: python3 -I deploy_deck.py <deck folder> <app name> <company> [--regate]
       python3 -I deploy_deck.py --app-name <email>

--app-name prints the person's own deploy name, hq-wrapped-<email name>-<6 hex>,
which is unique per person (two people named Alex never share an app).

1. Copies the deck folder to a private staging folder, so the files that are
   deployed are exactly the files that were scanned.
2. Refuses any file type the scanner cannot read (anything other than text
   files, fonts and images).
3. Runs the scan_deck.py checks on the copy. Any hit stops here: nothing is
   deployed, and only the rule and line number are printed.
4. Checks the app name in the company's deploy org. It refuses when an app with
   that name belongs to someone else, or when the owner's own app is public.
   --regate puts the company gate back on the owner's own public app; the owner
   still confirms it in step 5. It never makes or keeps an app public.
5. Asks the owner (consent.py: a Mac dialog, else a one-time code typed back in
   the terminal; never a flag). The question names the app, the company, the
   file count, any --regate, and the owner's older Wrapped pages that are still
   up, with an option to take those down after the deploy. No yes, no deploy.
6. Deploys the copy, company-gated, with the project-summary deploy script
   (HQ_DEPLOY_SUMMARY_REGATE=1, so a public app is never kept public).
7. Reads the app's access mode back and fails unless it is "company". If it is
   not, the app is taken down.
8. Takes down the owner's older Wrapped pages if they chose that, else lists
   them as still up. Apps owned by anyone else are never touched.

Exits 0 when deployed, 1 when the scan found something (not deployed), 2 when
the input is wrong or a step could not run, 3 when the app name is refused or
the final access mode is not company, 4 when the owner did not confirm, or the
deploy script's own exit code when the deploy itself fails."""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import consent  # noqa: E402
import scan_deck  # noqa: E402
import sources  # noqa: E402

# Binary types the deck may carry, with the file signature each must start with.
MAGIC = {
    ".woff2": (b"wOF2",), ".woff": (b"wOFF",), ".ttf": (b"\x00\x01\x00\x00", b"true"), ".otf": (b"OTTO",),
    ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"), ".webp": (b"RIFF",), ".ico": (b"\x00\x00\x01\x00",),
}
APP = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
DEPLOY = os.path.join(".claude", "skills", "project-summary", "scripts", "deploy-summary.sh")


def fail(msg, code=2):
    print(f"deploy_deck: {msg}", file=sys.stderr)
    return code


def _binary_ok(path, ext):
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return any(head.startswith(sig) for sig in MAGIC[ext])


def app_name_for(email):
    """Deploy name unique to one person: hq-wrapped-<email name>-<first 6 hex of sha256(email)>."""
    email = (email or "").strip().lower()
    if "@" not in email:
        raise ValueError("an email address is needed")
    local = re.sub(r"[^a-z0-9]+", "-", email.split("@", 1)[0]).strip("-")[:30].strip("-") or "me"
    return f"hq-wrapped-{local}-{hashlib.sha256(email.encode()).hexdigest()[:6]}"


def hq_json(*args):
    """Run an hq CLI command that prints JSON. Returns the parsed value or None."""
    try:
        r = subprocess.run(["hq", *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def my_ids():
    who = hq_json("whoami", "--json")
    if not isinstance(who, dict):
        return set()
    return {str(who[k]) for k in ("sub", "delegatedSub", "personUid") if who.get(k)}


def existing_app(app, company):
    """(ok, app record or None). ok is False when the lookup itself failed."""
    d = hq_json("deploy", "list", app, "--company", company, "--json")
    if not isinstance(d, dict) or not isinstance(d.get("apps"), list):
        return False, None
    return True, next((a for a in d["apps"] if isinstance(a, dict) and a.get("name") == app), None)


def preflight(app, company, regate):
    """None when the deploy may go ahead, else (exit code, message)."""
    me = my_ids()
    if not me:
        return 2, "cannot confirm who you are (hq whoami --json failed); sign in with hq login and try again"
    ok, rec = existing_app(app, company)
    if not ok:
        return 2, f"cannot list deploy apps in {company}; nothing deployed"
    if rec is None:
        return None  # a new app: created company-gated and owned by you
    if str(rec.get("ownerId") or "") not in me:
        return 3, (f"an app named {app} already exists in {company} and belongs to someone else. "
                   "Nothing deployed. Use your own name: deploy_deck.py --app-name <your email>")
    if rec.get("accessMode") == "public" and not regate:
        return 3, (f"your app {app} is public. Nothing deployed. A Wrapped deck is company-only: ask the owner, and only "
                   "after their yes in this session run again with --regate to put the company gate back on")
    return None


def old_apps(app, company, me):
    """The caller's own older personal Wrapped apps in this company (for example
    hq-wrapped-<firstname>), never the team deck and never anyone else's.
    A list of (app id, name); an app without an id is left out."""
    d = hq_json("deploy", "list", "hq-wrapped-", "--company", company, "--json")
    if not isinstance(d, dict) or not isinstance(d.get("apps"), list):
        return []
    out = []
    for a in d["apps"]:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        if (name.startswith("hq-wrapped-") and name != app and name != f"hq-wrapped-{company}"
                and str(a.get("ownerId") or "") in me and a.get("status") not in ("inactive", "deleted")
                and a.get("id")):
            out.append((str(a["id"]), name))
    return sorted(out)


def final_mode(app, company):
    d = hq_json("deploy", "inspect", app, "--company", company, "--json")
    return d.get("accessMode") if isinstance(d, dict) else None


def unscannable(folder):
    """Files the scan cannot check: hidden files, symlinks, unknown types, and
    binary files whose contents do not match their extension."""
    bad = []
    for d, dirs, names in os.walk(folder):
        for n in dirs + names:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, folder)
            low = n.lower()
            ext = os.path.splitext(low)[1]
            if os.path.islink(p) or low.startswith("."):
                bad.append(rel)
            elif n in names and not low.endswith(scan_deck.TEXT_EXT) and not (ext in MAGIC and _binary_ok(p, ext)):
                bad.append(rel)
    return sorted(bad)


def main(argv):
    if len(argv) == 3 and argv[1] == "--app-name":
        try:
            print(app_name_for(argv[2]))
        except ValueError as e:
            return fail(str(e))
        return 0
    regate = "--regate" in argv[1:]
    argv = [a for a in argv if a != "--regate"]
    if len(argv) != 4:
        return fail("usage: deploy_deck.py <deck folder> <app name> <company> [--regate]")
    deck, app, company = argv[1], argv[2], argv[3]
    if not os.path.isdir(deck) or not os.path.isfile(os.path.join(deck, "index.html")):
        return fail(f"{deck} is not a deck folder with an index.html")
    if not APP.match(app):
        return fail("app name must be lowercase letters, digits and dashes")
    if company not in sources.MANIFEST:
        return fail(f"company {company!r} is not in companies/manifest.yaml")
    if company != sources.COMPANY:
        # The scan's other-company filter is built for the bound company, so a deck
        # may only deploy into that company's org.
        return fail(f"company {company!r} is not the bound company {sources.COMPANY!r}; bind the session to it first")
    root = sources.ROOT
    script = os.path.join(root or "", DEPLOY)
    if not root or not os.path.isfile(script):
        return fail(f"cannot find {DEPLOY} under the HQ root")

    bad = unscannable(deck)
    if bad:
        for b in bad:
            print(f"{b}: file the scan cannot check (symlink, hidden, unknown type, or contents that do not match the name)")
        print(f"deploy_deck: NOT DEPLOYED, {len(bad)} file(s) the scan cannot check. Remove them and try again.")
        return 1
    stage = tempfile.mkdtemp(prefix="hq-wrapped-deploy-")
    os.chmod(stage, 0o700)
    try:
        copy = os.path.join(stage, os.path.basename(os.path.normpath(deck)))
        shutil.copytree(deck, copy, symlinks=False)
        bad = unscannable(copy)
        if bad:
            for b in bad:
                print(f"{b}: file the scan cannot check")
            print(f"deploy_deck: NOT DEPLOYED, {len(bad)} file(s) the scan cannot check. Remove them and try again.")
            return 1
        code = scan_deck.main(["scan_deck.py", copy])
        if code != 0:
            print("deploy_deck: NOT DEPLOYED, the deck scan did not pass.")
            return 1 if code == 1 else 2
        refused = preflight(app, company, regate)
        if refused:
            code, msg = refused
            print(f"deploy_deck: NOT DEPLOYED. {msg}")
            return code
        team_deck = app == f"hq-wrapped-{company}"
        older = [] if team_deck else old_apps(app, company, my_ids())
        n_files = sum(len(f) for _, _, f in os.walk(copy))
        lines = [f"Deploy the HQ Wrapped deck \"{app}\" to {company}?",
                 f"{n_files} file(s), scanned clean. Every member of {company} can open it."]
        if regate:
            lines.append("Your app is public now; this puts the company gate back on.")
        actions = ["Deploy"]
        if older:
            lines.append("Your older Wrapped page(s) still up: " + ", ".join(n for _, n in older) + ".")
            actions.append("Deploy and take down old")
        choice = consent.ask("HQ Wrapped: deploy", lines, actions)
        if not choice:
            print("deploy_deck: NOT DEPLOYED. The owner did not confirm.")
            return 4
        env = dict(os.environ, HQ_DEPLOY_SUMMARY_REGATE="1")  # never keep an existing app public
        r = subprocess.run(["bash", script, copy, app, company], cwd=root, env=env, capture_output=True, text=True)
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
        if r.returncode != 0:
            return r.returncode
        said = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l and l.split("=", 1)[0] in ("MODE", "LIVE"))
        mode = final_mode(app, company)
        if said.get("MODE") != "company" or mode != "company":
            taken = subprocess.run(["hq", "deploy", "takedown", app, "--company", company], capture_output=True, text=True).returncode == 0
            print(f"deploy_deck: FAILED, the access mode is not company (deploy script said {said.get('MODE') or 'nothing'}, "
                  f"the app reads {mode or 'unknown'}). "
                  + ("The app was taken down." if taken else "TAKEDOWN FAILED: take it down in the HQ console now."))
            return 3
        print("deploy_deck: deployed company-only (access mode checked after the deploy)")
        if older and choice == "Deploy and take down old":
            for app_id, name in older:  # by id, so a name can never resolve to another app
                ok = subprocess.run(["hq", "deploy", "takedown", app_id, "--company", company],
                                    capture_output=True, text=True).returncode == 0
                print(f"deploy_deck: older page {name} " + ("taken down" if ok else "could NOT be taken down; take it down in the HQ console"))
        elif older:
            print("deploy_deck: your older Wrapped page(s) are still up: " + ", ".join(n for _, n in older)
                  + ". Run this again and choose 'Deploy and take down old', or take them down in the HQ console.")
        return 0
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
