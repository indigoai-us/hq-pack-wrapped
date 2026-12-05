"""HQ feature stats for a Wrapped: sites shipped, bots and agents, chats,
connected apps, meetings, handoffs and rules taught to HQ.

Numbers only, no message text. Every block is optional: when a command fails
or the person's role cannot read it, the block records why and the rest still
runs. Every number is scoped to the Wrapped company; a block that cannot be
scoped (for example a company with no cloud_uid in companies/manifest.yaml)
lands in "unavailable" instead of counting other companies. Writes
$WRAPPED_OUT/hq.json.
"""
import collections
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources  # noqa: E402

HQ = sources._hq_root()
CO = sources.COMPANY
YEAR = sources.YEAR
OUT = sources.out_dir()
out = {"company": CO, "year": YEAR, "unavailable": {}}


def run(args, timeout=120):
    r = subprocess.run(args, cwd=HQ, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:160] if (r.stderr or r.stdout).strip() else f"exit {r.returncode}")
    return r.stdout


def run_json(args, timeout=120):
    s = run(args, timeout)
    starts = [p for p in (s.find("{"), s.find("[")) if p != -1]
    return json.loads(s[min(starts):]) if starts else None


def block(name):
    def wrap(fn):
        try:
            res = fn()
            if res is not None:
                out[name] = res
        except Exception as e:  # role cannot read it, command missing, timeout
            out["unavailable"][name] = str(e)[:160]
        return fn
    return wrap


def company_uid():
    """cloud_uid of the Wrapped company from companies/manifest.yaml. Raises when it is missing,
    so a block that needs it is marked unavailable instead of counting every company."""
    uid = (sources.MANIFEST.get(CO) or {}).get("cloud_uid")
    if not uid:
        raise RuntimeError("no cloud_uid for this company in companies/manifest.yaml, so this cannot be scoped to the company")
    return uid


def in_year(ts):
    return str(ts or "")[:4] == str(YEAR)


my_ids = set()


@block("identity")
def _identity():
    who = run_json(["hq", "whoami", "--json"]) or {}
    my_ids.update(v for k, v in who.items() if k in ("personUid", "sub") and isinstance(v, str) and v)
    if not my_ids:
        raise RuntimeError("hq whoami returned no person id")
    return None


def need_identity():
    if not my_ids:
        raise RuntimeError("hq whoami failed, so the person's own items cannot be found")


@block("deploys")
def _deploys():
    need_identity()
    apps = (run_json(["hq", "deploy", "list", "--company", CO, "--json"], 180) or {}).get("apps", [])
    owners = collections.Counter(a.get("ownerId") for a in apps if a.get("ownerId"))
    mine = [a for a in apps if a.get("ownerId") in my_ids]
    yr = [a for a in mine if in_year(a.get("createdAt"))]
    days = collections.Counter(str(a.get("createdAt"))[:10] for a in yr)
    months = collections.Counter(str(a.get("createdAt"))[:7] for a in yr)
    now = dt.datetime.now(dt.timezone.utc)

    def recent(a):
        try:
            t = dt.datetime.fromisoformat(str(a.get("lastVisitAt")).replace("Z", "+00:00"))
            return (now - t).days <= 30
        except ValueError:
            return False

    rank = sorted(owners.values(), reverse=True).index(len(mine)) + 1 if mine else None
    first = min((a.get("createdAt") for a in yr), default=None)
    return dict(
        total=len(mine), this_year=len(yr), visited_last_30d=sum(1 for a in mine if recent(a)),
        access_modes=dict(collections.Counter(a.get("accessMode") or "public" for a in mine)),
        busiest_day=days.most_common(1)[0] if days else None,
        by_month=sorted(months.items()), first_this_year=str(first)[:10] if first else None,
        rank_in_company=rank, people_who_deploy=len(owners), company_total=len(apps),
    )


@block("agents")
def _agents():
    need_identity()
    ag = run_json(["hq", "agents", "list", "--company", CO, "--json"]) or []
    if isinstance(ag, dict):
        ag = ag.get("agents") or []
    mine = [a for a in ag if a.get("ownerUid") in my_ids]
    friends = []
    for a in mine:
        name = a.get("name") or a.get("slug") or "agent"
        if sources.mentions_other_company(json.dumps(a)[:3000]):
            continue
        prof = a.get("profile")
        role = prof.get("description") or prof.get("role") if isinstance(prof, dict) else (prof if isinstance(prof, str) else None)
        friends.append(dict(name=name, runtime=a.get("runtimeKind") if isinstance(a.get("runtimeKind"), str) else None,
                            channels=sorted(k for k in (a.get("channels") or {}) if isinstance(k, str))[:6] if isinstance(a.get("channels"), dict) else None,
                            role=(role or "")[:140] or None))
    return dict(mine=len(mine), company_total=len(ag), friends=friends)


