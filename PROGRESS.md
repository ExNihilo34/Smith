# Smith overnight rebuild: progress

Started 2026-12-23 01:15 Pacific. No new runs after 04:15. Finish by 05:00.
Rule of the night: push to GitHub only once, at the very end. Never force-push.

## Current version

**3.36.1** (run 37), the final version of the night. Installed and running on this PC since 03:39.
Runs stopped here at 03:40: one more run would have needed one more 10-minute install close to the 04:15 line.

## What the past builds taught (studied before run 1)

Worked and is kept:
- The engine (1.0.0 to 2.0.0): checks emit findings, `decide` compares with open flags, `deliver` posts to Discord.
  493 self-tests. Watch-only default. Everything Smith writes goes through `HomeStore` (cannot leave its folder).
- 2.0.0 triage: grouping (24 flags became 6), accept, reminder back-off, score, do-next, advice table.
- 2.0.0 checks: exposure, leaks, deps. Version-free installer with backup zip, self-test gate and self-undo.
- Shared #break_room files and the schedule file stay byte-identical with the rest of the fleet.

Broke or was weak:
- 2.0.0's own page was an HTML file opened in the browser. Read-only, a minute stale, and now not wanted at all.
- Every action meant a .bat file and typing a number into a console window.
- Accepting a flag only showed in the numbers after the next look (up to 2 minutes).
- `data\state.json` is 1.2 MB and is rewritten every 2 minutes.
- The first full self-test run on 2.0.0 hung because tests reached the real PC (fixed then with SMITH_NO_HOST).

Never finished:
- The GitHub push of 2.0.0 (blocked on this PC; the code was only committed locally tonight).
- Ideas listed in ITERATION_LOG.md: key-file permissions check, quieter info flags (done in 3.21.0), a tray icon.

## Team (the Syndicate's roles, played by one engineer)

The Syndicate (C:\AI Agent\Syndicate, read only) is a 28-role office. Roles used here, as review hats:
Coordinator (scope and order of runs), Researcher (primary sources), Product Designer and Creative Director
(the look), Producer (the code), Tester (self-tests and on-screen checks), Inspector (requirement by requirement),
Auditor (secrets and safety), Librarian (versions and backups).

## Sources used

- Microsoft Learn, DWMWINDOWATTRIBUTE (dark title bar, caption and border colour):
  https://learn.microsoft.com/en-us/windows/win32/api/dwmapi/ne-dwmapi-dwmwindowattribute
- Microsoft Learn, Support dark and light themes in Win32 apps:
  https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/ui/apply-windows-themes
- Python documentation, tkinter (the standard-library native toolkit; Tk 9.0 ships with this Python 3.15).

## Runs

### Run 1: v3.0.0 (rebuild around a native desktop app)
- New `smith/api.py`: everything the app may read or change, with no window code, fully tested.
- New `smith/app/` (Tk, standard library): Overview, Flags, Fleet, Activity, Controls, About.
  Smooth round shapes are computed in Python because Tk draws jagged curves on Windows.
- Dark title bar in Smith's colours through the Windows DWM call. One window at a time. Sharp on high-DPI screens.
- Removed `smith/dashboard.py`, `dashboard.html` and the `page` command (no browser page any more).
- `tools/app_shot.py` takes a PNG of every screen for checking the look.
- Tests: 20 new in `tests/test_app.py` (api, shapes, the real window built hidden).

