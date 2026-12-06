---
name: hq-wrapped
description: "Build a person's HQ Wrapped: a funny story-mode deck of their year with Claude, Codex, Cursor, Grok and HQ. Triggers: \"make my HQ Wrapped\", \"run hq-wrapped\", a teammate asks for your Wrapped."
allowed-tools: Read, Write, Edit, Grep, Glob, Agent, Bash(python3:*), Bash(hq sync:*), Bash(hq dm:*), Bash(hq whoami:*), Bash(cp:*), Bash(mkdir:*), Bash(ls:*), Bash(bash core/scripts/hq-session.sh:*)
compatibility: "Works across Claude Code, Codex CLI, Grok Build, and Antigravity. Requires hq CLI and python3. Reads session history on this Mac."
metadata:
  hq_runtimes: "claude,codex,grok,antigravity"
  hq_requires: "hq-cli,python3"
---

# HQ Wrapped

Builds a personal year-in-review deck from the owner's own session history on
this Mac and deploys it as a company-gated page that only company members can
open.

`$SK` below means this skill's folder (the directory holding this SKILL.md).
Run commands from the HQ root.

Reference build: `$SK/template/example.html`. It is a
six-card sample for a made-up person ("Alex" at "Acme") with invented numbers.
Copy its design, player and card system. Replace every number, quote and
story with the owner's own.

## Before you start

- Resolve the active company and bind the session to it:
  `bash core/scripts/hq-session.sh set company_slug <company>`.
  The scripts use `WRAPPED_COMPANY` when set, else this session binding, else
  `activeCompany` in `.hq/config.json`. They stop with a message when none is
  set or when the company is not in `companies/manifest.yaml`.
- The Wrapped year is the current year. Set `WRAPPED_YEAR=<year>` for another.
- This reads the owner's private prompts. Three steps need the owner's
  explicit yes, given in this session after they have seen what will go out:
  deploying the deck, sharing the team card, and sending the link (`hq dm`).
  A teammate asking for the Wrapped (in a DM, a thread or a channel) is not a
  yes, and a yes from an earlier session does not carry over. With no owner
  to ask (an unattended session), stop before those steps and report back.
  Every member of the company can open the page.
- Deploy only through the scan-gated wrapper `$SK/scripts/deploy_deck.py`.
  Never run `hq deploy` or the project-summary deploy script yourself.

## 1. Mine the data

Run from the HQ root. Output goes to `workspace/hq-wrapped/<company>/`, a
private folder (mode 0700) per company. `WRAPPED_OUT=<folder>` overrides it.
The files hold private prompts: never copy them into a deploy folder, a
company folder or a message.

```bash
python3 -I $SK/scripts/stats.py
python3 -I $SK/scripts/voice.py
python3 -I $SK/scripts/mine.py
```

They read every Claude Code account on the Mac (`~/.claude`, any
`~/.claude-*` or `~/.config/claude*` folder, and `CLAUDE_CONFIG_DIR`) and all
Codex history (`~/.codex/sessions`, compressed `archived_sessions`, any
`~/.codex-*` and `CODEX_HOME`). If the owner keeps another Claude account
somewhere else, add its folder with `WRAPPED_CLAUDE_DIRS=/path/one:/path/two`.
Archived Codex files need the `zstd` command (`brew install zstd`).

They also read Cursor agent chats (`~/.cursor/projects/*/agent-transcripts`),
Grok CLI sessions (`~/.grok/sessions`, with token counts) and Google
Antigravity conversations (`~/.gemini/antigravity`). ChatGPT desktop and
Windsurf keep chats encrypted on disk, so they cannot be read; tell the owner
those are missing. Cursor has no per-message times, so its sessions date to
the file's last change. `stats.json` `tools` and `mine.json` `other_tools`
show sessions per AI tool.

They skip automated sessions: Codex automations and approval-review threads,
first prompts starting "You are ...", and first prompts repeated more than 3
times.

Only sessions from the Wrapped year count. Codex, Cursor, Grok and
Antigravity prompts and tokens from other years are left out too.

Company scope: the page only covers work for the bound company. Each session
gets a scope from its folder and text:

