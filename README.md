# Smith

A personal security agent for one Windows PC that runs a small fleet of AI agents
(traders, a builder, a travel guide and others). Every 2 minutes Smith looks at the
PC and at the files the agents leave behind, and says in Discord, in plain words,
when something looks wrong. It is **watch-only by default** and can never trade,
approve, restart an agent or touch a brokerage token.

Python 3.11+, standard library only. Current version: see `smith/__init__.py`.

## What it watches

| Area | Examples |
|---|---|
| Keys | stray `.env` copies, zips with keys inside, copies of the brokerage login token |
| Leaks | keys written into logs or typed into scripts (found by shape, never shown) |
| Repos | a key file that git tracks in a fleet repo, before the next push publishes it (reads `.git/index`, runs nothing) |
| Exposure | fleet programs that accept connections from other devices |
| Persistence | new Windows tasks and Run keys, changed startup scripts |
| Windows | Defender, firewall, UAC, Remote Desktop, update age, Tamper Protection, Guest |
| Add-ons | Python packages with published security holes (OSV database) |
| Fleet health | agents gone quiet, odd orders, budgets, schedules |

## How it tells you

- One flag per kind of problem (grouped), with a count and a list.
- A security score (0-100) and a "do next" list with plain advice.
- `accept` for flags you know about; they come back if they grow or get worse.
- Reminders back off: 6 hours, a day, three days, then weekly.
- Its own native desktop app (`smith/app`, Tk from the standard library; no browser, no internet): `open_smith.bat`.

## Layout

```
smith/            the agent (engine, triage, advice, api, app/, telemetry, checks/)
tests/            self-tests: python -m unittest discover -s tests -t .
tools/            install_smith.py (version-free installer), schedule_smith.ps1
home/             launcher files a version adds to the home folder
home_existing/    reference copies of the launchers already in the home folder
config.example.toml
CHANGELOG.md      what changed in each version, in plain words
ITERATION_LOG.md  what each weekly iteration did, measured, and plans next
```

## Weekly iterations

Every Sunday Claude reads Smith's own numbers (`data/iteration_brief.json`: slow or
failing checks, noisy kinds of flag, flags never acted on), improves the design,
runs the tests, installs the new version with a backup zip and a rollback, and
pushes here. No secrets, settings or data are ever committed (see `.gitignore`).

## Housekeeping

`python -B tools\archive_versions.py <Smith home>` packs outdated version folders into checked zips in
`<home>\backups` and removes the unpacked copies. It keeps the version in use and the one before it.
`python -B tools\make_package.py <empty folder>` exports the last commit for `tools\install_smith.py`.

## Checking the app after a change
- `python -B tools\app_shot.py <Smith home> <folder>` takes a picture of every screen.
- `python -B tools\app_drive.py <Smith home>` uses every feature of the app step by step and says what worked.
  It puts back what it changes (one accept, one pause) and never sends a Discord message.