### Run 2: v3.1.0 (everyday convenience, lighter engine)
- App: remembers size, place and last screen; search box and Copy on Flags; 7-day charts and smooth bars on Activity;
  "Put Smith on the desktop" (shortcut with Smith's own generated icon); own taskbar button.
- Engine: the leak scanner's per-script table (1.2 MB) left `state.json` for `data\leaks_cache.json`, written only
  when a scan runs (hourly). `state.json` is rewritten every 2 minutes, so this is 15 times less writing.
- Found by a test: a damaged status.json with a list where a table belongs crashed the snapshot. Fixed.
- Tests: 12 more (history, search, copy, prefs, icon, cache move, old-memory migration, window search).

### Run 3: v3.2.0 (polish, keyboard, packaging fix)
- Look: larger glowing score ring that sweeps to its value; icon tiles; floating answer pill; "next look" line;
  hover light on flags; moving dots while a job runs.
- Ease: Up/Down/Enter through the flags, Ctrl+F to search.
- BROKE AND FIXED: the install of 3.0.0 stopped at the self-test gate (4 errors): `.gitignore` said `data/`, which
  also hid `smith/data` and `tests/data` from git. Nothing was installed; 2.0.0 kept running. `.gitignore` now only
  names the home-level folders, the three files are in git, and `tools/make_package.py` builds every install from
  the commit so this cannot hide again. Tags v2.0.0, v3.0.0 and v3.1.0 therefore lack those three files
  (history is not rewritten); v3.2.0 is the first complete tag.
- Tests: 5 more (glow, easing, arrow keys, answer pill and clock, ring sweep).

### Run 4: v3.3.0 (this PC's own shields)
- Checks: firewall off (critical when off for every network type), Defender real-time protection off (critical),
  virus list older than 7 days (warning). Quiet when another antivirus runs (Defender passive mode).
  Read-only PowerShell: Get-NetFirewallProfile, Get-MpComputerStatus. Checked on this PC: all in order.
- App: "This PC" card on Fleet with eight settings. Filled about 10 minutes after the update, then every 6 hours.
- Tests: 6 more.

### Run 5: v3.4.0 (show in folder, new since last visit)
- "Show in folder" (Explorer only, never starts a file; falls back to the nearest folder that exists).
- "New" mark and a count on Overview for flags opened since the app was last closed (`seen_ts` in `data\app.json`).
- Tests: 4 more.

### Run 6: v3.5.0 (undo in the app)
- Gap found by comparing the app with the command line: the app could switch fixing on but could not list or undo
  fixes. Controls now has "What Smith fixed" with Undo (asks first; same code as `undo`).
- Tests: 5 more.

### Run 7: v3.6.0 (live awareness, split bar)
- Checked first: start-up takes 0.9 s and a screen change 0.1 to 0.17 s, the logs are already trimmed and read from
  the tail, so no speed work was needed. Spent the run on what was missing instead.
- New flag while the app is open: note + taskbar blink (FlashWindowEx, only when not in front).
- Overview: stacked bar of the four kinds with a clickable legend.
- Tests: 4 more.

### Run 8: v3.7.0 (false alarm fixed, readable log)
- Found on the live PC at 01:48: Smith warned "8 new things are set to start by themselves. These are not fleet
  programs" about Lookout, NightShift, Seeker, Vault and four Hestia tasks. All eight start inside `C:\AI Agent`;
  their command lines just do not name a folder. Smith now also reads each task's start folder, treats those as
  fleet tasks (told once, for your information) and shows the start folder for the ones that really are outside.
- Activity: the raw log box became "What happened", a readable list; routine "Look done" lines are counted, not
  listed. The raw-log box was removed for that reason; "Open the full log" opens the file.
- Tests: 6 more (2 exposure, 2 timeline, 1 window, 1 time words), 1 replaced.

### Run 9: v3.8.0 (fits a small window, honest first minutes)
- Checked every screen at the smallest window size (860 x 560). Found clipped: the chips and legend on Overview,
  the search box on Flags, the last button on About, and the buttons of an open flag. New `ui.Flow` wraps them.
- Before Smith's first look the Overview said "Nothing to do". It now says "Nothing to show yet".
- Tests: 2 more.

### Run 10: v3.9.0 (no more redraw every 2 minutes)
- Found by reading the refresh code: the app compared the status file's time stamp, which changes at every look,
  so every 2 minutes the open screen was torn down and rebuilt. That flickered and threw the keyboard out of the
  search box mid-word. New `api.view_key(snapshot, screen)`: a screen is redrawn only when what it shows changed
  (ages catch up every 10 minutes, never while typing; the search box gets the keyboard back after a redraw).
- The "Looked x ago" chip left the Overview; the same words tick live at the bottom left.
- Tests: 2 more.

### Run 11: v3.10.0 (safe packing of old versions)
- New `tools/archive_versions.py <home> [--keep N] [--dry-run]`: zips every outdated `Smith_vX.Y.Z` folder to
  `<home>\backups\Smith_vX.Y.Z_code.zip` (without `.venv` and `__pycache__`), opens the zip and compares every
  file's name, size and check sum with the folder, and only then removes the folder. Never touches CURRENT.
- Used tonight: 1.0.0, 1.1.0, 1.1.1, 1.1.2 and 1.1.3 packed (68 MB freed). The old `_claude_rollback_smith_v1.*.bat`
  files in the home point at those folders and no longer work; they were two generations old.
- Tests: 9 new (`tests/test_archive.py`).

### Run 12: v3.11.0 (what's new, press feedback, calmer screens)
- About shows "What's new": the last versions in plain words from the CHANGELOG.md that now ships with each version
  (so weekly updates explain themselves). "Show older versions" opens the rest.
- Buttons darken while pressed. Activity and About no longer redraw at every look either.
- Tests: 3 more.

### Run 13: v3.12.0 (flags you can read at a glance)
- Each closed flag shows one muted line with why it matters, so the list can be read without opening anything.
- Ages are whole units ("open 25 days", not "open 25.1 days"); new `api.age_short`.
- Overview's "about 3 min" became "takes about 3 min" (it was easy to misread as the flag's age).
- Tests: 1 more.

