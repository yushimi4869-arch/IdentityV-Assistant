"""同帧定位室外地图。入口 4 已由用户确认；喷泉只用作配准锚。

输入为 1920x1080 真彩 BGR。世界图幅会在两次开图之间平移，所以目标
始终由当前帧的两个独立锚估出，不复用上一次开图的屏幕坐标。
模板来自 logs/wasd_map_gt/01_prep_no_player.png，原图保持不变。

── ★★ 「接近门时的定位悬崖」（2026-09-30 真机事故）──────────────────
本模块原先的致命形状：`read()` 在**第一个不达标的锚**处就 `return`，
于是**另一个活得好好的锚根本没人问**。

真机怎么撞上的（run 2，`logs/run_full2.log` 14:45:45）：
  · 地图上「玩家标记」是一个**金黄圆盘 + 一片视野扇形**，扇形从圆盘朝
    人物**面朝的方向**伸出约 100~150px；
  · 节点 1 的终点在**东边**，角色一路按 `w`（= 地图 x+）走过去 ⇒ **扇形正对着门**；
  · 而"右墙双门形"这个锚**恰好就在门的那个位置**上
    ⇒ 越靠近终点，扇形越压在它上面 ⇒ 模板响应一路掉：
         x+0 → 0.973 ｜ x+80 → 0.941 ｜ **x+90 → 0.876 ★跌破 0.90**
    （合成实验 `logs/_mapref/anchors_independent.txt`，用真机帧搬动标记块）
  · 真机读数 0.888 / 0.869 与合成值同量级 ⇒ 成因确认；
  · 于是节点在**离门外 45px** 处判"同帧入口定位失败"，白跑一趟。

**关键事实：同帧里"喷泉上弧定位锚"恒为 0.935**（它在西侧，扇形够不着）。
⇒ 活锚一直都在，只是被短路逻辑挡住了。

修法 = 把"本次开图内已经验过的平移量"（`pin`）传进来，由**存活锚**交叉校验后沿用：
  · `pin` **只能**由严格双锚一致建立 ⇒ 它本身是真验过的，不是猜的；
  · 沿用前**必须**有活锚独立点头（与 `pin` 差 ≤ `anchor_agree_px`）；
  · 活锚没点头 → **仍然失败**（视窗真动过就得重定位，不许沿用）。
⚠️ `pin` 的生命周期 = **一次开图**：关图/重开图立刻作废（视窗平移就发生在
   两次开图之间，见 `core/node_nav.py` 顶部 ②④ 的实测）。
"""
import os

import cv2
import numpy as np

import config


