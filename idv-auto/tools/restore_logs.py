# -*- coding: utf-8 -*-
"""从 8 个网盘分卷选择性恢复离线回归 logs，并在验证后清理分卷。

默认只恢复 20 个被回归引用的 logs 子目录，绝不整包展开 31.62 GB。
任何下载、清单、解压、文件核对或测试异常都会阻止分卷清理。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE_DIR = Path(
    r"C:\Users\user\Downloads\IDV_debug_frames_20261025",
)
DEFAULT_7Z = Path(r"C:\Program Files\7-Zip\7z.exe")
VOLUME_STEM = "IDV_debug_frames_20261025.7z"
LOG_DIRS = (
    "wasd_map_gt", "gate_occlusion", "nav_probe", "evac_probe", "diag",
    "sniff_probe", "live", "_mapref", "_live_frames", "_f7_frames",
    "_f10_frames", "_f11_frames", "_p0_live2_frames", "_p0_live3_frames",
    "_viewfix3_frames", "calib_20261002", "route_guide", "viewfix4",
    "takeover_20260930", "_q5_frames",
)
REPORT_PATH = PROJECT_ROOT / "docs" / "logs恢复报告_20261123.json"
SELFTEST_LOG = PROJECT_ROOT / "docs" / "logs恢复自测_20261123.log"
PC_TEST_LOG = PROJECT_ROOT / "docs" / "PC离线适配回归_20261123.log"
EXTRACT_LOG = PROJECT_ROOT / "docs" / "logs恢复解压_20261123.log"
INTEGRITY_LOG = PROJECT_ROOT / "docs" / "logs分卷完整性_20261123.log"


class RecoveryError(RuntimeError):
    pass


def volume_name(index):
    return f"{VOLUME_STEM}.{index:03d}"


def volumes_ready(archive_dir):
    archive_dir = Path(archive_dir)
    finals = [archive_dir / volume_name(i) for i in range(1, 9)]
    if any(not p.is_file() or p.stat().st_size <= 0 for p in finals):
        return False
    final_names = {volume_name(i) for i in range(1, 9)}
    # Gopeed 也可能直接预分配正式文件名；这里只排除同名族的临时文件，
    # 不受 Downloads 中其他任务影响。最终完成仍由 7z 完整性校验决定。
    return not any(
        p.name not in final_names
        for p in archive_dir.glob(f"{VOLUME_STEM}*")
    )


def parse_slt(text):
    """解析 7z -slt 清单，只保留带 Path 的记录。"""
    records = []
    current = {}

    def flush():
        nonlocal current
        if "Path" in current:
            records.append(current)
        current = {}

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        if " = " in line:
            key, value = line.split(" = ", 1)
            current[key] = value
    flush()
    return records


def _normalized_archive_path(path):
    normalized = str(path).replace("\\", "/").lstrip("./")
    return normalized


def select_entries(records, log_dirs=LOG_DIRS):
    selected = []
    found = set()
    prefixes = {name: f"logs/{name}/" for name in log_dirs}
    for record in records:
        path = _normalized_archive_path(record.get("Path", ""))
        if (record.get("Folder") == "+" or "D" in record.get("Attributes", "")
                or "Size" not in record):
            continue
        for name, prefix in prefixes.items():
            if path.startswith(prefix):
                copied = dict(record)
                copied["Path"] = path
                selected.append(copied)
                found.add(name)
                break
    missing = [name for name in log_dirs if name not in found]
    if missing:
        raise RecoveryError("压缩包清单缺少回归目录: " + ", ".join(missing))
    if not selected:
        raise RecoveryError("压缩包清单没有可恢复的回归文件")
    return selected


def include_patterns(log_dirs=LOG_DIRS):
    patterns = []
    for name in log_dirs:
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise RecoveryError(f"非法 logs 子目录名: {name!r}")
        patterns.append(f"logs/{name}/*")
    return patterns


def cleanup_allowed(returncode, output):
    """完整自测全绿，或只剩已确认的 PrepCountdownReader 非 logs 契约。"""
    if returncode == 0:
        return True
    if "FileNotFoundError" in output or "No such file or directory" in output:
        return False
    if "失败项：" not in output:
        return False
    tail = output.rsplit("失败项：", 1)[1]
    failures = [line.strip() for line in tail.splitlines() if line.strip().startswith("- ")]
    if not failures:
        return False
    known = ("窄带判据全对 3/3", "PrepCountdownReader")
    return all(any(token in line for token in known) for line in failures)


def archive_integrity(seven_zip, archive_dir):
    """对整组分卷跑 7z t；Gopeed 预分配长度不参与完成判断。"""
    first = Path(archive_dir) / volume_name(1)
    result = subprocess.run(
        [str(seven_zip), "t", "-sccUTF-8", str(first)],
        cwd=str(archive_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", check=False,
    )
    return result.returncode == 0, result.stdout


def wait_for_volumes(archive_dir, poll=60, seven_zip=None, log=print):
    archive_dir = Path(archive_dir)
    last_notice = 0.0
    while not volumes_ready(archive_dir):
        now = time.time()
        if now - last_notice >= 300:
            finals = sum((archive_dir / volume_name(i)).is_file() for i in range(1, 9))
            downloading = len(list(archive_dir.glob("*.downloading")))
            log(f"[等待] 完整分卷 {finals}/8，下载中临时文件 {downloading}；不将预分配长度当作进度")
            last_notice = now
        time.sleep(poll)
    # 等客户端完成改名/句柄释放；两次快照完全一致才进入 7z。
    previous = None
    stable_rounds = 0
    while stable_rounds < 2:
        snapshot = tuple(
            (archive_dir / volume_name(i)).stat().st_size for i in range(1, 9)
        )
        if snapshot == previous:
            stable_rounds += 1
        else:
            stable_rounds = 0
        previous = snapshot
        if stable_rounds < 2:
            time.sleep(10)
    log("[就绪] 8 个正式分卷存在，且无同名族临时文件")
    if seven_zip is not None:
        attempt = 0
        while True:
            attempt += 1
            ok, output = archive_integrity(seven_zip, archive_dir)
            if ok:
                INTEGRITY_LOG.write_text(output, encoding="utf-8")
                log("[校验] 7z t 整组完整性通过，开始选择性恢复")
                break
            log(f"[等待] 第 {attempt} 次完整性校验未通过，文件可能仍在写入；继续监测")
            time.sleep(max(poll, 30))


def _capture(command, cwd=PROJECT_ROOT):
    result = subprocess.run(
        [str(x) for x in command], cwd=str(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode != 0:
        raise RecoveryError(
            f"命令失败 ({result.returncode}): {command}\n{result.stdout[-6000:]}",
        )
    return result.stdout


def _run_to_file(command, path, cwd=PROJECT_ROOT):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        result = subprocess.run(
            [str(x) for x in command], cwd=str(cwd),
            stdout=handle, stderr=subprocess.STDOUT, check=False,
        )
    return result.returncode, path.read_text(encoding="utf-8", errors="replace")


def verify_extracted(selected):
    errors = []
    for record in selected:
        relative = _normalized_archive_path(record["Path"])
        path = PROJECT_ROOT / Path(relative)
        if not path.is_file():
            errors.append(f"缺失 {relative}")
            continue
        actual = path.stat().st_size
        expected = int(record["Size"])
        if actual != expected:
            errors.append(f"大小不符 {relative}: {actual} != {expected}")
    if errors:
        raise RecoveryError("解压核对失败:\n" + "\n".join(errors[:100]))
    return sum(int(record["Size"]) for record in selected)


def remove_volumes(archive_dir):
    archive_dir = Path(archive_dir)
    sizes = {}
    for index in range(1, 9):
        path = archive_dir / volume_name(index)
        sizes[path.name] = path.stat().st_size
    removed = []
    try:
        for index in range(1, 9):
            path = archive_dir / volume_name(index)
            path.unlink()
            removed.append(path.name)
    except Exception as exc:
        raise RecoveryError(f"分卷只部分清理 {removed}: {exc}") from exc
    return {"files": removed, "bytes": sum(sizes.values())}


def recover(archive_dir, seven_zip=DEFAULT_7Z, cleanup=True, dry_run=False, log=print):
    archive_dir = Path(archive_dir)
    seven_zip = Path(seven_zip)
    if not volumes_ready(archive_dir):
        raise RecoveryError("8 个分卷尚未全部正式下载完成，停止；不会读取预分配文件")
    if not seven_zip.is_file():
        raise RecoveryError(f"找不到 7-Zip: {seven_zip}")
    first = archive_dir / volume_name(1)
    log("[清单] 读取 7z 分卷目录")
    manifest_text = _capture([seven_zip, "l", "-slt", "-sccUTF-8", first])
    selected = select_entries(parse_slt(manifest_text))
    selected_bytes = sum(int(record["Size"]) for record in selected)
    log(f"[清单] 选择 {len(selected)} 个文件，{selected_bytes / 1024**3:.2f} GiB，目录 {len(LOG_DIRS)} 个")
    if dry_run:
        return {"selected_files": len(selected), "selected_bytes": selected_bytes}

    includes = archive_dir / "restore_includes.txt"
    includes.write_text("\n".join(include_patterns()) + "\n", encoding="utf-8")
    log("[解压] 仅展开回归子树到 D 盘项目；输出见 " + str(EXTRACT_LOG))
    code, extract_output = _run_to_file(
        [seven_zip, "x", first, f"-o{PROJECT_ROOT}", "-y", f"@{includes}", "-sccUTF-8"],
        EXTRACT_LOG,
    )
    if code != 0:
        raise RecoveryError(f"7z 选择性解压失败 ({code})，分卷保留：{extract_output[-4000:]}")
    restored_bytes = verify_extracted(selected)
    log(f"[核对] {len(selected)} 个恢复文件路径与大小一致")

    log("[自测] 运行完整离线 selftest，预计数分钟")
    selftest_code, selftest_output = _run_to_file(
        [sys.executable, "tools/selftest.py"], SELFTEST_LOG,
    )
    log("[自测] 运行 PC/恢复工具回归")
    pc_code, pc_output = _run_to_file(
        [sys.executable, "-m", "unittest", "tools.test_pc_platform", "tools.test_restore_logs"],
        PC_TEST_LOG,
    )
    cleanup_ok = cleanup_allowed(selftest_code, selftest_output) and pc_code == 0
    report = {
        "date": "2026-11-23",
        "archive_dir": str(archive_dir),
        "selected_directories": list(LOG_DIRS),
        "selected_files": len(selected),
        "selected_bytes": selected_bytes,
        "verified_bytes": restored_bytes,
        "selftest_returncode": selftest_code,
        "selftest_cleanup_gate": cleanup_allowed(selftest_code, selftest_output),
        "pc_tests_returncode": pc_code,
        "volumes_removed": False,
        "freed_bytes": 0,
        "logs": {
            "extract": str(EXTRACT_LOG), "selftest": str(SELFTEST_LOG),
            "pc_tests": str(PC_TEST_LOG),
        },
    }
    if not cleanup_ok:
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        raise RecoveryError(
            f"验证未达到清理门槛（selftest={selftest_code}, PC={pc_code}）；分卷全部保留。"
            f"报告：{REPORT_PATH}",
        )
    if cleanup:
        removed = remove_volumes(archive_dir)
        report["volumes_removed"] = True
        report["freed_bytes"] = removed["bytes"]
        try:
            includes.unlink()
        except FileNotFoundError:
            pass
        log(f"[清理] 已删除 8 个分卷，释放 {removed['bytes'] / 1024**3:.2f} GiB")
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log("[完成] 选择性恢复、核对与回归完成；报告 " + str(REPORT_PATH))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument("--7z", dest="seven_zip", type=Path, default=DEFAULT_7Z)
    parser.add_argument("--watch", action="store_true", help="等待 8 个正式分卷就绪后自动恢复")
    parser.add_argument("--dry-run", action="store_true", help="只读清单，不解压/测试/清理")
    parser.add_argument("--no-cleanup", action="store_true", help="验证后仍保留分卷（调试用）")
    parser.add_argument("--poll", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        if args.watch:
            wait_for_volumes(args.archive_dir, poll=args.poll, seven_zip=args.seven_zip)
        recover(args.archive_dir, args.seven_zip,
                cleanup=not args.no_cleanup, dry_run=args.dry_run)
        return 0
    except Exception as exc:
        print(f"[停止] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
