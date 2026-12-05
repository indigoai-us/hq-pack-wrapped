"""Find every session on this Mac (all Claude accounts, live and archived Codex)
and keep only sessions that belong to the Wrapped company.

The company is WRAPPED_COMPANY when set, else the company this HQ session is
bound to (core/scripts/hq-session.sh get company_slug), else activeCompany or
companySlug in <hq-root>/.hq/config.json. It must be a company in
companies/manifest.yaml, or the scripts stop.
The year is WRAPPED_YEAR when set, else the current year.

Every session gets a scope:
  company  the session clearly belongs to the Wrapped company (its folder is
           under companies/<company>/ or one of the company's repos, or its
           text only names this company). Its prompts and titles may be quoted.
  general  folder is the HQ root, an unmapped repo or somewhere else, and the
           text does not mostly name another company. It counts toward totals,
           but nothing from it is quoted.
  other    another company's folder or repo, or text that mostly names another
           company. Dropped.

redact() removes secrets and personal data from any text before it is written
to an output file. scan_text() reports which secret rules match (scan_deck.py)."""
import collections, datetime as dt, glob, json, os, re, subprocess, sys

HOME = os.path.expanduser("~")
COMP = re.compile(r"companies/([a-z0-9][a-z0-9-]+)/")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
STATS = collections.Counter()
YEAR = int(os.environ.get("WRAPPED_YEAR") or dt.date.today().year)


# ----------------------------------------------------------------------------- redaction
# Secret and personal-data patterns. Used by redact() on every prompt- or
# title-derived string before it is written, and by scan_deck.py on the built page.
def _mixed(s, need_digits=1):
    return (sum(c.isdigit() for c in s) >= need_digits and any(c.isupper() for c in s)
            and any(c.islower() for c in s))


def _blob(tok):
    """A long random-looking token (hex, base64, id) rather than a word, path or slug."""
    if re.fullmatch(r"[A-Fa-f0-9]{32,}", tok):
        return True
    for seg in tok.split("/"):
        if len(seg) < 32:
            continue
        digits = sum(c.isdigit() for c in seg)
        if _mixed(seg) or digits >= 4 or (len(seg) >= 40 and any(c.isupper() for c in seg) and any(c.islower() for c in seg)):
            return True
    return False


def _aws_secret(tok):
    """40-character AWS secret access key shape: mixed case, digits, at most two slashes."""
    return len(tok) == 40 and tok.count("/") <= 2 and _mixed(tok)


# (rule name, regex, check on the match or None, replacement)
# The replacement keeps a key name and hides only its value for "name: value" rules.
SECRET_RULES = [
    ("pem-private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"), None, "[REDACTED]"),
    ("jwt", re.compile(r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]*"), None, "[REDACTED]"),
    ("jwt-like", re.compile(r"\beyJ[\w-]{15,}\.[\w.-]+"), None, "[REDACTED]"),
    ("stripe-key", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}"), None, "[REDACTED]"),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), None, "[REDACTED]"),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), None, "[REDACTED]"),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), None, "[REDACTED]"),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}"), None, "[REDACTED]"),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), None, "[REDACTED]"),
    ("slack-token", re.compile(r"\bxox[a-z]?[.-][\w.-]{10,}"), None, "[REDACTED]"),
    ("slack-app-token", re.compile(r"\bxapp-[\w-]{10,}"), None, "[REDACTED]"),
    ("api-key", re.compile(r"\bsk-[\w-]{16,}"), None, "[REDACTED]"),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None, "[REDACTED]"),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), None, "Bearer [REDACTED]"),
    ("secret-assignment", re.compile(
        r"(?i)\b((?:aws_)?(?:password|passwd|pwd|secret(?:[_-]?access)?(?:[_-]?key)?|client[_-]?secret|token|access[_-]?token|"
        r"auth[_-]?token|api[_-]?key|access[_-]?key)\b[\"']?\s*(?:[:=]|=>)\s*)[\"']?([^\s\"',;]+)"), None, r"\1[REDACTED]"),
    ("aws-secret-key", re.compile(r"(?<![A-Za-z0-9/+=])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])"), _aws_secret, "[REDACTED]"),
    ("uuid", re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), None, "[REDACTED]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), None, "[REDACTED]"),
    ("long-blob", re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])"), _blob, "[REDACTED]"),
]