class MapLandmarkReader:
    def __init__(self, cfg=None, root=None):
        self.cfg = dict(cfg or getattr(config, "ENTRY_NODE", {}) or {})
        self.root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._templates = None

    def _load(self):
        if self._templates is None:
            out = []
            for anchor in self.cfg.get("anchors", ()):
                path = os.path.join(self.root, anchor["template"])
                template = cv2.imdecode(np.fromfile(path, dtype=np.uint8),
                                        cv2.IMREAD_GRAYSCALE)
                if template is None or template.size == 0:
                    raise ValueError("地标模板无法解码：" + path)
                out.append((dict(anchor), template))
            self._templates = out
        return self._templates

    def _solo_margin(self, spec):
        """该锚能否单独定位所需的最小"峰−次峰"；`None` ⇒ 永不允许单独定位。

        ⚠️ 默认 `None`（**禁止**）：本项目明令「不得按单个锚猜目标」，只有实测
           证明"正负样本 margin 完全不重叠"的锚才配拿到授权（见 config 注释）。
        """
        if not spec.get("solo_margin"):
            return None
        return float(spec["solo_margin"])

    @staticmethod
    def _peak_margin(response, peak_pos, suppress=12):
        """`峰值 − 次峰`（次峰屏蔽峰值邻域 ±`suppress`px）= 这个峰有多"独特"。

        为什么要它、而不是直接用分数：2026-09-30 真机 frame_00045 上右墙锚**分低
        但峰位对**（0.548，argmax 仍是 (104,34)，与活锚喷泉的 (104,34) 一致）——
        "分数低"与"位置错"是两件事：遮挡降低的是响应幅度，不是峰的位置。
        ⇒ 想判断"这个峰可不可信"，要看它**比背景/旁峰高出多少**。
        """
        m = response.copy()
        y0, y1 = max(0, peak_pos[0] - suppress), peak_pos[0] + suppress + 1
        x0, x1 = max(0, peak_pos[1] - suppress), peak_pos[1] + suppress + 1
        m[y0:y1, x0:x1] = -1.0
        return float(response[peak_pos]) - float(m.max())

    def read(self, frame, map_view=None, pin=None):
        """返回 found/offset/target/anchors；两锚不一致时不提供目标。

        map_view 可传本帧 MapReader.read 的结果，减少重复跑地图 UI 闸。
        center/target 都是全帧绝对屏幕像素，y 向下为正。

        `pin` = **本次开图内已经验过的平移量**（`(dx, dy)` 或 None）。
        ⚠️⚠️ **2026-09-30 真机事故的修法**（成因见本文件顶部那段"接近门时定位悬崖"）：
           `read()` 原实现在**第一个不达标的锚**处就 return ⇒ 只要那个锚失败，
           整次定位就失败 —— 哪怕**另一个锚仍然好得很**。
           真机上正好撞上：人物**自己的视野扇形**从黄盘朝他面朝的方向伸出 ~100px，
           而终点就在那个方向上 ⇒ 越靠近门、扇形越压在"右墙双门形"上
           ⇒ 响应 0.973 → 0.941 → **0.876 < 0.90** ⇒ 节点在离门外 45px 处判失败。
           实测（合成实验 `logs/_mapref/anchors_independent.txt`）：同一帧里
           **喷泉锚恒为 0.935**（它在西侧，扇形够不着）—— 活锚一直都在，只是没人问它。
        ⇒ 传了 `pin` 时：**任一锚**响应达标**且**与 pin 一致 ⇒ 沿用 pin 继续闭环。
          这不是"放宽阈值"，而是**把证据用在正确的地方**：
            · pin **只能**由严格双锚一致（下面路径①）建立 ⇒ 它本身是真验过的；
            · 沿用时要有一个**独立的活锚**点头 ⇒ 不是盲信上一次的读数；
            · 活锚**没有**同意 ⇒ 仍然失败（视窗真动了就必须重来，不许猜）。
        `pin=None` 时行为与原实现**逐字节相同**（D006 灰度可回退）。
        """
        out = dict(found=False, offset=None, target=None, anchors=[], reason="",
                   pinned=False, solo=False)
        if frame is None or frame.shape[:2] != (1080, 1920):
            out["reason"] = "入口地图仅标定 1920x1080 真彩帧"
            return out
        if map_view is None:
            from .hud import MapReader
            map_view = {"found": MapReader().is_open(frame)}
        if not (map_view or {}).get("found"):
            out["reason"] = "地图 UI 未确认打开"
            return out
        try:
            templates = self._load()
        except (OSError, ValueError, cv2.error) as exc:
            out["reason"] = "地图地标不可用：%s" % exc
            return out
        if len(templates) < 2:
            out["reason"] = "必须配置至少两个独立地图锚"
            return out
        x1, y1, x2, y2 = self.cfg.get("landmark_roi", (590, 130, 1660, 940))
        gray = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        offsets = []
        first_fail = ""
        # ★★ 2026-09-30 真机（第 6 局）：**单锚唯一性闸**的开关。
        #   关掉 ⇒ 与本次改动前**逐字节相同**（第一个不达标的锚处短路，D006）。
        #   打开 ⇒ 全扫描，再由"峰的唯一性"决定能否让**一个**达标锚单独定位。
        solo_on = bool(self.cfg.get("solo_anchor_enabled", False))
        solo_ok = []          # 有资格单独定位的锚（name, offset, margin）
        for spec, template in templates:
            if template.shape[0] > gray.shape[0] or template.shape[1] > gray.shape[1]:
                out["reason"] = "地标模板大于搜索区域"
                return out
            response = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
            peak_pos = np.unravel_index(int(response.argmax()), response.shape)
            score = float(response[peak_pos])
            px, py = int(peak_pos[1]) + x1, int(peak_pos[0]) + y1
            bx, by = spec["base_xy"]
            offset = (px - bx, py - by)
            margin = self._peak_margin(response, peak_pos)
            hit = dict(name=spec["name"], score=score,
                       threshold=float(spec["threshold"]), top_left=(px, py),
                       offset=offset, margin=margin,
                       solo_margin=self._solo_margin(spec))
            out["anchors"].append(hit)
            if not np.isfinite(score) or score < hit["threshold"]:
                # ⚠️ 既没带 pin、又没开单锚闸 ⇒ **必须**保持原样：在第一个不达标的锚
                #    处短路（这是引入本特性前的既有行为，D006 要求逐字节相同）。
                if pin is None and not solo_on:
                    out["reason"] = "%s 响应 %.3f < %.3f" % (
                        hit["name"], hit["score"], hit["threshold"])
                    return out
                # 否则**继续评估后面的锚**（活锚可能还有）——只记下第一条失败原因。
                if not first_fail:
                    first_fail = "%s 响应 %.3f < %.3f" % (
                        hit["name"], hit["score"], hit["threshold"])
                continue
            offsets.append(offset)
            sm = hit["solo_margin"]
            if sm is not None and np.isfinite(margin) and margin >= float(sm):
                solo_ok.append((hit["name"], offset, margin, float(sm)))
        tolerance = float(self.cfg.get("anchor_agree_px", 3.0))
        for a in offsets:
            for b in offsets:
                if max(abs(a[0] - b[0]), abs(a[1] - b[1])) > tolerance:
                    out["reason"] = "双锚平移不一致（不得按单个锚猜目标）"
                    return out
        bx, by = self.cfg["gate_outside_base"]
        if first_fail:
            # ★★ 2026-09-30 真机（第 6 局）：**单锚唯一性闸**。
            #   形状：门外最后一步，右墙锚被玩家自己的视野扇形压到 0.548（喷泉仍 0.951）
            #   ⇒ 越靠近门越必然发生（结构性）。此时若还要求"两个锚都达标"，节点在
            #     门外永远定位不了 ⇒ 逼近 3 次全 `steps=0`。
            #   这里允许**一个**达标且**峰足够独特**的锚单独定位（逐锚授权，
            #   `solo_margin` 只给实测正负样本完全不重叠的锚；见 config 注释）。
            #   ⚠️ 仍然**不是猜**：offset 由**本帧**这个锚自己算出来；`solo=True` 标记
            #      出来，调用方据此决定要不要降低步伐速度/不许自我刷新 pin。
            if pin is None and solo_on and solo_ok:
                name, offset, margin, need = solo_ok[0]
                dx, dy = float(offset[0]), float(offset[1])
                target = (float(bx) + dx, float(by) + dy)
                if not (x1 <= target[0] < x2 and y1 <= target[1] < y2):
                    out["reason"] = "入口目标已移出本次标定搜索区域"
                    return out
                out.update(found=True, offset=(dx, dy), target=target, solo=True,
                           reason=("%s；但 %s 单锚唯一性达标（峰−次峰 %.3f ≥ %.2f）"
                                   "→ 本帧单锚定位（未沿用旧值）"
                                   % (first_fail, name, margin, need)))
                return out
            # 否则：**唯一**允许继续的情况 = 本次开图已经验过 pin，
            # 且**通过阈值的那些活锚**给出的 offset 与 pin 一致（独立点头）。
            if pin is None:
                out["reason"] = first_fail
                return out
            if not offsets:
                out["reason"] = first_fail + "；且无任何锚达标，不能沿用旧平移量"
                return out
            drift = max(max(abs(p[0] - float(pin[0])), abs(p[1] - float(pin[1])))
                        for p in offsets)
            if drift > tolerance:
                out["reason"] = ("%s；活锚平移量 %s 与已验证的 %s 差 %.1fpx > %.1fpx"
                                 "（视窗确实动过，必须重定位）"
                                 % (first_fail, offsets[0], tuple(pin), drift, tolerance))
                return out
            dx, dy = float(pin[0]), float(pin[1])
            target = (float(bx) + dx, float(by) + dy)
            if not (x1 <= target[0] < x2 and y1 <= target[1] < y2):
                out["reason"] = "入口目标已移出本次标定搜索区域"
                return out
            out.update(found=True, offset=(dx, dy), target=target, pinned=True,
                       reason=("%s；但本次开图已由双锚验证过平移量，且存活锚一致"
                               "（差 %.1fpx ≤ %.1fpx）→ 沿用" % (first_fail, drift, tolerance)))
            return out
        dx = float(np.median([p[0] for p in offsets]))
        dy = float(np.median([p[1] for p in offsets]))
        target = (float(bx) + dx, float(by) + dy)
        if not (x1 <= target[0] < x2 and y1 <= target[1] < y2):
            out["reason"] = "入口目标已移出本次标定搜索区域"
            return out
        out.update(found=True, offset=(dx, dy), target=target,
                   reason="双锚同帧平移一致")
        return out

    def probe_anchor(self, frame, name=None):
        """**单锚探针**：只回答「这个锚本帧在哪、响应多少、峰有多独特」。

        ★ 2026-12-20（b43）：给「相对定位的绝对再对齐」用 —— 相对模式（b42）不读
          任何装饰锚，但**每次开图首读需要一个绝对参考**把漂移的 base 拽回来；
          雪天版地图上「右墙双门形」这个**结构**锚仍然达标（12-19/12-20 真机日志里
          失败原因永远只报喷泉，而 `read()` 的 `first_fail` 取**配置顺序第一个**
          不达标的锚 ⇒ 右墙从未掉过阈值）。
        ⚠️ 本方法**不做任何证据链裁决**：双锚一致 / pin / solo 仍由 `read()` 独家负责，
           这里一个字都不改它。调用方（`core/entry_node.py`）自己加两道闸
           （响应阈值 + 峰−次峰下限、按锚反推的玩家 base 合法范围）。
        ⚠️ 不改 `read()` 的行为 ⇒ 现有回归一个都不会红。
        """
        out = dict(found=False, name=name, score=0.0, threshold=0.0, offset=None,
                   margin=0.0, top_left=None, reason="")
        if frame is None or frame.shape[:2] != (1080, 1920):
            out["reason"] = "入口地图仅标定 1920x1080 真彩帧"
            return out
        try:
            templates = self._load()
        except (OSError, ValueError, cv2.error) as exc:
            out["reason"] = "地标模板不可用：%s" % exc
            return out
        picked = None
        for spec, template in templates:
            if name is None or spec.get("name") == name:
                picked = (dict(spec), template)
                break
        if picked is None:
            out["reason"] = "未配置名为 %s 的锚" % name
            return out
        spec, template = picked
        x1, y1, x2, y2 = self.cfg.get("landmark_roi", (590, 130, 1660, 940))
        gray = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        if template.shape[0] > gray.shape[0] or template.shape[1] > gray.shape[1]:
            out["reason"] = "地标模板大于搜索区域"
            return out
        response = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
        peak_pos = np.unravel_index(int(response.argmax()), response.shape)
        score = float(response[peak_pos])
        px, py = int(peak_pos[1]) + x1, int(peak_pos[0]) + y1
        bx, by = spec["base_xy"]
        out.update(found=True, name=spec.get("name"), score=score,
                   threshold=float(spec["threshold"]), offset=(px - bx, py - by),
                   margin=self._peak_margin(response, peak_pos), top_left=(px, py),
                   reason="")
        return out

    def resolve(self, frame, map_view=None, base_point=None):
        """MapWalker 的动态 target 接口；找不到地标时返回 None。"""
        result = self.read(frame, map_view)
        if not result["found"]:
            return None
        if base_point is None:
            return result["target"]
        dx, dy = result["offset"]
        return float(base_point[0]) + dx, float(base_point[1]) + dy
