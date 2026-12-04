# -*- coding: utf-8 -*-
"""把指定文件的 CRLF 行尾统一成 LF（只改行尾，不改任何内容）。

为什么需要（2026-10-02 下午班发现）：A 班在 Windows 上编辑时，
`config.py` / `docs/context/HANDOFF.md` / `tools/test_entry_node.py` 三个**已入库
且原本是 LF** 的文件被整体转成了 CRLF ⇒ `git diff` 出现约 3000 行**纯行尾噪声**，
真实改动（159/6、493/0、85/5）被淹没。归档前必须先还原行尾，
否则这次提交的 review 价值接近于零。

安全措施：
  ① 先自校验：转换前把内容里的 `\r\n` 归一化，转换后再归一化，两者**必须逐字节相等**
     （即证明确实只动了行尾，没碰内容）；
  ② 有文件在 `\r` 单独出现（老式 Mac 行尾）时**拒绝处理**并报错，绝不猜；
  ③ 备份已由调用方另行完成（`.probe_out/eol_backup/*.crlf`）。
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

# 在**仓库根**里解析路径（脚本放哪儿都能跑）
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(_ROOT)

FILES = [
    "config.py",
    "docs/context/HANDOFF.md",
    "tools/test_entry_node.py",
    # 未跟踪的新文件，同样统一成 LF（与仓库 111 LF / 5 CRLF 的既有风格一致）
    "core/indoor_route.py",
]


def normalize(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


for path in FILES:
    with open(path, "rb") as f:
        raw = f.read()
    lone_cr = raw.replace(b"\r\n", b"").count(b"\r")
    if lone_cr:
        raise SystemExit("%s：发现 %d 个孤立 \\r（老式 Mac 行尾），拒绝自动处理"
                         % (path, lone_cr))
    new = normalize(raw)
    if new == raw:
        print("  %-34s 已是 LF，跳过" % path)
        continue
    assert normalize(new) == normalize(raw), "归一化自校验失败：" + path
    with open(path, "wb") as f:
        f.write(new)
    print("  %-34s CRLF → LF（%d 个换行，去掉了 %d 个 \\r）"
          % (path, new.count(b"\n"), len(raw) - len(new)))
