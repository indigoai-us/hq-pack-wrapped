<p align="center">
  <img src="./cover.jpg" alt="HQ Wrapped" />
</p>

# HQ Wrapped

A funny, story-mode deck of your year with Claude, Codex, Cursor, Grok and HQ,
built from your own session history on this Mac.

## Install

From the HQ marketplace:

```sh
hq install wrapped
```

Or straight from GitHub:

```sh
hq install https://github.com/indigoai-us/hq-pack-wrapped
```

Then ask Claude Code: "make my HQ Wrapped".

## What it does

- Reads your local session history from Claude Code, Codex, Cursor and Grok,
  plus your HQ activity (messages, deploys, integrations, projects).
- Writes a 20-odd card deck with your numbers, your most-used words and the
  moments worth laughing about. You review it before anything leaves your Mac.
- Scans the deck for secrets, keys and personal details, and refuses to deploy
  if it finds any.
- Deploys it as a page only members of your company can open.

Team mode builds one combined deck from teammates' cards.

## Requirements

- HQ with the `hq` CLI, signed in
- python3

## Tests

```sh
python3 -I -B tests/hq_wrapped_test.py
```

## License

MIT
