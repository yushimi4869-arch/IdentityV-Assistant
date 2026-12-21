"""One-way sync from the private IDV-auto working tree into the public engine's vendored copy.

The public repository embeds a read-only snapshot of the upstream automation
project (``idv-auto/``).  Upstream stays the single source of truth; this script
copies the *runtime payload* only and never writes anything back upstream.

Payload
-------
``core/`` ``tasks/`` ``maps/`` ``templates/`` ``tools/`` plus ``config.py``
``main.py`` ``requirements.txt``.

Never touched in the target: ``README.md``, ``.gitignore``, ``.gitattributes``.

Exclusions
----------
* ``logs/`` ``shots/`` ``pngshots/`` ``mobshots/`` ``work/`` ``docs/``
* ``.probe*`` probe scripts and ``_*_err.txt`` scratch console dumps
* ``__pycache__``, ``*.pyc``, ``*.log``, ``*.tmp``, ``*.bak``
* ``templates/region_samples/`` by default: the 18 real capture samples are a
  private 33 MB pack that was deliberately left out of the public snapshot.
  Pass ``--include-region-samples`` to copy them anyway.

Privacy scrubbing
-----------------
Upstream scripts contain the maintainer's Windows user name and private
absolute paths.  The public snapshot was imported with these replaced; the
same replacements are applied here byte-for-byte before comparison, so a sync
never reintroduces personal paths.  Text payload files only; images are copied
verbatim.

Usage
-----
    py -3.12 scripts/sync_idv_auto.py --dry-run   # list what would change
    py -3.12 scripts/sync_idv_auto.py             # apply
    py -3.12 scripts/sync_idv_auto.py --source D:\\autogames\\IDV-auto
"""
from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = Path(r"D:\autogames\IDV-auto")
DEFAULT_TARGET = REPO_ROOT / "idv-auto"

PAYLOAD_DIRS = ("core", "tasks", "maps", "templates", "tools")
PAYLOAD_FILES = ("config.py", "main.py", "requirements.txt")

EXCLUDED_DIRS = {
    "logs", "shots", "pngshots", "mobshots", "work", "docs", "__pycache__",
    ".git", ".probe_out", ".tmp",
}
EXCLUDED_DIR_NAMES = {"region_samples"}          # opt-in, see --include-region-samples
EXCLUDED_FILE_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".bak"}
EXCLUDED_FILE_GLOBS = (".probe*", "_*_err.txt")

TEXT_SUFFIXES = {
    ".py", ".md", ".txt", ".json", ".mjs", ".js", ".ts", ".html", ".css",
    ".ps1", ".bat", ".cmd", ".cfg", ".ini", ".toml", ".yaml", ".yml",
}

# idv-auto/.gitattributes exempts these historical CRLF files from the repo-wide
# "text=auto eol=lf" policy.  Keep their bytes as-is instead of normalizing.
PRESERVE_CRLF = {
    ".probe_startroom.py",
    "core/watchdog.py",
    "tasks/states.py",
    "tools/selftest.py",
    "tools/check_label_tool.py",
    "tasks/__init__.py",
}

# The exact replacements used when the public snapshot was imported.
# Order matters: the longer, project-specific path must go first.
SANITIZE_RULES = (
    (b"C:\\Users\\HUAWEI", b"C:\\Users\\user"),
    (b"c:\\Users\\HUAWEI", b"C:\\Users\\user"),
    (b"C:/Users/HUAWEI", b"C:/Users/user"),
    (b"c:/Users/HUAWEI", b"C:/Users/user"),
    (b"C:\\\\Users\\\\HUAWEI", b"C:\\\\Users\\\\user"),
    (b"D:\\autogames\\IDV-auto", b"D:\\IDV-auto"),
    (b"D:/autogames/IDV-auto", b"D:/IDV-auto"),
    (b"D:\\\\autogames\\\\IDV-auto", b"D:\\\\IDV-auto"),
    (b"D:\\autogames", b"D:\\IDV-auto"),
    (b"D:/autogames", b"D:/IDV-auto"),
)


