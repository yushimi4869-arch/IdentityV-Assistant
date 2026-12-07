"""onnxruntime「CUDA 不可用」警告静音回归（b17b，2026-12-06）+ DirectML provider（b30）。

真机启动日志（`%LOCALAPPDATA%\\IdentityV-Assistant\\logs\\2026-12-06.jsonl` L1044，
由引擎 stderr 抬成**红色 error**）：

    UserWarning: Specified provider 'CUDAExecutionProvider' is not in available
    provider names. Available providers: 'AzureExecutionProvider, CPUExecutionProvider'

本机装的是 **CPU 版 onnxruntime** ⇒ 这条是预期内、零信息量（判断靠
`hud.cuda_available()` 的返回值，不靠日志）。旧过滤器只写了
"CUDAExecutionProvider is not avaiable"（还带拼写错误），匹配不到新文案
⇒ 每次启动仍漏红字，和真错误混在一起。

本套件钉三件事：
  ① 真实文案必须被 `_ORT_QUIET_PATTERNS` 匹配（否则等于没静音）；
  ② CPU 版 wheel 走 `cuda_available()` 的快速否定（不建 session、不刷警告）；
  ③ ★ 2026-12-07 b30：`DmlExecutionProvider`（onnxruntime-directml）成为一等
     GPU 后端 —— `dml_available()` 快速否定/正探针、`gpu_provider_available()`
     的 auto/cuda/dml/cpu 选择、`get_ocr()` 只传对应 provider 的开关、
     `ocr_providers()` 兼容 rapidocr 1.4.4 的 `text_det/text_rec/text_cls`。
"""
import pathlib
import re
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config                                    # noqa: E402
from core import hud                             # noqa: E402


class OcrCudaWarnTests(unittest.TestCase):
    def test_real_warning_is_matched(self):
        msg = ("Specified provider 'CUDAExecutionProvider' is not in available "
               "provider names.Available providers: 'AzureExecutionProvider, "
               "CPUExecutionProvider'")
        self.assertTrue(any(re.match(p, msg) for p in hud._ORT_QUIET_PATTERNS),
                        "真实文案没被静音表匹配：%s" % (hud._ORT_QUIET_PATTERNS,))

    def test_legacy_and_create_failure_still_matched(self):
        for msg in ("CUDAExecutionProvider is not avaiable in this build",
                    "Failed to create CUDAExecutionProvider. Please reference ..."):
            self.assertTrue(any(re.match(p, msg) for p in hud._ORT_QUIET_PATTERNS), msg)

    def test_cpu_wheel_short_circuits_without_session(self):
        try:
            import onnxruntime as ort
        except Exception as exc:                     # noqa: BLE001
            self.skipTest("没有 onnxruntime：%r" % (exc,))
        if "CUDAExecutionProvider" in ort.get_available_providers():
            self.skipTest("本机是 GPU 版 onnxruntime，快速否定不适用")
        hud._CUDA_PROBE = None
        self.assertFalse(hud.cuda_available(), "CPU 版 wheel 必须直接判 False")
        self.assertFalse(hud.cuda_available(), "第二次必须走缓存")


