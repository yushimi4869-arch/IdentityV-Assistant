# Feature logic

**Language / 语言:** [中文](README_LOGIC.md) | English · [Back to README](../README_EN.md)

## Responsibilities

React edits settings and displays status and feedback. Rust owns configuration, windows, processes, map imports and updates. The Python automation engine owns capture, recognition, task decisions and input. The interface does not decide game actions.

The game launcher, login component and automation engine have separate lifecycles. Ordinary game launch neither changes game window layout nor starts match tasks. Proxy readiness does not prove account authentication.

## Game launcher and login component

The launcher locates the official `dwrg.exe`; its settings panel also accepts a manual path. Fever, installers and unrelated executables are rejected. Launch checks component updates, waits for proxy readiness, then starts the game directly.

Full component updates use [the latest official KKeygen/idv-login release](https://github.com/KKeygen/idv-login/releases/latest), without an assistant compatibility allowlist. Setup first scans for a valid installed runtime, then offers an official download through the selected source. Select the runtime or its `python-embed/python.exe`, not the downloaded installer. The assistant verifies and extracts downloads without silently executing third-party installer scripts.

Initial login and expired credentials require the user. The component keeps its account data under `%LOCALAPPDATA%\IdentityV-Assistant\login-data\idv-login`; the assistant does not read or display account credentials. The upstream component configures login certificates and a URI handler, unlike the visual automation engine.

Component checks happen on game launch, with a separate manual entry, never at assistant startup. From 0.2.0 all module hotfixes are skipped. One confirmation downloads, verifies and configures the latest official full release using its published size and SHA-256. Failed launch-time checks continue with the installed component and a brief notice; manual checks show the error. Read-only checks can be dismissed without later continuing the launch.

The assistant manages only processes it started and can identify. A pre-existing independent component must be closed by the user; it is not adopted or terminated by executable name. Assistant exit or update closes its owned proxy and attempts to restore the prior URI registration. The game remains open but loses that proxy.

## Tasks and queue

| Task | Behavior |
| --- | --- |
| Lobby login | Confirms known login screens twice, selects the platform, handles prompts and waits for home; configurable 30–900-second deadline, default 300 |
| Blackjack | Resumes from known home, matchmaking, preparation, match or result screens; selects actions by detected role and counts a cycle after returning home |
| Hunter match | Enters through diary deduction and uses the shared hunter match logic |
| Hunter rank | Enters through rank and traditional rank, sharing hunter combat decisions |
| Hide and Seek | Selects Bad Child, starts movement and camera together in confirmed living stages, and handles fixing, elimination and return flow |

Enabled tasks run in list order, starting the engine if needed. Infinite match loops default off. Pause releases held input and excludes paused time from deadlines; resume captures and recognizes the current screen before continuing.

From 0.1.9, a new task or queue checks the game window, responsiveness and capture before starting. Failure blocks the start and offers recheck and capture-diagnostic actions. Actual starts retain existing engine layout handling; resolution or foreground differences produce warnings without switching capture backends. Match loops do not repeat preflight. After a passed retry, use Start requested task to continue; the check itself never starts it automatically. Stop task and queue stops the current task and clears the queue. The Overview task progress card shows the current stage, task/stage active time, pause reason and next-step guidance. Paused time is excluded; timings do not persist across engine restarts.

Ordinary unrecoverable failures and login timeouts pause the current task and preserve the queue. The four match tasks attempt foreground/capture recovery for up to 300 active seconds; exhaustion stops the task and clears the queue while the engine remains running. The task-row Stop button also clears pending tasks. Recognized matchmaking/result waits differ from unknown-screen timeouts.

Hunter tasks attempt surrender when the recognized game timer reaches six minutes. If valid OCR has been unavailable for at least 30 seconds, a local six-minute active-combat timer can provide a fallback; actual clicks still require screen confirmation. Detailed stages and action schedules are in [state-machine.md](state-machine.md).

## Capture, input and windows

The default backend is WGC, capturing the game client area by window handle. Only explicit `auto` configuration tries WGC, DXcam, then MSS. Occlusion, monitor and multi-display behavior differs between backends.

**Capturing an obscured window does not mean input can run in the background.** Tasks send real Windows SendInput after checking foreground ownership, tracking held keys/buttons for cleanup. There is no default dry-run mode.

Explicit engine startup, including F3, or task startup activates the game layout: 1600×900 at the top right by default. The layout keeps the game's original frame by default and only adjusts the client size and position. When "Borderless layout" is enabled in Settings, the frame is removed while a task runs; whether the window is raised is controlled by "Keep game window on top". Temporary engine startup for diagnostics does not activate layout. A task returning to idle restores the original window and disables layout immediately; a queued handoff to the next task keeps it active. A rejected preflight does not activate layout. Shutdown releases input and attempts to restore the original window, with up to ten seconds for supervised cleanup. Ordinary game launch preserves existing window style and placement.

### Keep game window on top (always_on_top)

`game_window.always_on_top` defaults to `true`. When on, the layout raises the game with `HWND_TOPMOST` while a task runs; when off it still resizes and positions the client area but never writes `HWND_TOPMOST`, using `HWND_NOTOPMOST` once to revoke an earlier raise. The heartbeat re-check uses the same switch, and task end still restores the saved extended style.

### Engine startup and the single-instance guard

Before the engine object is built, the process takes the named mutex `Local\IdentityV-Assistant-Engine`; if it already exists it prints `ENGINE_ALREADY_RUNNING: another engine instance is alive; close the other IVA window first` to stderr and exits with code 3. The shell reports the non-zero exit and stderr tail as `last_error`, so a second assistant window asks the user to close the other one instead of competing for the game window and global shortcuts.

A single-task start is explicit: an unknown task returns `TASK_UNKNOWN`; a live runner while the engine is running or paused returns `TASK_ALREADY_RUNNING` with the task name in the message; a live runner while the engine already reports idle (a stale runner from an earlier session) is warned about, cancelled and awaited for up to five seconds before preflight and start continue.

### Live log overlay

`overlay.mode` has three choices: `off` (no window), `sidebar` (default, a 380 px sidebar outside the game's right edge), and `corner` (a 520×232 mask inside the game client area's bottom-left corner). The overlay is a lazily created transparent always-on-top WebView (label `overlay`, undecorated, skip-taskbar, never activated) loading the same frontend entry with `?overlay=1`. It shows the latest 14 run-log lines plus journal metrics.

Positioning uses the hwnd and client rect from engine `window_health`/heartbeat events; Rust re-checks the client rect, minimized state and window destruction every 250 ms, hiding while the game is minimized or gone and reappearing on restore. The sidebar is not click-through; the corner mask is. Both clamp to the Work Area of the game's monitor.

Visibility: shown on task start/resume/pause, hidden on task finish or engine stop; the Tasks page button toggles it manually. Because `corner` covers part of the game view, tasks in that mode force WGC window capture first. If WGC is unavailable, one warning is logged and capture falls back to the configured desktop backend, which may include the mask in recognition frames.

State is emitted as `overlay_state` (`{visible, reason, mode}`), where `reason` is `mode_off`, `manual_off`, `manual_on`, `task_active` or `task_inactive`. It is sent whenever visibility or the reason changes, plus once at startup and on mode switches. Settings shows "Sidebar is visible / Hidden: no task is running / Hidden: manually closed / Hidden: mode off", separating "hidden because idle" from "hidden because broken"; manual preview still works while no task is running.

### Global start/stop shortcuts (hotkeys)

`hotkeys.start` / `hotkeys.stop` default to **Ctrl+Alt+J** to start and **Ctrl+Alt+K** to stop, and can be changed under Settings → Global shortcuts. The Rust shell registers them with tauri-plugin-global-shortcut, so they work while the game is foreground or the assistant is not. Saving settings re-registers them without a restart.

The key only expresses start/stop intent: Rust emits a `hotkey` event (`{"action":"start"|"stop"}`), and the frontend turns it into the existing `start_task` / `resume_task` / `stop_task` command using the engine status and the task selected on the Tasks page (default `journal`), keeping task selection in one place. When idle or when the engine service is stopped, start launches the selected task (the existing `start_task` path already starts the service); when paused it resumes; while running it is ignored. Stop only stops a running or paused task. The engine shortcut F3, map recognition P and floor switching F6 are unaffected.

If registration fails (the combination is taken by another program, malformed, start equals stop, or equals F3), the previous shortcuts stay registered, a `HOTKEY_REGISTRATION_FAILED` error event reaches the frontend and Settings shows a notice; other settings are still saved and the user can change the key and save again. Re-registration releases only this module's two combinations instead of calling `unregister_all`, so the engine shortcut is preserved.

## Journal and map-pack format

Use Ctrl/Shift to select multiple ZIP files. Each pack imports independently; a failure does not stop later packs. Top notices stay for two seconds, then fade and collapse over half a second. Hover or keyboard focus retains the notice; manual dismissal is also available. Completion stays visible after scrolling or leaving the journal, and details remain in logs.

Import reads only PNG/JPEG/WebP files referenced by `pack.json`. It does not replace an existing `packId`, modify source ZIPs or read another application's data. Root or nested `pack.json` is supported; legacy `manifest.json` is not. Traversal, links, duplicate entries and excessive extraction are rejected. Current bounds include 20 MiB per image, 512 MiB per pack, 2 MiB per descriptor, 20,000 entries and 16 path levels.

Minimal example, with an actual `maps/1f.png` inside the ZIP:

```json
{
  "packId": "example-s0-hard",
  "packName": "Example maps",
  "seasonId": "s0",
  "difficulty": "hard",
  "maps": [
    {"index": 1, "category": "lf", "floors": {"1": "maps/1f.png"}}
  ]
}
```

Door categories are `lf`, `rf`, `lr`, `triple` and `td`. `floors` maps base images; optional `display` maps route images. S0 uses `1`, `2`, `b1f` floor keys; legacy `3` means basement. S1 uses `1`, `2`, `3` for B1, B2 and B3. Use `/` in image paths.

Season, difficulty, doors and display mode save silently. Reopening the page resets to the default browsing floor (S0 1F, S1 B1) and expands filters. Completed S1 recognition displays the detected floor. Detail and preview views stay inside the assistant, not over the game. Esc leaves preview first, then returns to the list.

0.2.0 bundles `s0_hard_11-05.zip` (29 maps) and `s0_nightmare_11-05.zip` (26), retaining base and route layers. Startup silently fills missing content and records details in runtime logs. Verified original packs move to `journal/backups`; customized packs are preserved and take display priority, with conflicts logged.

The bundled **S1 磷光症** collection adds 14 hard and 15 nightmare maps, with B1–B3 base images only. S1 hides door filters. Route display is disabled with import guidance until a route pack for the selected difficulty is available. S0 and S1 remember separate display preferences. S1 third floors saved as `b1f` by older imports remain readable.

### Recognize a map (0.2.0)

**L** cycles floors only inside the full-window **Enter map** preview, while the game or assistant is foreground. It does nothing in the map list, detail page or assistant text fields, and never controls the game or changes focus. S0 nightmare cycles basement→1F→2F; hard omits basement. S1 cycles B1→B2→B3. Unavailable floors are skipped.

**S0:** Difficulty defaults to **Auto**; **Hard** and **Nightmare** also control recognition when selected manually. Auto checks captured floor labels: `1, 2` means hard; `-1, 1, 2` means nightmare. Unclear labels stop recognition with retry guidance. Auto browsing uses the last detected difficulty; manual mode matches the chosen pool directly. Select base/route display, expand the first-floor map in game, then choose **Recognize 1F map** or press **P**. P can be changed in Settings, preserves game input and never activates the assistant. Pressing P again cancels and reaps the old helper before recapturing; rapid presses coalesce to the latest request instead of waiting for the previous match to finish. Pause or stop running/starting automation first.

Floor detection supports the new vertical selector. S0 also retains legacy horizontal-selector support and matches only 1F.

**S1:** Select Hard or Nightmare manually, open the B1, B2 or B3 map in game, and choose **Recognize current floor** or press P. The assistant locates the vertical selector, reads the highlighted floor, and matches only that floor of the selected difficulty. Candidates and automatic entry display the detected floor. Unclear selectors or B4 stop recognition without guessing or searching all floors. Both difficulties share underground floors, so S0 difficulty rules do not apply.

Recognition searches only the selected season's recognition floor (S0 1F with automatic or manual difficulty, S1 detected B1/B2/B3 with selected difficulty), ignoring the door filter. Route mode requires an available route image for the recognition floor and never silently substitutes a base display image. Door category and map number identify each candidate, so different doors can each have a Map 1. The interface shows up to four accepted candidates in match order, without accuracy percentages; logs and diagnostics retain the full results. **Automatically open the best match**, below the recognition button, defaults off and remembers your choice. When enabled, a successful match opens the first candidate in the full-window preview without activating the assistant or taking game focus. Automatic entry does not confirm that the candidate is correct.

Drag the black map area, or focus it and use arrow keys (Shift moves faster). All maps and floors share the saved position across restarts. Changing the image or window size restores the relative position while keeping at least 16 pixels clear at every edge. Close, floor and position controls stay above the map. Beside Close, choose top-left, top-right, center (default), bottom-left or bottom-right. Clicking the selected preset again keeps it selected; dragging or moving with arrow keys clears the preset selection and saves a custom position. Close the preview to return to the candidate list and choose another map.

A separate read-only process captures through WGC, without starting the automation service, changing game layout, sending game input or falling back to desktop capture. A tentative crop appears centered between the existing dividers during matching and updates when a better-matching region is found. **View recognized region** remains collapsed in the result. Each attempt keeps local diagnostic evidence as described below. Cancellation, changed recognition filters and leaving Journal invalidate the old request; late results cannot replace newer choices. Failed matches clear old candidates and ask you to open the first-floor map and retry. Requests time out after 120 seconds; image decoding is capped at 16,777,216 pixels.

Each recognition reuses normalized query edges and resized images, with a 32 MiB refinement cache released on completion or cancellation. This reuse does not change the scale search or match scores. Localization and geometry thresholds are heuristics. Limited exploration, occlusion, complex HUDs, game scaling and similar structures can cause missed or ambiguous matches. Generated fixtures and template-crop checks do not establish real gameplay accuracy. Check the candidates and recognized region before using the result.

The minimum region size applies both to proposals and to visible geometry after background cropping. Regions with a shorter side below 64 pixels are rejected so padding cannot make a small icon pass validation. Expand or zoom the map, or explore further, when the visible minimap is too small. This check does not exclude every larger HUD false match.

## Journal auto-run task (journal)

The task id is `journal` and shares the normal queue: it runs in task-list order and supports pause, resume and stop. It loads the embedded `idv-auto/` snapshot (upstream IDV-auto, one-way sync; see ADR 0004) inside the engine process. Capture uses the existing WGC channel and input uses foreground-checked Windows SendInput. `idv-auto/` is never edited or written back in place.

Configuration lives in the `config.json` `journal` section, which holds engine run keys only; map-recognition preferences live in `journal_view` and never reach the engine. If an old config still keeps recognition fields under `journal`, the UI migrates them to `journal_view` on first load. The engine reads: `sec` (per-round budget in seconds, default 540, clamped to 0.5–3600), `loop` (rounds, default 1, clamped to 1–10), `difficulty` (default `S0`; accepts 新手/novice/normal aliases), `stage` (rollout stage: `observe`/`dry_run`/`short`/`limited`/`normal`, default `limited`) and `live_snap` (default `false`). Invalid numbers fall back to the default and are clamped; an unknown stage falls back to `limited`.

`task_progress` payload fields: `task_id`, `stage` (prepare/waiting_lobby/entering/playing/evacuating/submitting/settling), `fsm_state`, `difficulty`, `loop`, `completed_cycles`, `sec_budget`, `active_seconds`, `live_snap`, `blocked_actions` and `final`. Later versions will add `bag_value`, `purple_confirmed`, `purple_max`, `muse_done` and `evac_remain_sec`; until then the task page keeps those metrics empty (`—`, `0/2`) instead of inferring progress.

Elevation: when the game runs elevated and the assistant does not, Windows UIPI silently drops SendInput. Preflight returns `ELEVATION_REQUIRED` and blocks the start; close the assistant, run it as administrator and retry. Journal also requires a 1920×1080 client area; a mismatch returns `RESOLUTION_UNSUPPORTED`, and a missing snapshot returns `JOURNAL_RESOURCES_MISSING`.

Stop semantics: `stop_task` sets cancellation and clears the remaining queue; the task exits before its next tick, releases every held key immediately and returns `user_stopped`. Pause releases all keys at the next tick boundary and waits; resume continues, and the active budget excludes paused time. Window loss returns `window_lost`; foreground or input-check failures end with `INPUT_FAILED`. While the task runs, engine stdout carries only the NDJSON protocol; embedded `print` calls from non-main threads go to stderr.

## Local data, logs and diagnostics

```text
%LOCALAPPDATA%\IdentityV-Assistant\
  config.json                 Settings and enabled tasks
  logs\YYYY-MM-DD.jsonl       Complete engine and UI events
  debug\captures\            Explicitly requested debug captures
  debug\failures\            Automatic failure screenshots
  debug\recognition\<id>\   Per-attempt reports and images
  backups\                   Settings saved before restoration
  journal\packs\<packId>\    Imported maps
  login-data\idv-login\      Independent login-component data
```

Dated logs retain the latest seven days. The interface shows the current session, up to 99,000 entries at 1,000 per page; clearing it does not delete disk logs. Normal mode keeps operation starts, outcomes, cancellations and actionable warnings/errors, while hiding routine recognition stages, shortcut triggers and autosave messages. Developer mode expands and searches the complete redacted records. Application bilingual messages render in the selected language; raw logs remain unchanged. Recognition triggers, helper startup, capture, localization, matching, candidates, elapsed time, cancellation and failures enter the runtime log. Image binary and credentials are excluded from text logs. Check logs and screenshots for personal information before sharing them.

Diagnostics discover windows, capture frames manually and inspect templates. Diagnostic input needs separate enabling and is unavailable while a task runs or is paused.

Failure screenshots default on and can be disabled in Settings. An error pause or window-recovery timeout saves at most one most recent successful WGC game-window frame per failure, skipping when none is available. Automatic saving excludes DXcam/MSS screen-region frames to avoid capturing other windows covering the game. Filenames and logs preserve the actual capture time, which may precede the failure. Retention is limited to 20 images and 100 MiB total, with a 20 MiB per-image limit. The count limit applies only to failure images; all assistant-generated screenshots also expire after three days. Unrelated manually added files are preserved. Images stay local and may contain names or chat.

### Settings backup and restore

The Recognition and diagnostics section at the bottom of Settings exports assistant preferences and task parameters without accounts, maps or logs. Import accepts this feature's versioned JSON, up to 1 MiB, validating fields, types, version and hotkey. An unavailable imported game path retains the local value. Review Current / After apply differences in the centered dialog, then choose Confirm apply. Matching settings need no application. Running, paused or queued tasks block restoration; an idle engine stops and reads restored settings on its next start. Original settings are retained under `backups`; configuration writes use atomic replacement, and failed desktop preference application attempts rollback. Save exports outside the assistant data directory.

A configuration read failure blocks editing and offers Reload settings. Failed saves remain marked Settings not saved with a retry action. Result notices hold for two seconds, then fade over half a second; hover or keyboard focus retains them. Confirmation dialogs do not close automatically.

### Diagnostic bundles

The default filename is `IdentityV-diagnostics-YYYY-MM-DD-HHmmss-SSS.zip`, using the local date, time and milliseconds to distinguish exports.

Choose **Export diagnostics**, select sessions, preview, then choose a ZIP destination; nothing uploads automatically. No historical selection means the current session only. Multiple historical sessions may be added, with selections reset on each open. Logs cover all modules: startup, settings changes, tasks, updates, map operations and recognition. Each attempt has a separate `recognition/<request-id>/flow.redacted.json` with filters, stages, localization checks, per-template scores and acceptance/rejection reasons, timings and cancellation reasons. Every sliding-search position is not logged. Environment and redacted settings reflect the current preview, not historical snapshots. Account directories, credentials, private keys and component runtimes are excluded. Review the contents before sharing.

**Include screenshots in diagnostics** defaults off and remembers your choice. It applies to the current and all selected historical sessions. Enabled exports include available images from the past three days: full windows (`full.png`), crops (`region_*.png`), processed edges/masks (`edges_*.png`, `mask_*.png`), exact prepared template edges (`template_*.png`), final regions (`region.png`) and session debug/failure images. Later attempts do not replace earlier evidence; cancellation or failure retains evidence already received. Images are not text-redacted. Sessions aged three to seven days contain logs and recognition text reports only. Legacy logs without session IDs appear separately by date, without inferred image ownership.

Current-only ZIPs are limited to **100 MB**; adding historical sessions removes the total size limit. Logs and reports take priority; remaining capacity includes the newest complete image groups first. Oversized or missing groups are omitted as a whole, without reducing image quality. Preview and `manifest.json` list omissions and reasons. Preview streams files into a frozen temporary ZIP; return to selection and preview again to include later operations. Saving or closing releases that temporary file. Local screenshots expire after three days, logs and recognition reports after seven. The running app prunes only its own expired files and retries locked files later. Settings → Recognition and diagnostics offers log and screenshot folder buttons.

The recognition feedback button has been removed; previously saved feedback remains with its evidence. Developers can use the [offline replay command](development.md#offline-diagnostic-replay) with the captured frame and prepared templates, without operating the game or automatically adjusting thresholds.

## Updates and validation limits

Assistant and login-component updates are separate. Assistant startup checking can be disabled; a new version is shown for review before download or installation. All sources enforce signature, signed version, installer URL, SHA-256 and size validation. GitHub direct is the default, with three manually selected proxies. Version 0.1.8 removes automatic probes. Speed and remaining-time estimates use the last five seconds of actual byte changes; stalled transfers show an unknown remaining time.

Full component installation reuses assistant download progress: bytes, percentage, speed and estimated time, with separate extraction, verification, configuration and proxy recovery stages. While it runs, closing the dialog, leaving the page or exiting is blocked. Download/verification can be cancelled; configuration and rollback cannot. Completion or cancellation releases the dialog; minimizing remains available.

Assistant installers do not include or apply login-component hotfixes. Full components use separate version directories, preserve external installations, accounts and the old runtime, and attempt rollback if configuration or owned-proxy restoration fails. Reminder suppression applies to a full release version; new versions prompt again and manual checks remain available.

See [Updates and releases](updates_EN.md) for repository migration, legacy compatibility and publishing. Tests cover screenshot recognition, logic, mocked IPC and package integrity. Validation of 0.1.9 and 0.1.10 does not cover installation, native-app execution, live account authentication or live gameplay.