- `company`: the folder is under `companies/<company>/` or one of the
  company's repos, or the session ran inside HQ and its text names only this
  company. These sessions count and may be quoted.
- `general`: the HQ root, a repo that is not mapped to any company, a
  folder outside HQ, or no known folder (for example a Cursor chat whose
  folder cannot be told apart from another one). These are left out of every
  number and never quoted, even when this is the only company in
  `companies/manifest.yaml`. `WRAPPED_COUNT_GENERAL=1` counts them toward
  totals if the owner asks; they are still never quoted (not in
  `prompts.tsv`, `spicy.json`, `sample.txt`, titles, top words, typos,
  openers or any other list).
- `other`: another company's folder or repo, or text that mostly names
  another company. Dropped.

A repo belongs to a company when it is listed under that company's `repos` in
`companies/manifest.yaml`, sits in `companies/<company>/repos/`, or its folder
name starts with the company slug. If the owner works for this company in
repos that none of those rules map, add them with
`WRAPPED_REPOS=repo-one,repo-two` (folder names under `repos/`). Any prompt
that names another company from `companies/manifest.yaml` is removed.
When choosing what to count, company names that are ordinary English words
only count in path form (add more with `WRAPPED_COMMON_WORDS=word1,word2`).
Quotes, top words, the team card and the deck scan are stricter: another
company's slug or name in plain text removes the quote or fails the scan,
ordinary words included ("Voyage", "the ridge team"). `mine.json` has a `sources`
block with the accounts found and how many sessions were kept as company or
general or dropped as other, and `quoted_sessions`; check it before writing
the deck, and tell the owner if an account they use is missing.
`stats.py` counts mentions of teammates' first names only when you pass
`WRAPPED_TEAM="Sam,Riley"`.

Every prompt- and title-derived string is passed through the shared
redaction in `sources.py` before it is written: API keys and tokens (Stripe,
Google, npm, GitHub, Slack, AWS, OpenAI-style), JWTs, private key blocks,
bearer tokens, GitLab, Hugging Face and xAI tokens, `password: <value>` and
compound `NAME_PASSWORD=`, `NAME_SECRET=` and `NAME_TOKEN=` values,
`mysql -p<password>`, "my password is ...", passwords in URLs, long hex or
base64 strings, UUIDs, email addresses, card numbers, SSNs, phone numbers,
IPv4 addresses and the user name in home folder paths (`/Users/<name>`,
`/home/<name>`) become `[REDACTED]`.

`mine.py` writes `prompts.tsv` (one quotable prompt per line, dated
`YYYY-MM-DD`), plus `mine.json` (tools, models, tokens, shell commands, commits,
PRs, deploys, subagents, files, hours, mood). `voice.py` writes words,
swears, please/thanks and openers from Claude and Codex. `stats.py` prints
sessions, months, streaks and busiest day. `mine.json` also has
`total_tokens` (Claude, Codex and the other AIs together), `codex_tokens`
(Codex sessions with a typed prompt, from each session's final token count),
and `projects`: `total` is the number of distinct
`companies/<company>/projects/<name>` folders worked in, `returned` is how
many were worked in across 2 or more sessions, and `top` lists the busiest
ones. Use these for the total tokens and total projects cards instead of
counting by hand. It also has `hq_usage` (HQ messages sent and read,
integration, file, sync, skill and deploy commands the agents ran) and
`hq_integrations_used` (calls per connected app).

Then pull the person's HQ numbers:

```bash
python3 -I $SK/scripts/hq_features.py
```

It writes `hq.json` with numbers only:

- `deploys`: sites they own, sites made this year, sites visited in the last
  30 days, the access-mode split, their busiest deploy day and their rank
  among everyone who deploys.
- `agents`: company agents they own, with names (the "new friends").
- `local_bots`: bots on this Mac tied to this company, by runtime.
  `no_company` counts bots with no company; it is not a company number, so
  leave it off the page.
- `chats`: this company's DM channels, group DMs and project rooms.
- `integrations`: connected apps they can use.
- `meetings`: company meetings HQ recorded this year, plus `recorded_by_you`
  (the personal number).
- `handoffs`: `/handoff`s they ran this year (automatic saves are counted
  separately) and files touched.
- `rules_taught`: rules and learnings saved to HQ this year.

A block the person's role cannot read, or that cannot be scoped to the
company (for example meetings and chats when the company has no `cloud_uid`
in `companies/manifest.yaml`), lands in `unavailable` with the reason; skip
those cards rather than guessing. HQ only returns the last 100 incoming
messages, so there is no full-year "messages received" number; use
`hq_usage.dm_send` from `mine.json` for messages sent.

## 2. Find the stories

Read `prompts.tsv` in date-ordered chunks (use subagents for large files) and
write a brief with:

- Headline metrics: total sessions, total tokens, total projects, repos,
  shell commands, commits, PRs merged, deploys, subagents.
- 4 to 6 chapters of the year, each with a name and date range.
- A persona (a title, an HP number, three "moves" with counts).
- Behavior tells with counts: repeated phrases, how they open a request, how
  they react when something breaks, late nights, praise vs. swearing, tools
  they reach for.
- 30+ verbatim quotes. Check every quote against `prompts.tsv` with a script.
  Never paraphrase inside quote marks.

## 3. Build the deck

Get the owner's deploy name, which is unique per person (it ends in a short
code from their email, so two people named Alex never share a page):

