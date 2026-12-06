"""Write this person's team card: aggregate numbers only, no prompts or quotes.
It feeds the company-wide Wrapped. Usage:
  python3 -I team_card.py --name "First Last" --email <your email> [--persona "Title"] [--persona-line "one line"]
Reads and writes $WRAPPED_OUT (default <hq-root>/workspace/hq-wrapped/<company>/). Writes team-card.json and
prints it so the owner can approve it before it is shared. Text fields are plain text: markup characters are
removed, and the deck must still insert them with esc() (see template/example.html).

Top words come only from company-scoped sessions (voice.py). The card carries no count of other-company or
general sessions. Before the card is written, every value except the email is run through the same secret,
personal-data and other-company scan as the deck (strict: company names that are ordinary words count too).
On any hit nothing is written, only the field and rule are printed, and the exit code is 1."""
import argparse, json, os, re, sys
sys.dont_write_bytecode = True  # keep the installed pack free of __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources

ap = argparse.ArgumentParser()
ap.add_argument("--name", required=True); ap.add_argument("--email", required=True)
ap.add_argument("--persona", default=""); ap.add_argument("--persona-line", default="")
a = ap.parse_args()
OUT = sources.out_dir()
m = json.load(open(OUT + "/mine.json")); v = json.load(open(OUT + "/voice.json")); st = json.load(open(OUT + "/stats.json"))

def clean(pairs, n):
    return [[sources.redact(str(k)), c] for k, c in pairs if not sources.mentions_other_company(str(k), strict=True)][:n]


def plain(s, n=120):
    """Plain text for a shared card: no markup characters or control characters, length capped."""
    return re.sub(r"[<>\x00-\x1f\x7f]", "", sources.redact(str(s or "")))[:n].strip()

tok = m.get("tokens") or {}
total_tokens = 0
for per_model in tok.values():
    if isinstance(per_model, dict):
        total_tokens += sum(x for x in per_model.values() if isinstance(x, (int, float)))
    elif isinstance(per_model, (int, float)):
        total_tokens += per_model
card = dict(
    version=1, company=sources.COMPANY, name=plain(a.name, 80), email=a.email.lower().strip(),
    persona=plain(a.persona, 80), persona_line=plain(a.persona_line, 200),
    sessions=st.get("total"), tools=st.get("tools"), first=st.get("first"), months=st.get("months"),
    active_days=st.get("active_days"), streak=st.get("streak"), busiest=st.get("busiest"), late_night=st.get("late_night"),
    top_hours=st.get("top_hours"), weekday=st.get("weekday"), daily=st.get("daily"), subagents=st.get("subagents"),
    prompts=v.get("prompts"), median_words=v.get("median_words"), please=v.get("please"), thanks=v.get("thanks"),
    swears=sum(c for _, c in v.get("swears") or []), status_checks=v.get("status_checks"), corrections=v.get("corrections"),
    interrupts=v.get("interrupts"), images=v.get("images"), hours=v.get("hours"),
    top_words=clean(v.get("words") or [], 12),
    tokens=int(total_tokens), commits=m.get("commits"), prs_merged=m.get("pr_merge"), deploys=m.get("deploys"),
    files_written=m.get("files_written"), lines_written=m.get("lines_written"),
    models=clean(m.get("models") or [], 5), skills=clean(m.get("skills") or [], 10),
    day_start_median_min=m.get("day_start_median"), day_end_median_min=m.get("day_end_median"),
    # Only this company's own numbers: no other-company or general session counts.
    sources=dict(company=sources.COMPANY, year=sources.YEAR, sessions=st.get("total")),
)


def scan_card(value, path="card"):
    """(field, rule) for every value in the card that the deck scan would flag."""
    hits = []
    if isinstance(value, dict):
        for k, v in value.items():
            if path == "card" and k == "email":
                continue  # the card's own address, needed to tell cards apart
            hits += scan_card(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            hits += scan_card(v, f"{path}[{i}]")
    elif isinstance(value, str):
        hits += [(path, r) for r in sources.scan_text(value)]
        if sources.mentions_other_company(value, strict=True):
            hits.append((path, "other-company"))
    return hits


card_path = OUT + "/team-card.json"
hits = scan_card(card)
if hits:
    if os.path.exists(card_path):
        os.remove(card_path)  # never leave an older card to be shared by mistake
    for field, rule in hits:
        print(f"{field}: {rule}")
    print(f"team_card: NOT WRITTEN, {len(hits)} finding(s). Fix the inputs (for example --persona-line) and run it again.")
    sys.exit(1)
json.dump(card, open(card_path, "w"), indent=1, default=str)
print(json.dumps(card, indent=1, default=str))
