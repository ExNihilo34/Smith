# Smith iteration log

Newest first. Each entry: what the numbers said, what changed, what was measured, what is next.

## 2026-12-23: v3.0.0 to v3.36.1 (the overnight rebuild)

One night, many small versions. The run-by-run record is in `PROGRESS.md`; this is the short form.

**What the live 2.0.0 showed**
- Its own page was a web page in the browser, which the owner no longer wanted.
- Smith's log held the real complaints: six Discord lines every weekday morning about one unfixed Morpheus
  sign-in; "8 new things start by themselves" for the fleet's own tasks and two do-nothing placeholders; lists
  that stopped at eight items with "and 11 more"; advice that pointed at .bat files.

**What changed**
- Look: a native desktop app (`smith/app`, Tk from the standard library) replaced the browser page. Same dark
  green identity, redrawn: score ring, cards, charts that answer the mouse, hints, a window that fades in fully
  drawn, no flicker on refresh.
- Ease of use: accept, take back, pause, approve, undo a fix, "Let Smith fix this", "These are fine", "Show all",
  "Copy all", search, keyboard, "What's new", "Where the points went", a score trend mark.
- Security: Windows firewall and antivirus facts, tasks started inside the fleet folder recognised, one flag
  per cause (Morpheus sign-in), six per-agent info flags folded into one, and a new check that warns before a
  key file can be pushed to GitHub (`checks/repos.py`).
- Reliability: a lock so a click in the app and a look can no longer overwrite each other; app faults are
  written down instead of vanishing; the installer package is built from the last commit only.
- Housekeeping: `tools/archive_versions.py` (old versions into checked zips), `tools/app_shot.py` (pictures of
  every screen), `tools/app_drive.py` (uses every feature and reports).

**Measured**
- Tests: 493 at 2.0.0, 618 now; every install ran them all (3.2.0, 3.6.0, 3.14.0, 3.21.0, 3.27.0, 3.35.0, 3.36.1).
  Two installs (3.0.0, 3.31.0) were stopped by that gate and undid themselves.
- The security score on the real PC went from 61 to 71 without anyone fixing anything: three false alarms
  and their points are gone. A look still takes 2 to 4 seconds.

**Ideas for next time**
- Late additions: text size for the whole window (3.36), a Sunday look-back line in Discord (3.33), a small
  7-day line in the "Open flags" box (3.34), Discord lag on a busy PC is a calm note (3.35).
- A 7-day score line on Overview (the numbers are only kept since tonight, so it would have been empty today).
- Let fix mode rebuild backup zips without their `.env` files (still only flagged).
- "One cause, one flag" for Meowth when Robinhood is not reachable (warnings, errors and "not active" are
  three lines for one cause). Needs care: Meowth handles real money.
- Key-file permissions: left out on purpose until Smith can also fix what it finds.
- Watch `never_acted_on` in the brief: the stray key copies and the zips have been open for 25 days.

## 2026-12-20: v2.0.0 (the redesign)

**What the live 1.1.3 showed** (12,482 looks since 2026-11-28)
- 24 open flags; 20 of them the same warning ("a zip holds 1 key file"), open since November.
- 3 open criticals re-posted every 6 hours for over a week (about 30 reminders each) with no way to say "I know".
- The slowest thing in a look: `schtasks /query /v`, about 2.2 s, every 10 minutes. Everything else: milliseconds.
- Security was one check of nine; nothing looked at listeners, autostarts, leaked keys or vulnerable add-ons.
- No page of its own, no advice, no numbers about itself.

**What changed**
- Triage layer (`smith/triage.py`): grouping, accept, reminder back-off, score, do-next.
- Advice (`smith/advice.py`), dashboard (`smith/dashboard.py`), telemetry + iteration brief (`smith/telemetry.py`).
- New checks: `checks/exposure.py` (listeners, autostarts, Windows settings; one PowerShell call per round),
  `checks/leaks.py`, `checks/deps.py` (OSV).
- Task-list question hourly instead of every 10 minutes; compact memory file; quiet log.
- Version-free installer (`tools/install_smith.py`) so later iterations reuse it.
- Tests: 455 old ones still pass, 38 new ones (`tests/test_v200.py`). Tests never touch the real PC or the internet.

**Measured on this PC before install**
- New checks, first run: exposure 8 s (two PowerShell calls), leaks 49 s for 8,453 scripts and 97 logs
  (spread over rounds by the 15 s budget; later rounds only re-read what changed), deps 0.3 s.
- Findings: no listeners open to the network, Windows settings fine, no leaked keys,
  3 add-ons with published holes (NineS: opentelemetry-api, pyasn1; Key: opentelemetry-api).

**Ideas for next time** (pick by what `iteration_brief.json` says after a week)
- Check the file permissions of live key files (who else on the PC can read them).
- Watch the browser-extension and Tailscale Funnel/Serve configuration for changes.
- A weekly Discord briefing with the score trend (the telemetry already keeps 35 days).
- Let fix mode rebuild backup zips without their `.env` files (today they are only flagged).
- Move the 2-minute process start to a long-running watcher if the brief shows look time matters.
- Key rotation reminders (age of each key file) and a check that secrets are in Credential Manager, not `.env`.
- Review `never_acted_on` in the brief: a flag nobody acts on for weeks needs better advice, a fix, or a lower level.