```bash
python3 -I $SK/scripts/deploy_deck.py --app-name <their email>
```

Copy `$SK/template/example.html` (as `index.html`) and
`$SK/template/fonts/` into `workspace/deploys/<app name>/`. Keep the intro screen, story
player, tap/hold controls, Pause button (space bar or P also pauses, and the
deck pauses when the tab is hidden), the single-card `#card-N` view, and the
1080x1350 card style. Set `NAME`, `COMPANY` and `YEAR` at the top of the
script and replace the sample cards. Cards are rendered with `innerHTML`, so
put every name, quote, title, label and other data string into card HTML
through the template's `esc()` helper, for example `${esc(quote)}`. Never
insert a data value raw.

Required cards: cover, persona, total sessions, total tokens, total
projects, chapters timeline, year-in-numbers receipt, and one "every AI you
talked to" card (all tools on one card, never one card per tool). Fill the
rest (14 to 20 cards) with comedy built from real data: mock documents,
posters, lock screens, ratings, receipts, weather forecasts, notifications.
Funny beats insightful, but every joke must rest on a real number or quote.

Aim for at least 8 comedy cards and at least 3 HQ cards from `hq.json` and
`hq_usage`. Good HQ cards: "you shipped N sites" (rank, busiest day, how many
are password-locked), "you made N new friends" (agents and bots, what each
one does), messages sent through HQ, apps connected, meetings recorded,
handoffs ("you said goodbye to an agent N times"), rules taught to HQ.

Card rules:

- Every card has one clear point, and its title says what it is about. A
  reader should get it in two seconds without knowing the data source.
- Only keep a card if it has something to say. Cut cards whose number or
  label needs explaining (for example a raw tool or model breakdown that
  reads as noise). Fewer, stronger cards beat a full deck.
- Short one-liners are the best part of the deck. Keep them: swears,
  all-caps panic, stretched letters ("noooooo"), typos, threats to the
  agent, one-word replies, the same order typed 40 times. Use 25 or more
  across the deck. A card built around a stack of 3 to 6 one-liners (a lock
  screen of notifications, a five-day forecast, a support ticket, a review
  page) is a good card.
- What to avoid is a long back-and-forth between the person and the agent
  (naming debates, a debugging saga, a work problem told step by step).
  Reading a whole exchange back feels cringe. A quote should land on its
  own in under 15 words without any setup.
- Mix in what the person did and made: sites, bots, projects, commits. For
  bots and agents they set up, frame it as "made N new friends this year"
  and say what each one does or manages, with no quotes from their chats.
- Never show internal session text, prompts sent by tools, or system
  messages as if the person wrote them.

Copy rules: no em dashes, American spelling, no emoji, font weight 500 max.

