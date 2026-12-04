"""在对局录制中打时间戳标记 —— 用来把"我在做什么"和帧对齐。

用法：
    python tools/mark.py "智者技能"                  # 用最新一次录制的目录
    python tools/mark.py "指引线出现" --tag newbie1
    python tools/mark.py "宝箱" t2

原理：在 shots/<tag>/ 下创建 MARK 文件，录制器下一 tick 读到后写入 marks.jsonl 并删除。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402


def latest_tag():
    root = config.SHOT_DIR
    if not os.path.isdir(root):
        return None
    dirs = [d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))]
    if not dirs:
        return None
    return max(dirs, key=lambda d: os.path.getmtime(os.path.join(root, d)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?", default="", help="标记文字")
    ap.add_argument("tag", nargs="?", default=None, help="录制 tag（可省略，自动取最新）")
    ap.add_argument("--list", action="store_true", help="列出所有录制目录")
    args = ap.parse_args()

    if args.list:
        root = config.SHOT_DIR
        if os.path.isdir(root):
            for d in sorted(os.listdir(root)):
                p = os.path.join(root, d)
                if os.path.isdir(p):
                    n = len([x for x in os.listdir(p) if x.endswith(".jpg")])
                    print(f"  {d}  ({n} 帧)")
        return 0

    tag = args.tag or latest_tag()
    if not tag:
        print("没有可用的录制目录（先跑 tools/record.py）")
        return 1
    d = os.path.join(config.SHOT_DIR, tag)
    if not os.path.isdir(d):
        print(f"目录不存在: {d}")
        return 1

    with open(os.path.join(d, "MARK"), "w", encoding="utf-8") as f:
        f.write(args.text or "mark")
    print(f"已打标记 [{tag}]: {args.text or 'mark'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