@block("local_bots")
def _bots():
    # hq bot list has no --company flag. Count only bots tied to this company; bots with no
    # company are reported as a separate number that is not a company number.
    data = run_json(["hq", "bot", "list", "--json"]) or {}
    bots = data.get("bots") if isinstance(data, dict) else data
    if not isinstance(bots, list):
        raise RuntimeError("hq bot list --json returned no bot list")
    def cos(b):
        c = [x for x in (b.get("companies") or []) if isinstance(x, str)]
        return set(c + ([b["companySlug"]] if isinstance(b.get("companySlug"), str) else []))
    mine = [b for b in bots if CO in cos(b)]
    return dict(total=len(mine), scope="company",
                by_runtime=dict(collections.Counter(b.get("runtime") for b in mine if isinstance(b.get("runtime"), str))),
                no_company=sum(1 for b in bots if not cos(b)))


@block("chats")
def _chats():
    # hq channels list has no --company flag; filter its JSON by the company's cloud_uid.
    uid = company_uid()
    rows = run_json(["hq", "channels", "list", "--json"]) or []
    if not isinstance(rows, list):
        raise RuntimeError("hq channels list --json returned no channel list")
    mine = [c for c in rows if isinstance(c, dict) and (c.get("companyUid") == uid or c.get("companySlug") == CO)]
    kinds = collections.Counter(c.get("scope") for c in mine)
    return dict(channels=len(mine), scope="company", group_dms=kinds.get("group", 0), project_rooms=kinds.get("project", 0),
                company_channels=kinds.get("company", 0))


@block("integrations")
def _integrations():
    s = run(["hq", "integrations", "list", "--usable", "--company", CO])
    providers = re.findall(r"--provider (\S+)", s)
    names = [l.strip().split(" (")[0] for l in s.splitlines() if l and not l.startswith(" ") and "(" in l]
    return dict(usable=len(providers), apps=[n for n in names if not sources.mentions_other_company(n)][:30])


@block("meetings")
def _meetings():
    company_uid()  # fail before paging when the company cannot be scoped
    rows, token = [], None
    for _ in range(40):
        args = ["hq", "meetings", "list", "--limit", "100", "--json"] + (["--next", token] if token else [])
        page = run_json(args) or {}
        rows += page.get("meetings") or []
        token = page.get("nextToken")
        oldest = min((str(m.get("startTime") or "") for m in rows), default="")
        if not token or (oldest and oldest[:4] < str(YEAR)):
            break
    cuid = company_uid()
    yr = [m for m in rows if in_year(m.get("startTime")) and m.get("companyId") == cuid]
    months = collections.Counter(str(m.get("startTime"))[:7] for m in yr)
    # this_year = company meetings the person can see; recorded_by_you is the personal number.
    return dict(this_year=len(yr), recorded_by_you=sum(1 for m in yr if m.get("recordedByCaller")),
                with_notes=sum(1 for m in yr if m.get("hasSignals")), by_month=sorted(months.items()),
                busiest_month=months.most_common(1)[0] if months else None)


@block("handoffs")
def _handoffs():
    other = re.compile(r"/companies/(?!%s\b)[a-z0-9-]+" % re.escape(CO))
    n, months, files = 0, collections.Counter(), 0
    auto = 0
    for p in glob.glob(os.path.join(HQ, "workspace", "threads", "T-%d*.json" % YEAR)):
        base = os.path.basename(p)
        if "-auto-" in base or "turn-ended" in base:  # saved automatically, not a /handoff the person ran
            auto += 1
            continue
        try:
            d = json.load(open(p))
        except (OSError, ValueError):
            continue
        if other.search(str(d.get("cwd") or "")) or sources.mentions_other_company(str(d.get("conversation_summary") or "")[:4000]):
            continue
        n += 1
        months[os.path.basename(p)[2:8]] += 1
        files += len(d.get("files_touched") or [])
    return dict(this_year=n, automatic_saves=auto, busiest_month=months.most_common(1)[0] if months else None, files_touched=files)


@block("rules_taught")
def _rules():
    n = 0
    for p in glob.glob(os.path.join(HQ, "personal", "policies", "*.md")):
        base = os.path.basename(p).lower()
        if base.startswith(("_", "readme")) or "digest" in base:
            continue
        head = open(p, errors="ignore").read(3000)
        if sources.mentions_other_company(head):
            continue
        m = re.search(r"^created(?:_at)?:\s*['\"]?(\d{4})", head, re.M)
        year = int(m.group(1)) if m else dt.date.fromtimestamp(getattr(os.stat(p), "st_birthtime", os.stat(p).st_mtime)).year
        n += year == YEAR
    return dict(this_year=n)


json.dump(out, open(os.path.join(OUT, "hq.json"), "w"), indent=1, default=str)
summary = {k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk not in ("friends", "apps", "by_month")}) for k, v in out.items()}
print(json.dumps(summary, indent=1, default=str))
