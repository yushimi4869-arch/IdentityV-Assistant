# Game launcher and independent login component

Status: accepted
Date: 2026-10-29

## Context

The launch page must locate and start the Identity V client without the Fever platform. Launch and path controls are centralized on the launch page. Login traffic requires a maintained protocol implementation. The automation engine has a separate lifecycle and must not own login sessions.

## Decision

Use one Rust game launcher module for executable discovery, validation, direct launch and login component coordination. Reuse the independent official idv-login component instead of copying its protocol implementation into the application. Its account data remains in its own data directory; the assistant does not expose or log credentials.

Only treat a component as owned when its process identity is known. Wait for proxy readiness and verify process mode before launching the game. A listening port or successful URI dispatch alone does not establish ownership or login success.

On assistant exit or update, stop only the login component started by this assistant. Leave the game and pre-existing external components running. A remaining game loses this component's login proxy when the assistant exits. Cleanup must also run on failed startup and must never terminate processes by broad executable-name matching.

## Alternatives

- A new protocol implementation would duplicate a large, evolving login stack and require separate account-authentication maintenance.
- Separate launcher logic in Settings and the new page would allow different validation and cleanup behavior.
- A general application lifecycle framework is unnecessary for this change.

## Consequences

Offline tests can verify discovery, process ownership, readiness, failures and cleanup, but cannot prove successful live account authentication. First login and expired credentials still require the user.

The upstream Windows download is an installer, not the runtime. Discover or select an already installed official runtime and use a dedicated component data directory under the assistant's local data folder. Do not silently execute the installer. Pin the supported runtime version to v6.3.2-stable until a later version's contract has been reviewed. The upstream application also manages certificates and its URI handler; process proxy mode must not be described as having no system-level effects.

## 2026-10-30 refinement

Managed setup provides automatic discovery, configuration and in-app official downloads. Reuse the existing download-source selection, verify the fixed release and standalone unpacker by size/SHA-256, extract to staging and atomically publish under the assistant executable directory. Preserve existing installations and do not run installer scripts.

Host the pinned runtime through an independent bootstrap stored in assistant data. Suppress upstream automatic shortcuts and first-use GUI; retain the official main function, account/authentication behavior and cleanup. CREATE_NO_WINDOW plus private pipes replaces console signaling. Important structured logs flow into application logs, and a second click cancels startup/setup. Readiness always includes current health and exact process/port ownership.

The launch page provides official update and hotfix entries. Official hotfixes may modify their own runtime files. Explicit managed restart exit code 75 permits at most three consecutive restarts before readiness, preserving the port, data directory and process ownership; normal exits never auto-restart. Background monitoring continues away from the launch page. Transient health failures show checking, three consecutive failures show unavailable, and an exited process invalidates readiness immediately.

Update decisions now use the assistant's existing update-dialog style. A separate preference checks automatically only on game launch; launch settings also provide manual checking. A hidden worker applies only the reviewed hotfix snapshot through upstream code while the owned proxy is paused, honoring the selected source and preserving official validation records. The proxy is restored on its original port even after a failed update, unless the assistant is exiting. Bootstrap retains rollback hooks but delegates new update prompts to the assistant. Full-release downloads use official asset links; future versions are not silently installed across the existing compatibility boundary.

### Subsequent update-check simplification

The component-check setting is no longer optional. This supersedes the separate preference above: always check component updates on game launch and retain the confirmation dialog and manual settings entry. Discard legacy toggle values. Do not check component updates at assistant startup or alter the assistant's own update preference.

Ordinary game launch preserves the game's window style and placement. Only running or paused automation tasks apply the engine's borderless layout; an idle service and capture diagnostics must not take over a newly launched game window. Service shutdown restores the engine's saved original window state.

The final window-layout behavior supersedes the task-only condition: explicitly enabling the engine (including F3) activates its window layout even while idle. Process startup for temporary diagnostics does not activate layout. The shell sends an explicit layout activation command after normal engine readiness; ordinary game launch remains independent.

### Exact-batch prompt suppression and persisted hotfix success

Game launch still checks component metadata. The user can suppress the prompt for
the exact offered version/module/commit IDs; manual checks bypass that preference
and new IDs prompt again. This UI preference is separate from upstream skipped
hotfixes and rollback records. Before applying, require a strict atomic write via
the pinned runtime's cache API. Report success only after reading back the
requested records and validation/restart bookkeeping from disk; in-memory records
alone are insufficient because ordinary upstream cached writes tolerate failures.

### 0.2.0: compatible full releases replace module hotfixes

This supersedes the hotfix workflow above. Do not fetch cloud hotfix metadata or run upstream hotfix application. Keep existing account and historical validation data. Check full-release metadata on game launch/manual request, but install only a size/hash-pinned compatible version. Unsupported upstream versions wait for an assistant release. Use a separate managed version directory and atomic configuration switch; preserve external installations. Downloads can be cancelled while the owned proxy keeps running. During configuration, pause only the owned proxy, restore it against the new runtime, and roll back configuration/old proxy on failure. Block app exit during installation. Reuse the assistant progress dialog rather than sending the user to GitHub.

### 0.2.0 refinement: latest official full releases

The November 6 decision supersedes the compatibility allowlist above. Resolve the latest official release and its exact Windows asset from GitHub metadata; require its published size and SHA-256, verify the extracted version matches, and preserve staging, process ownership, configuration rollback and existing account data. Do not block a newer release solely because the assistant has not reviewed it. Upstream API changes can still fail at actual runtime readiness and are reported rather than assumed compatible. Module hotfixes remain disabled.

A failed launch-time update check continues with an already installed component and a dismissible brief notice. Manual checks retain detailed errors. Closing a read-only check cancels it and ignores late results; only actual installation/configuration locks the update dialog.


### 0.2.1: tolerate brief post-launch health stalls

After initial readiness, monitor continuous probe failure for at least ten seconds before reporting the proxy unavailable. Show checking during that interval and reset it after a successful probe. This supersedes the three-failed-probes rule: recorded game launches briefly stalled the one-second health endpoint, then recovered a few seconds after the error. Process exit and invalid proxy mode/version still fail immediately; initial startup timeout, ownership and cancellation checks remain unchanged.

### 2026-12-05 amendment: preserve the game frame and restore when idle

Application window layout now defaults to preserving the game's existing frame. Resizing the client area, positioning the window and raising it while a task runs remain, but removing the frame, border and edge styles requires the explicit `game_window.borderless_layout` opt-in (default false). Without that opt-in, `GWL_STYLE` and `GWL_EXSTYLE` are not modified.

Task start is the single activation point for the task flow. Preflight no longer enables layout, so a start rejected by the elevation or resolution gate leaves the game window untouched. When a task finishes and returns the engine to idle, it restores the saved window state and disables further layout application; handing the queue to the next task keeps the layout active. Explicit engine activation and shutdown restoration above remain, but idle after a completed task no longer retains the layout.
