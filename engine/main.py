"""NDJSON entry point. stdout is reserved exclusively for protocol messages."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

# OpenCV reads this before its first import; bound decoded map allocation too.
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", "16777216")
from config.loader import load_config
from core.resources import resource_root
from ipc.messages import event


class RuntimeLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        level = "error" if record.levelno >= logging.ERROR else record.levelname.lower()
        return json.dumps(event("log", level=level, source=record.name,
                                message=super().format(record), data={"important": level != "debug"}), ensure_ascii=False)


def configure_logging() -> None:
    # Only this application's standard logger; don't enable verbose third-party traces.
    logger = logging.getLogger("window.automation")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RuntimeLogFormatter())
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False


def configure_stdio() -> None:
    # Frozen Python ignores PYTHONIOENCODING; the Rust IPC reader requires UTF-8.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n", write_through=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Identity V Assistant automation engine")
    parser.add_argument(
        "--config",
        type=Path,
        default=resource_root() / "config" / "default.json",
    )
    parser.add_argument("--self-test", action="store_true", help="Check packaged dependencies without touching the game")
    parser.add_argument("--recognize-journal", action="store_true", help="Capture and recognize once without starting automation")
    return parser.parse_args()


async def run() -> int:
    args = parse_args()
    if args.self_test:
        from core.package_check import check_package
        check_package()
        return 0
    if args.recognize_journal:
        from app.journal_recognition import main
        return main(args.config)
    try:
        config = load_config(args.config)
    except ValueError as error:
        # stdout is unavailable until the writer exists; stderr preserves IPC integrity.
        print(f"CONFIG_INVALID: {error}", file=sys.stderr)
        return 2
    from app.engine import AutomationEngine, acquire_single_instance_guard
    if not acquire_single_instance_guard():
        # stdout is reserved for NDJSON; the shell surfaces this stderr line as last_error.
        print("ENGINE_ALREADY_RUNNING: another engine instance is alive; "
              "close the other IVA window first", file=sys.stderr)
        return 3
    engine = AutomationEngine(config)
    await engine.run()
    return 0


if __name__ == "__main__":
    configure_stdio()
    configure_logging()
    raise SystemExit(asyncio.run(run()))