### Run 14: v3.13.0 (the score explains itself)
- Overview has "Where the points went": every flag that lowers the score, most costly first, with the points it
  gives back when fixed or accepted ("100 - 39 = 61"). Click a line to open that flag.
- `triage.score_parts` is now the one place the points are computed; `score` adds them up (same numbers as before).
- Tests: 3 more (the promised gain is checked against the score after accepting).

### Run 15: v3.14.0 (nothing you click is lost while Smith is mid-look)
- Found by reading the code that writes Smith's memory: a look reads `data\state.json` at its start and writes it
  back 4 to 17 seconds later (measured in `logs\metrics.jsonl`), so an "Approve startup items" made in that time
  (app or .bat) was silently overwritten; an "accept" could be lost the same way when the look also saved the list.
- Fix 1: `engine.state_lock` (a locked byte in `data\state.lock`, released by Windows if a program dies). A look
  holds it; approving waits for it (in the app on a worker thread, so the window never freezes).
- Fix 2: `triage.merge_accepted`, a three-way merge when a look saves the accepted list.
- `accept_smith.bat` no longer writes back a stale copy of the memory after waiting for your answer.
- Tests: 9 new (`tests/test_lock.py` uses a second real program to hold the lock, and one that dies holding it).
- Full suite at the 3.11.0 state: 564 tests OK in 504 s.

### Run 16: v3.15.0 (Fleet and Activity in plain words)
- Fleet: each agent shows "2 open flags" as a button that opens the Flags screen filtered to that agent; no more
  "Running / Running" double line; "last sign of life 5 hours ago" in whole units and never said twice.
- Activity: the checks have names a person would use ("Keys leaked into files" instead of "leaks").
- Tests: 3 more.

### Run 17: v3.16.0 (no silent failures inside the app)
- Found by asking "what happens when a click handler has a bug?": Tk prints such errors to a console, and the app
  has none (pythonw), so the button would just seem dead and nothing would be recorded.
- Now every such problem is written to `logs\app_error.log` (keys hidden, same problem once per 5 minutes) and a
  note in the app says where to look. New `api.note_app_error`.
- A job whose worker fails can no longer leave the app saying "One thing at a time" forever, and the answer
  queue keeps being read even if showing one answer fails.
