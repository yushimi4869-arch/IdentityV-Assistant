"""Verify OCR expectations against the user's real 1924x1127 screenshots."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision.ocr import RapidOcrEngine
from vision.ui_text import build_snapshot


ROOT = Path(
    os.environ.get(
        "IDV_SAMPLES_DIR",
        str(Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" / "游戏基础界面"),
    )
)
CASES = [
    ("IDV账号登录界面", ("OPPO", "进入游戏", "使用其他账号登录", "点击屏幕进入游戏")),
    ("主界面（有时会换界面", ("点击屏幕进入游戏",)),
    ("加载界面", ("当求生者头顶出现乌鸦",)),
    ("归宿页面-干净版", ("编辑大厅", "危机")),
    ("归宿页面-有限时购买图标版", ("编辑大厅", "危机")),
    ("玩法选择页面", ("排位模式", "混沌纷争", "日记推理", "加页手记")),
    ("登录分享界面-点击领取", ("登录分享", "点击领取", "点击分享", "补签卡")),
    ("登录分享界面-是否消耗补签卡弹窗", ("补签卡", "取消", "确定")),
    ("特殊奖励获取", ("获得新记忆", "确认", "立即使用")),
    ("邮件界面-一键领取按钮", ("一键领取", "删除已读")),
    ("协会界面（未签到", ("签到", "协会商店", "未开放")),
    ("协会界面-已签到", ("已签到",)),
    ("商店页面-注意特惠小红点", ("特惠", "购买")),
    ("商店-特惠界面-每日免费礼包", ("每日免费礼包", "免费", "今日限")),
    ("每日免费礼包-点击状态", ("领取", "免费")),
    ("每日免费礼包-领取状态", ("确认记录",)),
]


def imread_unicode(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"无法读取截图：{path}")
    return image


def main() -> int:
    engine = RapidOcrEngine()
    missing_files: list[str] = []
    failures: list[str] = []
    checked = 0
    for stem, expected in CASES:
        matches = list(ROOT.glob(f"*{stem}*.png"))
        if not matches:
            missing_files.append(stem)
            continue
        image = imread_unicode(matches[0])
        snapshot = build_snapshot(engine.read_text(image))
        checked += 1
        absent = [label for label in expected if not snapshot.has(label)]
        if absent:
            failures.append(f"{stem}: 缺少 {absent}; OCR={snapshot.text[:3000]}")
        else:
            print(f"OK {stem}: {expected}")
    if missing_files:
        print(f"MISSING files: {missing_files}")
    for failure in failures:
        print(f"FAIL {failure}")
    print(f"checked={checked}/{len(CASES)} failures={len(failures)} missing={len(missing_files)}")
    return 0 if not failures and not missing_files else 1


if __name__ == "__main__":
    raise SystemExit(main())
