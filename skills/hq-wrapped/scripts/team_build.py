"""Combine every shared team card into one company Wrapped dataset.
Reads companies/<company>/projects/hq-wrapped/team/*.json (pull them first with hq sync),
writes $WRAPPED_OUT/team.json (default <hq-root>/workspace/hq-wrapped/<company>/) with totals, a combined
activity calendar, awards and each person's line.

Cards come from teammates, so every text field is untrusted: markup and control characters are removed here,
and the deck must still insert every value with esc() (see template/example.html), never raw into innerHTML."""
import collections, glob, json, os, re, sys
sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources

root = sources._hq_root()
co = sources.COMPANY
cards = []
for p in sorted(glob.glob(os.path.join(root, "companies", co, "projects", "hq-wrapped", "team", "*.json"))):
    try:
        c = json.load(open(p))
    except Exception as e:
        print("skip", p, e, file=sys.stderr); continue
    if c.get("company") == co and c.get("sessions"):
        cards.append(c)
if not cards:
    sys.exit(f"no team cards in companies/{co}/projects/hq-wrapped/team/")


def plain(s, n=120):
    """Untrusted card text as plain text: no markup or control characters, length capped."""
    return re.sub(r"[<>\x00-\x1f\x7f]", "", sources.redact(str(s or "")))[:n].strip()


for c in cards:
    c["name"] = plain(c.get("name"), 80) or "Someone"
    c["persona"] = plain(c.get("persona"), 80)
    c["persona_line"] = plain(c.get("persona_line"), 200)
    c["top_words"] = [[plain(w, 40), k] for w, k in (c.get("top_words") or [])
                      if isinstance(k, (int, float)) and not sources.mentions_other_company(str(w), strict=True)]

def n(c, k):
    x = c.get(k); return x if isinstance(x, (int, float)) else 0

tot = {k: sum(n(c, k) for c in cards) for k in ("sessions", "prompts", "tokens", "commits", "prs_merged", "deploys",
                                               "files_written", "lines_written", "subagents", "please", "thanks", "swears", "late_night")}
tools = collections.Counter()
daily = collections.Counter()
hours = collections.Counter()
for c in cards:
    tools.update(c.get("tools") or {})
    daily.update(c.get("daily") or {})
    for h, k in c.get("hours") or []:
        hours[int(h)] += k

def per(c, k, base="prompts"):
    return n(c, k) / max(1, n(c, base))

def award(title, key, fmt, rev=False):
    best = sorted(cards, key=key, reverse=not rev)[0]
    return dict(award=title, name=best["name"], value=fmt(best))

awards = [
    award("Most sessions", lambda c: n(c, "sessions"), lambda c: f'{n(c, "sessions"):,} sessions'),
    award("Biggest token bill", lambda c: n(c, "tokens"), lambda c: f'{n(c, "tokens") / 1e9:.1f}B tokens'),
    award("Longest streak", lambda c: (c.get("streak") or [0])[0], lambda c: f'{(c.get("streak") or [0])[0]} days in a row'),
    award("Night owl", lambda c: per(c, "late_night", "sessions"), lambda c: f'{n(c, "late_night")} sessions after 10 PM'),
    award("Most polite", lambda c: per(c, "please") + per(c, "thanks"), lambda c: f'{n(c, "please")} pleases, {n(c, "thanks")} thanks'),
    award("Swear jar", lambda c: per(c, "swears"), lambda c: f'{n(c, "swears")} swears'),
    award("Shipper", lambda c: n(c, "deploys") + n(c, "prs_merged"), lambda c: f'{n(c, "deploys")} deploys, {n(c, "prs_merged")} PRs merged'),
    award("Fewest words", lambda c: n(c, "median_words") or 999, lambda c: f'{n(c, "median_words")} words per message', rev=True),
    award("Most status checks", lambda c: per(c, "status_checks"), lambda c: f'{n(c, "status_checks")} "any update?"s'),
    award("Delegator", lambda c: n(c, "subagents"), lambda c: f'{n(c, "subagents"):,} subagents'),
]
people = [dict(name=c["name"], persona=c.get("persona"), persona_line=c.get("persona_line"), sessions=n(c, "sessions"),
               tokens=n(c, "tokens"), tools=c.get("tools"), top_words=(c.get("top_words") or [])[:5],
               busiest=c.get("busiest"), streak=c.get("streak")) for c in cards]
busiest_day = max(daily.items(), key=lambda kv: kv[1]) if daily else None
out = dict(company=co, people_count=len(cards), totals=tot, tools=dict(tools), daily=dict(sorted(daily.items())),
           busiest_day=busiest_day, top_hours=hours.most_common(4), awards=awards, people=people)
json.dump(out, open(os.path.join(sources.out_dir(), "team.json"), "w"), indent=1, default=str)
print(json.dumps(dict(people=len(cards), totals=tot, tools=dict(tools)), indent=1))
