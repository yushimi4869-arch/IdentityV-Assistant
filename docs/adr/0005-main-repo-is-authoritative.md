# ADR 0005: The main repository is the single source of truth

Status: accepted
Date: 2026-12-05

## Context

`D:\autogames\IDV-auto\work\IVA\source` began as a throw-away build workspace
for the redesigned UI. It became the only place where the user's UI refactor,
the per-round Journal ledger and the 1280x840 window geometry existed. The
public repository `IdentityV-Assistant-public` lagged behind, so batch 10 had
to merge the two trees by hand: engine, Rust and frontend files moved in both
directions, and the result depended on a human-maintained list of exceptions.

That arrangement is fragile. A repository-to-copy sync can overwrite changes
that exist only in the copy. A copy-to-repository backport has to rediscover
which files are authoritative. Either direction can silently lose work, and a
release can be built from a tree that no longer corresponds to the published
source.

## Decision

**The main repository is authoritative.** `IdentityV-Assistant-public` is the
single source of truth for all first-party code and content: `engine`,
`frontend` (including the UI refactor and its tests), `src-tauri`, `scripts`,
`config`, `docs` and the vendored `idv-auto/` tree.

**The build copy is disposable.** `work/IVA/source` is only a build workspace.
On top of an exact copy of the managed tree it may contain build products
(`node_modules`, `dist`, `target`, `build`, `.build-tmp`, `.venv`) and local
`*.bak-*` backups. It must not hold source changes that the repository does
not have.

**One-way sync.** Every feature, UI, test or configuration change lands in the
repository first. It is then synced one way, repository to copy, before a
build. Editing the copy directly is unsupported, and a change that exists only
in the copy is treated as drift, not as work to preserve.

**Executable gate.** Before every release, run
`python scripts/check_release_parity.py`. It hashes the managed paths on both
sides and reports `copyOnly`, `repoOnly` and `differ` entries. Any drift must
be zero before packaging; a difference is fixed by landing the change in the
repository and re-syncing, never by editing or ignoring the copy.

**Relationship to ADR 0004.** ADR 0004 defines the upstream-to-repository
one-way sync for the vendored `idv-auto/` tree. This ADR defines the
repository-to-build-copy one-way sync for everything, including that vendored
tree. The two chains do not cross: upstream changes enter the repository
first, then the repository is copied to the build workspace.

## Consequences

The build copy can be deleted and rebuilt at any time without losing source.
Release artifacts are still produced from the copy, so its toolchains and
build products stay outside version control. Because the copy is no longer a
source of truth, a stale copy is a build error rather than a merge conflict.
The cost is that every change needs one extra sync step and the parity
gate must be run before packaging.
