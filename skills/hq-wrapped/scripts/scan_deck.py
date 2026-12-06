"""Scan a built Wrapped deck for secrets and other companies before it is deployed.

Usage: python3 -I scan_deck.py <index.html or deck folder>

Checks every text file (.html, .htm, .js, .css, .json, .txt, .svg) with the same
secret and personal-data rules as sources.redact() (keys, tokens, JWTs, private
keys, password values, database passwords, long ids, emails, card numbers,
SSNs, phone numbers, IP addresses, home folder paths) and the strict
other-company filter from sources.py (another company's slug or name in plain
text, even when it is an ordinary English word). Prints the rule and line number of each hit, never the matched text.
Exits 0 when clean, 1 on any hit, 2 when the path cannot be read.
Do not deploy when it exits non-zero."""
import os, sys

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources  # noqa: E402

TEXT_EXT = (".html", ".htm", ".js", ".mjs", ".css", ".json", ".txt", ".svg", ".md")


def files(path):
    if os.path.isfile(path):
        return [path]
    out = []
    for d, _, names in os.walk(path):
        out += [os.path.join(d, n) for n in sorted(names) if n.lower().endswith(TEXT_EXT)]
    return sorted(out)


def scan_file(path):
    hits = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for no, line in enumerate(f, 1):
            for rule in sources.scan_text(line):
                hits.append((no, rule))
            if sources.mentions_other_company(line, strict=True):
                hits.append((no, "other-company"))
    return hits


def main(argv):
    if len(argv) != 2:
        print("usage: scan_deck.py <index.html or deck folder>", file=sys.stderr)
        return 2
    path = argv[1]
    if not os.path.exists(path):
        print(f"scan_deck: {path} does not exist", file=sys.stderr)
        return 2
    found = 0
    try:
        targets = files(path)
        if not targets:
            print(f"scan_deck: no text files under {path}", file=sys.stderr)
            return 2
        for p in targets:
            rel = os.path.relpath(p, path) if os.path.isdir(path) else os.path.basename(p)
            for no, rule in scan_file(p):
                print(f"{rel}:{no}: {rule}")
                found += 1
    except OSError as e:
        print(f"scan_deck: cannot read {path}: {e.strerror}", file=sys.stderr)
        return 2
    if found:
        print(f"scan_deck: FAILED, {found} finding(s). Remove them and scan again. Do not deploy.")
        return 1
    print(f"scan_deck: clean ({len(targets)} file(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
