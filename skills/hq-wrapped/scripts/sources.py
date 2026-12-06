"""Find every session on this Mac (all Claude accounts, live and archived Codex)
and keep only sessions that belong to the Wrapped company.

The company is WRAPPED_COMPANY when set, else the company this HQ session is
bound to (core/scripts/hq-session.sh get company_slug), else activeCompany or
companySlug in <hq-root>/.hq/config.json. It must be a company in
companies/manifest.yaml, or the scripts stop.
The year is WRAPPED_YEAR when set, else the current year.

Every session gets a scope:
  company  the session clearly belongs to the Wrapped company (its folder is
           under companies/<company>/, one of the company's repos, or a
           workspace/worktrees/<repo>/ worktree of one). Its prompts and
           titles may be quoted. Having only one company does not change this.
  company-text  ran inside HQ (for example at the HQ root) and its text names only
           this company's folders. Counts toward the numbers; never quoted.
  general  folder is the HQ root, an unmapped repo, outside HQ or unknown, and
           the text does not mostly name another company. Left out of every
           number by default (WRAPPED_COUNT_GENERAL=1 counts it toward totals);
           nothing from it is ever quoted.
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


def _luhn(tok):
    """A payment card number: 13 to 19 digits, a card-network first digit, and a valid Luhn check."""
    d = [int(c) for c in tok if c.isdigit()]
    if not 13 <= len(d) <= 19 or d[0] not in (3, 4, 5, 6):
        return False
    total = 0
    for i, x in enumerate(reversed(d)):
        if i % 2:
            x *= 2
            if x > 9:
                x -= 9
        total += x
    return total % 10 == 0


def _phone(tok):
    return 10 <= sum(c.isdigit() for c in tok) <= 15


def _ipv4(m):
    """An IPv4 address, not loopback or unspecified, and not a version number ("version 1.2.3.4")."""
    if m.group(0) in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
        return False
    before = m.string[max(0, m.start() - 16):m.start()].lower()
    return not re.search(r"(?:\bv|\bver|\bversion|\brelease|\bbuild|\bbuild no\.?)\s*[:#]?\s*$", before)


# After "password is / was / :" (or "pw is", "password for <a few words> is"):
#   PASSWORD_LEADS  are skipped (up to 4 tokens): "set to", "now", "just", "the word", ":" ...
#   "set", "changed", "updated", "reset" are skipped only when "to" follows them.
#   PROSE_AFTER_PASSWORD words describe the password ("wrong", "required", "too short"):
#   reading stops there and nothing is redacted.
# The first other token is the password and is redacted, ordinary words included.
# If the line ends first, nothing is redacted.
PASSWORD_LEADS = frozenset("""
to now just the word a an new actually currently literally simply still is was = : - becomes become
""".split())
PASSWORD_LEADS_BEFORE_TO = frozenset("set changed updated reset rotated switched".split())
PROSE_AFTER_PASSWORD = frozenset("""
wrong reset expired required invalid incorrect missing changed set saved stored needed
not too being here below above in on for at with from by of as and or but so
case-sensitive correct right ok okay fine same different weak strong short long empty blank
locked unlocked updated rotated encrypted hashed hidden shown visible broken working valid known
unknown forgotten lost gone there my your our their his her its this that it only never always
already probably really very what which where also optional mandatory managed handled one
generated sent shared done good bad used reused rejected accepted protected masked removed deleted
""".split())
_TOKEN = re.compile(r"\S+")


SPAN = object()  # replacement marker: the rule's check returns the (start, end) to redact
_PUNCT = "\"'`.,;:!?()[]{}—–…"  # quotes, brackets, sentence marks, em/en dash, ellipsis


def _password_span(m):
    """(start, end) in the text of the password after a "password is" lead, or None when the words
    that follow only describe the password (or the value is already redacted, or the text ends).
    The rule's match is only the lead; the text after it (one line, or two when the lead ends its
    line) is read through a lookahead, so a later "password is" on the same line is checked too."""
    rest = m.group(2)
    lines = rest.split("\n")
    rest = lines[0] if lines[0].strip() or len(lines) == 1 else lines[0] + "\n" + lines[1]
    base = m.end(1)
    toks = list(_TOKEN.finditer(rest))
    skipped = 0
    for i, t in enumerate(toks):
        core = t.group(0).strip(_PUNCT)
        low = core.lower()
        if t.group(0) == "[REDACTED]" or low == "redacted":
            return None  # already redacted
        if not core or low in PASSWORD_LEADS:
            skip = True
        elif low in PASSWORD_LEADS_BEFORE_TO:
            nxt = toks[i + 1].group(0).strip(_PUNCT).lower() if i + 1 < len(toks) else ""
            if nxt not in ("to", ":", "=", ""):
                return None  # "password was reset yesterday"
            skip = bool(nxt)
            if not skip:
                return None
        elif low in PROSE_AFTER_PASSWORD:
            return None
        else:
            start = base + t.start() + t.group(0).index(core)
            return start, start + len(core)
        skipped += 1
        if skipped > 4:
            return None
    return None


def _assigned(m):
    """A secret-looking value after "KEY=". Booleans and null are never secrets. A small number is
    left alone only after a token or key name (max_token: 5); after a password or pass name every
    value counts, so a numeric password is redacted."""
    v = m.group(2)
    if re.fullmatch(r"(?i)true|false|null|none|undefined|nil", v):
        return False
    if re.fullmatch(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", v):
        return False  # a reference to a variable, not a value
    if re.fullmatch(r"\d{1,6}", v):
        return bool(re.search(r"(?i)pass|pwd|secret", m.group(1)))
    return True


def _iban(tok):
    """An IBAN: country code, check digits and a valid mod-97 check."""
    s = re.sub(r"\s", "", tok).upper()
    if not 15 <= len(s) <= 34:
        return False
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(n) % 97 == 1


_KEYWORD = (r"(?:[A-Za-z0-9_.-]*?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|auth[_-]?key|private[_-]?key)"
            r"|(?:[A-Za-z0-9.-]*[_.-])?pass)")

# (rule name, regex, check on the match object or None, replacement)
# The replacement keeps a key name and hides only its value for "name: value" rules.
# Rules run in order: url-credentials before email, card and ssn before phone.
SECRET_RULES = [
    ("pem-private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"), None, "[REDACTED]"),
    ("jwt", re.compile(r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]*"), None, "[REDACTED]"),
    ("jwt-like", re.compile(r"\beyJ[\w-]{15,}\.[\w.-]+"), None, "[REDACTED]"),
    ("stripe-key", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}"), None, "[REDACTED]"),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), None, "[REDACTED]"),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), None, "[REDACTED]"),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), None, "[REDACTED]"),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}"), None, "[REDACTED]"),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{10,}"), None, "[REDACTED]"),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}"), None, "[REDACTED]"),
    ("xai-key", re.compile(r"\bxai-[A-Za-z0-9]{20,}"), None, "[REDACTED]"),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), None, "[REDACTED]"),
    ("slack-token", re.compile(r"\bxox[a-z]?[.-][\w.-]{10,}"), None, "[REDACTED]"),
    ("slack-app-token", re.compile(r"\bxapp-[\w-]{10,}"), None, "[REDACTED]"),
    ("api-key", re.compile(r"\bsk-[\w-]{16,}"), None, "[REDACTED]"),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None, "[REDACTED]"),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), None, "Bearer [REDACTED]"),
    # KEY=value with the key word anywhere in a compound name: PGPASSWORD=, MY_SERVICE_SECRET=,
    # client_secret:, api-key =>. "tokens: 40" and "passwordProtected: false" are not keys.
    ("secret-assignment", re.compile(
        r"(?i)(?<![A-Za-z0-9_.-])(" + _KEYWORD + r"(?:[_.-][A-Za-z0-9]+)*[\"']?\s*(?:[:=]|=>)\s*)"
        r"[\"']?([^\s\"',;<>]+)"), _assigned, r"\1[REDACTED]"),
    ("password-prose", re.compile(
        r"(?i)\b((?:password|passwd|passcode|passphrase|pwd|pw)(?:\s+for(?:\s+[\w'-]+){1,3}?)?"
        r"(?:'s\b|\s+(?:is|was)\b|\s*[:=]))(?=([^<>\n]*(?:\r?\n[^<>\n]*)?))"),
     _password_span, SPAN),
    ("mysql-password", re.compile(
        r"((?i:\b(?:mysql|mariadb|mysqldump|mysqladmin|mysqlsh)\b)[^\n|;&]*?\s-p)([^\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("cli-password", re.compile(r"((?i:\bredis-cli\b)[^\n|;&]*?\s-a\s+)[\"']?([^\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("cli-password", re.compile(r"((?i:\bsshpass\b)[^\n|;&]*?\s-p\s*)[\"']?([^\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("cli-password", re.compile(r"((?i:\bcurl\b)[^\n|;&]*?\s(?:-u|--user)[\s=]+[\"']?[^:\s\"']+:)([^\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("url-credentials", re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^/\s:@\"'<>]+:)([^@\s/\"'<>]+)(@)"), None, r"\1[REDACTED]\3"),
    ("aws-secret-key", re.compile(r"(?<![A-Za-z0-9/+=])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])"),
     lambda m: _aws_secret(m.group(0)), "[REDACTED]"),
    ("uuid", re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), None, "[REDACTED]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), None, "[REDACTED]"),
    ("card-number", re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])"), lambda m: _luhn(m.group(0)), "[REDACTED]"),
    ("ssn", re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"), None, "[REDACTED]"),
    ("phone", re.compile(r"(?<![\w.+-])(?:\+?1[ .-]?)?(?:\(\d{3}\)\s?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"),
     lambda m: _phone(m.group(0)), "[REDACTED]"),
    ("phone", re.compile(r"(?<![\w.+])\+\d{1,3}(?:[ .-]?\d{2,4}){2,4}(?![\w-])"), lambda m: _phone(m.group(0)), "[REDACTED]"),
    ("ipv4", re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w.])"),
     _ipv4, "[REDACTED]"),
    ("ssn", re.compile(r"(?i)(\b(?:ssn|social security(?: number| no\.?)?|soc\.? sec\.?)\b[^0-9\n]{0,20})(\d{3}[ .-]?\d{2}[ .-]?\d{4})(?!\d)"),
     None, r"\1[REDACTED]"),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"), lambda m: _iban(m.group(0)), "[REDACTED]"),
    # Home folders: /Users/<name>, /home/<name>, file:///Users/<name>, C:\Users\<name>, C:/Users/<name>,
    # JSON-escaped \/Users\/<name>. A ~/ path names no user, so it is left as is.
    ("home-path", re.compile(r"(?<![\w.])(/(?:Users|home)/)(?!Shared(?:/|\b))([^/\\\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("home-path", re.compile(r"(\\/(?:Users|home)\\/)(?!Shared\\)([^/\\\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("home-path", re.compile(r"(?i)\b([A-Z]:\\{1,2}Users\\{1,2})([^\\\s\"'<>]+)"), None, r"\1[REDACTED]"),
    ("long-blob", re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])"),
     lambda m: _blob(m.group(0)), "[REDACTED]"),
]


def redact(text):
    """Text with every secret, token, key, email, long id, personal number and home folder name replaced by [REDACTED]."""
    if not isinstance(text, str) or not text:
        return text
    for _, rx, check, repl in SECRET_RULES:
        if repl is SPAN:
            # Every lead is checked (matching restarts right after each one); the spans are
            # replaced from the end so earlier positions stay valid.
            spans = sorted({sp for sp in (check(m) for m in rx.finditer(text)) if sp}, reverse=True)
            for a, b in spans:
                text = text[:a] + "[REDACTED]" + text[b:]
        elif check is None:
            text = rx.sub(repl, text)
        else:
            text = rx.sub(lambda m: (m.expand(repl) if check(m) else m.group(0)), text)
    return text


def scan_text(text):
    """Names of the secret rules that match text (never the matched values)."""
    hits = []
    for name, rx, check, _ in SECRET_RULES:
        for m in rx.finditer(text):
            if rx.groups >= 2 and m.group(2) == "[REDACTED]":
                continue  # the value was already redacted
            if check is None or check(m):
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
# Sessions scoped "general" (HQ root, unmapped repo, outside HQ) are left out of
# every number unless WRAPPED_COUNT_GENERAL=1. They are never quoted either way.
COUNT_GENERAL = os.environ.get("WRAPPED_COUNT_GENERAL", "").strip() == "1"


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
# A repo folder: repos/public/<repo>, repos/private/<repo>, or a git worktree of it at
# workspace/worktrees/<repo>/<branch>. Either one maps through repo_company().
REPO_IN_PATH = re.compile(r"(?:^|/)(?:repos/(?:public|private)|workspace/worktrees)/([^/\s\"']+)")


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

# Strict form for anything that leaves the machine (quotes, the deck scan, the team
# card): every other company's slug and name of 4+ characters counts in plain text,
# ordinary English words included ("Voyage", "the ridge team"), and
# WRAPPED_COMMON_WORDS does not exempt them. A false hit only costs a quote or a
# rewrite of one deck line.
_strict = set()
_mine_words = {COMPANY.lower(), NAMES.get(COMPANY, "").lower()}
for s, n in NAMES.items():
    if s == COMPANY or s == "personal" or s.startswith(("_", "zz-", "test")):
        continue
    for w in (s, s.replace("-", " "), n):
        if w and len(w) >= 4 and w.lower() not in _mine_words:
            _strict.add(re.escape(w).replace(r"\ ", r"[\s_-]+"))
OTHER_WORDS_STRICT = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(sorted(_strict, key=len, reverse=True)) + r")(?![A-Za-z0-9])", re.I) if _strict else None
# This company's own slug and name are blanked out before the word checks, so
# "acme-labs" is not read as the company "acme".
OWN_WORDS = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(
    re.escape(w).replace(r"\ ", r"[\s_-]+") for w in sorted({x for x in _mine_words if x}, key=len, reverse=True)) + r")(?![A-Za-z0-9])", re.I)


# Codex threads written by the harness itself (approval reviewers, history handoffs), not by the person.
SYSTEM_MARKERS = (">>> APPROVAL REQUEST START", "PARENT TURN PERMISSION CONTEXT", "The following is the Codex agent history",
                  ">>> TRANSCRIPT START", "The Codex agent has requested the following action")
LINE_PREFIXES = (">>>", "Review the code changes against the base branch", "Review the current code changes", "The active permission profile", "Planned action JSON",
                 "Assess the exact planned action")


def is_system_text(s):
    """A user-role message that the harness wrote, not the person."""
    s = s.lstrip()
    return s.startswith(LINE_PREFIXES) or any(m in s[:300] for m in SYSTEM_MARKERS)


def mentions_other_company(text, strict=False):
    """True if text names another company (path form, another company's repo, or a distinctive name).
    strict=True also matches names that are ordinary English words, in plain text."""
    for m in COMP.finditer(text):
        if m.group(1) != COMPANY:
            return True
    for m in REPO_IN_PATH.finditer(text):
        co = repo_company(m.group(1))
        if co and co != COMPANY:
            return True
    # Run on the original text. A match is ignored only when it sits entirely inside a
    # span of this company's own slug or name, so "acme-labs" and "Acme Labs" still
    # count as another company when bound to acme, and "acme" inside "acme-labs" does
    # not count when bound to acme-labs.
    own = [m.span() for m in OWN_WORDS.finditer(text)]

    def foreign(rx):
        for m in rx.finditer(text):
            a, b = m.span()
            if not any(s <= a and b <= e for s, e in own):
                return True
        return False

    if strict and OTHER_WORDS_STRICT and foreign(OTHER_WORDS_STRICT):
        return True
    return bool(OTHER_WORDS and foreign(OTHER_WORDS))


def clean(text):
    """A quotable string: None when it names another company, else redacted."""
    if not isinstance(text, str):
        return text
    if mentions_other_company(text, strict=True):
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
    """Scope of a session: 'company', 'company-text', 'general' or 'other' (see the module notes)."""
    # Folder rules only make a session company work when the folder is inside this
    # HQ root (~/side/workspace/worktrees/acme-x is not acme's). Another company's
    # folder anywhere still drops the session.
    verdicts = set()
    for cwd in cwds:
        cwd = cwd or ""
        here = in_hq(cwd)
        m = re.search(r"/companies/([a-z0-9][a-z0-9-]+)(?:/|$)", cwd)
        if m:
            if m.group(1) != COMPANY:
                verdicts.add("other")
            elif here:
                verdicts.add("company")
            continue
        m = REPO_IN_PATH.search(cwd)
        if m:
            co = repo_company(m.group(1))
            if co and co != COMPANY:
                verdicts.add("other")
            elif co and here:
                verdicts.add("company")
    if "other" in verdicts:
        return "other"
    counts = collections.Counter(COMP.findall(text))
    mine = counts.pop(COMPANY, 0)
    others = sum(counts.values())
    if others and others > 2 * mine:
        return "other"
    if "company" in verdicts:
        return "company"
    # The text rule only applies inside HQ (for example a session at the HQ root
    # that only works on companies/<company>/ files). Such a session counts toward
    # the numbers but is never quoted ("company-text"). A session that ran outside
    # HQ, or has no known folder, is never company work, even when this is the
    # only company on the machine.
    real = [c for c in cwds if c and not c.startswith("__")]
    if mine and not others and real and all(in_hq(c) for c in real):
        return "company-text"
    return "general"


_ROOTS = {os.path.normpath(ROOT), os.path.realpath(ROOT)}


def in_hq(path):
    """True when path is the HQ root or inside it (by whole path segments)."""
    p = os.path.normpath(path or "")
    return any(p == r or p.startswith(r.rstrip("/") + "/") for r in _ROOTS)


SCOPE = {}


def _keep(key, cwds, text, kind):
    """Record the session's scope. True when it counts: company always, general
    only with WRAPPED_COUNT_GENERAL=1, other never."""
    scope = classify(cwds, text)
    SCOPE[key] = scope
    STATS[f"{kind}_{'other_company' if scope == 'other' else scope}"] += 1
    if scope == "general" and not COUNT_GENERAL:
        return False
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


def general_hint():
    """One line for the owner: how many sessions were left out as general, and how to count them."""
    n = sum(v for k, v in STATS.items() if k.endswith("_general"))
    if not n or COUNT_GENERAL:
        return ""
    return (f"hq-wrapped: {n} session(s) outside this company's folders (HQ root, other repos, outside HQ) were left out "
            "of the numbers. To count them (never quoted), run again with WRAPPED_COUNT_GENERAL=1.")


def report():
    return dict(company=COMPANY, year=YEAR, claude_accounts=claude_roots(), codex_homes=codex_roots(), **STATS)
