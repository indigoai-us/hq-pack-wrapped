"""Deep pass over every interactive session: tools, models, tokens, timing, behavior, plus a redacted prompt dump.

Totals count every kept session. Quote outputs (prompts.tsv, money, titles, top_by_*, dm_to, repos) only use
sessions whose scope is "company" (see sources.py), and every prompt- or title-derived string goes through
sources.redact() before it is written."""
import json, os, glob, re, collections, datetime as dt, sys, statistics

HOME = os.path.expanduser("~")
sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources
OUTDIR = sources.out_dir()
SKIP = ("-private-tmp", "-private-var", "hqbench")
tz = dt.datetime.now().astimezone().tzinfo
C = collections.Counter

def ts(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(tz)
    except Exception:
        return None

red = sources.redact

def blocks(content, kind):
    if isinstance(content, list):
        return [c for c in content if isinstance(c, dict) and c.get("type") == kind]
    return []

def texts(content):
    if isinstance(content, str):
        return [content]
    return [c.get("text", "") for c in blocks(content, "text")]

CMD = re.compile(r"<command-name>/?([\w:\-]+)</command-name>(?:.*?<command-args>(.*?)</command-args>)?", re.S)
types = C(); models = C(); tok = collections.defaultdict(C); tools = C(); mcp = C(); skills = C(); agents = C()
hq_cmds = C(); hq_integrations = C()
bash = C(); dm_to = C(); secret_names = C(); companies = collections.defaultdict(set); repos = collections.defaultdict(set)
ext = C(); lines_written = 0; files_written = set(); model_switch = C(); queued = 0; slash = C()
lat = []; yes = C(); day_first = {}; day_last = {}; day_praise = C(); day_swear = C(); day_msgs = C(); adj = C(); money = []
sessions = []; dump = []; pr_create = 0; pr_merge = 0; commits = 0; deploys = 0; webs = C(); first_prompts = C()
SWEAR = re.compile(r"\b(fuck\w*|shit\w*|damn|wtf|hell|crap)\b", re.I)
PRAISE = re.compile(r"\b(great|excellent|amazing|love|perfect|beautiful|awesome|nice|incredible|sick|fire)\b", re.I)
ADJ = ["beautiful", "simple", "clean", "fast", "ugly", "janky", "confusing", "broken", "perfect", "easy", "clear", "boring", "sexy", "premium", "native", "magical", "insane", "obvious"]
MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s?([kKmMbB])?\b|\b(\d+(?:\.\d+)?)\s?([kKmM])\s?(?:arr|mrr|rev|revenue)\b", re.I)
SECRET = re.compile(r"\b([A-Z][A-Z0-9]+(?:_[A-Z0-9]+){1,6})\b")
COMP = re.compile(r"companies/([a-z0-9][a-z0-9-]+)/")
REPO = re.compile(r"repos/(?:public|private)/([\w.-]+)")
PROJ = re.compile(r"companies/%s/projects/([A-Za-z0-9][\w.-]*)" % re.escape(sources.COMPANY))
NOT_PROJECT = re.compile(r"\.(md|json|jsonl|ya?ml|txt|html|tsv|csv|sh|py)$", re.I)
project_sessions = collections.defaultdict(set)
codex_tok = dict(sessions=0, input_tokens=0, cached_input_tokens=0, output_tokens=0, total_tokens=0)

for d in sources.claude_project_dirs():
    base = os.path.basename(d)
    if any(s in base for s in SKIP) or base == "-":
        continue
    for p in sources.claude_files(d):
        S = dict(id=os.path.basename(p)[:8], quote=sources.quotable(p), prompts=[], times=[], title=None, entry=None, tools=C(), models=C(), tok=collections.defaultdict(C),
                 mcp=C(), skills=C(), agents=C(), bash=[], comp=set(), repo=set(), proj=set(), files=set(), lines=0, ext=C(), queued=0, lat=[], slash=[], webs=C())
        last_asst = None
        with open(p, errors="ignore") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                ty = o.get("type"); types[ty] += 1
                if o.get("cwd"): S["proj"].update(PROJ.findall(o["cwd"] + "/"))
                S["entry"] = S["entry"] or o.get("entrypoint")
                for k in ("summary", "title", "customTitle", "aiTitle"):
                    if ty in ("summary", "custom-title", "ai-title") and isinstance(o.get(k), str):
                        S["title"] = o[k]
                t = ts(o["timestamp"]) if o.get("timestamp") else None
                if ty == "queue-operation" and o.get("operation") == "enqueue":
                    S["queued"] += 1
                if o.get("isSidechain"):
                    continue
                m = o.get("message") or {}
                if ty == "assistant":
                    if t: last_asst = t; S["times"].append(t)
                    mod = m.get("model")
                    u = m.get("usage") or {}
                    if mod and mod != "<synthetic>":
                        S["models"][mod] += 1
                        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                            S["tok"][mod][k] += u.get(k) or 0
                    for b in blocks(m.get("content"), "tool_use"):
                        n = b.get("name", ""); inp = b.get("input") or {}
                        S["tools"][n] += 1
                        if n.startswith("mcp__"):
                            S["mcp"][n.split("__")[1]] += 1
                        raw = json.dumps(inp)[:4000]
                        S["comp"].update(COMP.findall(raw)); S["repo"].update(REPO.findall(raw)); S["proj"].update(PROJ.findall(raw))
                        if n == "Skill": S["skills"][str(inp.get("skill"))] += 1
                        if n == "Agent": S["agents"][str(inp.get("subagent_type") or "general")] += 1
                        if n == "Bash": S["bash"].append(str(inp.get("command", ""))[:600])
                        if n in ("Edit", "Write", "NotebookEdit"):
                            fp = str(inp.get("file_path", "")); S["files"].add(fp)
                            S["ext"][os.path.splitext(fp)[1] or "none"] += 1
                            S["lines"] += str(inp.get("new_string") or inp.get("content") or "").count("\n") + 1
                        if n in ("WebSearch", "WebFetch"): S["webs"][n] += 1
                    continue
                if ty != "user" or o.get("isMeta"):
                    continue
                for tx in texts(m.get("content")):
                    s = tx.strip()
                    if not s or s.startswith("[Request interrupted"):
                        continue
                    mm = CMD.search(s)
                    if mm:
                        S["slash"].append((mm.group(1), (mm.group(2) or "").strip()[:80])); continue
                    if s.startswith("<") or s.startswith("Caveat:") or s.startswith("This session is being continued") or s.startswith("Base directory for this skill"):
                        continue
                    if t:
                        S["times"].append(t)
                        if last_asst and 0 < (t - last_asst).total_seconds() < 7200:
                            S["lat"].append((t - last_asst).total_seconds())
                    S["prompts"].append((t, s))
        if not S["prompts"] or (S["entry"] or "").startswith("sdk"):
            continue
        fp0 = S["prompts"][0][1][:120]
        if fp0.startswith("You are ") or fp0.lower().startswith("reply in one sentence"):
            continue
        first_prompts[fp0] += 1
        if first_prompts[fp0] > 3:
            continue
        S["prompts"] = [(t, s) for t, s in S["prompts"] if t and t.year == sources.YEAR]
        if not S["prompts"]:
            continue
        sessions.append(S)

for S in sessions:
    models.update(S["models"]); tools.update(S["tools"]); mcp.update(S["mcp"]); skills.update(S["skills"]); agents.update(S["agents"])
    for mod, c in S["tok"].items(): tok[mod].update(c)
    for c in S["comp"]: companies[c].add(S["id"])
    for r in sources.company_repos(S["repo"]): repos[r].add(S["id"])
    for pr in S["proj"]: project_sessions[pr].add(S["id"])
    files_written |= S["files"]; lines_written += S["lines"]; ext.update(S["ext"]); queued += S["queued"]; lat += S["lat"]; webs.update(S["webs"])
    for name, args in S["slash"]:
        slash[name] += 1
        if name == "model" and args: model_switch[args] += 1
    for cmd in S["bash"]:
        first = " ".join(cmd.strip().split()[:2])
        bash[first] += 1
        if re.search(r"\bgh pr create\b", cmd): pr_create += 1
        if re.search(r"\bgh pr merge\b", cmd): pr_merge += 1
        if re.search(r"\bgit (-C \S+ )?commit\b", cmd): commits += 1
        if re.search(r"hq(_| )deploy (upload|create)|deploy-summary\.sh|hq-deploy deploy", cmd): deploys += 1
        for hm in re.finditer(r"(?:^|[;&|(]\s*|\bthen\s+)hq ([a-z-]+)(?: ([a-z-]+))?", cmd):
            top, sub = hm.group(1), hm.group(2) or ""
            if top == "dm":
                if sub in ("inbox", "thread", "read", "channel", "history", "requests"):
                    hq_cmds["dm_read"] += 1
                else:
                    hq_cmds["dm_send"] += 1
            elif top in ("integrations", "files", "sync", "skill", "secrets", "run", "deploy", "meetings", "signals", "search", "share", "mesh", "agents", "bot", "channels"):
                hq_cmds[top] += 1
        for pm in re.finditer(r"hq integrations (?:call|tools|run)[^;&|]*?--provider[ =]([\w.-]+)", cmd):
            hq_integrations[re.sub(r"^remote-(mcp-)?|-[0-9a-f]{16,}$", "", pm.group(1).lower()).replace("-dev", "").replace("-to", "")] += 1
        mm = re.search(r"\bhq dm (?:send )?[\"']?([\w@.#-]+)", cmd)
        if mm and S["quote"] and not sources.mentions_other_company(mm.group(1), strict=True): dm_to[mm.group(1).lower().split("@")[0]] += 1  # recipient name only, no email address
        if re.search(r"hq (secrets|run)\b", cmd):
            for nm in set(SECRET.findall(cmd)):
                if nm not in ("HQ_ROOT", "AWS_PROFILE", "HOME", "PATH", "TMPDIR"): secret_names[nm] += 1
    for t, s in S["prompts"]:
        day = t.date(); day_msgs[day] += 1
        day_first[day] = min(day_first.get(day, t), t); day_last[day] = max(day_last.get(day, t), t)
        day_swear[day] += len(SWEAR.findall(s)); day_praise[day] += len(PRAISE.findall(s))
        low = s.lower()
        for a in ADJ:
            adj[a] += len(re.findall(r"\b" + a + r"\b", low))
        if S["quote"] and re.match(r"^(yes|yep|yeah|ok|go|do it|ship it)[,. !]", low + " ") and len(s) < 40:
            yes[low.rstrip(".!")] += 1
        for g in MONEY.finditer(s):
            num, unit = (g.group(1), g.group(2)) if g.group(1) else (g.group(3), g.group(4))
            try:
                val = float(num.replace(",", "")) * {"k": 1e3, "m": 1e6, "b": 1e9}.get((unit or "").lower(), 1)
            except ValueError:
                continue
            ctx = s[max(0, g.start() - 60):g.end() + 40].replace("\n", " ")
            if 100 <= val <= 5e10 and S["quote"] and not sources.mentions_other_company(ctx, strict=True): money.append((val, red(ctx), str(day)))
        if S["quote"]:
            dump.append((t, S["id"], red(S["title"] or ""), red(s.replace("\n", " ⏎ "))[:600]))

# codex prompts into the dump
cx = 0
for p in sources.codex_files():
    sid = "cx" + os.path.basename(p).replace(".zst", "")[-12:-6]
    f = sources.open_lines(p)
    usage, cx_model, cx_proj, typed = None, None, set(), 0
    if True:
        for line in f:
            try: o = json.loads(line)
            except Exception: continue
            pl = o.get("payload") or {}
            if o.get("type") == "turn_context":
                cx_model = pl.get("model") or cx_model
                cx_proj.update(PROJ.findall(str(pl.get("cwd") or "") + "/"))
            elif o.get("type") == "session_meta":
                cx_proj.update(PROJ.findall(str(pl.get("cwd") or "") + "/"))
            elif pl.get("type") == "token_count":
                u = (pl.get("info") or {}).get("total_token_usage")
                if u and (usage is None or (u.get("total_tokens") or 0) >= (usage.get("total_tokens") or 0)):
                    usage = u
            elif pl.get("type") in ("function_call", "custom_tool_call"):
                cx_proj.update(PROJ.findall(str(pl.get("arguments") or pl.get("input") or "")[:4000]))
            if o.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user":
                t = ts(o.get("timestamp", ""))
                for c in pl.get("content") or []:
                    tx = ((c or {}).get("text") or "").strip()
                    if tx and t and t.year == sources.YEAR and not tx.startswith(("<", "#")) and not sources.is_system_text(tx) and len(tx) < 4000:
                        typed += 1; cx += 1
                        if sources.quotable(p):
                            dump.append((t, sid, "codex", red(tx.replace("\n", " ⏎ "))[:600]))
    # Only sessions with a typed prompt in the Wrapped year count, same rule as Claude sessions.
    if typed:
        for pr in cx_proj: project_sessions[pr].add(sid)
        if usage:
            codex_tok["sessions"] += 1
            for k in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens"):
                codex_tok[k] += usage.get(k) or 0
            mod = cx_model or "codex"
            # Codex input_tokens includes cached input; split it the way Claude reports it.
            tok[mod]["input_tokens"] += (usage.get("input_tokens") or 0) - (usage.get("cached_input_tokens") or 0)
            tok[mod]["cache_read_input_tokens"] += usage.get("cached_input_tokens") or 0
            tok[mod]["output_tokens"] += usage.get("output_tokens") or 0

import other_ais
other_tools = collections.Counter()
for o in other_ais.other_sessions():
    other_tools[o["tool"]] += 1
    for pr in PROJ.findall(str(o.get("cwd") or "") + "/"): project_sessions[pr].add(o["sid"])
    if o["tokens"] and o["model"]:
        tok[o["model"]]["input_tokens"] += o["tokens"]
        models[o["model"]] += 1
    for t, tx in (o["prompts"] if o.get("scope") == "company" else []):
        dump.append((t, o["sid"], o["tool"].lower(), red(tx.replace("\n", " ⏎ "))[:600]))
dump = [r for r in dump if not sources.mentions_other_company(r[3], strict=True) and not sources.mentions_other_company(r[2], strict=True)]
dump.sort(key=lambda r: r[0])
with open(OUTDIR + "/prompts.tsv", "w") as f:
    for t, sid, title, s in dump:
        f.write(f"{t:%Y-%m-%d %a %H:%M}\t{sid}\t{title[:50]}\t{s}\n")

def dur(S):
    ts_ = sorted(S["times"]); return (ts_[-1] - ts_[0]).total_seconds() / 3600 if ts_ else 0
quoted = [S for S in sessions if S["quote"] and not sources.mentions_other_company((S["title"] or "") + " " + S["prompts"][0][1][:120], strict=True)]
by_prompts = sorted(quoted, key=lambda S: -len(S["prompts"]))[:8]
by_tools = sorted(quoted, key=lambda S: -sum(S["tools"].values()))[:5]
med = lambda xs: statistics.median(xs) if xs else None


def names(counter, n):
    """Top n (name, count) pairs, redacted, without names of other companies."""
    return [(red(str(k)), c) for k, c in counter.most_common() if not sources.mentions_other_company(str(k), strict=True)][:n]
spans = {d: (day_last[d] - day_first[d]).total_seconds() / 3600 for d in day_first}
mins = lambda t: t.hour * 60 + t.minute
out = dict(
    sessions=len(sessions), prompts=sum(len(S["prompts"]) for S in sessions), codex_prompts=cx, types=types.most_common(20),
    models=models.most_common(), tokens={m: dict(c) for m, c in tok.items()},
    tools=names(tools, 40), mcp=names(mcp, 25), skills=names(skills, 40), agents=names(agents, 15),
    bash=names(bash, 50), pr_create=pr_create, pr_merge=pr_merge, commits=commits, deploys=deploys, dm_to=dm_to.most_common(25),
    secrets_used=dict(distinct=len(secret_names), uses=sum(secret_names.values())), companies=sorted(((c, len(v)) for c, v in companies.items()), key=lambda kv: -kv[1])[:60],
    repos=sorted(((c, len(v)) for c, v in repos.items()), key=lambda kv: -kv[1])[:40],
    files_written=len(files_written), lines_written=lines_written, ext=ext.most_common(15), queued=queued, webs=dict(webs),
    slash=names(slash, 30), model_switch=names(model_switch, 20),
    latency=dict(n=len(lat), median=statistics.median(lat) if lat else 0, p25=statistics.quantiles(lat, n=4)[0] if len(lat) > 4 else 0,
                 under10=sum(1 for x in lat if x < 10), under30=sum(1 for x in lat if x < 30), over600=sum(1 for x in lat if x > 600)),
    yes=names(yes, 40), adj=adj.most_common(),
    money=sorted(money, key=lambda m: -m[0])[:40],
    day_start_median=med([mins(t) for t in day_first.values()]), day_end_median=med([mins(t) for t in day_last.values()]),
    longest_days=sorted(((str(d), round(h, 1), day_msgs[d]) for d, h in spans.items()), key=lambda r: -r[1])[:6],
    busiest_msg_days=[(str(d), n) for d, n in day_msgs.most_common(6)],
    swear_days=[(str(d), n) for d, n in day_swear.most_common(8) if n], praise_days=[(str(d), n) for d, n in day_praise.most_common(8)],
    mood={str(d): [day_praise[d], day_swear[d], day_msgs[d]] for d in sorted(day_msgs)},
    top_by_prompts=[(S["id"], red(S["title"]), len(S["prompts"]), round(dur(S), 1), str(S["prompts"][0][0].date()), red(S["prompts"][0][1][:120])) for S in by_prompts],
    top_by_tools=[(S["id"], red(S["title"]), sum(S["tools"].values()), str(S["prompts"][0][0].date()), red(S["prompts"][0][1][:120])) for S in by_tools],
    titled=sum(1 for S in sessions if S["title"]),
    titles=[(str(S["prompts"][0][0].date()), red(S["title"])) for S in sorted(quoted, key=lambda S: S["prompts"][0][0])
            if S["title"] and not sources.mentions_other_company(S["title"], strict=True)],
    quoted_sessions=len(quoted),
    one_prompt_sessions=sum(1 for S in sessions if len(S["prompts"]) == 1),
)
out['companies'] = [(c, n) for c, n in out.get('companies', []) if c == sources.COMPANY]
out['sources'] = sources.report()
out['other_tools'] = dict(other_tools)
out['hq_usage'] = dict(hq_cmds)
proj = {k: v for k, v in project_sessions.items()
        if not k.startswith("_") and not NOT_PROJECT.search(k) and not sources.mentions_other_company(k, strict=True)}
out['projects'] = dict(
    total=len(proj),
    returned=sum(1 for v in proj.values() if len(v) >= 2),
    top=sorted(((red(k), len(v)) for k, v in proj.items()), key=lambda kv: -kv[1])[:15],
    rule="distinct companies/<company>/projects/<name> folders worked in (cwd, tool inputs) across sessions with a typed prompt in %d; returned = worked in 2+ sessions" % sources.YEAR)
out['codex_tokens'] = codex_tok
out['total_tokens'] = sum(sum(c.values()) for c in tok.values())
out['hq_integrations_used'] = [(k, n) for k, n in hq_integrations.most_common(15) if not sources.mentions_other_company(k, strict=True)]
json.dump(out, open(OUTDIR + "/mine.json", "w"), indent=1, default=str)
print("ok", len(sessions), len(dump), os.path.getsize(OUTDIR + "/prompts.tsv"))
