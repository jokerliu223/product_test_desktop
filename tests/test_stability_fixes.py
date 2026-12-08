"""长时间稳定性修复的回归测试（不触网、不写真实结果库）

覆盖：
- TestManager 线程清理 / stop_all 遇到已析构对象不抛异常；
- DutTestThread 异常路径仍且仅发一次 finished_signal；
- AutoTestController：连续 3 次失败告警并跳过该 IP、IP 消失后重置计数、
  冷却复测使用最新扫描结果、芯片冲突拒绝写盘、stop 清理已结束 worker、
  busy 看门狗；
- OEM 记忆：同 SN+模板跳过、换模板重烧、强制重烧、DUT marker 生效；
- 人工确认等待 30 分钟；
- 关窗停止所有 worker；扫描/ SFTP 超时基础防护。
"""
import inspect
import os
import tempfile
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow
from app.models import ssh_client
from app.models import test_executor as te
from app.models.auto_runner import (
    DEFAULT_BUSY_TIMEOUT_MS, AutoDtsWorker, AutoTestController)
from app.models.device_scanner import DeviceScanner
from app.models.result_store import ResultStore
from app.widgets.test_execution_panel import TestExecutionPanel
from tests.test_auto_runner import (
    FakeDtsWorker, FakeScanWorker, FakeSSH, PLATFORMS, TARGET,
)

SE9_DIR = os.path.join(PLATFORMS, "SE9")
SE13_DIR = os.path.join(PLATFORMS, "SE13")


# ----------------------------------------------------------------------
# TestManager
# ----------------------------------------------------------------------

class _DeadThread:
    """模拟底层 C++ 对象已析构的 QThread 包装对象"""

    def stop(self):
        raise RuntimeError("wrapped C/C++ object has been deleted")


class _StoppableThread:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True

    def deleteLater(self):
        pass


