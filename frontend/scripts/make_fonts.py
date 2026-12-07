"""从系统 Noto Sans SC 可变字体生成三档静态子集（300/400/700）。

用途：界面统一到思源黑体（Noto Sans SC 同源），避免每台机器字体不一致。
子集范围 = GB2312 全部汉字 + 源码里出现的字符 + 常用标点/拉丁。
运行：py -3.12 scripts/make_fonts.py
"""
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

SRC = Path(r"C:\Windows\Fonts\NotoSansSC-VF.ttf")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "public" / "fonts"
WEIGHTS = {300: "Light", 400: "Regular", 700: "Bold"}


def charset() -> set[int]:
    chars: set[str] = set()
    # GB2312 一、二级汉字 + 符号
    for hi in range(0xA1, 0xF8):
        for lo in range(0xA1, 0xFF):
            try:
                chars.add(bytes([hi, lo]).decode("gb2312"))
            except UnicodeDecodeError:
                continue
    # 源码实际用到的字符（含中英混排、箭头、破折号等）
    for pattern in ("*.tsx", "*.ts", "*.css", "*.html"):
        for path in list((ROOT / "src").rglob(pattern)) + list((ROOT / "index.html").parent.glob("index.html")):
            chars.update(path.read_text(encoding="utf-8", errors="ignore"))
    codes = {ord(ch) for ch in chars if ord(ch) >= 0x20}
    # 常用区块兜底
    for start, end in ((0x20, 0x7E), (0xA0, 0xFF), (0x2000, 0x206F), (0x3000, 0x303F), (0xFF00, 0xFFEF)):
        codes.update(range(start, end + 1))
    return codes


def main() -> None:
    codes = charset()
    OUT.mkdir(parents=True, exist_ok=True)
    for weight, name in WEIGHTS.items():
        font = TTFont(SRC)
        instantiateVariableFont(font, {"wght": weight}, inplace=True)
        options = subset.Options()
        options.set(layout_features="*", name_IDs="*", notdef_outline=True, recalc_bounds=True)
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(unicodes=codes)
        subsetter.subset(font)
        font.flavor = "woff2"
        target = OUT / f"SourceHanSansSC-{name}.woff2"
        font.save(target)
        print(f"{target.name}: {target.stat().st_size / 1024 / 1024:.2f} MB, {len(codes)} codepoints")


if __name__ == "__main__":
    main()
