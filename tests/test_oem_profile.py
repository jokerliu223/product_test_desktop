"""OEM 配置模板机制测试

覆盖：模板发现与解析、DTS_TYPE 自动同步、UI 模板下拉框与信号，
以及执行器按模板逐项调用 burn_oem.sh <key> <value> 的编排。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.models import test_executor as te
from app.models.config_service import ConfigService

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLATFORMS = os.path.join(ROOT, "platforms")
SE13_DIR = os.path.join(PLATFORMS, "SE13")

EXPECTED_PAIRS = [
    ("PRODUCT_TYPE", "0x12"),
    ("MODULE_TYPE", "SE13"),
    ("VENDER", "SOPHGO"),
    ("DTS_TYPE", "cv84x6_se13v1_32G"),
    ("HW_VERSION", "V1"),
    ("PRODUCT", "SE13"),
    ("CHIP", "CV84X6"),
]


class TestOemConfigService(unittest.TestCase):
    def setUp(self):
        self.svc = ConfigService(SE13_DIR)

    def test_profiles(self):
        self.assertEqual(self.svc.get_oem_profiles(), ["SE13_default"])

    def test_pairs(self):
        self.assertEqual(self.svc.get_oem_pairs("SE13_default"),
                         EXPECTED_PAIRS)

    def test_missing_profile_or_platform(self):
        self.assertEqual(self.svc.get_oem_pairs("not_exist"), [])
        self.assertEqual(self.svc.get_oem_pairs(""), [])
        se9 = ConfigService(os.path.join(PLATFORMS, "SE9"))
        self.assertEqual(se9.get_oem_profiles(), [])


class TestBuildOemPairs(unittest.TestCase):
    def test_dts_type_overridden(self):
        pairs = [("PRODUCT_TYPE", "0x12"),
                 ("DTS_TYPE", "cv84x6_se13v1_32G"),
                 ("CHIP", "CV84X6")]
        out = te.build_oem_pairs(pairs, "cv84x6_se13v1_16G")
        self.assertEqual(out, [("PRODUCT_TYPE", "0x12"),
                               ("DTS_TYPE", "cv84x6_se13v1_16G"),
                               ("CHIP", "CV84X6")])

    def test_key_match_is_case_insensitive(self):
        out = te.build_oem_pairs([("dts_type", "old")], "new")
        self.assertEqual(out, [("dts_type", "new")])

    def test_no_target_keeps_template(self):
        pairs = [("DTS_TYPE", "cv84x6_se13v1_32G")]
        self.assertEqual(te.build_oem_pairs(pairs, ""), pairs)


class _FakeStore:
    def __init__(self, target=""):
        self._target = target

    def get_setting(self, key, default=""):
        return self._target


class _FakeRunner:
    def __init__(self, result="pass"):
        self.calls = []
        self.result = result

    def run_ssh(self, ssh, case_name, work_dir="", timeout=None,
                extra_args=""):
        self.calls.append((case_name, extra_args))
        return {"result": self.result, "output": "QA_PASS_OEM",
                "duration": 0.5}


class TestBurnOemHandler(unittest.TestCase):
    """执行器必须按模板逐项调用 burn_oem.sh，而不是无参调用"""

    def _make_thread(self):
        orig = te.ResultStore
        te.ResultStore = lambda: _FakeStore()
        try:
            thread = te.DutTestThread("1.1.1.1", "SE13", SE13_DIR, [], {})
        finally:
            te.ResultStore = orig
        return thread

    def test_runs_each_pair_with_args_and_dts_override(self):
        thread = self._make_thread()
        thread.write_oem = True
        thread.oem_profile = "SE13_default"
        thread.result_store = _FakeStore("cv84x6_se13v1_16G")
        runner = _FakeRunner()
        thread.runner = runner
        results = []
        thread.case_result_signal.connect(
            lambda ip, case, res, detail, dur:
            results.append((case, res, detail, dur)))

        self.assertTrue(thread._handle_burn_oem("/data/SE13_test_files"))

        expected = ["%s %s" % (k, v) for k, v in EXPECTED_PAIRS]
        expected[3] = "DTS_TYPE cv84x6_se13v1_16G"
        self.assertEqual([a for _, a in runner.calls], expected)
        self.assertTrue(all(c == "burn_oem" for c, _ in runner.calls))
        self.assertEqual(results, [("burn_oem", "pass", "", 3.5)])

    def test_missing_profile_fails_without_burning(self):
        thread = self._make_thread()
        thread.write_oem = True
        thread.oem_profile = ""
        runner = _FakeRunner()
        thread.runner = runner
        results = []
        thread.case_result_signal.connect(
            lambda ip, case, res, detail, dur:
            results.append((case, res, detail)))

        self.assertFalse(thread._handle_burn_oem("/data/SE13_test_files"))
        self.assertEqual(runner.calls, [])
        self.assertEqual(results, [("burn_oem", "fail", "未选择 OEM 配置模板")])


class TestOemCombo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_populates_and_emits_selected_profile(self):
        from app.widgets.test_config_panel import TestConfigPanel
        panel = TestConfigPanel()
        panel.set_platform("SE13", SE13_DIR)

        self.assertEqual(panel.oem_combo.count(), 1)
        self.assertEqual(panel.oem_combo.currentData(), "SE13_default")
        self.assertFalse(panel.oem_combo.isEnabled())  # 未勾选写入OEM

        panel.chk_write_oem.setChecked(True)
        self.assertTrue(panel.oem_combo.isEnabled())

        emitted = []
        panel.test_start_requested.connect(
            lambda cases, write_oem, profile:
            emitted.append((write_oem, profile)))
        panel._on_start()
        self.assertEqual(emitted, [(True, "SE13_default")])

        panel.chk_write_oem.setChecked(False)
        self.assertFalse(panel.oem_combo.isEnabled())

    def test_no_profiles_disables_combo(self):
        from app.widgets.test_config_panel import TestConfigPanel
        panel = TestConfigPanel()
        panel.set_platform("SE9", os.path.join(PLATFORMS, "SE9"))
        panel.chk_write_oem.setChecked(True)
        self.assertFalse(panel.oem_combo.isEnabled())
        self.assertEqual(panel.oem_combo.currentData(), None)


if __name__ == "__main__":
    unittest.main()