- Tests: 2 more.

### Run 18: v3.17.0 (charts you can read with the mouse)
- Activity charts: the column under the mouse lights up and the number above the chart changes to that moment
  ("17  ·  Tue 3 PM"); moving away shows the newest again. New `api.history_when`, `ui.Columns(on_hover=...)`.
- Considered and dropped: a drive-encryption (BitLocker) row. The only way to ask without administrator rights
  answered "0" on this PC (Windows 11 Home desktop), which I could not confirm the meaning of from a primary
  source, and Home has no switch for the owner to act on. A fact Smith cannot stand behind does not go in.
- Tests: 2 more.

### Run 19: v3.18.0 (a fix is one button away)
- A flag Smith could put right itself (it says so in its own words) now has a "Let Smith fix this" button while
  watch-only is on; it asks first, then switches fixing on (the same switch as on Controls; every fix has an undo).
- In the app the advice no longer points at `fix_mode_smith.bat`; Discord messages are unchanged.
- Tests: 1 more.

### Run 20: v3.19.0 (placeholder tasks are not a warning)
- Seen live after the 3.14.0 install: "2 new things are set to start by themselves" were two tasks ("Backup",
  "Night") whose whole command is `cmd.exe /c rem`, which starts nothing (switched-off placeholders of another
  build). Such a task is now told once as information; the day it is given a real command it is flagged as changed.
  `exposure.does_nothing` matches only that exact command (tested against look-alikes such as `rem & calc.exe`).
- Tests: 1 more.

### Run 21: v3.20.0 (which way the score is heading)
- Overview: a small mark next to the score, "Up 4 since yesterday" (green) or "Down 5 since yesterday" (red),
  from the scores Smith writes to `logs\metrics.jsonl`. Nothing is shown when the score did not move or when
  there is no number at least half a day old. New `api.score_change`.
- Tests: 1 more (9 cases).

### Run 22: v3.21.0 (quieter "for your information" list)
- An idea left unfinished since 2.0.0. The six flags "X installs N add-ons without a fixed version" (one per
  agent) are now one flag, "6 agents install add-ons without a fixed version", listing each requirements.txt.
  The memory is regrouped silently at the first look (schema 3), so nothing is posted because of it.
- Found while doing it: the "Let Smith fix this" button of 3.18.0 did not appear on grouped flags (the group
  writes a slightly different sentence). Both sentences are recognised now, and a test ties them to the engine.
- Tests: 1 more, 1 widened.

### Run 23: v3.22.0 (hints)
- Rest the mouse on a mark and a small dark hint explains it: the score ring, Watch-only / Fixing on, Discord,
  the trend mark, "new since your last visit", the green +points, an agent's version, the state at the bottom left.
  New `ui.tip`, `ui.show_tip`, `ui.hide_tip` (one hint at a time; gone on click, leave or redraw).
- Considered and left out: a check of who may read the live key files (Windows file permissions). On this
  one-person PC it would add a flag that stays open and that Smith cannot fix in watch-only mode; the known
  risk is already stated in Smith's Discord summary. Kept under "Next ideas" for when an automatic fix exists.
- Not verified with a real mouse (no way to move one from here): the show and hide logic is tested directly.
- Tests: 1 more.

