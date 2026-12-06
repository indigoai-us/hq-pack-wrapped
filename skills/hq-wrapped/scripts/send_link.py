"""Send the Wrapped link to one person, only after the owner confirms.

Usage: python3 -I send_link.py <recipient email> "<message with link>"

The recipient must be one email address (no group, channel or alias). The message
is scanned with the deck rules first (secrets, personal data, other companies).
Then the owner sees the recipient and the exact message (consent.py: a Mac dialog,
else a one-time code typed back in the terminal) and must choose Send. Only then
does it run `hq dm send <email> <message>`.

Exits 0 when sent, 1 when the message failed the scan, 2 on bad input or a failed
send, 4 when the owner did not confirm."""
import re, subprocess, sys
import os

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import consent  # noqa: E402
import sources  # noqa: E402

EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")


def main(argv):
    if len(argv) != 3:
        print("usage: send_link.py <recipient email> \"<message with link>\"", file=sys.stderr)
        return 2
    to, msg = argv[1].strip(), argv[2].strip()
    if not EMAIL.match(to):
        print("send_link: the recipient must be one email address", file=sys.stderr)
        return 2
    if not msg:
        print("send_link: empty message", file=sys.stderr)
        return 2
    hits = sources.scan_text(msg) + (["other-company"] if sources.mentions_other_company(msg, strict=True) else [])
    if hits:
        print("send_link: NOT SENT, the message failed the scan: " + ", ".join(sorted(set(hits))))
        return 1
    choice = consent.ask("HQ Wrapped: send the link", [f"Send this message to {to}?", "", msg], ["Send"])
    if choice != "Send":
        print("send_link: NOT SENT. The owner did not confirm.")
        return 4
    r = subprocess.run(["hq", "dm", "send", to, msg], capture_output=True, text=True)
    if r.returncode != 0:
        print("send_link: the send failed; nothing was confirmed as delivered.", file=sys.stderr)
        return 2
    print(f"send_link: sent to {to}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
