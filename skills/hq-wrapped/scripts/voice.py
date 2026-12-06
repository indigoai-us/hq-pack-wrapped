"""Words, swears, please/thanks and openers. Writes voice.json, allwords.json, spicy.json and sample.txt.
Counts use every kept prompt in the Wrapped year. Words, openers and typos (which name people, clients and
products) and quote outputs (spicy.json, sample.txt, longest_head) only use sessions whose scope is "company",
never another company's or general sessions, and are redacted."""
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

def texts(content):
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                out.append(c.get("text", ""))
    return out

msgs = []          # (time, text, quotable) of the user's own prompts
asst = collections.Counter()
images = 0
interrupts = 0
first_prompts = collections.Counter()
A_PAT = {
    "youre_right": re.compile(r"\byou'?re (absolutely )?right\b", re.I),
    "sorry": re.compile(r"\b(sorry|apologi[sz]e)\b", re.I),
    "great_q": re.compile(r"\bgreat (question|idea|call)\b", re.I),
    "done": re.compile(r"^(done|all set)\b", re.I),
}
for d in sources.claude_project_dirs():
    base = os.path.basename(d)
    if any(s in base for s in SKIP) or base == "-":
        continue
    for p in sources.claude_files(d):
        local, first, entry = [], None, None
        a_local = collections.Counter(); img_local = 0; int_local = 0
        with open(p, errors="ignore") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                entry = entry or o.get("entrypoint")
                t = ts(o.get("timestamp", "")) if o.get("timestamp") else None
                if o.get("isSidechain"):
                    continue
                m = o.get("message") or {}
                if o.get("type") == "assistant":
                    for tx in texts(m.get("content")):
                        for k, rx in A_PAT.items():
                            if rx.search(tx):
                                a_local[k] += 1
                    continue
                if o.get("type") != "user" or o.get("isMeta"):
                    continue
                c = m.get("content")
                if isinstance(c, list):
                    img_local += sum(1 for x in c if isinstance(x, dict) and x.get("type") == "image")
                for tx in texts(c):
                    if tx.startswith("[Request interrupted"):
                        int_local += 1; continue
                    s = tx.strip()
                    if not s or s.startswith("<") or s.startswith("/") or s.startswith("Caveat:"):
                        continue
                    if s.startswith("This session is being continued") or s.startswith("Base directory for this skill"):
                        continue
                    first = first or s[:120]
                    local.append((t, s))
        if (entry or "").startswith("sdk") or not local:
            continue
        if first.startswith("You are ") or first.lower().startswith("reply in one sentence"):
            continue
        first_prompts[first] += 1
        if first_prompts[first] > 3:
            continue
        q = sources.quotable(p)
        msgs += [(t, s, q) for t, s in local if t and t.year == sources.YEAR]
        asst.update(a_local); images += img_local; interrupts += int_local


# Codex prompts count toward the same voice stats
for p in sources.codex_files():
    local, first = [], None
    for line in sources.open_lines(p):
        try: o = json.loads(line)
        except Exception: continue
        pl = o.get("payload") or {}
        if o.get("type") == "session_meta" and pl.get("thread_source") == "automation":
            local = []; break
        if o.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user":
            t = ts(o.get("timestamp", ""))
            for c in pl.get("content") or []:
                s = ((c or {}).get("text") or "").strip()
                if s and t and not s.startswith(("<", "#", "/")) and not sources.is_system_text(s) and len(s) < 4000:
                    first = first or s[:120]; local.append((t, s))
    if not local or first.startswith("You are "):
        continue
    first_prompts[first] += 1
    if first_prompts[first] > 3:
        continue
    q = sources.quotable(p)
    msgs += [(t, s, q) for t, s in local if t.year == sources.YEAR]

import other_ais
for o in other_ais.other_sessions():
    msgs += [(t, s, o.get("scope") == "company") for t, s in o["prompts"] if t.year == sources.YEAR]

# Redact first, so no secret can surface as a top word, typo, opener or quote.
msgs = [(t, sources.redact(s), q) for t, s, q in msgs if not sources.mentions_other_company(s)]
quotes = [(t, s) for t, s, q in msgs if q and not sources.mentions_other_company(s, strict=True)]
msgs = [(t, s) for t, s, q in msgs]

STOP = set("""a an the and or but if then so to of in on at for with from by is are was were be been it its this that these those i you we he she they me my your our us them
do does did done can could would should will just not no yes ok okay what how why when where which who there here have has had get got go make
all any some more also than as about up out into over like too very really now still only one two its it's i'm im dont don't can't cant isnt
let let's lets see want need use using used please thanks thank redacted""".split())

