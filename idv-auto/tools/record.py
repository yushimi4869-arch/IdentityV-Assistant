"""对局录制器：用户手动玩，本工具负责抓。

工作方式：
  - 按固定间隔抓帧（默认 0.8s），JPEG 存盘
  - 额外侦测"画面突变"（>阈值）时不等到下一个 tick 就加抓，避免漏掉技能/结算等瞬变
  - 每帧写一行 manifest.jsonl（序号/时间戳/文件/变化率）
  - ★ 2026-09-28 新增：**记录按键按下/松开**（keys.jsonl，`GetAsyncKeyState` 轮询，只读不注入）
    —— 路线规划阶段的硬需求：光有画面推不出"按了多久 W"，切不出航段。
    方向从**画面**里算（assist.cone_angle 视场锥），按键从**这里**拿，两者一合 = 完整航段。
  - 支持标记文件：外部创建 shots/<tag>/MARK（内容为文字）即写入一条 marks.jsonl 并删除该文件
    → 用户/AI 可以说"现在是智者技能"，标记一下，事后就能按时间戳对齐

用法：
    python tools/record.py --tag newbie1 --minutes 20
    python tools/mark.py "智者技能"            # 另一个终端打标记
    python tools/record.py --tag t --minutes 3 --interval 0.3   # 高帧率短录
    python tools/record.py --tag route1 --minutes 15 --no-keys  # 不录按键

输出（shots/<tag>/）：
    f_xxxxx.jpg / b_xxxxx.jpg   常规帧 / 画面突变加抓帧
    manifest.jsonl              帧表（序号/时间戳/文件/变化率）
    keys.jsonl                  ★按键表（t / iso / key / state=down|up）
    marks.jsonl                 热键/文件标记
    summary.json                汇总
"""
import argparse
import json
import os
import sys
import threading
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402
from core import capture, hotkey as hk          # noqa: E402



