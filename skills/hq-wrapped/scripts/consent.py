"""Owner consent for the steps that publish or send: deploying the deck, sharing the
team card, and sending the link.

ask() shows what is about to happen to the person at the keyboard and returns the
action they chose, or None. It never takes a yes from an argument, an environment
variable, a file or standard input, so an agent cannot answer it for the owner by
passing a flag.

1. On a Mac it opens a system dialog (/usr/bin/osascript, an absolute path so a
   program earlier in PATH cannot stand in for it). Cancel is the default button,
   and the dialog gives up after 10 minutes, which counts as no.
2. Otherwise, when the process has a terminal (/dev/tty), it prints a one-time
   code there and the owner must type it back.
3. Otherwise there is no one to ask, and the answer is no.

Only the deploy, share and send scripts in this folder ask; other commands do not."""
import io, os, re, secrets, subprocess, sys

OSASCRIPT = "/usr/bin/osascript"
TIMEOUT = 600
TTY = os.path.join("/dev", "tty")


def _quote(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _dialog(title, lines, actions):
    if sys.platform != "darwin" or not os.path.exists(OSASCRIPT):
        return "unavailable"
    buttons = ["Cancel"] + list(actions)
    script = (f"display dialog {_quote(chr(10).join(lines))} with title {_quote(title)} "
              f"buttons {{{', '.join(_quote(b) for b in buttons)}}} default button \"Cancel\" cancel button \"Cancel\" "
              f"with icon caution giving up after {TIMEOUT}")
    try:
        r = subprocess.run([OSASCRIPT, "-e", script], capture_output=True, text=True, timeout=TIMEOUT + 30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    if r.returncode != 0:
        # -128 is the Cancel button. Anything else (no GUI session) means the dialog could not be shown.
        return None if "-128" in (r.stderr or "") else "unavailable"
    return parse_dialog(r.stdout or "", actions)


def parse_dialog(out, actions):
    """The action named exactly in osascript's "button returned:<name>, gave up:<bool>" output, or None."""
    m = re.search(r"button returned:(.*?), gave up:(true|false)\s*$", out.strip(), re.S)
    if not m or m.group(2) == "true":
        return None
    return m.group(1) if m.group(1) in actions else None


def _tty(title, lines, actions):
    # A terminal is not seekable, so a buffered "r+" open fails on it. Open it the
    # way the standard library's getpass does: os.open, an unbuffered FileIO and a
    # TextIOWrapper.
    try:
        fd = os.open(TTY, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return "unavailable"
    try:
        tty = io.TextIOWrapper(io.FileIO(fd, "w+"), line_buffering=True)
    except (OSError, ValueError):
        os.close(fd)
        return "unavailable"
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    with tty:
        tty.write(f"\n=== {title} ===\n" + "\n".join(lines) + "\n\n")
        for i, a in enumerate(actions, 1):
            tty.write(f"  {i}. {a}\n")
        tty.write(f"\nTo go ahead, type the code {code} followed by the option number (for example {code} 1).\n"
                  "Anything else cancels: ")
        tty.flush()
        answer = tty.readline().strip().upper().split()
    if len(answer) == 2 and answer[0] == code and answer[1].isdigit() and 1 <= int(answer[1]) <= len(actions):
        return actions[int(answer[1]) - 1]
    if len(answer) == 1 and answer[0] == code and len(actions) == 1:
        return actions[0]
    return None


def ask(title, lines, actions):
    """The action the owner chose, or None (cancelled, timed out, or no one to ask)."""
    for way in (_dialog, _tty):
        got = way(title, lines, actions)
        if got != "unavailable":
            return got
    print("hq-wrapped: no one to ask (no Mac dialog and no terminal). Run this command yourself in a terminal.",
          file=sys.stderr)
    return None
