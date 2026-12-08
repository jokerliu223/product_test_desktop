"""OEM 产品类型/号池烧录的 UI 与执行器接线测试

旧版「INI 模板 + 内存 memo」已由号池（SN/MAC reserve/burn）取代：
- 配置面板只选产品类型（SM13 额外填 MODULE_TYPE）；
- 执行器通过 OemService.allocate_and_burn 取下一对号并烧录；
- 本板已有 SN 时默认 SKIP，强制重烧才继续。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.models import test_executor as te

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SE13_DIR = os.path.join(ROOT, "platforms", "SE13")
SE9_DIR = os.path.join(ROOT, "platforms", "SE9")


class _FakeStore:
    def __init__(self, target=""):
        self._target = target

    def get_setting(self, key, default=""):
        return self._target


class FakeOemService:
    def __init__(self, existing=None, result=None):
        self.existing = dict(existing or {})
        self.result = dict(result or {"success": True, "message": "ok",
                                      "fields": []})
        self.calls = []

    def read_oem_from_ssh(self, _ssh):
        return dict(self.existing)

    def allocate_and_burn(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return dict(self.result)


def _make_thread(service, product_type="0x01", module_type="S64-A0-A3-10",
                 write_oem=True, force_oem=False):
    orig = te.ResultStore
    te.ResultStore = lambda: _FakeStore()
    try:
        return te.DutTestThread(
            "1.1.1.1", "SE13", SE13_DIR, [], {}, write_oem=write_oem,
            product_type=product_type, module_type=module_type,
            force_oem=force_oem, oem_service=service)
    finally:
        te.ResultStore = orig


class TestBurnOemHandler(unittest.TestCase):
    def _run(self, service, **kwargs):
        thread = _make_thread(service, **kwargs)
        thread.result_store = _FakeStore("cv84x6_se13v1_16G")
        results = []
        thread.case_result_signal.connect(
            lambda ip, case, res, detail, dur:
            results.append((case, res, detail)))
        ok = thread._handle_burn_oem("/data/SE13_test_files")
        return ok, service, results

    def test_existing_sn_skips_without_allocating(self):
        service = FakeOemService(existing={"sn0": "OLD"})
        ok, service, results = self._run(service)
        self.assertTrue(ok)
        self.assertEqual(service.calls, [])
        self.assertEqual(results, [("burn_oem", "skip", "本板已烧录")])

    def test_force_reburns_even_with_existing_sn(self):
        service = FakeOemService(existing={"sn0": "OLD"})
        ok, service, results = self._run(service, force_oem=True)
        self.assertTrue(ok)
        self.assertEqual(len(service.calls), 1)
        self.assertEqual(results, [("burn_oem", "pass", "")])

    def test_dts_target_and_product_type_are_passed(self):
        service = FakeOemService()
        _, service, _ = self._run(service)
        args, kwargs = service.calls[0]
        self.assertEqual(args[0], "1.1.1.1")
        self.assertEqual(args[1], "0x01")
        self.assertEqual(args[2], "S64-A0-A3-10")
        self.assertEqual(args[3], "cv84x6_se13v1_16G")
        self.assertEqual(kwargs["force"], False)
        # 复用执行器现有 SSH 连接，避免重复建连
        self.assertIn("ssh", kwargs["ssh_cred"])

    def test_failure_result_is_reported(self):
        service = FakeOemService(result={"success": False,
                                         "message": "号池为空"})
        ok, service, results = self._run(service)
        self.assertFalse(ok)
        self.assertEqual(results, [("burn_oem", "fail", "号池为空")])

    def test_already_burned_from_service_is_skip(self):
        service = FakeOemService(result={"success": False,
                                         "code": "already_burned",
                                         "message": "该设备已烧录过 SN"})
        ok, service, results = self._run(service)
        self.assertTrue(ok)
        self.assertEqual(results, [("burn_oem", "skip", "本板已烧录")])

    def test_missing_product_type_fails_without_allocating(self):
        service = FakeOemService()
        ok, service, results = self._run(service, product_type="")
        self.assertFalse(ok)
        self.assertEqual(service.calls, [])
        self.assertEqual(results, [("burn_oem", "fail", "未选择产品类型")])

    def test_write_oem_disabled_skips(self):
        service = FakeOemService()
        ok, service, results = self._run(service, write_oem=False)
        self.assertTrue(ok)
        self.assertEqual(service.calls, [])
        self.assertEqual(results, [("burn_oem", "skip", "未启用写入OEM")])


class TestOemConfigPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from app.widgets.test_config_panel import TestConfigPanel
        self.panel = TestConfigPanel()
        self.panel.set_platform("SE13", SE13_DIR)
        # 测试不得改写仓库里的 test_case_config.ini：拦掉落盘调用
        self.panel.config_svc.update_case_enabled = (
            lambda case_name, enabled: True)

    def test_product_types_come_from_rules(self):
        codes = [self.panel.oem_type_combo.itemData(i)
                 for i in range(self.panel.oem_type_combo.count())]
        self.assertEqual(codes, ["0x01", "0x16"])
        self.assertEqual(self.panel.product_type(), "0x01")
        self.assertEqual(self.panel.module_type(), "S64-A0-A3-10")
        # SE13 的 MODULE_TYPE 自动取自规则，不需要操作员填写
        self.assertTrue(self.panel.lbl_module.isHidden())

    def test_write_oem_enables_product_type_and_force(self):
        self.assertFalse(self.panel.oem_type_combo.isEnabled())
        self.panel.chk_write_oem.setChecked(True)
        self.assertTrue(self.panel.oem_type_combo.isEnabled())
        self.assertTrue(self.panel.chk_force_oem.isEnabled())

    def test_sm13_shows_editable_module_type(self):
        index = self.panel.oem_type_combo.findData("0x16")
        self.panel.oem_type_combo.setCurrentIndex(index)
        self.panel.chk_write_oem.setChecked(True)
        self.assertFalse(self.panel.lbl_module.isHidden())
        self.assertFalse(self.panel.module_edit.isHidden())
        self.assertTrue(self.panel.module_edit.isEnabled())
        self.panel.module_edit.setText("SM13-MOD")
        self.assertEqual(self.panel.module_type(), "SM13-MOD")

    def test_start_signal_carries_product_type_module_and_force(self):
        self.panel.chk_write_oem.setChecked(True)
        self.panel.chk_force_oem.setChecked(True)
        emitted = []
        self.panel.test_start_requested.connect(
            lambda cases, write, ptype, module, force:
            emitted.append((write, ptype, module, force)))
        self.panel._on_start()
        self.assertEqual(emitted, [(True, "0x01", "S64-A0-A3-10", True)])

    def test_platform_without_rules_has_no_product_types(self):
        self.panel.set_platform("SE9", SE9_DIR)
        self.assertEqual(self.panel.oem_type_combo.count(), 0)
        self.panel.chk_write_oem.setChecked(True)
        self.assertFalse(self.panel.oem_type_combo.isEnabled())
        self.assertEqual(self.panel.product_type(), "")


if __name__ == "__main__":
    unittest.main()