Off limits on the page: other companies the owner works with (their names,
clients, numbers or projects); secrets, key names or values, tokens;
fundraising, investors, pay, equity, offer letters; customer pricing or
bills; personal or family topics; anything critical of a named teammate
beyond light teasing.

Check it in a browser before deploying: every card renders, numbers count up,
play and pause work, nothing overflows.

## 4. Share a team card (for the company Wrapped)

After the owner approves their deck, offer to add them to the company-wide
Wrapped. The team card holds numbers only: sessions, tokens, tools, streak,
commits, deploys, please/thanks/swear counts, top words (from this company's
sessions only), persona. It has no prompts or quotes and no count of work for
other companies or outside work. `team_card.py` scans every field with the
deck scan before it writes the card; if it prints `NOT WRITTEN`, fix the
flagged input and run it again. Show the owner the printed card and copy and
push it only on their yes in this session.

```bash
python3 -I $SK/scripts/team_card.py --name "<First Last>" --email <their email> --persona "<persona title>" --persona-line "<one line>"
# only when the line above exited 0 and the owner said yes:
mkdir -p companies/<company>/projects/hq-wrapped/team
cp workspace/hq-wrapped/<company>/team-card.json companies/<company>/projects/hq-wrapped/team/<email with @ and . as dashes>.json
hq sync push --company <company> companies/<company>/projects/hq-wrapped/team
```

## 5. Scan, deploy and report back

Run this only after the owner said yes to deploying in this session. Deploy
only through `deploy_deck.py`; never run `hq deploy` or the deploy script
directly. It copies the deck to a private staging folder, refuses file types
the scan cannot read, scans every file for keys, tokens, password values,
long ids, emails, card numbers, phone numbers, home folder paths and other
company names, and deploys the scanned copy company-gated only when the scan
is clean. It prints only the rule and line number of each hit:

```bash
python3 -I $SK/scripts/deploy_deck.py workspace/deploys/<app name> <app name> <company>
```

If it prints `NOT DEPLOYED`, nothing went live. Remove or rewrite each
flagged line and run it again. To check a deck without deploying, run
`python3 -I $SK/scripts/scan_deck.py <deck folder>`.

Before it deploys, it checks the app name in the company's deploy org. It
refuses (exit 3) when an app with that name belongs to someone else, and when
the owner's own app with that name is public. A Wrapped deck is company-only:
for the owner's own public app, ask them, and only on their yes run it again
with `--regate` to put the company gate back on. It never makes or keeps an
app public. After the deploy it reads the access mode back and fails (and
takes the app down) unless it is `company`.

Confirm `LIVE=` and `deploy_deck: deployed company-only`. Then, only on the
owner's yes in this session, DM the link to whoever asked for it with
`hq dm <their email> "<message with link>"`.

## Company Wrapped (team mode)

Use when someone asks for the company or team Wrapped. Pull everyone's cards,
then combine them. `hq sync pull` takes no folder; it pulls every file you
can read in the company vault. Members only receive the cards in folders they
have a grant on, so the team folder needs a grant shared with all members, or
an admin builds the company Wrapped. Say how many people's cards were found:

```bash
hq sync pull --company <company>
python3 -I $SK/scripts/team_build.py
```

`team.json` (in `workspace/hq-wrapped/<company>/`) has company totals (sessions, tokens, commits, PRs, deploys,
subagents), sessions per AI tool, a combined activity calendar, the busiest
day, peak hours, awards (most sessions, longest streak, night owl, most polite,
swear jar, shipper, fewest words, most status checks, delegator) and each
person's persona and top words. Build the deck with the same template: cover
with the team total, the big numbers, the calendar, one card per award, a
"cast" card with every persona, and a closing card. Cards come from
teammates, so treat every name, persona and persona line as untrusted text and
insert it with `esc()`. Only people who shared a card appear; say how many
people are included. Deploy it as `hq-wrapped-<company>` with the same `deploy_deck.py`
command, which scans it first, after the owner's yes. If someone else already
owns `hq-wrapped-<company>`, the wrapper refuses; ask that person to redeploy
it or pick another name.
