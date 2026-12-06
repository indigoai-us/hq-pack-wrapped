"""Sessions, months, streaks, busiest day and tools. Writes $WRAPPED_OUT/stats.json.
Counts use every kept session in the Wrapped year; phrases (quotes) only use sessions
whose scope is "company" and are redacted."""
import json, os, glob, re, collections, datetime as dt, sys

HOME = os.path.expanduser("~")
sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources
OUTDIR = sources.out_dir()
SKIP = ("-private-tmp", "-private-var", "hqbench")
tz = dt.datetime.now().astimezone().tzinfo

def ts(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(tz)
    except Exception:
        return None

sessions = []  # dict(tool, start, end, times, entry, project)
skills = collections.Counter()
phrases = collections.Counter()
phrase_dates = collections.defaultdict(list)
names = collections.Counter()
entry_counts = collections.Counter()
subagent_files = 0
user_msgs = 0
# First names to count mentions of (WRAPPED_TEAM="Sam,Riley"). Empty by default.
TEAM = [n.strip() for n in os.environ.get("WRAPPED_TEAM", "").split(",") if n.strip()]
CMD = re.compile(r"<command-name>/?([\w:\-]+)</command-name>")
SLASH = re.compile(r"^/([a-z][\w:\-]+)")

def texts(content):
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                out.append(c.get("text", ""))
    return out

for d in sources.claude_project_dirs():
    base = os.path.basename(d)
    if any(s in base for s in SKIP) or base == "-":
        continue
    for p in sources.claude_files(d):
        times, entry, nuser, firstp = [], None, 0, None
        quote = sources.quotable(p)
        try:
            f = open(p, errors="ignore")
        except OSError as e:
            print("skip", p, e, file=sys.stderr); continue
        with f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                t = ts(o.get("timestamp", "")) if o.get("timestamp") else None
                if t and t.year == sources.YEAR:
                    times.append(t)
                entry = entry or o.get("entrypoint")
                if o.get("type") != "user" or o.get("isMeta") or o.get("isSidechain"):
                    continue
                for tx in texts((o.get("message") or {}).get("content")):
                    if not tx or tx.startswith("<local-command") or tx.startswith("[Request interrupted"):
                        continue
                    m = CMD.search(tx) or SLASH.match(tx.strip())
                    if m:
                        skills["/" + m.group(1).split(":")[-1]] += 1
                        nuser += 1
                        continue
                    if tx.startswith("<"):
                        continue
                    firstp = firstp or tx.strip()[:120]
                    nuser += 1
                    for n in TEAM:
                        if re.search(r"\b" + re.escape(n) + r"\b", tx):
                            names[n] += 1
                    s = tx.strip()
                    if quote and t and t.year == sources.YEAR and 6 <= len(s) <= 90 and "\n" not in s:
                        k = s.lower().rstrip(".!?")
                        phrases[k] += 1
                        if t: phrase_dates[k].append(t)
        entry_counts[entry] += 1
        if not times or nuser == 0 or (entry or "").startswith("sdk"):
            continue
        user_msgs += nuser
        sessions.append(dict(tool="Claude", times=sorted(times), entry=entry, firstp=firstp))
    subagent_files += len(glob.glob(d + "/*/subagents/*.jsonl"))

codex_orig = collections.Counter()
for p in sources.codex_files():
    times, nuser, orig = [], 0, None
    f = sources.open_lines(p)
    if True:
        for line in f:
            try:
                o = json.loads(line)
            except Exception:
                continue
            t = ts(o.get("timestamp", "")) if o.get("timestamp") else None
            if t and t.year == sources.YEAR: times.append(t)
            pl = o.get("payload") or {}
            if o.get("type") == "session_meta":
                orig = pl.get("originator")
            if o.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user" and t and t.year == sources.YEAR:
                for c in pl.get("content") or []:
                    tx = (c or {}).get("text") or ""
                    if tx and not tx.lstrip().startswith(("<", "#")):
                        nuser += 1
    codex_orig[orig] += 1
    if times and nuser and orig and "exec" not in str(orig):
        sessions.append(dict(tool="Codex", times=sorted(times), entry=orig))

import other_ais
for o in other_ais.other_sessions():  # prompts are already limited to the Wrapped year
    tms = sorted(t for t, _ in o["prompts"])
    sessions.append(dict(tool=o["tool"], times=tms, entry=o["tool"], firstp=o["prompts"][0][1][:120]))

fp = collections.Counter(s.get("firstp") for s in sessions if s.get("firstp"))
def auto(s):
    f = s.get("firstp")
    if not f: return False
    if f.startswith("You are ") or f.lower().startswith("reply in one sentence"): return True
    return fp[f] > 3
dropped = sum(1 for s in sessions if auto(s))
sessions = [s for s in sessions if not auto(s)]
print("dropped automated", dropped, file=sys.stderr)
# intervals: split a session at gaps > 30 min
def intervals(s):
    out, a, b = [], s["times"][0], s["times"][0]
    for t in s["times"][1:]:
        if (t - b).total_seconds() > 1800:
            out.append((a, b)); a = t
        b = t
    out.append((a, b))
    return [(x, y if y > x else x + dt.timedelta(minutes=2)) for x, y in out]

for s in sessions:
    s["iv"] = intervals(s)
    s["start"] = s["times"][0]

months = [0] * 12
days = collections.Counter()
tool_counts = collections.Counter()
for s in sessions:
    months[s["start"].month - 1] += 1
    days[s["start"].date()] += 1
    tool_counts[s["tool"]] += 1

# streak
ds = sorted(days)
best, cur, bs, be, cs = 0, 0, None, None, None
prev = None
for d in ds:
    if prev and (d - prev).days == 1:
        cur += 1
    else:
        cur, cs = 1, d
    if cur > best:
        best, bs, be = cur, cs, d
    prev = d

busiest = max(days.items(), key=lambda kv: kv[1]) if days else (None, 0)

# overlap: share of sessions that ran while another was running
allv = [(a, b, i) for i, s in enumerate(sessions) for a, b in s["iv"]]
allv.sort()
overl = set()
active = []
for a, b, i in allv:
    active = [x for x in active if x[1] > a]
    for x in active:
        if x[2] != i:
            overl.add(i); overl.add(x[2])
    active.append((a, b, i))

# busiest day tracks + peak concurrency
bd = busiest[0]
tracks = collections.defaultdict(list)
evs = []
for i, s in enumerate(sessions):
    for a, b in s["iv"]:
        if a.date() == bd:
            h = lambda t: round(t.hour + t.minute / 60, 2)
            tracks[s["tool"]].append([h(a), h(b)])
            evs += [(a, 1), (b, -1)]
evs.sort()
c, peak, peakt = 0, 0, None
for t, e in evs:
    c += e
    if c > peak:
        peak, peakt = c, t

hours = collections.Counter(s["start"].hour for s in sessions)
weekday = collections.Counter(s["start"].strftime("%a") for s in sessions)
late = sum(1 for s in sessions if s["start"].hour >= 22 or s["start"].hour < 4)

first = min((s["start"] for s in sessions), default=None)
phrases_out = []
for k, v in phrases.most_common(200):
    if sources.mentions_other_company(k):
        continue
    phrases_out.append((sources.redact(k), v, [str(x.date()) for x in phrase_dates[k][:4]]))
    if len(phrases_out) == 40:
        break
STATS_OUT = dict(
    year=sources.YEAR, total=len(sessions), tools=tool_counts, daily={str(k): v for k, v in days.items()}, first=str(first) if first else None, months=months,
    active_days=len(days), streak=[best, str(bs), str(be)],
    busiest=[str(busiest[0]) if busiest[0] else None, busiest[1]], peak=[peak, str(peakt) if peakt else None],
    overlap_pct=round(100 * len(overl) / max(1, len(sessions))),
    tracks={k: sorted(v) for k, v in tracks.items()},
    skills=skills.most_common(15), names=names.most_common(),
    user_msgs=user_msgs, subagents=subagent_files, late_night=late,
    top_hours=hours.most_common(4), weekday=weekday.most_common(),
    entries=entry_counts.most_common(8), codex_orig=codex_orig.most_common(5),
    phrases=phrases_out,
)
json.dump(STATS_OUT, open(OUTDIR + "/stats.json", "w"), default=str, indent=1)
print(json.dumps(STATS_OUT, default=str, indent=1))
if sources.general_hint():
    print(sources.general_hint(), file=sys.stderr)