### Run 24: v3.23.0 (a repeatable "use every feature" check)
- New `tools/app_drive.py <home>`: opens the real app on the real home and uses it step by step (every screen,
  every filter, search, opening all flags, copy, show in folder, accept and take back, an agent's flag button,
  the points sum, the charts, What's new, a hint, pause and resume, Look now, the self-check). It prints one
  line per step and ends with "N of N steps worked". The three switches that are not mine to flip on the real
  home (fixing on, approve, undo) run on a throwaway copy of Smith's memory. It never sends the Discord test.
- Why: the weekly task and tonight's final review both say "launch it, use every feature". Until now that was
  done by hand and differently each time.
- First real run (3.14.0 home, without the two jobs): 19 of 19 steps worked; the accepted list and the pause
  file were as before afterwards.
- Tests: 1 more (the whole drive on a made-up home, and that everything is put back).

### Run 25: v3.24.0 (the whole list)
- Found by reading the real Flags screen: "19 zips hold key files" listed eight and ended in "and 11 more".
  The advice is "delete the copies yourself", but eleven of them were never named anywhere.
- A group now remembers every place it stands for (`Finding.items`, up to 200). Discord still gets the short
  list. The app has "Show all 19" under the list, and Copy and Show in folder use the whole list.
- Small: the thin line at the bottom (time to the next look) has a hint.
- Tests: 2 more.

### Run 26: v3.25.0 (the whole list, everywhere it was cut short)
- 3.24.0 covered the grouped flags only. The flag on the real PC that started it ("11 stray copies of key
  files") is not a group: it builds its own short list. It and the two "keys leaked into files" flags now hand
  over the whole list too (`ctx.flag(..., items=...)`).
- USER_GUIDE.txt caught up: one plain line for each version from 3.14.0 to 3.24.0.
- Tests: 1 more.

### Run 27: v3.26.0 ("These are fine" on the flag itself)
- Flags such as "2 new things are set to start by themselves" told the reader to double-click
  approve_smith.bat, even inside the app. They now carry a "These are fine" button (it asks first, then does
  what Approve on Controls does) and the words point at the button. A test fails if a check ever words the
  .bat hint in a way the app would not recognise.
- Closing the window now cancels its pending timers (`App.destroy`), which ends the "invalid command name"
  noise seen when several windows are opened and closed in one process (the tests, app_drive).
- Checked on the live PC after the 3.21.0 install: the six per-agent flags were folded into one without a
  Discord message (log: "took over: 6 open flags were folded"); app_drive with both jobs: 21 of 21 steps.
- Tests: 2 more.

### Run 28: v3.27.0 (Copy all)
- Much of Smith's advice ends in "ask Claude to ...". Until now that meant copying flags one at a time.
  The Flags screen has "Copy all": every flag listed (after the filter and the search) goes on the clipboard
  as one plain text with a short header (date, version, score, mode). Whole lists included, keys hidden as always.
- An empty list copies nothing and says so, so it never wipes what was on the clipboard.
- Tests: 1 widened.

### Run 29: v3.28.0 (one cause, one flag: Morpheus's sign-in)
- Found by reading Smith's own log, not the code. Morpheus has needed a new Robinhood sign-in since 12-15.
  Every weekday that cost six Discord lines: at 6:32 two flags "cleared" (Morpheus starts the day with a clean
  slate), at 6:50 "needs you to sign in" and "checks are failing" came back, at 7:12 "has gone quiet", at 1:18 PM
  another "cleared". Nothing had changed on any of those days.
- `checks/morpheus.py`: the sign-in flag now stays from the first sign until Morpheus has a good check again
  (its state.json `last_ok` newer than the first sign). With no fresh sign at all it lets go after 5 days
  (`[morpheus] signin_keep_days`), so it cannot stay for ever on a guess.
- `engine.SAME_THING`: while the sign-in flag is open, "checks are failing", "stuck" and "gone quiet / stopped"
  for Morpheus are its consequences and are not listed. One already open is folded without a "cleared" line.
  When the sign-in works again and Morpheus is still silent, that is reported as new.
- Morpheus itself was only read, never touched.
- Tests: 3 more.

### Run 30: v3.29.0 (new check: a key file on its way to GitHub)
- Why: the fleet pushes itself to GitHub every week, and several of its repos are public. A key file that git
  tracks is published by the next push and stays in the history. Nothing watched for that.
- New `smith/checks/repos.py`: finds the git repos in the fleet folder (8 today, 0.11 s) and reads each one's
  own list of tracked files straight from `.git\index` (versions 2, 3 and 4). It never runs git, never opens
  a tracked file and changes nothing. A tracked `.env` or `mcp_auth.json` (outside tests and examples) is a
  critical flag when the repo has a push address, a warning when it has none. Walked every 10 minutes.
- Today's answer on the real PC: all 8 repos are clean, so the check is silent. My reader and `git ls-files`
  agree on every repo (257, 257, 169, 74, 44, 215, 204, 102 files).
- Sources: the index layout is from git's own documentation (gitformat-index: header, 62-byte entry, flags,
  padding, version 4 path compression).
- Tests: 10 new (`tests/test_repos.py`), one of them against real git, including an index switched to version 4.

### Run 31: v3.30.0 (soft arrival)
- Look only. The window used to pop up and fill in while you watched. It now stays clear for the half second it
  takes to draw, then eases to solid in about a sixth of a second. Measured on the real start path: opacity
  0 for 0.45 s, then 76, 135, 179, 211, 233, 246, 255. A safety timer makes it solid after 1.5 s whatever happens.
- Toasts rise into place and hints ease in instead of blinking on.
- Tools and tests get a solid window at once (`App(..., fade=False)` is the default), so pictures are unaffected.
- Tests: 1 more.

### Run 32: v3.31.0 (security review of tonight's new code)
Read as the reviewer, looking for what an unlucky or hostile input could do.
- `checks/repos.py`: a tracked file's name is whatever its author typed. A name with a line break or a backtick
  could have added lines or formatting to a Discord message. Names are now made printable, cut to a sane
  length and kept inside their code span; the repo name in the title loses Discord's formatting marks too.
- `tools/app_drive.py`: if the window had failed between "pause" and "resume", Smith would have stayed paused,
  and a failed "take back" would have left a flag accepted for 7 days. Both are now undone through the plain
  path first (`api.set_paused(False)`, `api.take_back`) in a way a window fault cannot skip.
- Looked at and left as is: `report_text` and `full_detail` pass through `util.redact`; "These are fine" asks
  before approving; `repos.remote` drops any name or password from a push address; the index reader stops at
  32 MB, 2 million entries and any malformed entry.
- Tests: 1 more.

### Run 33: v3.32.0 (the fleet line names the cause)
- Follow-up to run 29, seen in a real "Look now": Morpheus's line still read "stopped early in its 6:30 AM to
  1:00 PM yesterday window", which sends the reader looking for a crash. While the sign-in is missing the line
  now reads "waiting for you to sign in to Robinhood again, so it is not practising". That one line is what the
  Fleet screen, Overview and the 8 AM Discord summary all show.
- `ITERATION_LOG.md` has tonight's entry.
- Tests: 1 more.

### Run 34: v3.33.0 (Sunday looks back)
- An idea left open since 2.0.0 ("a weekly briefing with the score trend"). The daily Discord summary of a
  Sunday now carries one extra line: "This week: the security score went up from 61 to 71. 23 flags opened,
  20 cleared, 21 messages from me." No extra message, no new schedule. `[alerts] week_review_day` picks the day.
- Smith keeps the day's last score in its telemetry from now on (`telemetry.day_set`), 35 days like the rest.
  The line appears once two different days have a score, so the first one is due on Sunday 12-27.
- Tests: 1 more (nine days of looks; only the Sunday summaries carry the line).

### Run 35: v3.34.0 (the week in one small line)
- Look. The "Open flags" tile on Overview now draws the last 7 days as one thin line with a dot on "now", in the
  place of its flag mark. On the real PC it shows tonight's drop from 24 to 7 at a glance. Hovering says it in
  words ("The last 7 days: down from 24 to 7 open flags. The dot is now.").
- No line when there is nothing to say: under two numbers, or a week in which the count never moved.
- The app reads its 7-day numbers from the log at most every two minutes now (`App.history`), not on every
  redraw of Overview or Activity.
- Tests: 1 more. Checked on a picture of the real app.
- 3.34.1, same run, a correction found on that picture: the line was drawn from the count of flags of every
  kind (12, "for your information" ones included) next to a number that leaves those out (7). It now uses the
  same count as the number (`need` in `logs\metrics.jsonl`, written since tonight), so on this PC the line
  appears once that count has moved, not today. A correct empty space beats a pretty wrong line.

### Run 36: v3.35.0 (a busy PC is not a Meowth fault) and a stopped install
- Tonight at 2:55 AM Smith posted "Meowth is logging a lot of warnings". The warnings were all one line from the
  Discord library: "Can't keep up ... websocket is 41.4s behind". It is written when Discord's answer to a
  keep-alive takes over 10 seconds (source read: discord.py `gateway.py`, `KeepAliveHandler.behind_msg`), which is
  what a very busy PC looks like. The PC was busy because of this rebuild's own tests and installs.
- Those lines no longer count as Meowth warnings. Five or more in an hour raise one calm "for your information"
  note, "Meowth's link to Discord has been slow", with the count, the worst delay and plain words: not a fault in
  Meowth, trading does not go through Discord. It goes into the 8 AM summary instead of pinging at night.
  Real warnings beside them still count exactly as before.
- **The 3.31.0 install was stopped by its own gate, as designed.** One test of 613 failed: the replay that
  compares Smith with 1.1.1 word for word saw the new Morpheus sign-in wording (3.28.0, never run against the
  replay; that was noted as open). Smith 3.27.0 kept watching; nothing was half-installed. The replay now names
  the two intended differences exactly (`as_111_said_it` in `tests/test_schedule_smith.py`); the 1.1.1 golden
  file is untouched.
- Tests: 1 more.

### Run 37: v3.36.0 (text size)
- Ease of use. Controls has a new row, "Text size": Normal, Large, Larger. Everything in the window grows with
  it (letters, spacing, buttons, the score ring), not only the letters. The window closes and comes straight
  back in the new size, on the screen it left. The choice is kept in `data\app.json`.
- How: every measure in the app already went through one scale (`ui.px`, made for sharp screens), so the text
  size multiplies that scale and the font sizes (`ui.init(root, zoom)`); nothing else had to know.
- Checked on pictures of the real app at "Larger" (Overview, Flags with a flag open, Fleet, Controls): nothing
  cut off or overlapping. `tools/app_drive.py` has a step for it (on its throwaway copy).
- The smallest window size now never exceeds the screen. `App.destroy()` may be called twice.
- 3.36.1, same run: Ctrl with + or - steps the text size and Ctrl + 0 returns to normal, as in a browser. The
  About screen lists the keys.
- Tests: 1 more.

## Cleanup log
- 01:59 packed 1.0.0 to 1.1.3 into `C:\AI Agent\Smith\backups` (each zip checked file by file first).
- `C:\AI Agent\_to_delete\Smith_v3.0.0_attempt_2026-12-23_0134` and `...\Smith_v3.31.0_attempt_2026-12-23_0316`
  were put there by the installer when it stopped those two installs. They hold only Smith's code (no keys, no
  data). They are outside this project folder, so they were left alone; they can be deleted at any time.

