#!/usr/bin/env python3
"""Release parity gate: the main repository is the source of truth.

`IdentityV-Assistant-public` owns every first-party source file: `engine`,
`frontend` (UI and tests), `src-tauri`, `scripts`, `config`, `docs` and the
vendored `idv-auto/` tree. `work/IVA/source` is only a build workspace: an
exact copy of that managed tree plus build products (`node_modules`, `.venv`,
`dist`, `target`, `build`, `.build-tmp`, `gen`) and local `*.bak-*` backups.
It must never hold source changes that the repository lacks.

The gate walks the managed paths on both sides, hashes every file with
SHA-256 and reports:

    copyOnly  present only in the build workspace
    repoOnly  present only in the repository
    differ    present on both sides with different bytes

Exit status: 0 when there is no drift, 1 when drift exists, 2 for usage or
path errors. The script only reads files; it never writes.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import sys
from pathlib import Path

DEFAULT_TARGET = Path(__file__).resolve().parents[2] / "IDV-auto" / "work" / "IVA" / "source"

# Managed source paths, relative to both roots. Directories are walked
# recursively; the listed files are compared individually.
MANAGED_DIRS = (
    "engine",
    "frontend",
    "src-tauri/src",
    "src-tauri/capabilities",
    "scripts",
    "config",
    "docs",
    "idv-auto",
)
MANAGED_FILES = (
    "src-tauri/tauri.conf.json",
    "src-tauri/Cargo.toml",
    "README.md",
    "README_EN.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "GLOSSARY.md",
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
)

# Build products, caches, design screenshots and VCS metadata are not source.
IGNORED_DIRS = {
    "node_modules",
    ".venv",
    "dist",
    "target",
    "__pycache__",
    ".pytest_cache",
    ".build-tmp",
    "gen",
    "build",
    "ui-refs",
    ".git",
}
IGNORED_DIR_PATTERNS = ("pytest-of-*",)
IGNORED_FILES = {"package-lock.json", "UI-VISUAL-HANDOFF.md"}
IGNORED_FILE_PATTERNS = ("*.pyc", "*.bak-*")


def _ignored_dir(name: str) -> bool:
    if name in IGNORED_DIRS:
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in IGNORED_DIR_PATTERNS)


def _ignored_file(name: str) -> bool:
    if name in IGNORED_FILES:
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in IGNORED_FILE_PATTERNS)


def collect(root: Path) -> dict[str, Path]:
    """Return relative POSIX path -> absolute path for all managed files."""
    files: dict[str, Path] = {}
    for rel_dir in MANAGED_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [
                name for name in dirnames if not _ignored_dir(name)
            ]
            for name in filenames:
                if _ignored_file(name):
                    continue
                path = Path(dirpath) / name
                files[path.relative_to(root).as_posix()] = path
    for rel_file in MANAGED_FILES:
        path = root / rel_file
        if path.is_file():
            files[rel_file] = path
    return files


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _sort(paths: list[str]) -> list[str]:
    return sorted(paths, key=str.casefold)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare the authoritative repository with a build copy."
    )
    parser.add_argument(
        "--target",
        default=str(DEFAULT_TARGET),
        help=f"build copy to compare (default: {DEFAULT_TARGET})",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="print only the summary line",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    target_root = Path(args.target).expanduser().resolve()

    for label, root in (("repository", repo_root), ("target", target_root)):
        if not root.is_dir():
            print(f"ERROR: {label} directory not found: {root}", file=sys.stderr)
            return 2

    try:
        repo_files = collect(repo_root)
        copy_files = collect(target_root)
        repo_only = _sort([path for path in repo_files if path not in copy_files])
        copy_only = _sort([path for path in copy_files if path not in repo_files])
        common = _sort([path for path in repo_files if path in copy_files])
        differ = [
            path
            for path in common
            if digest(repo_files[path]) != digest(copy_files[path])
        ]
    except OSError as error:
        print(f"ERROR: cannot read managed file: {error}", file=sys.stderr)
        return 2

    ok = not copy_only and not repo_only and not differ

    if args.quiet:
        print(
            "PARITY "
            f"{'OK' if ok else 'FAIL'}: "
            f"copyOnly={len(copy_only)} "
            f"repoOnly={len(repo_only)} "
            f"differ={len(differ)}"
        )
        return 0 if ok else 1

    print(f"repository: {repo_root}")
    print(f"target:     {target_root}")
    print(f"managed files: repository={len(repo_files)} target={len(copy_files)}")
    print()

    print(f"copyOnly ({len(copy_only)}):")
    for path in copy_only:
        print(f"  + {path}")

    print(f"repoOnly ({len(repo_only)}):")
    for path in repo_only:
        print(f"  - {path}")

    print(f"differ ({len(differ)}):")
    for path in differ:
        print(f"  ~ {path}")

    print()
    print("PARITY OK" if ok else "PARITY FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