class FixB30DmlProviderTests(unittest.TestCase):
    """★ 2026-12-07 b30 P0-3：DirectML（`DmlExecutionProvider`）一等 GPU OCR 后端。

    IVA 引擎已切到 `onnxruntime-directml`（Windows 无 CUDA/cuDNN DLL 也能吃 GPU）；
    IDV-auto 与 IVA 同源共享 `core/hud.py`，必须同口径支持 DML：
      ① `dml_available()` 与 `cuda_available()` 同构（快速否定 + 真建 session 核验）；
      ② `gpu_provider_available()` 按 `config.OCR_GPU_PROVIDER` 选 cuda/dml/None；
      ③ `get_ocr()` 只把选中后端的 `use_*` 开关传给 RapidOCR，并按后端分缓存；
      ④ `ocr_providers()` 同时认旧版与 rapidocr 1.4.4（`text_det/text_rec/text_cls`）。
    """

    def setUp(self):
        hud._OCR_CACHE.clear()
        self._old_dml_probe = hud._DML_PROBE
        hud._DML_PROBE = None

    def tearDown(self):
        hud._OCR_CACHE.clear()
        hud._DML_PROBE = self._old_dml_probe

    # ------------------------------------------------------------ fake wheels
    @staticmethod
    def _fake_ort(providers, session_providers=None, fail=False):
        calls = {"sessions": [], "available": 0}

        class _Session:
            def __init__(self, _model, _opts, providers=None, **kw):
                if fail:
                    raise RuntimeError("dml session boom")
                calls["sessions"].append(list(providers or []))

            def get_providers(self):
                return list(session_providers if session_providers is not None
                            else providers)

        def _get_available():
            calls["available"] += 1
            return list(providers)

        ort = types.ModuleType("onnxruntime")
        ort.get_available_providers = _get_available
        ort.InferenceSession = _Session
        ort.SessionOptions = lambda: object()
        ort.set_default_logger_severity = lambda _lvl: None
        return ort, calls

    @staticmethod
    def _fake_rapidocr():
        rec = {}

        class _FakeRapidOCR:
            def __init__(self, **kw):
                rec["kw"] = dict(kw)

        mod = types.ModuleType("rapidocr_onnxruntime")
        mod.__file__ = str(pathlib.Path("fake") / "rapidocr_onnxruntime" / "__init__.py")
        mod.RapidOCR = _FakeRapidOCR
        return mod, rec

    # ------------------------------------------------------- dml_available
    def test_dml_fast_negate_skips_session_and_caches(self):
        """wheel 没编进 DmlExecutionProvider → 直接 False：零 session、第二次走缓存。"""
        ort, calls = self._fake_ort(["AzureExecutionProvider", "CPUExecutionProvider"])
        with mock.patch.dict(sys.modules, {"onnxruntime": ort}):
            self.assertFalse(hud.dml_available(), "无 DML provider 必须直接判 False")
            self.assertFalse(hud.dml_available(), "第二次必须走缓存")
        self.assertEqual(calls["sessions"], [], "快速否定绝不许建 session")
        self.assertEqual(calls["available"], 1, "缓存命中后不许再查 provider 列表")

    def test_dml_positive_probe_verifies_session_providers(self):
        """provider 列表里有 DML → 真建 session 并核验 `s.get_providers()`。"""
        ort, calls = self._fake_ort(["DmlExecutionProvider", "CPUExecutionProvider"])
        with mock.patch.dict(sys.modules, {"onnxruntime": ort}):
            self.assertTrue(hud.dml_available(model_path="dummy_det.onnx"),
                            "DML provider 可用必须判 True")
        self.assertEqual(calls["sessions"], [["DmlExecutionProvider"]],
                         "探针必须显式 requests DmlExecutionProvider")

    def test_dml_session_failure_reports_false(self):
        """有名字但建不起 session（DLL 缺失）→ False + 日志，绝不假装可用。"""
        logged = []
        ort, _calls = self._fake_ort(["DmlExecutionProvider"], fail=True)
        with mock.patch.dict(sys.modules, {"onnxruntime": ort}):
            self.assertFalse(hud.dml_available(model_path="dummy_det.onnx", log=logged.append))
        self.assertTrue(any("DML 探针失败" in s for s in logged), logged)

    def test_dml_session_reports_cpu_fallback_as_false(self):
        """session 建成功但实际 provider 回落 CPU（DML 被拒）→ 必须判 False。"""
        ort, calls = self._fake_ort(["DmlExecutionProvider"],
                                    session_providers=["CPUExecutionProvider"])
        with mock.patch.dict(sys.modules, {"onnxruntime": ort}):
            self.assertFalse(hud.dml_available(model_path="dummy_det.onnx"),
                             "s.get_providers() 里没有 DML 就不能判可用")
        self.assertEqual(len(calls["sessions"]), 1)

    # ------------------------------------------------- gpu_provider_available
    def test_gpu_provider_available_modes(self):
        """OCR_GPU_PROVIDER：cpu / cuda / dml / auto 四种选择严格按可用性。"""
        cases = [
            ("cpu", True, True, None),     # 显式 CPU：哪怕 CUDA/DML 都可用
            ("cuda", True, True, "cuda"),
            ("cuda", False, True, None),   # 指定 CUDA 但不可用 → 不偷偷换 DML
            ("dml", True, True, "dml"),
            ("dml", True, False, None),
            ("auto", True, True, "cuda"),  # auto：CUDA 优先
            ("auto", False, True, "dml"),  # CUDA 不可用 → DML 兜底
            ("auto", False, False, None),  # 都不可用 → CPU
        ]
        for choice, cuda_ok, dml_ok, want in cases:
            with mock.patch.object(config, "OCR_GPU_PROVIDER", choice), \
                    mock.patch.object(hud, "cuda_available",
                                      lambda log=None, _v=cuda_ok: _v), \
                    mock.patch.object(hud, "dml_available",
                                      lambda log=None, _v=dml_ok: _v):
                self.assertEqual(hud.gpu_provider_available(), want,
                                 "OCR_GPU_PROVIDER=%s cuda=%s dml=%s" % (choice, cuda_ok, dml_ok))

    def test_gpu_provider_available_defaults_to_auto_when_key_missing(self):
        with mock.patch.object(config, "OCR_GPU_PROVIDER", "auto"), \
                mock.patch.object(hud, "cuda_available", lambda log=None: False), \
                mock.patch.object(hud, "dml_available", lambda log=None: True):
            self.assertEqual(hud.gpu_provider_available(), "dml")
        self.assertEqual(str(getattr(config, "OCR_GPU_PROVIDER", "auto")), "auto")

    # ------------------------------------------------------------- get_ocr
    def test_get_ocr_passes_dml_kwargs_and_keys_cache_by_provider(self):
        """DML 生效 → 只传 det/cls/rec_use_dml；缓存 key 用 `(tuning, "dml")`。"""
        mod, rec = self._fake_rapidocr()
        with mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": mod}), \
                mock.patch.object(hud, "gpu_provider_available", lambda log=None: "dml"), \
                mock.patch.object(config, "OCR_USE_GPU", True):
            hud.get_ocr(hud.OCR_PANEL, use_gpu=True)
        kw = rec["kw"]
        self.assertTrue(kw.get("det_use_dml") and kw.get("cls_use_dml")
                        and kw.get("rec_use_dml"), kw)
        self.assertNotIn("det_use_cuda", kw, "DML 档绝不许同时传 CUDA 开关")
        self.assertIsNone(kw.get("det_model_path"))
        tkey = (tuple(sorted(hud.OCR_PANEL.items())), "dml")
        self.assertIn(tkey, hud._OCR_CACHE, "缓存 key 必须按生效 provider 区分")

    def test_get_ocr_cuda_kwargs_still_win_when_cuda_selected(self):
        mod, rec = self._fake_rapidocr()
        with mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": mod}), \
                mock.patch.object(hud, "gpu_provider_available", lambda log=None: "cuda"), \
                mock.patch.object(config, "OCR_USE_GPU", True):
            hud.get_ocr(hud.OCR_PANEL, use_gpu=True)
        kw = rec["kw"]
        self.assertTrue(kw.get("det_use_cuda") and kw.get("cls_use_cuda")
                        and kw.get("rec_use_cuda"), kw)
        self.assertNotIn("det_use_dml", kw)
        self.assertIn((tuple(sorted(hud.OCR_PANEL.items())), "cuda"), hud._OCR_CACHE)

    def test_get_ocr_cpu_paths_never_touch_provider_probe(self):
        """use_gpu=False（显式）或 config.OCR_USE_GPU=False ⇒ 纯 CPU，零 provider 探测。"""
        mod, rec = self._fake_rapidocr()

        def _boom(log=None):
            raise AssertionError("CPU 档绝不许探测 CUDA/DML")
        with mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": mod}), \
                mock.patch.object(hud, "gpu_provider_available", _boom):
            hud.get_ocr(hud.OCR_PANEL, use_gpu=False)
            with mock.patch.object(config, "OCR_USE_GPU", False):
                hud.get_ocr(hud.OCR_PANEL)          # use_gpu=None → 读 config=False
        kw = rec["kw"]
        for flag in ("det_use_cuda", "det_use_dml", "cls_use_cuda", "cls_use_dml",
                     "rec_use_cuda", "rec_use_dml"):
            self.assertNotIn(flag, kw, "CPU 档不许传任何 GPU 开关：%s" % (kw,))
        self.assertIn((tuple(sorted(hud.OCR_PANEL.items())), "cpu"), hud._OCR_CACHE)

    # -------------------------------------------------------- ocr_providers
    def test_ocr_providers_rapidocr_144_reports_dml_and_cuda(self):
        """1.4.4 的 `text_det/text_rec/text_cls`：DML / CUDA / CPU 必须逐项读出来。"""
        class _Node:
            def __init__(self, provs):
                self._p = list(provs)

            def get_providers(self):
                return list(self._p)

        modern = types.SimpleNamespace(
            text_det=_Node(["DmlExecutionProvider", "CPUExecutionProvider"]),
            text_rec=_Node(["CUDAExecutionProvider", "CPUExecutionProvider"]),
            text_cls=_Node(["CPUExecutionProvider"]))
        self.assertEqual(hud.ocr_providers(modern),
                         {"det": "DML", "rec": "CUDA", "cls": "CPU"})

    def test_ocr_providers_legacy_attribute_paths_still_work(self):
        """旧版 `text_detector.infer.session` / `text_recognizer.session.session` 路径不回归。"""
        class _Node:
            def __init__(self, provs):
                self._p = list(provs)

            def get_providers(self):
                return list(self._p)

        legacy = types.SimpleNamespace(
            text_detector=types.SimpleNamespace(
                infer=types.SimpleNamespace(session=_Node(["CUDAExecutionProvider"]))),
            text_recognizer=types.SimpleNamespace(
                session=types.SimpleNamespace(session=_Node(["CPUExecutionProvider"]))),
            text_classifier=None)
        self.assertEqual(hud.ocr_providers(legacy), {"det": "CUDA", "rec": "CPU"})
        self.assertEqual(hud.ocr_providers(object()), {},
                         "读不到 → 不列（不猜 provider）")

    # ------------------------------------------------- readers follow config
    def test_four_readers_default_use_gpu_none_and_honor_config(self):
        """`SubmitReader/SubmitButtonReader/PickupReader/BagFullReader` 默认跟随 config。"""
        for cls in (hud.SubmitReader, hud.SubmitButtonReader,
                    hud.PickupReader, hud.BagFullReader):
            self.assertIsNone(cls().use_gpu, "%s 默认必须 None（跟随 config.OCR_USE_GPU）" % cls.__name__)
            self.assertIs(cls(use_gpu=False).use_gpu, False,
                          "%s 显式 False 必须仍可强制 CPU（D006 回退口）" % cls.__name__)

        seen = []
        dummy = lambda _img: ([], 0.0)            # noqa: E731
        with mock.patch.object(hud, "get_ocr",
                               lambda tuning, use_gpu=None, log=None:
                               (seen.append((tuning, use_gpu)) or dummy)):
            hud.SubmitReader().ocr
            hud.SubmitButtonReader().ocr
            hud.PickupReader().ocr
            hud.BagFullReader().ocr
        self.assertEqual([g for _t, g in seen], [None, None, None, None],
                         "四个 reader 都必须把 use_gpu=None 交给 get_ocr（由 config 决定）")
        self.assertIs(config.OCR_USE_GPU, True, "生产总闸默认开（D006 可回退 False）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
