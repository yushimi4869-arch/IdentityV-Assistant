"""`tools/label_tool.py` 的 UI 冒烟测试 —— 无头跑一遍「落标 → 打标 → 导出」全链路。

为什么留着它：标注页是用户给**真值**的唯一入口，它要是白屏 / 落标偏了，
用户会以为「我看错了」而不是「工具有 bug」，代价极高。改过 label_tool.py 就跑一次。

前置：先 `python tools/label_tool.py --dir pngshots/line_truth_raw --out logs/trial/_line_label.html`
注意：本机 playwright 没装 chromium，用 `channel="msedge"`（Windows 自带 Edge）。
"""
from playwright.sync_api import sync_playwright
import pathlib, json
url = pathlib.Path("logs/trial/_line_label.html").resolve().as_uri()
with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge")
    pg = b.new_page(viewport={"width": 1500, "height": 1000})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("console", lambda m: errs.append("console:"+m.text) if m.type == "error" else None)
    pg.goto(url); pg.wait_for_timeout(700)
    print("cards =", pg.locator(".card").count())
    c0 = pg.locator(".card").first
    print("card0 id =", c0.locator(".id").inner_text(), "| 检出框 svg rect =", c0.locator("svg rect").count())
    c0.locator(".wrap").click(position={"x": 300, "y": 180})
    pg.wait_for_timeout(150)
    print("落标后十字线 svg line =", c0.locator("svg line").count(), "| 文案:", c0.locator(".c").inner_text())
    c0.locator('button[data-l="yes"]').click(); pg.wait_for_timeout(150)
    print("状态:", c0.locator(".st").inner_text(), "| 进度:", pg.locator("#prog").inner_text())
    pg.locator(".card").nth(11).locator('button[data-l="no"]').click(); pg.wait_for_timeout(150)
    print("进度:", pg.locator("#prog").inner_text())
    pg.locator("#btnExp").click(); pg.wait_for_timeout(200)
    j = json.loads(pg.locator("#ta").input_value())
    print("导出 n =", j["n"], "| 已标 =", {k: v["label"] for k, v in j["frames"].items() if v["label"]})
    s12 = j["frames"]["s12"]
    print("s12 落标 px =", s12["pt_px"], "| 检测器 =", s12["detector"])
    print("s15 检测器 =", j["frames"]["s15"]["detector"])
    pg.screenshot(path="logs/trial/_label_page.png")
    print("页面错误 =", errs[:3] if errs else "无")
    b.close()
