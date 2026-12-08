"""自动产测状态机与后台线程测试（不触网、不写盘）

覆盖：
- AutoTestController 串行状态机：无 DTS 目标 / 首台设备 / ready / rebooted /
  error / 测试完成冷却复测 / 忙碌时忽略后续设备 / stop；
- AutoScanWorker 停止响应与信号；
- AutoDtsWorker 用假 SSH 覆盖一致、写入成功、写入失败、读取失败、连接失败；
- 主窗口工具栏控件与配置面板公共取值。
"""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QApplication, QCheckBox, QPushButton

from app.main_window import MainWindow
from app.models.auto_runner import AutoDtsWorker, AutoScanWorker
from app.models.auto_runner import AutoTestController
from app.models.dts_manager import APPLY_SUCCESS_MARKER
from app.models.result_store import ResultStore
from app.widgets.device_scan_panel import DeviceScanPanel
from app.widgets.test_config_panel import TestConfigPanel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLATFORMS = os.path.join(ROOT, "platforms")
TARGET = "bm1688_se9v1_16G"


# ----------------------------------------------------------------------
# 假 worker：控制器工厂注入，不启动任何线程
# ----------------------------------------------------------------------

class FakeScanWorker(QObject):
    devices_signal = pyqtSignal(list)
    error_signal = pyqtSignal(str)

    instances = []

    def __init__(self):
        super().__init__()
        FakeScanWorker.instances.append(self)
        self.params = None
        self.interval = None
        self.started = False
        self.stopped = False

    def set_params(self, *args):
        self.params = args

    def set_interval(self, seconds=10):
        self.interval = seconds

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def wait(self, *args):
        return True


class FakeDtsWorker(QObject):
    ready_signal = pyqtSignal(str)
    rebooted_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str, str)

    instances = []

    def __init__(self, ip, ssh_cred, platform_name, target, device):
        super().__init__()
        FakeDtsWorker.instances.append(self)
        self.ip = ip
        self.ssh_cred = ssh_cred
        self.platform_name = platform_name
        self.target = target
        self.device = device
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def wait(self, *args):
        return True


class FakeSSH:
    """按命令内容返回固定结果，不产生真实网络访问"""

    def __init__(self, current=TARGET, connect_ok=True, apply_ok=True,
                 supports=True):
        self.current = current
        self.connect_ok = connect_ok
        self.apply_ok = apply_ok
        self.supports = supports
        self.connected = False
        self.closed = False
        self.commands = []

    def connect(self, ip, user, password, port=22):
        self.connected = self.connect_ok
        return self.connect_ok

    def close(self):
        self.closed = True

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        self.commands.append(cmd)
        if "id -u" in cmd:
            return "0\n", "", 0
        if "mmcblk0boot1" in cmd:
            if self.current:
                return self.current + "\n", "", 0
            return "", "read failed", 1
        if "OEMconfig" in cmd:
            return "", "not found", 1
        if "reboot" in cmd:
            return "", "", 0
        if "dts_tool" in cmd and "printf" in cmd:
            if self.apply_ok:
                return APPLY_SUCCESS_MARKER + "\n", "", 0
            return "", "write failed", 1
        if "dts_tool" in cmd:
            entry = TARGET if self.supports else "other_chip_other_group_8G"
            return ("Current DTS type: %s\n1) %s\n"
                    % (self.current or TARGET, entry)), "", 1
        return "", "", 0