@dataclass
class SyncResult:
    updated: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def changed_count(self) -> int:
        return len(self.updated) + len(self.created)

    @property
    def changed_paths(self) -> list[str]:
        return [*self.updated, *self.created]

    def summary(self) -> str:
        return (f"updated {len(self.updated)}, created {len(self.created)}, "
                f"unchanged {self.unchanged}, skipped {len(self.skipped)}")


def sanitize(data: bytes, path: Path) -> bytes:
    """Apply privacy scrubbing and the vendored repo's EOL policy."""
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return data
    for old, new in SANITIZE_RULES:
        data = data.replace(old, new)
    if path.as_posix() not in PRESERVE_CRLF:
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return data


def is_excluded(relative: Path, include_region_samples: bool = False) -> str | None:
    """Return the exclusion reason for a payload-relative path, or None to copy."""
    parts = relative.parts
    for part in parts[:-1]:
        if part in EXCLUDED_DIRS:
            return f"excluded directory {part}/"
        if part in EXCLUDED_DIR_NAMES and not include_region_samples:
            return "private region sample pack (use --include-region-samples)"
    name = relative.name
    if name.startswith(".probe"):
        return "probe file"
    if relative.suffix.lower() in EXCLUDED_FILE_SUFFIXES:
        return f"scratch suffix {relative.suffix}"
    if name.startswith("_") and name.endswith("_err.txt"):
        return "scratch console dump"
    return None


def payload_paths(source: Path, include_region_samples: bool = False):
    """Yield (relative path, excluded reason) for every candidate payload file."""
    for directory in PAYLOAD_DIRS:
        root = source / directory
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(source)
            yield relative, is_excluded(relative, include_region_samples)
    for name in PAYLOAD_FILES:
        path = source / name
        if path.is_file():
            yield Path(name), None


def sync(source: Path = DEFAULT_SOURCE, target: Path = DEFAULT_TARGET,
         dry_run: bool = False, include_region_samples: bool = False,
         verbose: bool = True) -> SyncResult:
    if not source.is_dir():
        raise SystemExit(f"source repository not found: {source}")
    if not target.is_dir():
        raise SystemExit(f"embedded target not found: {target}")

    result = SyncResult()
    for relative, reason in payload_paths(source, include_region_samples):
        if reason is not None:
            result.skipped.append((str(relative).replace("\\", "/"), reason))
            continue
        source_path = source / relative
        target_path = target / relative
        raw = source_path.read_bytes()
        data = sanitize(raw, relative)
        existing = target_path.read_bytes() if target_path.is_file() else None
        if existing is not None and existing == data:
            result.unchanged += 1
            continue
        # Same content after scrubbing/EOL policy but different bytes: rewrite to
        # normalize line endings without reporting a semantic change as "NEW".
        normalized_only = existing is not None and sanitize(existing, relative) == data
        existed = existing is not None
        action = "NORMALIZE" if normalized_only else ("UPDATE" if existed else "NEW")
        if not dry_run:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = target_path.with_name(target_path.name + ".sync-tmp")
            tmp.write_bytes(data)
            tmp.replace(target_path)
        (result.updated if existed else result.created).append(
            str(relative).replace("\\", "/"))
        if verbose:
            print(f"{action:9s} {relative}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help=f"upstream IDV-auto checkout (default {DEFAULT_SOURCE})")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET,
                        help=f"embedded snapshot to update (default {DEFAULT_TARGET})")
    parser.add_argument("--dry-run", action="store_true",
                        help="list every file that would change without writing")
    parser.add_argument("--include-region-samples", action="store_true",
                        help="also copy templates/region_samples (33 MB private pack)")
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    args = parser.parse_args(argv)
    result = sync(args.source, args.target, args.dry_run,
                  args.include_region_samples, verbose=not args.quiet)
    prefix = "DRY-RUN " if args.dry_run else ""
    print(f"{prefix}sync {result.summary()}")
    for relative, reason in result.skipped:
        if not args.quiet:
            print(f"SKIP   {relative}  ({reason})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