def diff_score(a, b):
    """下采样灰度差，返回变化比例（快，够用）。"""
    ga = cv2.cvtColor(cv2.resize(a, (240, 135)), cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(cv2.resize(b, (240, 135)), cv2.COLOR_BGR2GRAY)
    return float((cv2.absdiff(ga, gb) > 22).mean())


class _FrameFetcher(threading.Thread):
    """**独立线程**抓帧，主循环只读"最新帧 + 时间戳 + 序号"。

    为什么非这样不可（2026-09-28 真机踩到，损失一整局）：
        `nemu_capture_display` 是**无超时的阻塞 C 调用**。MuMu 渲染面一卡
        （推演开始 / 加载画面 / 分辨率变化…），它会**永久阻塞**：
        主循环静默冻死 —— 帧停在第 23 秒，而按键/热键是**另外的线程**，
        照样录到 11 分半（用户以为一直在录，实际画面全丢了）。
        而且 Ctrl+C 都杀不掉（信号要等下一个字节码边界，永远等不到）。
    → 抓帧挪进独立线程后，主循环就能**发现停滞并大声报出来**（`--stall-sec`）。
      ⚠️ 诚实说明：被卡住的那个线程**收不回来**（C 调用不可中断，只能泄漏着），
      但"知道它卡了"远好于"以为在录"。
    """

    def __init__(self, cap):
        super().__init__(daemon=True)
        self.cap = cap
        self._stop = threading.Event()
        self.lock = threading.Lock()
        self.frame, self.stamp, self.n, self.err = None, 0.0, 0, None

    def run(self):
        while not self._stop.is_set():
            try:
                f = self.cap.grab()
            except Exception as e:                      # noqa: BLE001
                with self.lock:
                    self.err = "%s: %s" % (type(e).__name__, e)
                time.sleep(0.5)
                continue
            with self.lock:
                self.frame, self.stamp, self.n, self.err = f, time.time(), self.n + 1, None

    def latest(self):
        with self.lock:
            return self.frame, self.stamp, self.n, self.err

    def stop(self):
        self._stop.set()


def _manifest_last_i(path):
    """已存 manifest 里的最大帧号（没有就 -1）。"""
    last = -1
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        last = max(last, int(json.loads(line).get("i", -1)))
                    except (json.JSONDecodeError, TypeError, ValueError):
                        pass
        except OSError:
            pass
    return last


def _pick_out_dir(tag, append):
    """决定本次写到哪个目录 —— **不许覆盖上一次的帧**。

    2026-09-28 真机踩到（损失一整局）：`save()` 的帧名是 `f_{idx:05d}.jpg`，
    而 `idx` **每次启动都从 0 重数**；manifest/keys 又是 **append 模式**。
    于是同一个 tag 跑第二次时：
      - 新帧**把上一次的同名帧原地覆盖**（老帧全灭，manifest 却还留着老记录 → 图文对不上）
      - `keys.jsonl` 里两段的 `t` 都从 0 起 → 单看 `t` 会以为是同一次录制
    本局实证：`route_0928/` 被 3 个进程写过，存活帧只剩最后一段（11:44:54 起 2044 帧），
    前两段（11:14 的 50 帧 + 11:15–11:44 的按键）**只剩 manifest/keys 的空壳**。

    策略：
      - 不给 `--append` 且判到该 tag 已有帧 → **另存为 `<tag>_r2` / `_r3` …**（打印出来，绝不静默）
      - 给 `--append` → 写回原目录，但**帧号从已有最大号往后接**（见调用处 `idx_base`）
    """
    out = os.path.join(config.SHOT_DIR, tag)
    if append:
        return out, 0
    n = 2
    while _manifest_last_i(os.path.join(out, "manifest.jsonl")) >= 0:
        cand = os.path.join(config.SHOT_DIR, "%s_r%d" % (tag, n))
        if _manifest_last_i(os.path.join(cand, "manifest.jsonl")) < 0:
            print("[record] ⚠️ %s/ 已经有录制 → 本次另存为 %s/（要续写原目录请加 --append）"
                  % (tag, os.path.basename(cand)))
            return cand, 0
        n += 1
    return out, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=time.strftime("run_%m%d_%H%M%S"))
    ap.add_argument("--minutes", type=float, default=20.0, help="最长录制时长（安全止损）")
    ap.add_argument("--interval", type=float, default=0.8, help="常规抓帧间隔（秒）")
    ap.add_argument("--boost", type=float, default=0.18, help="画面变化超过此比例时加抓")
    ap.add_argument("--boost-min-gap", type=float, default=0.25, help="加抓的最小间隔")
    ap.add_argument("--quality", type=int, default=90, help="JPEG 质量")
    ap.add_argument("--scale", type=float, default=1.0, help="保存前缩放（<1 省空间）")
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--max-mb", type=float, default=1200.0, help="占用上限，超过即停")
    ap.add_argument("--stall-sec", type=float, default=8.0,
                    help="抓帧多久没更新就告警（秒）。实测 MuMu 渲染面会卡住 IPC 抓帧，"
                         "主循环会被无超时的 C 调用冻死 → 见 _FrameFetcher")
    ap.add_argument("--stall-abort", type=float, default=90.0,
                    help="停滞超过这么久就停止录制（秒；0=永不停止，只告警）")
    ap.add_argument("--no-hotkeys", action="store_true", help="禁用全局热键标记")
    ap.add_argument("--append", action="store_true",
                    help="★ 续写已存在的 tag 目录（帧号自动接着上次，绝不覆盖）。"
                         "不给就自动另存为 <tag>_r2/_r3… —— 详见 _pick_out_dir")
    ap.add_argument("--no-keys", action="store_true",
                    help="不记录按键（默认记录 W/A/S/D/SHIFT/SPACE/CTRL/F/G/L/TAB → keys.jsonl）")
    ap.add_argument("--keys", default=None,
                    help="自定义要记的键（逗号分隔，默认 core.hotkey.ROUTE_KEYS）")
    ap.add_argument("--mark-keys", default=None,
                    help="自定义标记热键（逗号分隔 K=说明，如 'F4=开始撤离,F8=按下L'）；"
                         "不传则用 core.hotkey.DEFAULT_MAP")
    args = ap.parse_args()

    out, idx_base = _pick_out_dir(args.tag, args.append)
    args.tag = os.path.basename(out)
    if args.append:
        idx_base = _manifest_last_i(os.path.join(out, "manifest.jsonl")) + 1
    os.makedirs(out, exist_ok=True)
    manifest = os.path.join(out, "manifest.jsonl")
    marks = os.path.join(out, "marks.jsonl")
    mark_file = os.path.join(out, "MARK")
    if os.path.exists(mark_file):
        os.remove(mark_file)

    cap = None
    listener = None
    keylog = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"[record] 实例 {args.inst}（{cap.version}） {cap.width}x{cap.height}  "
              f"间隔 {args.interval}s  上限 {args.minutes}min")
        print(f"[record] 输出目录: {os.path.abspath(out)}")
        print(f"[record] 打标记: python tools/mark.py \"文字\" --tag {args.tag}")
        sys.stdout.flush()

        prev = cap.grab()
        t0 = time.time()

        # ★ 按键记录（2026-09-28）：与**同一 t0** 对齐，事后能和帧逐条对时间
        keys_path = os.path.join(out, "keys.jsonl")
        keys_lock = threading.Lock()
        n_key = 0

        def write_key(name, state, t_rel):
            nonlocal n_key
            with keys_lock:
                n_key += 1
                with open(keys_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": round(t_rel, 3),
                                        "iso": time.strftime("%H:%M:%S"),
                                        "key": name, "state": state},
                                       ensure_ascii=False) + "\n")

        if not args.no_keys:
            kk = args.keys.split(",") if args.keys else None
            kk = tuple(k.strip().upper() for k in kk if k.strip()) if kk else hk.ROUTE_KEYS
            hk.assert_no_conflict()          # 热键自检（与 MuMu 保留键冲突会直接报）
            keylog = hk.KeyLogger(write_key, keys=kk, t0=t0)
            keylog.start()
            print("[record] 按键记录已启用 —— " + "/".join(kk) + f" → keys.jsonl")
            sys.stdout.flush()

        deadline = t0 + args.minutes * 60
        n_tick = n_boost = n_mark = 0
        bytes_total = 0
        last_save = 0.0
        marks_lock = threading.Lock()

        def write_mark(text, src="file"):
            nonlocal n_mark
            with marks_lock:
                n_mark += 1
                with open(marks, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": round(time.time() - t0, 3),
                                        "iso": time.strftime("%H:%M:%S"),
                                        "text": text, "src": src,
                                        "frame_hint": idx_base + n_tick + n_boost},
                                       ensure_ascii=False) + "\n")
            print(f"[record] MARK({src}): {text}")
            sys.stdout.flush()

        listener = None
        if not args.no_hotkeys:
            mapping = hk.DEFAULT_MAP
            if args.mark_keys:
                mapping = {}
                for part in args.mark_keys.split(","):
                    part = part.strip()
                    if not part:
                        continue
                    k, _, v = part.partition("=")
                    mapping[k.strip().upper()] = v.strip() or k.strip()
                hk.assert_no_conflict(mapping)
            listener = hk.HotkeyListener(lambda n, l: write_mark(l, src=n),
                                         mapping=mapping)
            listener.start()
            print("[record] 热键标记已启用 —— " +
                  " | ".join(f"{k}={v}" for k, v in mapping.items()))
            sys.stdout.flush()

        def save(img, kind, diff):
            nonlocal bytes_total
            if args.scale != 1.0:
                img = cv2.resize(img, None, fx=args.scale, fy=args.scale,
                                 interpolation=cv2.INTER_AREA)
            idx = idx_base + n_tick + n_boost
            fn = f"{kind}_{idx:05d}.jpg"
            p = os.path.join(out, fn)
            ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
            if ok:
                enc.tofile(p)
                bytes_total += enc.size
            rec = {"i": idx, "kind": kind, "file": fn,
                   "t": round(time.time() - t0, 3),
                   "iso": time.strftime("%H:%M:%S"),
                   "diff": round(diff, 4)}
            with open(manifest, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        fetcher = _FrameFetcher(cap)
        fetcher.start()
        # 等第一帧（最多 5s）
        _t = time.time()
        while fetcher.latest()[0] is None and time.time() - _t < 5.0:
            time.sleep(0.05)
        prev, _, last_n, ferr = fetcher.latest()
        if prev is None:
            print(f"[record][FAIL] 5 秒抓不到第一帧（{ferr}）")
            return 1

        last_stall_log = 0.0
        stall_since = None
        last_save = time.time()          # 供下面的"存盘看门狗"用（别让 0.0 误触发）
        while time.time() < deadline and bytes_total < args.max_mb * 1024 * 1024:
            now = time.time()
            # 标记文件（供 tools/mark.py 或外部程序写入）
            if os.path.exists(mark_file):
                try:
                    with open(mark_file, "r", encoding="utf-8") as f:
                        txt = f.read().strip()
                    os.remove(mark_file)
                except OSError:
                    txt = ""
                if txt:
                    write_mark(txt, src="file")

            frame, stamp, n, err = fetcher.latest()
            if err and now - last_stall_log > 5.0:      # 抓帧报错（可恢复）
                last_stall_log = now
                print(f"[record] ⚠️ 抓帧异常：{err}")
                sys.stdout.flush()

            # ★ 存盘看门狗（2026-09-28 补）：**独立于抓帧线程的 n**。
            # 为什么非要独立：11:14 那一段实测"帧只落了 23 秒、进程却活了 30 分钟"
            # —— 说明"n 有没有涨"不足以证明"帧有没有落盘"，得直接盯 last_save。
            if now - last_save > max(args.stall_sec, 5.0) and now - last_stall_log > 5.0:
                last_stall_log = now
                print(f"[record] ⚠️⚠️ **{now - last_save:.0f}s 没存下任何帧**"
                      f"（抓帧 n={n}，上次 {last_n}）—— 画面在丢，别停手先看这个。")
                sys.stdout.flush()

            if n == last_n:
                # ★ 没有新帧 = **抓帧线程被卡住了**（见 _FrameFetcher 注释）
                if stall_since is None:
                    stall_since = now
                waited = now - stall_since
                if waited > args.stall_sec and now - last_stall_log > 5.0:
                    last_stall_log = now
                    print(f"[record] ⚠️⚠️ 抓帧**停滞 {waited:.0f}s**（停在帧 #{n}）—— "
                          f"MuMu 渲染面可能卡了（推演开始/加载画面/分辨率变化）。"
                          f"按键仍在记录（keys.jsonl 不受影响）。")
                    sys.stdout.flush()
                if args.stall_abort and waited > args.stall_abort:
                    print(f"[record] ✘ 停滞超过 {args.stall_abort:.0f}s → **停止录制**"
                          f"（画面已丢，别再浪费用户这一局；按键已存 keys.jsonl）")
                    sys.stdout.flush()
                    break
                time.sleep(0.05)
                continue
            if args.stall_abort and now - last_save > args.stall_abort:
                print(f"[record] ✘ **{now - last_save:.0f}s 没落盘** → 停止录制"
                      f"（抓帧线程还在出帧、主循环却没存 —— 画面已丢）")
                sys.stdout.flush()
                break
            last_n, stall_since = n, None
            d = diff_score(prev, frame)
            prev = frame

            if now - last_save >= args.interval:
                n_tick += 1
                save(frame, "f", d)
                last_save = now
            elif d >= args.boost and now - last_save >= args.boost_min_gap:
                n_boost += 1
                save(frame, "b", d)
                last_save = now

            if (n_tick + n_boost) % 50 == 0 and (n_tick + n_boost) > 0:
                el = now - t0
                print(f"[record] {el:6.0f}s  帧 {n_tick}+{n_boost}  "
                      f"{bytes_total / 1048576:.1f}MB")
                sys.stdout.flush()

            nxt = last_save + (args.boost_min_gap if d >= args.boost else args.interval)
            sleep = nxt - time.time()
            if sleep > 0:
                time.sleep(min(sleep, 0.05))
        fetcher.stop()

        el = time.time() - t0
        summary = {
            "tag": args.tag, "seconds": round(el, 1),
            "tick_frames": n_tick, "boost_frames": n_boost, "marks": n_mark,
            "key_events": n_key,
            "mb": round(bytes_total / 1048576, 2),
            "resolution": f"{cap.width}x{cap.height}", "instance": args.inst,
            "version": cap.version,
        }
        with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"[record] 结束：{el:.0f}s，常规 {n_tick} + 加抓 {n_boost} 帧，"
              f"标记 {n_mark}，按键事件 {n_key}，共 {summary['mb']}MB")
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print("\n[record] 手动中断")
        return 0
    except Exception as e:
        print(f"[record][FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        for t in (listener, keylog):
            try:
                if t:
                    t.stop()
            except Exception:
                pass
        if cap:
            cap.close()


if __name__ == "__main__":
    sys.exit(main())
