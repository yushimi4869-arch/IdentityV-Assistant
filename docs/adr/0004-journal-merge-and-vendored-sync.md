# ADR 0004: Merge Journal automation and keep the vendored upstream one-way

Status: accepted
Date: 2026-12-05

## Context

The assistant already identifies Journal maps, but the 加页手记 PVE round is still
played by hand. `IDV-auto` (Copyright (C) 2026 yushimi4869-arch, GPL-3.0-only) is
the mature implementation of that loop: capture, key motion, route knowledge,
loot/chest policy, evacuation and the round ledger. Its tree entered this
repository as an embedded snapshot through the user's own commit `8795b52`; the
upstream repository does not contain this assistant's source.

The embedded code was written for a MuMu emulator and a module-level launcher. It
cannot run unmodified: it needs the assistant's WGC capture, foreground-checked
SendInput, configuration and task lifecycle. Two GPL projects are now combined in
one installer.

## Decision

**Ownership.** `IDV-auto` remains the upstream owner of the Journal FSM, route
data and gameplay policy. This repository owns only the integration layer: the
engine task, capture/input adapters, configuration schema, UI, packaging and
compliance text. Fixes to the loop belong upstream, not in the embedded copy.

**One-way sync.** `scripts/sync_idv_auto.py` copies the upstream tree into
`idv-auto/` and records provenance. Editing `idv-auto/` inside this repository is
unsupported and will be overwritten; there is no reverse sync, no patch queue and
no dual-maintenance branch. A sync is reviewed as an upstream change, then the
assistant's adapter tests run against it.

**Licensing.** First-party assistant code stays GPL-3.0-only, Copyright (C) 2026
WaltomAdaam2. The embedded snapshot stays GPL-3.0-only, Copyright (C) 2026
yushimi4869-arch (IDV-auto authors), with the verbatim FSF text in the upstream
`LICENSE`. `THIRD_PARTY_NOTICES.md` records the snapshot, its source commit and the
one-way sync. Both grants cover code only: game screenshots, recognition templates,
wiki text and imported map packs keep their original rights and are not relicensed.
No CLA, DCO or contributor gate is introduced.

**Elevation.** IDV-auto drives the PC client through `SendInput`. Windows UIPI
silently drops that input when the game runs elevated and the assistant does not.
The engine preflight therefore blocks the Journal task with `ELEVATION_REQUIRED`
and tells the user to run the assistant as administrator. No automatic
self-elevation, scheduled-task shim or UIAccess trick is added.

**stdout purity.** The engine's stdout is the NDJSON protocol. IDV-auto logs with
`print` from its own FSM and badge threads. While the Journal task runs, writes
from non-main threads are diverted to stderr; only the asyncio main thread writes
protocol messages. This is a hard boundary, not a logging preference.

## Consequences

The integration can be tested without a game window, but real input still needs
the game foreground, administrator rights and a calibrated 1920×1080 client. Sync
brings upstream behavior changes wholesale; local patches must be upstreamed or
expressed as adapter/configuration differences. The assistant's release bundle
must ship both GPL notices and the game-asset reservation. Rolling the snapshot
back is a normal revert of the vendored tree plus its provenance record.
