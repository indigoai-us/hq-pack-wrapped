"""Read the person's own messages from Cursor, Grok and Google Antigravity.
ChatGPT desktop and Windsurf store chats encrypted on disk, so they are skipped.
other_sessions() returns dicts: tool, sid, cwd, prompts [(datetime, text)], model, tokens, scope.
Only prompts from the Wrapped year are kept, and only sessions that belong to the
Wrapped company are returned (same rules as sources.py). scope is "company" when
the session's prompts may be quoted. "general" sessions (no known folder, outside HQ)
are left out unless WRAPPED_COUNT_GENERAL=1, and are never quoted."""
import datetime as dt, glob, json, os, re, sqlite3, sys
from urllib.parse import unquote
sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources

H = os.path.expanduser("~")
tz = dt.datetime.now().astimezone().tzinfo
WRAP = re.compile(r"</?(user_query|image_files|attached_files|external_links)>")
AUTOMATED = ("checkpoint sibling", "You are ")


def _txt(c):
    if isinstance(c, str):
        return c
    return "".join(p.get("text", "") for p in c or [] if isinstance(p, dict) and p.get("type") == "text")


def _clean(t):
    t = WRAP.sub("", t or "").strip()
    return "" if t.startswith(("[Image]", "<")) or sources.is_system_text(t) else t


def cursor_cwd(proj, limit=5000):
    """The real folder behind a Cursor project name, or None.

    Cursor names a project folder by its path with "/" (and ".") turned into "-",
    so "Users-jane-hq-companies-acme-labs-x" could be companies/acme-labs/x or
    companies/acme/labs/x. Every hyphen is tried as "/", "-" and "." against the
    folders that exist on disk. Exactly one existing folder is the answer; none
    or more than one is ambiguous and returns None, so the session is never
    attributed to a company by guesswork."""
    parts = proj.split("-")
    if not parts[0]:
        return None
    found, steps, listing = [], [0], {}

    def names(base):
        if base not in listing:
            try:
                listing[base] = os.listdir(base)
            except OSError:
                listing[base] = []
        return listing[base]

    def walk(i, base, seg):
        steps[0] += 1
        if len(found) > 1 or steps[0] > limit:
            return
        if not any(n.startswith(seg) for n in names(base)):
            return  # no folder here starts with this name
        if i == len(parts):
            p = os.path.join(base, seg)
            if os.path.isdir(p) and p not in found:
                found.append(p)
            return
        nxt = parts[i]
        if os.path.isdir(os.path.join(base, seg)):
            walk(i + 1, os.path.join(base, seg), nxt)        # "-" was "/"
        for joiner in ("-", "."):
            walk(i + 1, base, seg + joiner + nxt)           # "-" was part of the name

    walk(1, "/", parts[0])
    if steps[0] > limit or len(found) != 1:
        sources.STATS["cursor_ambiguous_folder"] += 1
        return None
    return found[0]


def cursor():
    for f in glob.glob(f"{H}/.cursor/projects/*/agent-transcripts/*/*.jsonl"):
        proj = f.split("/")[-4]
        cwd = cursor_cwd(proj)
        ts = dt.datetime.fromtimestamp(os.path.getmtime(f), tz)
        prompts = []
        for line in open(f, errors="ignore"):
            try: o = json.loads(line)
            except ValueError: continue
            if o.get("role") == "user":
                t = _clean(_txt((o.get("message") or {}).get("content")))
                if t: prompts.append((ts, t))
        yield dict(tool="Cursor", sid="cu" + os.path.basename(f)[:6], cwd=cwd, prompts=prompts, model=None, tokens=0)


def epoch(v):
    """A timestamp as a local datetime, or None. Grok writes 10-digit seconds;
    13-digit milliseconds, microseconds and ISO strings are also read."""
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"\d+(\.\d+)?", s):
            v = float(s)
        else:
            try:
                d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
                return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(tz)
            except ValueError:
                return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return None
    if v >= 1e17:
        v /= 1e9      # nanoseconds
    elif v >= 1e14:
        v /= 1e6      # microseconds
    elif v >= 1e11:
        v /= 1e3      # milliseconds
    try:
        return dt.datetime.fromtimestamp(v, tz)
    except (OverflowError, OSError, ValueError):
        return None


