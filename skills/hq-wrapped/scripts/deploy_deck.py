"""Scan a built Wrapped deck and deploy it only when the scan is clean.

Usage: python3 -I deploy_deck.py <deck folder> <app name> <company>

1. Copies the deck folder to a private staging folder, so the files that are
   deployed are exactly the files that were scanned.
2. Refuses any file type the scanner cannot read (anything other than text
   files, fonts and images).
3. Runs the scan_deck.py checks on the copy. Any hit stops here: nothing is
   deployed, and only the rule and line number are printed.
4. Deploys the copy, company-gated, with the project-summary deploy script.

Exits 0 when deployed, 1 when the scan found something (not deployed), 2 when
the input is wrong or a step could not run, or the deploy script's own exit
code when the deploy itself fails."""
import os, re, shutil, subprocess, sys, tempfile

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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
    if len(argv) != 4:
        return fail("usage: deploy_deck.py <deck folder> <app name> <company>")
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
        r = subprocess.run(["bash", script, copy, app, company], cwd=root)
        return r.returncode
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