class TestAutoTestController(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeScanWorker.instances = []
        FakeDtsWorker.instances = []
        self.ctrl = AutoTestController()
        self.ctrl._scan_worker_factory = FakeScanWorker
        self.ctrl._dts_worker_factory = FakeDtsWorker
        self.statuses = []
        self.tests = []
        self.need_dts = []
        self.stopped = []
        self.ctrl.status_signal.connect(self.statuses.append)
        self.ctrl.run_test_signal.connect(self.tests.append)
        self.ctrl.need_dts_signal.connect(lambda: self.need_dts.append(True))
        self.ctrl.stopped_signal.connect(lambda: self.stopped.append(True))

    def _start(self, target=TARGET):
        self.ctrl.set_platform("SE9", os.path.join(PLATFORMS, "SE9"), target)
        self.ctrl.set_enabled_cases(["eth_check"], False, "")
        self.ctrl.start(("192.168.1.1", "192.168.1.10",
                         "linaro", "linaro", 22))
        return FakeScanWorker.instances[-1]

    # ---- 无目标 ----

    def test_no_target_emits_need_dts_and_does_not_test(self):
        scan = self._start(target="")
        scan.devices_signal.emit([{"ip": "1.1.1.1", "ssh_ok": True}])

        self.assertEqual(self.need_dts, [True])
        self.assertEqual(FakeDtsWorker.instances, [])
        self.assertFalse(self.ctrl.is_busy())

    def test_no_target_need_dts_only_once(self):
        scan = self._start(target="")
        devices = [{"ip": "1.1.1.1", "ssh_ok": True}]
        scan.devices_signal.emit(devices)
        scan.devices_signal.emit(devices)
        self.assertEqual(self.need_dts, [True])

    # ---- 串行流程 ----

    def test_first_ssh_ok_device_starts_dts_worker_only(self):
        scan = self._start()
        scan.devices_signal.emit([
            {"ip": "1.1.1.1", "ssh_ok": False},
            {"ip": "2.2.2.2", "ssh_ok": True},
        ])

        self.assertEqual(len(FakeDtsWorker.instances), 1)
        worker = FakeDtsWorker.instances[0]
        self.assertEqual(worker.ip, "2.2.2.2")
        self.assertTrue(worker.started)
        self.assertTrue(self.ctrl.is_busy())

    def test_second_device_ignored_while_busy(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        scan.devices_signal.emit([{"ip": "3.3.3.3", "ssh_ok": True}])

        self.assertEqual(len(FakeDtsWorker.instances), 1)
        self.assertEqual(FakeDtsWorker.instances[0].ip, "2.2.2.2")

    def test_ready_requests_test_and_keeps_busy(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        FakeDtsWorker.instances[0].ready_signal.emit("2.2.2.2")

        self.assertEqual(self.tests, ["2.2.2.2"])
        self.assertTrue(self.ctrl.is_busy())
        # 测试进行中，新的扫描结果不得再启动第二台
        scan.devices_signal.emit([{"ip": "3.3.3.3", "ssh_ok": True}])
        self.assertEqual(len(FakeDtsWorker.instances), 1)

    def test_dts_error_clears_busy_and_retries_next_scan(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        FakeDtsWorker.instances[0].error_signal.emit("2.2.2.2", "写入失败")

        self.assertFalse(self.ctrl.is_busy())
        self.assertTrue(any("写入失败" in s for s in self.statuses))
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        self.assertEqual(len(FakeDtsWorker.instances), 2)

    def test_rebooted_clears_busy_and_waits_for_scan(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        FakeDtsWorker.instances[0].rebooted_signal.emit("2.2.2.2")

        self.assertFalse(self.ctrl.is_busy())
        self.assertTrue(any("等待设备重启" in s for s in self.statuses))
        # 冷却期间扫描结果被忽略
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        self.assertEqual(len(FakeDtsWorker.instances), 1)
        # 冷却结束后由下一轮扫描重新发现
        self.ctrl._on_cooldown_done()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        self.assertEqual(len(FakeDtsWorker.instances), 2)

    def test_test_finished_cooldown_repeats_same_device(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        FakeDtsWorker.instances[0].ready_signal.emit("2.2.2.2")
        self.assertEqual(self.tests, ["2.2.2.2"])

        self.ctrl.notify_test_finished()
        self.assertFalse(self.ctrl.is_busy())
        self.assertEqual(len(FakeDtsWorker.instances), 1)  # 冷却中

        self.ctrl._on_cooldown_done()
        self.assertEqual(len(FakeDtsWorker.instances), 2)
        self.assertEqual(FakeDtsWorker.instances[1].ip, "2.2.2.2")
        self.assertTrue(self.ctrl.is_busy())

    def test_stop_stops_scan_and_dts_workers(self):
        scan = self._start()
        scan.devices_signal.emit([{"ip": "2.2.2.2", "ssh_ok": True}])
        dts = FakeDtsWorker.instances[0]

        self.ctrl.stop()

        self.assertTrue(scan.stopped)
        self.assertTrue(dts.stopped)
        self.assertFalse(self.ctrl.is_running())
        self.assertEqual(self.stopped, [True])


class TestAutoScanWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_stop_sets_event_and_interval_is_clamped(self):
        worker = AutoScanWorker()
        worker.set_interval(0)
        self.assertEqual(worker._interval, 1)
        worker.set_params("1.1.1.1", "1.1.1.2", "u", "p", 22)
        self.assertEqual(worker._params, ("1.1.1.1", "1.1.1.2", "u", "p", 22))
        worker.stop()
        self.assertTrue(worker._stop_event.is_set())

    def test_run_emits_devices_and_stops(self):
        class FakeScanner:
            def __init__(self, log_callback=None):
                pass

            def scan(self, *args):
                return [{"ip": "1.1.1.1", "ssh_ok": True}]

        worker = AutoScanWorker(scanner_factory=FakeScanner)
        worker.set_params("1.1.1.1", "1.1.1.2", "u", "p", 22)
        worker.set_interval(60)
        seen = []
        worker.devices_signal.connect(
            lambda devices: (seen.extend(devices), worker.stop()))
        worker.run()  # stop 后 Event.wait 立即返回，不会真的等 60 秒
        self.assertEqual(seen[0]["ip"], "1.1.1.1")

    def test_run_reports_error_then_stops(self):
        class BoomScanner:
            def __init__(self, log_callback=None):
                pass

            def scan(self, *args):
                raise RuntimeError("boom")

        worker = AutoScanWorker(scanner_factory=BoomScanner)
        worker.set_params("1.1.1.1", "1.1.1.2", "u", "p", 22)
        worker.set_interval(60)
        errors = []
        worker.error_signal.connect(
            lambda message: (errors.append(message), worker.stop()))
        worker.run()
        self.assertEqual(errors, ["boom"])


class TestAutoDtsWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run(self, ssh):
        device = {"ip": "1.1.1.1", "chip_type": "bm1688",
                  "dts_type": "bm1688_se9v1_8G", "ssh_ok": True}
        worker = AutoDtsWorker(
            "1.1.1.1", {"user": "linaro", "password": "linaro", "port": 22},
            "SE9", TARGET, device, ssh_factory=lambda: ssh)
        ready, rebooted, errors = [], [], []
        worker.ready_signal.connect(ready.append)
        worker.rebooted_signal.connect(rebooted.append)
        worker.error_signal.connect(lambda ip, msg: errors.append((ip, msg)))
        worker.run()
        return worker, ready, rebooted, errors

    def test_match_emits_ready(self):
        ssh = FakeSSH(current=TARGET)
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(ready, ["1.1.1.1"])
        self.assertEqual(rebooted, [])
        self.assertEqual(errors, [])
        self.assertTrue(ssh.closed)

    def test_mismatch_applies_and_reboots(self):
        ssh = FakeSSH(current="bm1688_se9v1_8G")
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(ready, [])
        self.assertEqual(rebooted, ["1.1.1.1"])
        self.assertEqual(errors, [])
        self.assertTrue(any("reboot" in cmd for cmd in ssh.commands))

    def test_apply_failure_reports_error_without_reboot(self):
        ssh = FakeSSH(current="bm1688_se9v1_8G", apply_ok=False)
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(ready, [])
        self.assertEqual(rebooted, [])
        self.assertEqual(errors[0][0], "1.1.1.1")
        self.assertIn("写入失败", errors[0][1])
        self.assertFalse(any("reboot" in cmd for cmd in ssh.commands))

    def test_unsupported_target_reports_error(self):
        ssh = FakeSSH(current="bm1688_se9v1_8G", supports=False)
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(rebooted, [])
        self.assertIn("不支持", errors[0][1])

    def test_unreadable_dts_skips_instead_of_testing(self):
        ssh = FakeSSH(current="")
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(ready, [])
        self.assertEqual(rebooted, [])
        self.assertIn("无法读取", errors[0][1])

    def test_connect_failure_reports_error(self):
        ssh = FakeSSH(connect_ok=False)
        _, ready, rebooted, errors = self._run(ssh)
        self.assertEqual(ready, [])
        self.assertEqual(errors, [("1.1.1.1", "SSH 连接失败")])
        self.assertTrue(ssh.closed)


class TestAutoModeUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.win = MainWindow(result_store=ResultStore(self.db_path))

    def tearDown(self):
        self.win.close()
        os.unlink(self.db_path)

    def test_toolbar_has_auto_controls(self):
        checkboxes = [c.text() for c in self.win.findChildren(QCheckBox)]
        buttons = [b.text() for b in self.win.findChildren(QPushButton)]
        self.assertIn("自动产测", checkboxes)
        self.assertIn("停止自动产测", buttons)
        self.assertTrue(self.win.chk_auto.isChecked())
        self.assertIsNotNone(self.win.auto_status)
        # 构造期只登记 QTimer，不应真的启动扫描线程
        self.assertFalse(self.win.auto_controller.is_running())

    def test_run_test_uses_current_config(self):
        calls = []
        self.win.test_execution.start = lambda *args: calls.append(args)
        self.win._on_auto_run_test("1.1.1.1")

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["1.1.1.1"])
        self.assertEqual(calls[0][1], self.win.platform_combo.currentText())
        self.assertIsInstance(calls[0][3], list)


class TestConfigPanelAccessors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_enabled_cases_and_oem_product_type(self):
        panel = TestConfigPanel()
        panel.set_platform("SE13", os.path.join(PLATFORMS, "SE13"))
        # 测试不得改写仓库里的 test_case_config.ini：拦掉落盘调用
        panel.config_svc.update_case_enabled = (
            lambda case_name, enabled: True)

        cases = panel.enabled_cases()
        self.assertIsInstance(cases, list)
        self.assertTrue(cases)
        first = cases[0]
        panel._checkboxes[first].setChecked(False)
        self.assertNotIn(first, panel.enabled_cases())

        panel.chk_write_oem.setChecked(True)
        self.assertTrue(panel.write_oem())
        self.assertEqual(panel.product_type(), "0x01")
        self.assertEqual(panel.module_type(), "S64-A0-A3-10")
        self.assertFalse(panel.force_oem())


class TestDeviceScanPanelSetDevices(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_set_devices_populates_only_ssh_ok(self):
        panel = DeviceScanPanel()
        panel.set_devices([
            {"ip": "1.1.1.1", "ssh_ok": True, "chip_type": "bm1688",
             "dts_type": TARGET},
            {"ip": "2.2.2.2", "ssh_ok": False},
        ])
        self.assertEqual(panel.table.rowCount(), 1)
        self.assertEqual(panel.table.item(0, 1).text(), "1.1.1.1")

    def test_set_devices_keeps_manual_selection(self):
        panel = DeviceScanPanel()
        devices = [{"ip": "1.1.1.1", "ssh_ok": True, "chip_type": "bm1688",
                    "dts_type": TARGET}]
        panel.set_devices(devices)
        panel.table.cellWidget(0, 0).setChecked(True)
        panel.set_devices(devices)
        self.assertTrue(panel.table.cellWidget(0, 0).isChecked())
        self.assertEqual(panel.selected_ips(), ["1.1.1.1"])


if __name__ == "__main__":
    unittest.main()
