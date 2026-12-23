# Smith iteration log

Newest first. Each entry: what the numbers said, what changed, what was measured, what is next.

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
