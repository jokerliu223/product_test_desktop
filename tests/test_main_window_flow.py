"""开始测试前的 DTS 决策门测试

这条路径是「点开始测试」到「写 boot 分区 + 重启」之间唯一的闸门，
五个分支必须各有持久回归：取消 / 忽略 / 二次确认取消 / 确认写入 / 写 OEM 取消。
"""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtGui import QCloseEvent
from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow, _DtsProgressDialog
from app.models.result_store import ResultStore

TARGET = "bm1688_se9v1_16G"


class TestStartTestsGate(unittest.TestCase):
    SEAMS = ("_mismatch_asker", "_dts_ok_notifier", "_apply_confirmer",
             "_oem_confirmer", "_dts_apply_runner", "_dts_apply_reporter",
             "_oem_dialog_factory", "_oem_service_factory")

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._orig_seams = {n: getattr(MainWindow, n) for n in self.SEAMS}
        for name in self.SEAMS:
            setattr(MainWindow, name, None)

        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.win = MainWindow(result_store=ResultStore(self.db_path))
        self.win.result_store.set_setting("dts_target_SE9", TARGET)

        self.devices = [
            {"ip": "1.1.1.1", "dts_type": "bm1688_se9v1_8G",
             "chip_type": "bm1688", "ssh_ok": True},
        ]
        self.starts = []
        self.runs = []
        self.oem_calls = []
        self.dts_ok_calls = []
        self.win.device_scan.selected_ips = (
            lambda: [d["ip"] for d in self.devices])
        self.win.device_scan.selected_devices = lambda: list(self.devices)
        self.win.test_execution.start = (
            lambda *args, **kwargs: self.starts.append(args))

        def record_run(devices, target, ssh_cred):
            self.runs.append((list(devices), target, ssh_cred))
            return [{"ip": d["ip"], "ok": True, "msg": "",
                     "rebooted": True} for d in devices]

        MainWindow._dts_apply_runner = record_run
        MainWindow._dts_apply_reporter = lambda results: None
        # DTS 正常提示用真实模态框会阻塞；记录调用即可
        MainWindow._dts_ok_notifier = (
            lambda unknown: self.dts_ok_calls.append(list(unknown)))

    def tearDown(self):
        for name, value in self._orig_seams.items():
            setattr(MainWindow, name, value)
        self.win.close()
        os.unlink(self.db_path)

    # ---- 五个分支 ----

    def test_mismatch_cancel_writes_nothing(self):
        MainWindow._mismatch_asker = lambda mismatches, target: "cancel"
        self.win._start_tests([], False)
        self.assertEqual(self.starts, [])
        self.assertEqual(self.runs, [])

    def test_mismatch_ignore_starts_tests_without_writing(self):
        MainWindow._mismatch_asker = lambda mismatches, target: "ignore"
        self.win._start_tests([], False)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.runs, [])

    def test_apply_confirm_cancel_writes_nothing(self):
        MainWindow._mismatch_asker = lambda mismatches, target: "apply"
        MainWindow._apply_confirmer = lambda mismatches, target: False
        self.win._start_tests([], False)
        self.assertEqual(self.runs, [])
        self.assertEqual(self.starts, [])

    def test_apply_confirmed_passes_full_device_dicts_and_skips_start(
            self):
        MainWindow._mismatch_asker = lambda mismatches, target: "apply"
        MainWindow._apply_confirmer = lambda mismatches, target: True
        self.win._start_tests([], False)

        self.assertEqual(self.starts, [])
        self.assertEqual(len(self.runs), 1)
        devices, target, _cred = self.runs[0]
        self.assertEqual(target, TARGET)
        self.assertEqual(devices[0]["ip"], "1.1.1.1")
        # 必须带真实芯片与 dts_type：worker 在芯片探测失败时要靠 dts_type 推导
        self.assertEqual(devices[0]["chip_type"], "bm1688")
        self.assertEqual(devices[0]["dts_type"], "bm1688_se9v1_8G")

    def test_write_oem_cancel_does_not_start(self):
        # 无 DTS 不一致，仅勾选写入OEM；操作员取消互斥告警则不得开始测试
        self.devices = [{"ip": "1.1.1.1", "dts_type": TARGET,
                         "chip_type": "bm1688", "ssh_ok": True}]
        MainWindow._oem_confirmer = (
            lambda target: self.oem_calls.append(target) or False)
        self.win._start_tests([], True)
        self.assertEqual(self.oem_calls, [TARGET])
        self.assertEqual(self.starts, [])
        self.assertEqual(self.runs, [])

    def test_oem_button_opens_dialog_with_scan_selection(self):
        opened = []

        class FakeDialog:
            def __init__(self, *args, **kwargs):
                opened.append((args, kwargs))

            def exec_(self):
                return 0

        MainWindow._oem_service_factory = lambda *args, **kwargs: "service"
        MainWindow._oem_dialog_factory = FakeDialog
        self.win._open_oem_burn()

        self.assertEqual(len(opened), 1)
        args, kwargs = opened[0]
        self.assertEqual(args[0], self.win.platform_combo.currentText())
        self.assertEqual(kwargs["current_ip"], "1.1.1.1")
        self.assertEqual(kwargs["service"], "service")

    def test_unknown_dts_warns_but_is_not_mismatch(self):
        # 当前 DTS 读不到（"?"）只提示，不得当成不一致弹窗或阻止测试
        self.devices = [{"ip": "1.1.1.1", "dts_type": "?",
                         "chip_type": "?", "ssh_ok": True}]
        MainWindow._mismatch_asker = (
            lambda *args: self.fail("读不到 DTS 不应判为不一致"))
        self.win._start_tests([], False)
        self.assertIn("无法读取 DTS",
                      self.win.status_bar.currentMessage())
        self.assertEqual(len(self.starts), 1)

    def test_oem_product_type_passed_to_execution_panel(self):
        # 写入OEM 时选中的产品类型/MODULE_TYPE/强制重烧必须一路传到执行面板
        self.devices = [{"ip": "1.1.1.1", "dts_type": TARGET,
                         "chip_type": "bm1688", "ssh_ok": True}]
        MainWindow._oem_confirmer = lambda target: True
        self.win._start_tests([], True, "0x01", "S64-A0-A3-10", True)

        self.assertEqual(len(self.starts), 1)
        self.assertTrue(self.starts[0][5])          # write_oem
        self.assertEqual(self.starts[0][6], "0x01")  # product_type
        self.assertEqual(self.starts[0][7], "S64-A0-A3-10")  # module_type
        self.assertTrue(self.starts[0][8])          # force_oem

    # ---- DTS 正常提示 ----

    def test_all_match_notifies_ok_and_starts(self):
        self.devices = [{"ip": "1.1.1.1", "dts_type": TARGET,
                         "chip_type": "bm1688", "ssh_ok": True}]
        self.win._start_tests([], False)
        self.assertEqual(self.dts_ok_calls, [[]])
        self.assertEqual(len(self.starts), 1)

    def test_unknown_dts_notifies_skipped_and_starts(self):
        self.devices = [{"ip": "1.1.1.1", "dts_type": "?",
                         "chip_type": "?", "ssh_ok": True}]
        self.win._start_tests([], False)
        self.assertEqual(self.dts_ok_calls, [["1.1.1.1"]])
        self.assertEqual(len(self.starts), 1)

    def test_mismatch_does_not_notify_ok(self):
        MainWindow._mismatch_asker = lambda mismatches, target: "ignore"
        self.win._start_tests([], False)
        self.assertEqual(self.dts_ok_calls, [])
        self.assertEqual(len(self.starts), 1)


class TestProgressDialogCloseGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_close_ignored_until_finished(self):
        dlg = _DtsProgressDialog("正在配置 DTS...", "取消", 0, 0)
        event = QCloseEvent()
        dlg.closeEvent(event)
        self.assertFalse(event.isAccepted())  # 写盘未完成，X/Alt+F4 必须无效

        dlg.finish()  # worker 结束
        event = QCloseEvent()
        dlg.closeEvent(event)
        self.assertTrue(event.isAccepted())


if __name__ == "__main__":
    unittest.main()