class TestResultPopupOrdering(unittest.TestCase):
    """结果弹窗保持模态，但确认信号必须在弹窗之后发出"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ack_emitted_after_modal_notifier(self):
        panel = TestExecutionPanel()
        order = []
        panel._finish_notifier = lambda all_pass, text: order.append("modal")
        panel.finished_acknowledged.connect(lambda summaries: order.append("ack"))

        panel._on_all_finished(
            {"1.1.1.1": {"pass": 1, "fail": 0, "fail_list": []}})

        self.assertEqual(order, ["modal", "ack"])

    def test_ack_still_emitted_if_notifier_raises(self):
        panel = TestExecutionPanel()

        def boom(all_pass, text):
            raise RuntimeError("dialog closed unexpectedly")

        panel._finish_notifier = boom
        seen = []
        panel.finished_acknowledged.connect(seen.append)

        with self.assertRaises(RuntimeError):
            panel._on_all_finished(
                {"1.1.1.1": {"pass": 0, "fail": 1, "fail_list": []}})

        self.assertEqual(len(seen), 1)


class TestTestManagerCleanup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_stop_all_continues_after_dead_thread(self):
        manager = te.TestManager()
        good = _StoppableThread()
        manager._threads = {"1.1.1.1": _DeadThread(), "2.2.2.2": good}

        manager.stop_all()  # 不能因第一个对象已析构而中断

        self.assertTrue(good.stopped)

    def test_finished_thread_is_removed(self):
        manager = te.TestManager()
        thread = _StoppableThread()
        manager._threads = {"1.1.1.1": thread}

        manager._on_thread_stopped("1.1.1.1", thread)

        self.assertNotIn("1.1.1.1", manager._threads)


# ----------------------------------------------------------------------
# DutTestThread 异常兜底
# ----------------------------------------------------------------------

class _FakeStore:
    def save_test_run(self, *args, **kwargs):
        return 1

    def save_case_result(self, *args, **kwargs):
        pass

    def get_setting(self, *args, **kwargs):
        return ""


class _RaisingSSH:
    @property
    def is_connected(self):
        return False

    def connect(self, *args, **kwargs):
        raise RuntimeError("boom")

    def exec_cmd(self, *args, **kwargs):
        return "", "", 1

    def close(self):
        pass


def _make_thread(**kwargs):
    orig = te.ResultStore
    te.ResultStore = lambda: _FakeStore()
    try:
        return te.DutTestThread(
            "1.1.1.1", kwargs.pop("platform", "SE9"),
            kwargs.pop("platform_dir", SE9_DIR), [], {}, **kwargs)
    finally:
        te.ResultStore = orig


class TestDutThreadFinishedSignal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_exception_path_emits_finished_exactly_once(self):
        thread = _make_thread()
        thread.ssh = _RaisingSSH()
        seen = []
        thread.finished_signal.connect(lambda ip, summary: seen.append(summary))

        thread.run()

        self.assertEqual(len(seen), 1)
        self.assertIn("error", seen[0])
        self.assertIn("boom", seen[0]["error"])


# ----------------------------------------------------------------------
# 芯片判定 / DTS worker
# ----------------------------------------------------------------------

class TestChipResolution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_conflict_refuses_to_write(self):
        device = {"ip": "1.1.1.1", "chip_type": "bm1688",
                  "dts_type": "cv84x6_se13v1_32G", "ssh_ok": True}
        ssh = FakeSSH(current="cv84x6_se13v1_32G")
        worker = AutoDtsWorker(
            "1.1.1.1", {"user": "linaro", "password": "linaro", "port": 22},
            "SE13", "cv84x6_se13v1_32G", device, ssh_factory=lambda: ssh)
        errors, rebooted = [], []
        worker.error_signal.connect(lambda ip, msg: errors.append(msg))
        worker.rebooted_signal.connect(rebooted.append)

        worker.run()

        self.assertIn("芯片信息不一致", errors[0])
        self.assertEqual(rebooted, [])
        self.assertFalse(any("reboot" in cmd for cmd in ssh.commands))

    def test_fresh_dts_prefix_wins_over_scan_cache(self):
        # 扫描缓存为 "?" 时应从本轮重读的 DTS 推导芯片
        device = {"chip_type": "?", "dts_type": "?"}
        from app.models.auto_runner import _resolve_chip
        chip, error = _resolve_chip(device, TARGET)
        self.assertEqual((chip, error), ("bm1688", ""))


# ----------------------------------------------------------------------
# AutoTestController
# ----------------------------------------------------------------------

class TestAutoControllerStability(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeScanWorker.instances = []
        FakeDtsWorker.instances = []
        self.ctrl = AutoTestController(cooldown_ms=0)
        self.ctrl._scan_worker_factory = FakeScanWorker
        self.ctrl._dts_worker_factory = FakeDtsWorker
        self.tests = []
        self.failures = []
        self.watchdog = []
        self.ctrl.run_test_signal.connect(self.tests.append)
        self.ctrl.failure_signal.connect(
            lambda ip, reason: self.failures.append((ip, reason)))
        self.ctrl.watchdog_signal.connect(self.watchdog.append)
        self.ctrl.set_platform("SE9", SE9_DIR, TARGET)
        self.ctrl.set_enabled_cases(["usb_check"], False, "")
        self.ctrl.start(("10.0.0.1", "10.0.0.10", "linaro", "linaro", 22))
        self.scan = FakeScanWorker.instances[-1]
        self.devices = [
            {"ip": "1.1.1.1", "ssh_ok": True, "chip_type": "bm1688"},
            {"ip": "2.2.2.2", "ssh_ok": True, "chip_type": "bm1688"},
        ]

    def _ready(self, ip):
        self.assertTrue(FakeDtsWorker.instances)
        self.assertEqual(FakeDtsWorker.instances[-1].ip, ip)
        FakeDtsWorker.instances[-1].ready_signal.emit(ip)

    def _fail_once(self, ip, n=1):
        self.ctrl.notify_test_finished(
            {ip: {"pass": 0, "fail": 1, "fail_list": ["usb_check"]}})
        for _ in range(n):
            self.ctrl._on_cooldown_done()

    def test_three_consecutive_failures_notify_and_skip_ip(self):
        for _ in range(3):
            self.scan.devices_signal.emit(self.devices)
            self._ready("1.1.1.1")
            self._fail_once("1.1.1.1")

        self.assertEqual(len(self.failures), 1)
        self.assertEqual(self.failures[0][0], "1.1.1.1")
        self.assertIn("连续失败 3 次", self.failures[0][1])
        self.assertIn("1.1.1.1", self.ctrl._failed_ips)
        # 跳过坏板后应继续处理下一台
        self.assertEqual(FakeDtsWorker.instances[-1].ip, "2.2.2.2")

    def test_failure_count_resets_when_ip_disappears(self):
        self.ctrl._failure_counts = {"1.1.1.1": 2}
        self.ctrl._failed_ips = {"1.1.1.1"}

        self.scan.devices_signal.emit(
            [{"ip": "2.2.2.2", "ssh_ok": True, "chip_type": "bm1688"}])

        self.assertNotIn("1.1.1.1", self.ctrl._failure_counts)
        self.assertNotIn("1.1.1.1", self.ctrl._failed_ips)

    def test_cooldown_uses_latest_scan_device(self):
        self.scan.devices_signal.emit(
            [{"ip": "1.1.1.1", "ssh_ok": True, "chip_type": "bm1688",
              "dts_type": "bm1688_se9v1_8G"}])
        self._ready("1.1.1.1")
        self.ctrl.notify_test_finished({})

        # 测试期间同一 IP 的最新扫描结果已刷新
        self.scan.devices_signal.emit(
            [{"ip": "1.1.1.1", "ssh_ok": True, "chip_type": "bm1688",
              "dts_type": TARGET}])
        self.ctrl._on_cooldown_done()

        self.assertEqual(FakeDtsWorker.instances[-1].device["dts_type"],
                         TARGET)

    def test_stop_cleans_retired_workers(self):
        self.scan.devices_signal.emit(self.devices)

        self.ctrl.stop()

        self.assertTrue(self.scan.stopped)
        self.assertEqual(self.ctrl._retired_workers, [])
        self.assertFalse(self.ctrl.is_running())
        self.assertFalse(self.ctrl.is_busy())

    def test_watchdog_stops_auto_mode(self):
        self.ctrl._busy_timeout_ms = 1
        self.scan.devices_signal.emit(self.devices)
        self.assertTrue(self.ctrl.is_busy())

        self.ctrl._on_watchdog_timeout()

        self.assertEqual(len(self.watchdog), 1)
        self.assertIn("超时", self.watchdog[0])
        self.assertFalse(self.ctrl.is_running())

    def test_watchdog_longer_than_manual_wait(self):
        # 看门狗必须严格大于人工等待上限，否则操作员确认/输入时会被误判超时
        self.assertEqual(DEFAULT_BUSY_TIMEOUT_MS, 60 * 60 * 1000)
        self.assertGreater(DEFAULT_BUSY_TIMEOUT_MS,
                           te.INTERACTIVE_TIMEOUT_SECONDS * 1000)
        self.assertGreater(DEFAULT_BUSY_TIMEOUT_MS,
                           te.INPUT_TIMEOUT_SECONDS * 1000)
        self.assertEqual(AutoTestController()._busy_timeout_ms,
                         DEFAULT_BUSY_TIMEOUT_MS)


# ----------------------------------------------------------------------
# OEM 记忆
# ----------------------------------------------------------------------

class _OemConfig:
    def __init__(self, pairs):
        self._pairs = pairs

    def get_oem_pairs(self, profile):
        return list(self._pairs)


class _OemRunner:
    def __init__(self):
        self.calls = []

    def run_ssh(self, ssh, case_name, work_dir="", timeout=None,
                extra_args=""):
        self.calls.append((case_name, extra_args))
        return {"result": "pass", "output": "QA_PASS_OEM", "duration": 0.1}


class _OemSSH:
    def __init__(self, sn="SN123", marker=False):
        self.sn = sn
        self.marker = marker

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        if "mmcblk0boot1" in cmd and "skip=0" in cmd:
            if self.sn:
                return self.sn + "\n", "", 0
            return "", "read failed", 1
        if "test -f" in cmd:
            return ("yes\n" if self.marker else "no\n"), "", 0
        if cmd.startswith("touch "):
            self.marker = True
            return "", "", 0
        return "", "", 1

    def close(self):
        pass


class TestOemMemo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        te.reset_oem_memo()

    def _burn(self, profile="SE13_default", force=False, ssh=None,
              runner=None):
        thread = _make_thread(platform="SE13", platform_dir=SE13_DIR,
                              write_oem=True, oem_profile=profile,
                              force_oem=force)
        thread.result_store = _FakeStore()
        thread.config_svc = _OemConfig(
            [("PRODUCT_TYPE", "0x12"), ("DTS_TYPE", "cv84x6_se13v1_32G")])
        thread.ssh = ssh or _OemSSH()
        thread.runner = runner or _OemRunner()
        results = []
        thread.case_result_signal.connect(
            lambda ip, case, res, detail, dur:
            results.append((case, res, detail)))
        ok = thread._handle_burn_oem("/data/SE13_test_files")
        return ok, thread, results

    def test_same_sn_and_profile_skips(self):
        ok1, _, results1 = self._burn()
        self.assertTrue(ok1)
        self.assertEqual(len(results1), 1)
        self.assertEqual(results1[0][1], "pass")

        runner = _OemRunner()
        ok2, _, results2 = self._burn(runner=runner)

        self.assertTrue(ok2)
        self.assertEqual(runner.calls, [])   # 没有再次执行 burn_oem.sh
        self.assertEqual(results2[0], ("burn_oem", "skip", "本板 OEM 已烧录"))

    def test_changed_profile_burns_again(self):
        self._burn(profile="SE13_default")
        runner = _OemRunner()

        ok, _, results = self._burn(profile="batch_2", runner=runner)

        self.assertTrue(ok)
        self.assertTrue(runner.calls)        # 换模板必须重烧
        self.assertEqual(results[0][1], "pass")

    def test_force_burns_again(self):
        self._burn()
        runner = _OemRunner()

        ok, _, results = self._burn(force=True, runner=runner)

        self.assertTrue(ok)
        self.assertTrue(runner.calls)
        self.assertEqual(results[0][1], "pass")

    def test_dut_marker_survives_session(self):
        # 内存记忆清空后，DUT 上的 marker 仍应让本板跳过
        te.reset_oem_memo()
        runner = _OemRunner()
        ok, _, results = self._burn(ssh=_OemSSH(marker=True), runner=runner)

        self.assertTrue(ok)
        self.assertEqual(runner.calls, [])
        self.assertEqual(results[0][2], "本板 OEM 已烧录")


# ----------------------------------------------------------------------
# 人工确认等待 / 关窗 / 扫描中断
# ----------------------------------------------------------------------

class TestInteractiveWait(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_timeout_is_thirty_minutes(self):
        self.assertEqual(te.INTERACTIVE_TIMEOUT_SECONDS, 30 * 60)
        thread = _make_thread()
        captured = []

        def fake_wait(timeout=te.INTERACTIVE_TIMEOUT_SECONDS):
            captured.append(timeout)
            return "pass"

        thread._wait_for_interaction = fake_wait
        ok, _ = thread._handle_interactive("led_check", "LED指示灯检查")

        self.assertTrue(ok)
        self.assertEqual(captured, [30 * 60])

    def test_stop_unblocks_wait_quickly(self):
        thread = _make_thread()
        thread._stop_event.set()
        self.assertFalse(
            thread._wait_event(thread._interaction_event, 60 * 60))

    def test_input_timeout_is_thirty_minutes(self):
        self.assertEqual(te.INPUT_TIMEOUT_SECONDS, 30 * 60)
        default = inspect.signature(
            te.DutTestThread._wait_for_input).parameters["timeout"].default
        self.assertEqual(default, 30 * 60)

        thread = _make_thread()
        captured = []

        def fake_wait(timeout=te.INPUT_TIMEOUT_SECONDS):
            captured.append(timeout)
            return "SN1 SN2"

        thread._wait_for_input = fake_wait
        thread._exec_script = lambda *args, **kwargs: True

        thread._handle_burn_sn("/data/SE9_test_files", "board_sn")
        thread._handle_burn_mac("/data/SE9_test_files")

        self.assertEqual(captured, [30 * 60, 30 * 60])

    def test_stop_unblocks_input_wait(self):
        thread = _make_thread()
        thread._stop_event.set()
        self.assertIsNone(thread._wait_for_input(60 * 60))


class TestCloseEventStopsWorkers(unittest.TestCase):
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

    def test_close_stops_auto_tests_and_scan(self):
        calls = []
        self.win.auto_controller.stop = lambda: calls.append("auto")
        self.win.test_execution.shutdown = lambda *a, **k: calls.append("tests")
        self.win.device_scan.shutdown = lambda *a, **k: calls.append("scan")

        self.win.close()

        self.assertEqual(calls, ["auto", "tests", "scan"])


class TestScanAndSftpSafety(unittest.TestCase):
    def test_scan_returns_immediately_when_stopped(self):
        event = threading.Event()
        event.set()
        scanner = DeviceScanner()

        self.assertEqual(
            scanner.scan("10.0.0.1", "10.0.0.5", "u", "p",
                         stop_event=event), [])

    def test_sftp_channel_gets_bounded_timeout(self):
        class _Channel:
            def __init__(self):
                self.timeout = None

            def settimeout(self, value):
                self.timeout = value

        class _Sftp:
            def __init__(self):
                self.channel = _Channel()

            def get_channel(self):
                return self.channel

        class _Transport:
            def is_active(self):
                return True

        class _Client:
            def __init__(self, sftp):
                self.sftp = sftp

            def get_transport(self):
                return _Transport()

            def open_sftp(self):
                return self.sftp

        sftp = _Sftp()
        client = ssh_client.SSHClient()
        client._client = _Client(sftp)

        self.assertIs(client.open_sftp(), sftp)
        self.assertEqual(sftp.channel.timeout,
                         ssh_client.SFTP_TIMEOUT_SECONDS)
        self.assertEqual(ssh_client.SFTP_TIMEOUT_SECONDS, 120)


if __name__ == "__main__":
    unittest.main()
