"""把无损样本帧打包成一个**可点击标注**的本地 HTML（给用户打真值标签用）。

为什么需要它（2026-09-28，D033 收尾）：
    用户口头说「线在中间偏左」我只能猜到 ±5%；而**重定 `GUIDE_BANDS` 缺的正是
    「线的真实像素颜色」**。让他**在线的最亮处点一下**，我就能直接读那个点的 HSV ——
    这是把「人的目视」变成「机器可用的真值」最短的一条路。

输出一个自包含 HTML（图内嵌 base64，无需服务器）：
    · 每帧一张卡：编号 / 时间 / 当前检测器框（红=gold 蓝=blue）
    · 点图上任意位置 → 落一个十字标（再点即移动）；显示**归一化坐标**和**原图像素坐标**
    · 每帧三个按钮：有线 / 没线 / 看不清
    · 顶部进度 + 「导出 JSON」→ 文本框 + 复制 + 下载
    · 状态存 localStorage，关掉浏览器不丢

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/label_tool.py --dir pngshots/line_truth_raw --out logs/trial/_line_label.html
    $PY tools/label_tool.py --dir pngshots/line_truth_raw --only s12,s20,s22 --out /tmp/x.html

⚠️ 图会被缩到 --maxw 宽再存成 JPEG（q=--q）内嵌 —— 体积换清晰度。
   要看 1:1 细线请配 `tools/guide_label_sheet.py` 出的原生大图。
"""
import argparse
import base64
import json
import os
import sys
import time

import cv2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, vision  # noqa: E402

IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp")