def redact(text):
    """Text with every secret, token, key, email and long id replaced by [REDACTED]."""
    if not isinstance(text, str) or not text:
        return text
    for _, rx, check, repl in SECRET_RULES:
        if check is None:
            text = rx.sub(repl, text)
        else:
            text = rx.sub(lambda m: (m.expand(repl) if check(m.group(0)) else m.group(0)), text)
    return text


def scan_text(text):
    """Names of the secret rules that match text (never the matched values)."""
    hits = []
    for name, rx, check, _ in SECRET_RULES:
        for m in rx.finditer(text):
            if name == "secret-assignment" and m.group(2).startswith("[REDACTED]"):
                continue
            if check is None or check(m.group(0)):
                hits.append(name)
                break
    return hits


# ----------------------------------------------------------------------------- HQ root and company
def _is_root(path):
    return bool(path) and os.path.exists(os.path.join(path, "companies", "manifest.yaml"))


def _hq_root():
    """HQ root: HQ_ROOT, else the first parent of this script or of the cwd that holds companies/manifest.yaml."""
    if _is_root(os.environ.get("HQ_ROOT")):
        return os.environ["HQ_ROOT"]
    for start in (os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
        root = start
        for _ in range(8):
            if _is_root(root):
                return root
            parent = os.path.dirname(root)
            if parent == root:
                break
            root = parent
    return None


def _session_company(root):
    """company_slug bound to this HQ session, or None."""
    script = os.path.join(root, "core", "scripts", "hq-session.sh")
    if not os.path.exists(script):
        return None
    try:
        r = subprocess.run(["bash", script, "get", "company_slug"], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    slug = (r.stdout or "").strip().splitlines()[-1].strip() if r.returncode == 0 and (r.stdout or "").strip() else ""
    return slug or None


def _config_company(root):
    """activeCompany (or companySlug) from <hq-root>/.hq/config.json, or None."""
    try:
        cfg = json.load(open(os.path.join(root, ".hq", "config.json")))
    except (OSError, ValueError):
        return None
    for key in ("activeCompany", "companySlug"):
        v = cfg.get(key) if isinstance(cfg, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _manifest(root):
    """slug -> {name, cloud_uid, repos[]} from companies/manifest.yaml (no yaml dependency)."""
    out = {}
    if not root:
        return out
    slug, in_repos = None, False
    for line in open(os.path.join(root, "companies", "manifest.yaml"), errors="ignore"):
        line = line.rstrip("\n")
        m = re.match(r"^  ([a-z0-9][a-z0-9-]*):\s*$", line)
        if m:
            slug, in_repos = m.group(1), False
            out[slug] = dict(name=slug, cloud_uid=None, repos=[])
            continue
        if not slug:
            continue
        m = re.match(r"^    ([A-Za-z_]+):\s*(.*?)\s*$", line)
        if m:
            key, val = m.group(1), m.group(2).strip().strip("'\"")
            in_repos = key == "repos" and val == ""
            if key == "name" and val:
                out[slug]["name"] = val
            elif key == "cloud_uid" and val:
                out[slug]["cloud_uid"] = val
            elif key == "repos" and val.startswith("["):
                out[slug]["repos"] += [x.strip().strip("'\"") for x in val.strip("[]").split(",") if x.strip()]
            continue
        if in_repos:
            m = re.match(r"^\s+-\s*(?:path:\s*|name:\s*)?['\"]?([^'\"#]+?)['\"]?\s*(?:#.*)?$", line)
            if m:
                out[slug]["repos"].append(m.group(1).strip())
            elif re.match(r"^\s{6,}\S", line):
                continue
            else:
                in_repos = False
    return out


ROOT = _hq_root()
if not ROOT:
    sys.exit("hq-wrapped: cannot find the HQ root (a folder with companies/manifest.yaml). Run from the HQ root or set HQ_ROOT.")
MANIFEST = _manifest(ROOT)


def resolve_company():
    slug = os.environ.get("WRAPPED_COMPANY", "").strip()
    how = "WRAPPED_COMPANY"
    if not slug:
        slug, how = _session_company(ROOT) or "", "the session binding"
    if not slug:
        slug, how = _config_company(ROOT) or "", "activeCompany in .hq/config.json"
    if slug == "personal":
        slug = ""
    if not slug or not SLUG.match(slug):
        sys.exit("hq-wrapped: no company. Bind the session first (bash core/scripts/hq-session.sh set company_slug <company>) "
                 "or set WRAPPED_COMPANY=<company>.")
    if slug not in MANIFEST:
        sys.exit(f"hq-wrapped: company '{slug}' (from {how}) is not in companies/manifest.yaml. "
                 "Set WRAPPED_COMPANY to a company listed there.")
    return slug


COMPANY = resolve_company()
NAMES = {s: v["name"] for s, v in MANIFEST.items()}
REAL_COMPANIES = {s for s in MANIFEST if s != "personal" and not s.startswith(("_", "zz-", "test"))}
SINGLE_COMPANY = REAL_COMPANIES <= {COMPANY}


def out_dir():
    """Private output folder: WRAPPED_OUT, else <hq-root>/workspace/hq-wrapped/<company>/. Mode 0700."""
    d = os.environ.get("WRAPPED_OUT") or os.path.join(ROOT, "workspace", "hq-wrapped", COMPANY)
    if not os.environ.get("WRAPPED_OUT"):
        parent = os.path.join(ROOT, "workspace", "hq-wrapped")
        os.makedirs(parent, mode=0o700, exist_ok=True)
        os.chmod(parent, 0o700)
    if os.environ.get("WRAPPED_OUT") and os.path.isdir(d) and os.listdir(d) and not os.path.exists(os.path.join(d, ".hq-wrapped")):
        raise SystemExit(f"WRAPPED_OUT {d} already exists and was not made by hq-wrapped; pick an empty or new folder")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    open(os.path.join(d, ".hq-wrapped"), "a").close()
    return d


# ----------------------------------------------------------------------------- repo -> company
def _repo_map():
    """repo folder name -> company slug, from manifest repos lists, companies/<co>/repos/ entries and WRAPPED_REPOS."""
    out = {}
    for slug, meta in MANIFEST.items():
        for r in meta["repos"]:
            out.setdefault(os.path.basename(str(r).rstrip("/")), slug)
        d = os.path.join(ROOT, "companies", slug, "repos")
        if os.path.isdir(d):
            for e in os.listdir(d):
                if e.startswith("."):
                    continue
                out.setdefault(e, slug)
                p = os.path.join(d, e)
                if os.path.islink(p):
                    out.setdefault(os.path.basename(os.path.realpath(p)), slug)
    for r in os.environ.get("WRAPPED_REPOS", "").split(","):
        if r.strip():
            out[r.strip()] = COMPANY
    return out


REPOS = _repo_map()
REPO_IN_PATH = re.compile(r"(?:^|/)repos/(?:public|private)/([^/\s\"']+)")


def repo_company(name):
    """Company that owns a repo folder name, or None when it is not mapped."""
    if name in REPOS:
        return REPOS[name]
    best = None
    for slug in MANIFEST:
        if len(slug) >= 3 and (name == slug or name.startswith(slug + "-")) and (not best or len(slug) > len(best)):
            best = slug
    return best


def company_repos(names):
    """Only the repo names that belong to the Wrapped company."""
    return [r for r in names if repo_company(r) == COMPANY]


# ----------------------------------------------------------------------------- other company names
# Words that name another company. Short slugs and slugs that are ordinary English
# words (from the system dictionary) only count in path form, so everyday prose is
# not dropped. Add more path-only words with WRAPPED_COMMON_WORDS=word1,word2.
def _dictionary():
    try:
        return {l.strip().lower() for l in open("/usr/share/dict/words", errors="ignore")}
    except OSError:
        return set()


COMMON = {"personal"} | _dictionary() | {w.strip().lower() for w in os.environ.get("WRAPPED_COMMON_WORDS", "").split(",") if w.strip()}
_other = set()
for s, n in NAMES.items():
    if s == COMPANY:
        continue
    if s not in COMMON and len(s) >= 5 and not s.startswith(("zz-", "test")):
        _other.add(re.escape(s))
    if n and len(n) >= 5 and n.lower() not in COMMON and n.lower() != COMPANY and n.lower() != NAMES.get(COMPANY, "").lower():
        _other.add(re.escape(n))
OTHER_WORDS = re.compile(r"\b(" + "|".join(sorted(_other, key=len, reverse=True)) + r")\b", re.I) if _other else None


# Codex threads written by the harness itself (approval reviewers, history handoffs), not by the person.
SYSTEM_MARKERS = (">>> APPROVAL REQUEST START", "PARENT TURN PERMISSION CONTEXT", "The following is the Codex agent history",
                  ">>> TRANSCRIPT START", "The Codex agent has requested the following action")
LINE_PREFIXES = (">>>", "Review the code changes against the base branch", "Review the current code changes", "The active permission profile", "Planned action JSON",
                 "Assess the exact planned action")


def is_system_text(s):
    """A user-role message that the harness wrote, not the person."""
    s = s.lstrip()
    return s.startswith(LINE_PREFIXES) or any(m in s[:300] for m in SYSTEM_MARKERS)


def mentions_other_company(text):
    """True if text names another company (path form, another company's repo, or a distinctive name)."""
    for m in COMP.finditer(text):
        if m.group(1) != COMPANY:
            return True
    for m in REPO_IN_PATH.finditer(text):
        co = repo_company(m.group(1))
        if co and co != COMPANY:
            return True
    return bool(OTHER_WORDS and OTHER_WORDS.search(text))


def clean(text):
    """A quotable string: None when it names another company, else redacted."""
    if not isinstance(text, str):
        return text
    if mentions_other_company(text):
        return None
    return redact(text)


# ----------------------------------------------------------------------------- session discovery
def claude_roots():
    """Every Claude Code config dir on this Mac: ~/.claude, ~/.claude-*, ~/.config/claude*, CLAUDE_CONFIG_DIR, WRAPPED_CLAUDE_DIRS."""
    cands = [HOME + "/.claude"] + glob.glob(HOME + "/.claude-*") + glob.glob(HOME + "/.config/claude*")
    for env in ("CLAUDE_CONFIG_DIR", "WRAPPED_CLAUDE_DIRS"):
        cands += [p for p in os.environ.get(env, "").split(":") if p]
    seen, out = set(), []
    for c in cands:
        if os.path.isdir(os.path.join(c, "projects")):
            r = os.path.realpath(c)
            if r not in seen:
                seen.add(r); out.append(c)
    return out


def codex_roots():
    cands = [HOME + "/.codex"] + glob.glob(HOME + "/.codex-*") + [p for p in os.environ.get("CODEX_HOME", "").split(":") if p]
    seen, out = set(), []
    for c in cands:
        if os.path.isdir(c):
            r = os.path.realpath(c)
            if r not in seen:
                seen.add(r); out.append(c)
    return out


def open_lines(path):
    """Iterate text lines of a .jsonl or .jsonl.zst file."""
    if path.endswith(".zst"):
        try:
            out = subprocess.run(["zstd", "-dc", path], capture_output=True, timeout=120).stdout
        except (OSError, subprocess.SubprocessError):
            STATS["zst_unreadable"] += 1
            return iter(())
        return iter(out.decode("utf-8", "ignore").splitlines())
    return open(path, errors="ignore")


def classify(cwds, text):
    """Scope of a session: 'company', 'general' or 'other' (see the module notes)."""
    verdicts = set()
    for cwd in cwds:
        cwd = cwd or ""
        m = re.search(r"/companies/([a-z0-9][a-z0-9-]+)(?:/|$)", cwd)
        if m:
            verdicts.add("company" if m.group(1) == COMPANY else "other")
            continue
        m = REPO_IN_PATH.search(cwd)
        if m:
            co = repo_company(m.group(1))
            if co:
                verdicts.add("company" if co == COMPANY else "other")
    if "other" in verdicts:
        return "other"
    counts = collections.Counter(COMP.findall(text))
    mine = counts.pop(COMPANY, 0)
    others = sum(counts.values())
    if others and others > 2 * mine:
        return "other"
    if "company" in verdicts:
        return "company"
    if SINGLE_COMPANY or (mine and not others):
        return "company"
    return "general"


SCOPE = {}


def _keep(key, cwds, text, kind):
    scope = classify(cwds, text)
    SCOPE[key] = scope
    STATS[f"{kind}_{'other_company' if scope == 'other' else scope}"] += 1
    return scope != "other"


def quotable(key):
    """True when prompts and titles from this session may appear in quote outputs."""
    return SCOPE.get(key) == "company"


def claude_project_dirs():
    """Project folders across every Claude account (deduped by folder name + session files)."""
    out = []
    for root in claude_roots():
        out += sorted(glob.glob(os.path.join(root, "projects", "*")))
    return out


_seen_ids = set()


def claude_files(d):
    """Session files in one project folder that belong to the Wrapped company. Skips duplicates across accounts."""
    out = []
    for p in sorted(glob.glob(d + "/*.jsonl")):
        sid = os.path.basename(p)
        if sid in _seen_ids:
            continue
        _seen_ids.add(sid)
        cwds, chunks = set(), []
        for i, line in enumerate(open(p, errors="ignore")):
            if '"cwd"' in line:
                m = re.search(r'"cwd"\s*:\s*"([^"]*)"', line)
                if m: cwds.add(m.group(1))
            if i < 400:
                chunks.append(line[:4000])
        if _keep(p, cwds, "".join(chunks), "claude"):
            out.append(p)
    return out


def codex_files():
    """Live and archived Codex sessions (.jsonl and .jsonl.zst) that belong to the Wrapped company."""
    files = []
    for root in codex_roots():
        files += glob.glob(os.path.join(root, "sessions", "**", "*.jsonl"), recursive=True)
        files += glob.glob(os.path.join(root, "sessions", "**", "*.jsonl.zst"), recursive=True)
        files += glob.glob(os.path.join(root, "archived_sessions", "*.jsonl"))
        files += glob.glob(os.path.join(root, "archived_sessions", "*.jsonl.zst"))
    seen, out = set(), []
    for p in sorted(files):
        key = os.path.basename(p).replace(".zst", "")
        if key in seen:
            continue
        seen.add(key)
        cwds, chunks = set(), []
        for i, line in enumerate(open_lines(p)):
            if i == 0 and '"session_meta"' in line:
                try:
                    meta = json.loads(line).get("payload") or {}
                    cwds.add(meta.get("cwd") or "")
                    if meta.get("thread_source") == "automation" or meta.get("source") == "exec":
                        cwds.add("__automation__")
                except Exception: pass
            if i < 400:
                chunks.append(line[:4000])
            else:
                break
        body = "".join(chunks)
        if any(m in body for m in SYSTEM_MARKERS):
            cwds.add("__automation__")
        if "__automation__" in cwds:
            STATS["codex_automation_skipped"] += 1
            continue
        if _keep(p, cwds, body, "codex"):
            out.append(p)
    return out


def report():
    return dict(company=COMPANY, year=YEAR, claude_accounts=claude_roots(), codex_homes=codex_roots(), **STATS)