## Test results

| Version | Tests | Result |
|---|---|---|
| 2.0.0 | 493 | OK |
| 3.0.0 | 513 | 4 errors, 1 failure at the installer gate (missing data files; see run 3). Not installed. |
| 3.1.0 | 525 | not run in full (same cause) |
| 3.2.0 | 529 | OK (installer run, 666 s) |
| 3.6.0 | 547 | OK (installer run, 451 s) |
| 3.14.0 | 580 | OK (installer run, 510 s) |
| 3.21.0 | 591 | OK (installer run, 797 s, slower because other tests ran beside it) |
| 3.27.0 | 598 | OK (installer run, 571 s) |
| 3.35.0 | 617 | OK (installer run, 613 s) |
| 3.36.1 | 618 | OK (installer run, 535 s). The final version. |
| 3.31.0 | 613 | 1 failure at the installer gate (the 1.1.1 replay met the new Morpheus wording; see run 36). Not installed. |

Every version in between was committed after its own targeted suites passed (always `tests.test_app` plus the
suites of the files it touched). The full run happens at each install, where a single failure stops the install.
An earlier form of this table listed a count for every version; those were estimates and have been removed.

## Installed

- 3.0.0: stopped by the installer's self-test gate at 01:34 (missing data files). Nothing changed.
- 3.2.0: installed 01:47, reported in at 01:47:16. Backup `C:\AI Agent\backups\Smith\Smith_v2.0.0_before_3.2.0_2026-12-23_0147.zip`.
  `data\state.json` went from 1,261 KB to 109 KB at the first look. The installed app was started with
  `open_smith.bat`: window in 1.6 s, a second start opened no second window, closing saved the window place.
