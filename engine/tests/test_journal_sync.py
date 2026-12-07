import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_sync_module():
    path = REPO_ROOT / "scripts" / "sync_idv_auto.py"
    spec = importlib.util.spec_from_file_location("sync_idv_auto", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def fixture_source(root: Path) -> Path:
    source = root / "source"
    files = {
        "config.py": "PC_CLIENT_SIZE = (1920, 1080)\nROOT = r'D:\\autogames\\IDV-auto'\n",
        "main.py": "print('main')\n",
        "requirements.txt": "numpy\n",
        "core/mod.py": "HOME = r'C:\\Users\\HUAWEI\\AppData'\n",
        "tasks/state.py": "import config\n",
        "maps/emo/x.json": '{"path": "D:\\\\autogames\\\\IDV-auto\\\\maps"}\n',
        "templates/ok.png": b"\x89PNG\r\n",
        "templates/region_samples/private.png": b"PRIVATE",
        "tools/ok.py": "print('tool')\n",
        "tools/_ef_err.txt": "scratch stderr",
        "logs/run.log": "log",
        "work/local.py": "private launcher",
        ".probe_gate.py": "probe",
        "docs/plan.md": "docs",
        "README.md": "upstream readme",
    }
    for name, content in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="\n")
    return source


def fixture_target(root: Path) -> Path:
    target = root / "target"
    (target / "core").mkdir(parents=True)
    (target / "core" / "mod.py").write_text("HOME = 'old'\n", encoding="utf-8")
    (target / "README.md").write_text("target readme", encoding="utf-8")
    (target / ".gitignore").write_text("target ignore", encoding="utf-8")
    return target


def test_sync_dry_run_lists_changes_without_writing(tmp_path: Path) -> None:
    module = load_sync_module()
    source, target = fixture_source(tmp_path), fixture_target(tmp_path)
    old = (target / "core" / "mod.py").read_text(encoding="utf-8")
    result = module.sync(source, target, dry_run=True, verbose=False)
    assert "core/mod.py" in result.changed_paths
    assert (target / "core" / "mod.py").read_text(encoding="utf-8") == old
    assert not (target / "tasks").exists()
    assert not (target / "tools").exists()
    skipped = {path for path, _reason in result.skipped}
    assert "templates/region_samples/private.png" in skipped
    assert "tools/_ef_err.txt" in skipped
    assert not (target / "logs").exists()
    assert not (target / "work").exists()
    assert ".probe_gate.py" not in skipped   # outside payload, never considered


def test_sync_copies_scrubbed_payload_and_leaves_meta_files_untouched(tmp_path: Path) -> None:
    module = load_sync_module()
    source, target = fixture_source(tmp_path), fixture_target(tmp_path)
    result = module.sync(source, target, dry_run=False, verbose=False)
    assert result.changed_count >= 7
    text = (target / "core" / "mod.py").read_text(encoding="utf-8")
    assert "HUAWEI" not in text
    assert "C:\\Users\\user\\AppData" in text
    assert "D:\\IDV-auto" in (target / "config.py").read_text(encoding="utf-8")
    assert "D:\\autogames" not in (target / "config.py").read_text(encoding="utf-8")
    assert (target / "README.md").read_text(encoding="utf-8") == "target readme"
    assert (target / ".gitignore").read_text(encoding="utf-8") == "target ignore"
    assert not (target / "templates" / "region_samples").exists()
    assert not (target / "logs").exists()
    assert not (target / "docs").exists()
    assert (target / "templates" / "ok.png").read_bytes() == b"\x89PNG\r\n"
    # Second run must be a no-op.
    again = module.sync(source, target, dry_run=True, verbose=False)
    assert again.changed_count == 0


def test_sync_enforces_lf_and_keeps_historical_crlf_exemptions(tmp_path: Path) -> None:
    module = load_sync_module()
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "core").mkdir(parents=True, exist_ok=True)
        (root / "core" / "mod.py").write_bytes(b"X = 1\r\n")
        (root / "core" / "watchdog.py").write_bytes(b"W = 1\r\n")
        (root / "maps" / "emo").mkdir(parents=True, exist_ok=True)
        (root / "maps" / "emo" / "x.json").write_bytes(b'{"x": 1}\r\n')
    result = module.sync(source, target, dry_run=False, verbose=False)
    assert "core/mod.py" in result.changed_paths
    assert "maps/emo/x.json" in result.changed_paths
    assert "core/watchdog.py" not in result.changed_paths
    assert (target / "core" / "mod.py").read_bytes() == b"X = 1\n"
    assert (target / "maps" / "emo" / "x.json").read_bytes() == b'{"x": 1}\n'
    assert (target / "core" / "watchdog.py").read_bytes() == b"W = 1\r\n"
    assert module.sync(source, target, dry_run=True, verbose=False).changed_count == 0


def test_sync_command_line_dry_run_exits_zero(tmp_path: Path, capsys) -> None:
    module = load_sync_module()
    source, target = fixture_source(tmp_path), fixture_target(tmp_path)
    code = module.main(["--source", str(source), "--target", str(target), "--dry-run", "--quiet"])
    assert code == 0
    assert "DRY-RUN" in capsys.readouterr().out
    assert not (target / "tasks").exists()