HTML = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>指引线真值标注</title>
<style>
 :root{--bg:#14161a;--card:#1d2026;--fg:#e8eaee;--dim:#8b93a1;--ok:#3ecf8e;--no:#ff6b6b;--un:#f0b429;}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif}
 header{position:sticky;top:0;z-index:9;background:#101317ee;backdrop-filter:blur(6px);
        padding:10px 16px;border-bottom:1px solid #2a2e37;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
 header b{font-size:15px}
 .pill{background:#242833;border-radius:999px;padding:3px 11px;font-size:13px;color:var(--dim)}
 .pill.on{color:var(--fg)}
 button{background:#2a2f3a;color:var(--fg);border:1px solid #3a4150;border-radius:7px;
        padding:5px 12px;font-size:13px;cursor:pointer;font-family:inherit}
 button:hover{background:#343b48}
 button.sel-yes{background:#14503a;border-color:#3ecf8e;color:#bff5dd}
 button.sel-no{background:#5a1f22;border-color:#ff6b6b;color:#ffd4d4}
 button.sel-un{background:#5a4410;border-color:#f0b429;color:#ffe9b8}
 #grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(520px,1fr));gap:14px;padding:14px}
 body.one #grid{grid-template-columns:1fr}
 .card{background:var(--card);border:1px solid #2a2e37;border-radius:10px;overflow:hidden}
 .hd{display:flex;gap:10px;align-items:center;padding:8px 11px;border-bottom:1px solid #262b34}
 .hd .id{font-weight:700;font-size:15px}
 .hd .t{color:var(--dim);font-size:12px}
 .hd .st{margin-left:auto;font-size:12px;color:var(--dim)}
 .wrap{position:relative;line-height:0;background:#000}
 .wrap img{width:100%;display:block}
 .wrap svg{position:absolute;inset:0;width:100%;height:100%}
 .ops{display:flex;gap:8px;align-items:center;padding:8px 11px;border-top:1px solid #262b34;flex-wrap:wrap}
 .ops .c{color:var(--dim);font-size:12px;margin-left:auto;font-variant-numeric:tabular-nums}
 #exp{display:none;padding:14px}
 #exp textarea{width:100%;height:260px;background:#0e1116;color:#cfe3ff;border:1px solid #333a46;
               border-radius:8px;padding:10px;font:12px/1.45 ui-monospace,Consolas,monospace}
 .hint{color:var(--dim);font-size:12.5px;padding:0 14px 8px}
</style></head><body class="one">
<header>
  <b>指引线真值标注</b>
  <span class="pill" id="prog">0 / 0 已标</span>
  <span class="pill">点图上<strong>线最亮处</strong>落标；再点即移动</span>
  <span class="pill">红框=gold 蓝框=blue（检测器当前输出）</span>
  <button id="btnCols">切 2 列</button>
  <button id="btnExp">导出 JSON</button>
  <button id="btnClr">清空</button>
</header>
<div class="hint" id="hint"></div>
<div id="grid"></div>
<div id="exp"><textarea id="ta" readonly></textarea>
  <div style="margin-top:8px;display:flex;gap:10px"><button id="btnCopy">复制</button>
  <button id="btnDl">下载 .json</button></div></div>
<script>
const FRAMES = __DATA__;
const KEY = "line_label_" + FRAMES.key;
/* 预览面板可能是 sandbox iframe，localStorage 会抛 SecurityError —— 必须兜住，
   否则 render() 整个挂掉、页面空白。存不了就退回内存态。 */
const mem = {};
const store = {
  get(){ try { return localStorage.getItem(KEY); } catch(e){ return mem[KEY] || null; } },
  set(v){ try { localStorage.setItem(KEY, v); } catch(e){ mem[KEY] = v; } }
};
let st = {};
try { st = JSON.parse(store.get() || "{}"); } catch(e){ st = {}; }
const save = () => store.set(JSON.stringify(st));

function pick(id, label){
  st[id] = st[id] || {};
  st[id].label = label;
  save(); render();
}
function setPt(id, nx, ny){
  st[id] = st[id] || {};
  st[id].pt = [ +nx.toFixed(4), +ny.toFixed(4) ];
  save(); render();
}

function render(){
  const g = document.getElementById("grid");
  g.innerHTML = "";
  let done = 0;
  FRAMES.items.forEach(f => {
    const s = st[f.id] || {};
    if (s.label) done++;
    const card = document.createElement("div");
    card.className = "card";
    const bx = f.box
      ? `<rect x="${f.box[0]}%" y="${f.box[1]}%" width="${f.box[2]}%" height="${f.box[3]}%"
               fill="none" stroke="${f.kind === "gold" ? "#ff4d4d" : "#4da3ff"}" stroke-width="2.5"
               vector-effect="non-scaling-stroke"/>` : "";
    const pt = s.pt
      ? `<line x1="${s.pt[0]*100-3}" y1="${s.pt[1]*100}" x2="${s.pt[0]*100+3}" y2="${s.pt[1]*100}" stroke="#3ecf8e" stroke-width="2" vector-effect="non-scaling-stroke"/>
         <line x1="${s.pt[0]*100}" y1="${s.pt[1]*100-3}" x2="${s.pt[0]*100}" y2="${s.pt[1]*100+3}" stroke="#3ecf8e" stroke-width="2" vector-effect="non-scaling-stroke"/>` : "";
    const px = s.pt ? `像素 (${Math.round(s.pt[0]*f.ow)}, ${Math.round(s.pt[1]*f.oh)})` : "未落标";
    card.innerHTML = `
      <div class="hd"><span class="id">${f.id}</span><span class="t">${f.t}</span>
        <span class="st">${s.label ? ({yes:"已标：有线",no:"已标：没线",unsure:"已标：看不清"})[s.label] : "未标"}</span></div>
      <div class="wrap"><img src="${f.img}">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none">${bx}${pt}</svg></div>
      <div class="ops">
        <button class="${s.label==="yes"?"sel-yes":""}" data-l="yes">有线</button>
        <button class="${s.label==="no"?"sel-no":""}" data-l="no">没线</button>
        <button class="${s.label==="unsure"?"sel-un":""}" data-l="unsure">看不清</button>
        <span class="c">${px}</span>
      </div>`;
    const wrap = card.querySelector(".wrap");
    wrap.addEventListener("click", e => {
      const r = wrap.getBoundingClientRect();
      setPt(f.id, Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
                 Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)));
    });
    card.querySelectorAll(".ops button").forEach(b =>
      b.addEventListener("click", () => pick(f.id, b.dataset.l)));
    g.appendChild(card);
  });
  document.getElementById("prog").textContent = `${done} / ${FRAMES.items.length} 已标`;
  document.getElementById("prog").className = "pill" + (done === FRAMES.items.length ? " on" : "");
}

function exportJSON(){
  const out = { dir: FRAMES.dir, built: FRAMES.built, n: FRAMES.items.length, frames: {} };
  FRAMES.items.forEach(f => {
    const s = st[f.id] || {};
    out.frames[f.id] = {
      file: f.name, label: s.label || null,
      pt_norm: s.pt || null,
      pt_px: s.pt ? [Math.round(s.pt[0]*f.ow), Math.round(s.pt[1]*f.oh)] : null,
      detector: f.box ? { kind: f.kind, box_px: [
        Math.round(f.box[0]*f.ow/100), Math.round(f.box[1]*f.oh/100),
        Math.round(f.box[2]*f.ow/100), Math.round(f.box[3]*f.oh/100) ] } : null
    };
  });
  return JSON.stringify(out, null, 2);
}
document.getElementById("btnExp").onclick = () => {
  document.getElementById("exp").style.display = "block";
  document.getElementById("ta").value = exportJSON();
  document.getElementById("exp").scrollIntoView({behavior:"smooth"});
};
/* confirm() 在 sandbox iframe 里可能被屏蔽 → 用「点两次」代替弹窗 */
let clrArm = 0;
document.getElementById("btnClr").onclick = () => {
  const b = document.getElementById("btnClr");
  const now = Date.now();
  if (now - clrArm > 4000) {
    clrArm = now; b.textContent = "再点一次清空";
    setTimeout(() => { b.textContent = "清空"; clrArm = 0; }, 4000);
    return;
  }
  st = {}; save(); render(); clrArm = 0; b.textContent = "清空";
};
document.getElementById("btnCopy").onclick = () => {
  const ta = document.getElementById("ta"); ta.select();
  try { document.execCommand("copy"); document.getElementById("hint").textContent = "已复制 ✓"; }
  catch(e){ document.getElementById("hint").textContent = "复制失败，请手动全选文本框内容"; }
};
document.getElementById("btnDl").onclick = () => {
  const b = new Blob([exportJSON()], {type:"application/json"});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(b); a.download = "line_labels.json"; a.click();
};
document.getElementById("btnCols").onclick = () => {
  document.body.classList.toggle("one");
  document.getElementById("btnCols").textContent =
    document.body.classList.contains("one") ? "切 2 列" : "切 1 列（放大）";
};
document.getElementById("hint").textContent =
  "提示：先判「有线/没线」；判有线时点一下线的最亮处（我给你读颜色）。"
  + "全部标完点右上「导出 JSON」，把文本框内容整段贴回来即可。";
render();
</script></body></html>
"""


def stem(p):
    return os.path.splitext(os.path.basename(p))[0].split("_")[0]


def pretty_time(name):
    """`s12_195804__MuMu-20260928-195803-848.png` → `19:58:04`"""
    import re
    m = re.search(r"_(\d{6})__", name)
    if not m:
        return ""
    t = m.group(1)
    return f"{t[0:2]}:{t[2:4]}:{t[4:6]}"


def list_imgs(d, only=None):
    fs = [os.path.join(d, f) for f in sorted(os.listdir(d))
          if f.lower().endswith(IMG_EXT)]
    fs = [f for f in fs if not os.path.basename(f).startswith("_")
          and os.path.basename(f) not in ("sheet.jpg", "sheet.png")]
    if only:
        keys = {k.strip() for k in only.split(",") if k.strip()}
        fs = [f for f in fs if stem(f) in keys]
    fs.sort(key=lambda f: (int(stem(f)[1:]) if stem(f)[1:].isdigit() else 10 ** 9))
    return fs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--only", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--maxw", type=int, default=1120, help="内嵌图的最大宽度")
    ap.add_argument("--q", type=int, default=88, help="内嵌 JPEG 质量")
    a = ap.parse_args()

    fs = list_imgs(a.dir, a.only)
    if not fs:
        print("没有帧")
        return 1

    items = []
    for p in fs:
        img = capture.imread_true(p)
        if img is None:
            print(f"  !! 读不出 {p}")
            continue
        oh, ow = img.shape[:2]
        # 检测器当前输出（真彩空间，取面积最大的那条）
        best = None
        for k in vision.GUIDE_BANDS:
            d = vision.trace_guide_line(img, k)
            if d.get("found") and (best is None or d["area"] > best[1]["area"]):
                best = (k, d)
        box = kind = None
        if best:
            kind, d = best
            x, y, w, h = d["box"]
            box = [x / ow * 100, y / oh * 100, w / ow * 100, h / oh * 100]
        dw = min(a.maxw, ow)
        dh = round(oh * dw / ow)
        small = cv2.resize(img, (dw, dh), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, a.q])
        b64 = base64.b64encode(buf.tobytes()).decode()
        items.append(dict(id=stem(p), name=os.path.basename(p), t=pretty_time(os.path.basename(p)),
                          ow=ow, oh=oh, box=box, kind=kind,
                          img="data:image/jpeg;base64," + b64))
        print(f"  {stem(p)}  {dw}x{dh}  "
              + (f"检出 {kind} box={[round(v) for v in box]}" if box else "无检出"))

    data = dict(key=os.path.abspath(a.dir).replace("\\", "/"), dir=a.dir,
                built=time.strftime("%Y-%m-%d %H:%M:%S"), items=items)
    html = HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html)
    mb = os.path.getsize(a.out) / 1e6
    print(f"\n{len(items)} 帧 → {os.path.abspath(a.out)}  ({mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