- 3.14.0: installed, 580 tests OK in 510 s, reported in at 02:18:54. The false "8 new things start by themselves"
  went down to 2 (see run 20); the score rose from 61 to 64.
- 3.6.0: installed, reported in at 01:56:13. The "This PC" list filled at the first look (all eight in order).
- 3.21.0: installed, 591 tests OK, reported in at 02:40:49. The six per-agent "add-ons without a fixed version"
  flags were folded into one without a Discord message. `tools\app_drive.py` on the live home: 21 of 21 steps.
  At the next 30-minute round the two do-nothing tasks (Backup, Night) left the warning list, as 3.19.0 intended.
- 3.27.0: installed, 598 tests OK in 571 s, reported in at 03:00:30.
- 3.31.0: stopped by the gate at 03:16 (1 of 613 tests; see run 36). 3.27.0 kept watching.
- 3.35.0: installed, 617 tests OK, reported in at 03:29:27. First look: "Folded heartbeat.Morpheus.stale into its
  cause without a message", Morpheus's line reads "waiting for you to sign in to Robinhood again", the long lists
  carry all their items (11 and 19), the new GitHub check is silent (8 repos clean), nothing was posted.
- **3.36.1 (final): installed, 618 tests OK in 535 s, reported in at 03:39:01.** Final review on the installed
  version: `tools\app_drive.py` 22 of 22 steps (with a real "Look now" and the self-check); started with
  `open_smith.bat`: window in 1.0 s, a second start opened no second window, closing saved the window place, no
  error log; pictures of all six screens looked at; score 71, 6 flags worth a look, not paused, nothing posted.
  Secrets check of the 104 tracked files: only the made-up values the tests use.
