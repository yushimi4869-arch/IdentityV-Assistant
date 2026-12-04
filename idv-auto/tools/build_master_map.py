# -*- coding: utf-8 -*-
"""厄运之女·新手：用真实全览帧构建主图的离线原型。

只读 PNG，不连接模拟器/PC、不发输入。几何层只估平移；对齐使用
「地板色块掩码 + 相位相关粗对齐 + ECC 精修」，不使用已被实测否决的 SIFT。

产物：
  maps/emo_novice/f1_master.png           拼接图（未覆盖像素严格为 0）
  maps/emo_novice/f1_coverage.png         真实覆盖掩码
  maps/emo_novice/f1_master.json          坐标原点、逐帧变换与覆盖率
  maps/emo_novice/f1_alignment_report.json 留出帧重对齐残差（不是实机定位误差）

用法：
  py tools/build_master_map.py
  py tools/build_master_map.py --holdout 2 --reference map_overview.png
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config
from core.map_align import floor_mask

PANEL = (470, 60, 1520, 1000)
IMG_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


@dataclass
class Frame:
    name: str
    image: np.ndarray       # 面板大小，BGR
    mask: np.ndarray        # 面板大小，0/1 真实地板覆盖
    path: str = ""


@dataclass
class Transform:
    dx: float
    dy: float
    score: float
    method: str
    overlap: float

    def matrix(self):
        return np.float32([[1, 0, self.dx], [0, 1, self.dy]])

    def as_dict(self):
        return dict(dx=round(float(self.dx), 4), dy=round(float(self.dy), 4),
                    score=round(float(self.score), 5), method=self.method,
                    overlap=round(float(self.overlap), 5))


@dataclass
class Mosaic:
    image: np.ndarray
    coverage: np.ndarray
    walkable: np.ndarray
    origin: tuple[int, int]
    reference: str
    transforms: dict[str, Transform]
    reference_mask: np.ndarray
    source_count: int


def _mask_quality(ref, aligned):
    a, b = (ref > 0), (aligned > 0)
    inter = int(np.logical_and(a, b).sum())
    union = int(np.logical_or(a, b).sum())
    denom = min(int(a.sum()), int(b.sum()))
    containment = inter / max(denom, 1)
    iou = inter / max(union, 1)
    # containment 容许「这帧只探明了主图的一块」；IoU 防止小碎块乱贴也得高分。
    score = 0.7 * containment + 0.3 * iou
    return float(score), float(containment), float(iou)


def warp_to_reference(image, transform):
    """把 moving 帧按 estimate_translation 的结果贴回 reference 坐标系。"""
    h, w = image.shape[:2]
    # Transform.dx/dy 是「内容需要移动的位移」。OpenCV 默认后向采样已经
    # 按这个方向工作；再加 WARP_INVERSE_MAP 会把平移反向做第二次。
    flags = cv2.INTER_LINEAR
    if image.ndim == 2:
        flags = cv2.INTER_NEAREST
    return cv2.warpAffine(image, transform.matrix(), (w, h), flags=flags,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def estimate_translation(reference, moving):
    """估 moving→reference 的平移，返回可交给 warp_to_reference 的 Transform。

    phaseCorrelate(reference, moving) 给的是 reference→moving 的位移，所以粗对齐
    初值必须取负；ECC 与最终 warpAffine 的默认后向采样使用同一约定。
    """
    ref = (reference > 0).astype(np.float32)
    mov = (moving > 0).astype(np.float32)
    if ref.shape != mov.shape:
        raise ValueError(f"掩码尺寸不一致: {ref.shape} vs {mov.shape}")
    if int(ref.sum()) < 50 or int(mov.sum()) < 50:
        raise ValueError("有效地板像素不足 50，拒绝猜平移")
    h, w = ref.shape
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    fa = cv2.GaussianBlur(ref, (0, 0), 3)
    fb = cv2.GaussianBlur(mov, (0, 0), 3)
    (sx, sy), response = cv2.phaseCorrelate(fa * win, fb * win)
    phase_t = Transform(-float(sx), -float(sy), float(response), "phase", 0.0)
    phase_aligned = warp_to_reference(moving, phase_t)
    phase_t.score, phase_t.overlap, _ = _mask_quality(ref, phase_aligned)

    warp = phase_t.matrix()
    best = phase_t
    try:
        cc, warp = cv2.findTransformECC(
            fa, fb, warp, cv2.MOTION_TRANSLATION,
            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 160, 1e-6), None, 5)
        ecc_t = Transform(float(warp[0, 2]), float(warp[1, 2]), float(cc), "phase+ecc", 0.0)
        ecc_aligned = warp_to_reference(moving, ecc_t)
        ecc_t.score, ecc_t.overlap, _ = _mask_quality(ref, ecc_aligned)
        # ECC 是局部优化；若精修反而破坏色块重叠，保留相位结果，不硬信 cc。
        if ecc_t.score >= best.score:
            best = ecc_t
    except cv2.error:
        pass
    return best


def build_mosaic(frames, reference=None):
    """把多帧贴到参考面板并平均真实覆盖区；返回未覆盖为 0 的主图。"""
    if not frames:
        raise ValueError("没有可用于拼接的帧")
    by_name = {f.name: f for f in frames}
    if len(by_name) != len(frames):
        raise ValueError("帧 name 必须唯一")
    if reference is None:
        reference = max(frames, key=lambda f: int((f.mask > 0).sum())).name
    if reference not in by_name:
        raise ValueError(f"参考帧不存在: {reference}")
    ref = by_name[reference]
    h, w = ref.mask.shape
    transforms, aligned = {}, []
    for frame in frames:
        if frame.mask.shape != (h, w) or frame.image.shape[:2] != (h, w):
            raise ValueError(f"{frame.name}: 图像/掩码尺寸必须与参考帧一致")
        if frame.name == reference:
            t = Transform(0.0, 0.0, 1.0, "identity", 1.0)
        else:
            t = estimate_translation(ref.mask, frame.mask)
        transforms[frame.name] = t
        am = (warp_to_reference(frame.mask, t) > 0).astype(np.uint8)
        ai = warp_to_reference(frame.image, t)
        # 只把地板附近的墙线/图例一并带上；远处黑雾不参与累加。
        valid = cv2.dilate(am, np.ones((5, 5), np.uint8), iterations=1)
        aligned.append((frame.name, ai, am, valid))

    x0, y0, x1, y1 = w, h, 0, 0
    for _name, _img, _am, valid in aligned:
        x, y, ww, hh = cv2.boundingRect(valid)
        if ww and hh:
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, x + ww), max(y1, y + hh)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("所有帧都没有真实覆盖，拒绝输出空白主图")

    cw, ch = x1 - x0, y1 - y0
    acc = np.zeros((ch, cw, 3), np.float32)
    weights = np.zeros((ch, cw), np.float32)
    walkable = np.zeros((ch, cw), np.uint8)
    reference_visual = None
    for name, img, am, valid in aligned:
        cropped_valid = valid[y0:y1, x0:x1]
        walkable |= (am[y0:y1, x0:x1] > 0).astype(np.uint8)
        if name == reference:
            reference_visual = (img[y0:y1, x0:x1], cropped_valid > 0)
            continue
        v = cropped_valid.astype(np.float32)
        acc += img[y0:y1, x0:x1].astype(np.float32) * v[..., None]
        weights += v
    image = np.zeros_like(acc, dtype=np.uint8)
    averaged = weights > 0
    image[averaged] = np.clip(acc[averaged] / weights[averaged, None], 0, 255).astype(np.uint8)
    if reference_visual is not None:
        ref_image, ref_valid = reference_visual
        image[ref_valid] = ref_image[ref_valid]
        known = averaged | ref_valid
    else:
        known = averaged
    image[~known] = 0
    coverage = known.astype(np.uint8)
    reference_mask = np.zeros((h, w), np.uint8)
    reference_mask[y0:y1, x0:x1] = walkable
    return Mosaic(image=image, coverage=coverage, walkable=walkable, origin=(x0, y0),
                  reference=reference, transforms=transforms,
                  reference_mask=reference_mask, source_count=len(frames))


def read_image(path):
    data = np.fromfile(str(path), dtype=np.uint8)
    if not data.size:
        raise ValueError(f"空图片: {path}")
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"图片解码失败: {path}")
    return image


def load_frame(path, expected_view="fullview"):
    from core.hud import MapReader
    image = read_image(path)
    if image.shape[:2] != (1080, 1920):
        raise ValueError(f"{Path(path).name}: 需要 1920×1080，实际 {image.shape[1]}×{image.shape[0]}")
    view = MapReader().read(image).get("view")
    if expected_view and view != expected_view:
        raise ValueError(f"{Path(path).name}: 视图 {view!r} ≠ {expected_view!r}，拒绝混入主图")
    x0, y0, x1, y1 = PANEL
    panel = image[y0:y1, x0:x1].copy()
    return Frame(name=Path(path).name, image=panel, mask=floor_mask(panel), path=str(path))


def discover_sources():
    sources = []
    screenshot_root = Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots"
    folders = [
        ROOT / "pngshots" / "map_f9",
        ROOT / "pngshots" / "regions",
        screenshot_root / "多次试验总结出的固定刷新点",
        screenshot_root / "随机箱子位置样本&总路线指引样本",
    ]
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            if path.suffix.lower() not in IMG_EXTS:
                continue
            if folder.name == "regions" and "全览" not in path.name:
                continue
            if folder.name == "多次试验总结出的固定刷新点" and "全览" not in path.name:
                continue
            if folder.name == "随机箱子位置样本&总路线指引样本":
                if "随机箱子样本" not in path.name and "全览模式" not in path.name:
                    continue
                if "路线指引" in path.name and "原图" not in path.name:
                    continue
            if "标注" in path.name or "标记" in path.name:
                continue  # 人工参考图可用来标点，不能把红绿数字烘进主图
            if "样本4" in path.name:
                continue  # 标定文档已证实是另一层/另一布局，不混入 f1
            sources.append(path)
    return sources


def split_train_holdout(frames, holdout_n, reference=None):
    """稳定切分训练/留出帧；指定参考帧时强制把它留在训练集。"""
    count = max(0, min(int(holdout_n), len(frames) - 3))
    if not count:
        return list(frames), []
    candidates = [f for f in frames if reference is None or f.name != reference]
    held_ids = {id(f) for f in candidates[-count:]}
    train = [f for f in frames if id(f) not in held_ids]
    held = [f for f in frames if id(f) in held_ids]
    return train, held


def evaluate_holdout(mosaic, frame):
    """返回留出帧的重对齐残差；这只是几何一致性，不冒充实机定位误差。"""
    t = estimate_translation(mosaic.reference_mask, frame.mask)
    aligned = warp_to_reference(frame.mask, t)
    residual = estimate_translation(mosaic.reference_mask, aligned)
    score, containment, iou = _mask_quality(mosaic.reference_mask, aligned)
    return dict(name=frame.name, transform=t.as_dict(),
                residual_px=round(float(np.hypot(residual.dx, residual.dy)), 4),
                score=round(score, 5), containment=round(containment, 5), iou=round(iou, 5))


def save_png(path, image):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, data = cv2.imencode(".png", image)
    if not ok:
        raise OSError(f"PNG 编码失败: {path}")
    data.tofile(str(path))


def save_mosaic_outputs(mosaic, output):
    """分别保存干净视觉、严格可走地板和真实观测覆盖，三者不得混用。"""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    save_png(output / "f1_master.png", mosaic.image)
    save_png(output / "f1_walkable.png", mosaic.walkable * 255)
    save_png(output / "f1_coverage.png", mosaic.coverage * 255)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", help="额外图片/目录；可重复")
    parser.add_argument("--output", default=str(ROOT / "maps" / "emo_novice"))
    parser.add_argument("--holdout", type=int, default=2)
    parser.add_argument("--reference", help="参考帧文件名（默认选真实覆盖最大者）")
    args = parser.parse_args(argv)

    paths = discover_sources()
    if args.source:
        for item in args.source:
            p = Path(item)
            if p.is_dir():
                paths.extend(x for x in sorted(p.iterdir()) if x.suffix.lower() in IMG_EXTS)
            else:
                paths.append(p)
    # 按路径去重，保持顺序稳定。
    paths = list(dict.fromkeys(str(Path(p).resolve()) for p in paths))
    frames, skipped = [], []
    for path in paths:
        try:
            frame = load_frame(path)
            if int(frame.mask.sum()) < 500:
                raise ValueError(f"地板像素不足 500（{int(frame.mask.sum())}）")
            frames.append(frame)
        except Exception as exc:
            skipped.append(dict(path=path, reason=str(exc)))
    if len(frames) < 3:
        raise RuntimeError(f"可用全览帧只有 {len(frames)}，至少需要 3；skipped={skipped}")

    train, held = split_train_holdout(frames, args.holdout, reference=args.reference)
    mosaic = build_mosaic(train, reference=args.reference)
    evaluations = [evaluate_holdout(mosaic, frame) for frame in held]

    out = Path(args.output)
    save_mosaic_outputs(mosaic, out)
    residuals = [row["residual_px"] for row in evaluations]
    metadata = dict(
        schema=2, map="厄运之女", difficulty="新手", floor="f1",
        reference=mosaic.reference, source_count=mosaic.source_count,
        panel=list(PANEL), canvas_origin_in_reference_panel=list(mosaic.origin),
        canvas_size=[int(mosaic.image.shape[1]), int(mosaic.image.shape[0])],
        scale=1.0, uncovered_value=0,
        coverage_pixels=int(mosaic.coverage.sum()),
        walkable_pixels=int(mosaic.walkable.sum()),
        walkable_ratio=round(float(mosaic.walkable.mean()), 6),
        coverage_ratio=round(float(mosaic.coverage.mean()), 6),
        transforms={name: t.as_dict() for name, t in mosaic.transforms.items()},
        train_frames=[f.name for f in train], holdout_frames=[f.name for f in held],
        skipped=skipped,
        note=("origin 是主图左上角在参考帧 MAP_PANEL 中的坐标；master=干净视觉，"
              "walkable=严格真实地板，coverage=地板附近真实观测像素；参考帧视觉优先。"),
        fog_suppress=bool(getattr(config, "MAP_ALIGN", {}).get("fog_suppress", True)),
    )
    (out / "f1_master.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    report = dict(
        metric="留出帧重对齐残差（几何一致性，不是实机玩家定位误差）",
        holdout=evaluations,
        residual_median_px=None if not residuals else round(float(np.median(residuals)), 4),
        residual_p95_px=None if not residuals else round(float(np.percentile(residuals, 95)), 4),
        skipped=skipped,
    )
    (out / "f1_alignment_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(dict(output=str(out), reference=mosaic.reference,
                          train=len(train), holdout=len(held), skipped=len(skipped),
                          coverage_ratio=metadata["coverage_ratio"],
                          residual_median_px=report["residual_median_px"],
                          residual_p95_px=report["residual_p95_px"]), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