def grok():
    for d in glob.glob(f"{H}/.grok/sessions/*/*/"):
        h = d + "chat_history.jsonl"
        if not os.path.exists(h):
            continue
        sid, cwd, model, tokens = os.path.basename(d.rstrip("/")), unquote(d.split("/")[-3]), None, 0
        try:
            s = json.load(open(d + "summary.json")); sid = s["info"]["id"]; cwd = s["info"].get("cwd") or cwd
            model = s.get("current_model_id")
        except Exception:
            pass
        try:
            u = json.load(open(d + "usage.json")).get("session") or {}
            tokens = int(u.get("totalTokens") or 0); model = u.get("primaryModelId") or model
        except Exception:
            pass
        when = {}
        if os.path.exists(d + "updates.jsonl"):
            for line in open(d + "updates.jsonl", errors="ignore"):
                try: o = json.loads(line)
                except ValueError: continue
                up = (o.get("params") or {}).get("update") or {}
                if up.get("sessionUpdate") == "user_message_chunk" and o.get("timestamp"):
                    when.setdefault((up.get("_meta") or {}).get("promptIndex"), o["timestamp"])
        prompts = []
        for line in open(h, errors="ignore"):
            try: o = json.loads(line)
            except ValueError: continue
            if o.get("type") == "user" and "prompt_index" in o and "synthetic_reason" not in o:
                t = _clean(_txt(o.get("content")))
                at = epoch(when.get(o["prompt_index"]))
                if t and at:
                    prompts.append((at, t))
        yield dict(tool="Grok", sid="gk" + sid[-6:], cwd=cwd, prompts=prompts, model=model, tokens=tokens)


def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]; i += 1; r |= (x & 0x7f) << s; s += 7
        if x < 0x80:
            return r, i


def _fields(b):
    out, i = {}, 0
    while i < len(b):
        k, i = _varint(b, i); f, w = k >> 3, k & 7
        if w == 0: v, i = _varint(b, i)
        elif w == 1: v = b[i:i + 8]; i += 8
        elif w == 5: v = b[i:i + 4]; i += 4
        elif w == 2: n, i = _varint(b, i); v = b[i:i + n]; i += n
        else: raise ValueError("wire type")
        out.setdefault(f, []).append(v)
    return out


def antigravity():
    base = f"{H}/.gemini/antigravity"
    if not os.path.exists(base + "/conversation_summaries.db"):
        return
    try:
        idx = sqlite3.connect(f"file:{base}/conversation_summaries.db?mode=ro", uri=True)
        meta = {cid: (json.loads(ws or "[]"), depth) for cid, ws, depth in
                idx.execute("select conversation_id, workspace_uris, nesting_depth from conversation_summaries")}
    except sqlite3.Error:
        sources.STATS["antigravity_unreadable"] += 1
        return
    for f in glob.glob(f"{base}/conversations/*.db"):
        cid = os.path.basename(f)[:-3]
        ws, depth = meta.get(cid, ([], 0))
        if depth:
            continue
        cwd = ws[0].replace("file://", "", 1) if ws else None
        prompts = []
        try:
            c = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
            rows = c.execute("select step_payload from steps where step_type=14 order by idx").fetchall()
        except sqlite3.Error:
            sources.STATS["antigravity_unreadable"] += 1
            continue
        for (p,) in rows:
            try:
                top = _fields(p)
                ui = _fields(top[19][0]) if 19 in top else {}
                text = _clean(ui.get(2, [b""])[0].decode("utf-8", "replace"))
                m = _fields(top[5][0]) if 5 in top else {}
                t = _fields(m[1][0]) if 1 in m else {}
                secs = t.get(1, [0])[0]
            except (ValueError, IndexError, KeyError, TypeError):
                continue
            if text and secs:
                prompts.append((dt.datetime.fromtimestamp(secs, tz), text))
        yield dict(tool="Antigravity", sid="ag" + cid[-6:], cwd=cwd, prompts=prompts, model=None, tokens=0)


def other_sessions():
    out = []
    for reader in (cursor, grok, antigravity):
        try:
            for s in reader():
                if not s["prompts"] or s["prompts"][0][1].startswith(AUTOMATED) or any(a in s["prompts"][0][1][:300] for a in AUTOMATED[:1]):
                    sources.STATS[f"{s['tool'].lower()}_automated_skipped"] += 1
                    continue
                s["prompts"] = [(t, x) for t, x in s["prompts"] if not any(a in x[:300] for a in AUTOMATED[:1])]
                # Only the Wrapped year. A session with no prompt in the year (and its tokens) is left out.
                s["prompts"] = [(t, x) for t, x in s["prompts"] if t.year == sources.YEAR]
                if not s["prompts"]:
                    sources.STATS[f"{s['tool'].lower()}_other_year"] += 1
                    continue
                if sources._keep(s["sid"], {s["cwd"] or ""}, " ".join(x for _, x in s["prompts"][:200]), s["tool"].lower()):
                    s["scope"] = sources.SCOPE.get(s["sid"], "general")
                    out.append(s)
        except OSError as e:
            sources.STATS[f"{reader.__name__}_error"] += 1
    return out


if __name__ == "__main__":
    ss = other_sessions()
    import collections
    print(collections.Counter(s["tool"] for s in ss), sum(len(s["prompts"]) for s in ss), sources.report())
