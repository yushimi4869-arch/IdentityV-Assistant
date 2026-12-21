"""WebView2 指标目录防爆清理（★ 2026-12-19 b41，D006 可回退）。

事故背景（2026-12-19 实测）：``%LOCALAPPDATA%\\io.github.identityv-assistant\\
EBWebView\\DeferredBrowserMetrics`` 在指标长期无法上报时会**无限堆积** ——
12-17 00:10 重置后两天多堆到 66,711MB / 53,369 个文件，把 C 盘写到 0 字节，
随后引擎写盘抛 ``[Errno 28] No space left on device``，任务以 ``engine_error``
停摆（因果是"盘满在前、报错在后"）。

这里在引擎启动后用**后台线程**按阈值整目录删除（永久删除，不进回收站；
12-16 的教训：批量清理堆进回收站会锁死资源管理器）。删除失败只记日志，
绝不阻塞任务。

D006 回退：环境变量 ``IVA_WEBVIEW_METRICS_GUARD=0`` 关闭；
阈值 ``IVA_WEBVIEW_METRICS_MAX_MB``（默认 2048）/ ``IVA_WEBVIEW_METRICS_MAX_FILES``
（默认 20000）。
"""
from __future__ import annotations

import os
import shutil
import threading
from datetime import datetime
from pathlib import Path


def _log_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return base / "IdentityV-Assistant" / "logs" / "disk_guard.log"


def _write_log(message: str) -> None:
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")
    except Exception:
        pass


def _metrics_dir() -> Path | None:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return None
    return Path(base) / "io.github.identityv-assistant" / "EBWebView" / "DeferredBrowserMetrics"


def _measure(path: Path) -> tuple[int, int]:
    total = 0
    count = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
                count += 1
            except OSError:
                continue
    return total, count


def _force_remove(path: Path) -> None:
    """永久删除（不进回收站）；只读属性先清掉再重试。"""

    def _retry(func, target, _exc):  # noqa: ANN001 - shutil 回调签名
        try:
            os.chmod(target, 0o666)
            func(target)
        except Exception:
            pass

    shutil.rmtree(path, onexc=_retry)


def purge_if_needed() -> dict[str, object]:
    """检查并（必要时）删除指标目录；返回本次动作摘要。"""
    path = _metrics_dir()
    if path is None or not path.is_dir():
        return {"action": "absent"}
    try:
        max_mb = int(os.environ.get("IVA_WEBVIEW_METRICS_MAX_MB", "2048") or 2048)
        max_files = int(os.environ.get("IVA_WEBVIEW_METRICS_MAX_FILES", "20000") or 20000)
    except ValueError:
        max_mb, max_files = 2048, 20000
    try:
        total, count = _measure(path)
    except Exception as error:      # noqa: BLE001
        _write_log(f"measure failed: {type(error).__name__}: {error}")
        return {"action": "measure_failed"}
    size_mb = total // (1024 * 1024)
    if size_mb < max_mb and count < max_files:
        return {"action": "ok", "mb": size_mb, "files": count}
    _write_log(f"purge start: {size_mb}MB / {count} files (limit {max_mb}MB / {max_files})")
    try:
        _force_remove(path)
    except Exception as error:      # noqa: BLE001
        _write_log(f"purge failed: {type(error).__name__}: {error}")
        return {"action": "purge_failed", "mb": size_mb, "files": count}
    _write_log(f"purge done: removed {size_mb}MB / {count} files")
    return {"action": "purged", "mb": size_mb, "files": count}


def start_background_guard() -> None:
    """在引擎启动时调用：后台线程执行一次检查，绝不阻塞启动。"""
    flag = os.environ.get("IVA_WEBVIEW_METRICS_GUARD", "1").strip().lower()
    if flag in ("0", "false", "off", "no"):
        return
    threading.Thread(target=purge_if_needed, name="webview-metrics-guard",
                     daemon=True).start()