words = collections.Counter()
lower_start = 0; qmarks = 0; nopunct = 0; plz = 0; thx = 0; swears = collections.Counter()
lengths = []
SWEAR = re.compile(r"\b(fuck\w*|shit\w*|damn|wtf|hell|crap|ass)\b", re.I)
PL = re.compile(r"\bpl(ease|s|z)\b", re.I)
TH = re.compile(r"\b(thanks|thank you|thx|ty)\b", re.I)
status = 0
STATUS = re.compile(r"^(update( me)?|status|still going|whats going on|what's going on|hows? (it|the|this)|are you (doing|done|still)|any update|where are we|progress)\b", re.I)
correct = 0
CORR = re.compile(r"^(no[,. ]|nope|thats wrong|that's wrong|wrong|its not|it's not|not what i|i mean|actually)", re.I)
openers = collections.Counter()
hour = collections.Counter()
for t, s in msgs:
    w = re.findall(r"[a-zA-Z][a-zA-Z']+", s)
    lengths.append(len(w))
    if s[0].islower(): lower_start += 1
    if "?" in s: qmarks += 1
    if s[-1] not in ".!?)": nopunct += 1
    if PL.search(s): plz += 1
    if TH.search(s): thx += 1
    for m in SWEAR.findall(s): swears[m.lower()] += 1
    if STATUS.match(s): status += 1
    if CORR.match(s): correct += 1
    hour[t.hour] += 1

# Words, openers and typos come only from company-scoped prompts: they are the
# person's proper nouns (people, clients, products), so they follow the quote rule.
for t, s in quotes:
    w = re.findall(r"[a-zA-Z][a-zA-Z']+", s)
    for x in w:
        x = x.lower().strip("'")
        if len(x) > 2 and x not in STOP:
            words[x] += 1
    if w: openers[" ".join(x.lower() for x in w[:2])] += 1

# misspellings: words not in the system dictionary, used 3+ times
dic = set()
for path in ("/usr/share/dict/words",):
    try:
        dic |= {l.strip().lower() for l in open(path)}
    except OSError as e:
        print("no dict", e, file=sys.stderr)
def known(x):
    return x in dic or x.rstrip("s") in dic or x.rstrip("ed") in dic or x.rstrip("ing") in dic or x.endswith("ly") and x[:-2] in dic
typos = [(x, n) for x, n in words.most_common(4000) if n >= 2 and not known(x) and x.isalpha()]

lengths.sort()
n = len(msgs)
short = [s for _, s in msgs if 0 < len(s.split()) <= 3]
longest = max(msgs, key=lambda m: len(m[1].split())) if msgs else None
longest_q = max(quotes, key=lambda m: len(m[1].split())) if quotes else None
out = dict(
    prompts=n, median_words=lengths[n // 2] if n else 0, short_pct=round(100 * len(short) / max(1, n)),
    lower_start_pct=round(100 * lower_start / max(1, n)), q_pct=round(100 * qmarks / max(1, n)),
    nopunct_pct=round(100 * nopunct / max(1, n)), please=plz, thanks=thx, swears=swears.most_common(),
    status_checks=status, corrections=correct, interrupts=interrupts, images=images,
    asst=dict(asst), longest_words=len(longest[1].split()) if longest else 0,
    longest_date=str(longest[0].date()) if longest else None,
    longest_quoted_words=len(longest_q[1].split()) if longest_q else 0,
    longest_quoted_date=str(longest_q[0].date()) if longest_q else None,
    longest_head=sources.redact(longest_q[1][:160]) if longest_q else None, words=words.most_common(60), openers=openers.most_common(25),
    typos=typos[:60], hours=sorted(hour.items()),
)
json.dump(out, open(OUTDIR + "/voice.json", "w"), indent=1, default=str)
json.dump(dict(words), open(OUTDIR + "/allwords.json", "w"))
spicy = [(str(t.date()), sources.redact(s[:200])) for t, s in quotes if (SWEAR.search(s) or re.search(r"\b(lol|haha|lmao|omg|wow|insane|amazing|love)\b", s, re.I)) and len(s) < 220]
json.dump(spicy, open(OUTDIR + "/spicy.json", "w"), indent=0)
# a sample of prompts for the personality read
import random
random.seed(7)
pool = [s for _, s in quotes if 4 <= len(s.split()) <= 40]
sample = random.sample(pool, min(150, len(pool)))
open(OUTDIR + "/sample.txt", "w").write("\n".join(sources.redact(s.replace("\n", " ")[:220]) for s in sample))
print("ok", n)
