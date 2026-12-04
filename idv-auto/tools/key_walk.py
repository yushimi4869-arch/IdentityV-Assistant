# -*- coding: utf-8 -*-
"""临时：按住某个键 N 秒（无脑小工具）。用完可删。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                # noqa: E402
from core import capture                     # noqa: E402
from core import input as idv_input          # noqa: E402


def main():
    sec = float(sys.argv[1])
    key = sys.argv[2] if len(sys.argv) > 2 else "w"
    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    print("按住 %r %.2fs" % (key, sec))
    inp.key_hold(key, sec)
    cap.close()
    print("done")


if __name__ == "__main__":
    main()