- 03:40 cleanup: 2.0.0, 3.2.0, 3.6.0, 3.14.0 and 3.21.0 packed into `C:\AI Agent\Smith\backups` (each zip
  checked file by file, 69 MB freed). Kept unpacked: 3.27.0, 3.35.0, 3.36.1. `_stage` removed.

## Open problems

- Tags v2.0.0, v3.0.0 and v3.1.0 lack three data files the tests need (found in run 3). They are history only;
  v3.2.0 is the first complete tag. Nothing to do unless one of them is ever checked out.
- The small line in the "Open flags" box has only tonight's numbers to draw from, so it stays hidden until the
  count has changed during a week (3.34.1). Same for the Sunday look-back line: the first one is due 12-27.
- The self-tests take 9 to 13 minutes at every install; most of it is the schedule replays. Not a fault, but it
  is why an install that fails its gate costs a quarter of an hour.
- Installs and full test runs make this PC busy enough that Meowth's Discord link lags. Tonight that produced one
  Discord warning at 2:55 AM ("Meowth is logging a lot of warnings"). Nothing was wrong with Meowth; from 3.35.0
  on Smith says so itself.
- No Discord test message was sent tonight (on purpose, at night). "Send a test message" in Controls does it.

## Next ideas

- Look: smoother bars, a trend line for the score, softer hover and press feedback, a tray icon.
- Ease: act on several flags at once, keyboard through the flag list, a tray icon with the score.
- Checks: who can read the live key files (file permissions). Drive encryption only with a reliable source (see run 18).
