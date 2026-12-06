"""Share this person's team card with the company, only after the owner confirms.

Usage: python3 -I share_card.py

Reads team-card.json from the private output folder (written by team_card.py, which
scans it), scans it again, shows the owner what goes to the company vault
(consent.py: a Mac dialog, else a one-time code typed back in the terminal), and
only on Share copies it to companies/<company>/projects/hq-wrapped/team/ and runs
`hq sync push --company <company>` for that one file.

Exits 0 when shared, 1 when the card failed the scan, 2 on a missing card or a
failed push, 4 when the owner did not confirm."""
import json, os, shutil, subprocess, sys

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import consent  # noqa: E402
import sources  # noqa: E402


def scan(value, path="card"):
    hits = []
    if isinstance(value, dict):
        for k, v in value.items():
            if not (path == "card" and k == "email"):
                hits += scan(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            hits += scan(v, f"{path}[{i}]")
    elif isinstance(value, str):
        hits += [(path, r) for r in sources.scan_text(value)]
        if sources.mentions_other_company(value, strict=True):
            hits.append((path, "other-company"))
    return hits


def main(argv):
    src = os.path.join(sources.out_dir(), "team-card.json")
    try:
        card = json.load(open(src))
    except (OSError, ValueError):
        print("share_card: no team card; run team_card.py first", file=sys.stderr)
        return 2
    if card.get("company") != sources.COMPANY:
        print("share_card: the card is for another company", file=sys.stderr)
        return 2
    hits = scan(card)
    if hits:
        for field, rule in hits:
            print(f"{field}: {rule}")
        print("share_card: NOT SHARED, the card failed the scan.")
        return 1
    email = str(card.get("email") or "").lower()
    if "@" not in email:
        print("share_card: the card has no email", file=sys.stderr)
        return 2
    name = email.replace("@", "-").replace(".", "-") + ".json"
    rel = os.path.join("companies", sources.COMPANY, "projects", "hq-wrapped", "team", name)
    words = ", ".join(str(w) for w, _ in (card.get("top_words") or [])[:8])
    lines = [f"Share your team card with every member of {sources.COMPANY}?", "",
             f"Name: {card.get('name')}   Persona: {card.get('persona') or '-'}",
             f"Sessions: {card.get('sessions')}   Prompts: {card.get('prompts')}   Tokens: {card.get('tokens')}",
             f"Top words: {words or '-'}", f"Saved as {rel}"]
    if consent.ask("HQ Wrapped: share team card", lines, ["Share"]) != "Share":
        print("share_card: NOT SHARED. The owner did not confirm.")
        return 4
    dst = os.path.join(sources.ROOT, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    r = subprocess.run(["hq", "sync", "push", "--company", sources.COMPANY, rel], cwd=sources.ROOT,
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("share_card: the push failed; the card is saved locally at " + rel, file=sys.stderr)
        return 2
    print("share_card: shared " + rel)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
