import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.models import dts_manager as dm


class FakeSSH:
    def __init__(self, responses):
        self.responses = list(responses)
        self.commands = []

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        self.commands.append((cmd, sudo))
        return self.responses.pop(0)


class TestReadCurrent(unittest.TestCase):
    def test_boot1_first(self):
        ssh = FakeSSH([("bm1688_se9v1_8G\n", "", 0)])
        self.assertEqual(dm.read_current_type(ssh, "linaro"), "bm1688_se9v1_8G")

    def test_fallback_to_oemconfig(self):
        ssh = FakeSSH([("", "Permission denied", 1),
                       ("[base]\nDTS_TYPE = config-cv84x6_se13v1_32G\n", "", 0)])
        self.assertEqual(dm.read_current_type(ssh, "linaro"), "cv84x6_se13v1_32G")

    def test_both_fail_returns_empty(self):
        ssh = FakeSSH([("", "err", 1), ("", "err", 1)])
        self.assertEqual(dm.read_current_type(ssh, "linaro"), "")


class TestMismatch(unittest.TestCase):
    def test_diff(self):
        dev = {"dts_type": "bm1688_se9v1_8G", "chip_type": "bm1688"}
        self.assertTrue(dm.is_dts_mismatch(dev, "bm1688_se9v1_16G"))

    def test_prefix_equal(self):
        dev = {"dts_type": "config-bm1688_se9v1_16G", "chip_type": "bm1688"}
        self.assertFalse(dm.is_dts_mismatch(dev, "bm1688_se9v1_16G"))

    def test_chip_mismatch(self):
        dev = {"dts_type": "cv186ah_se9v1_16G", "chip_type": "cv186ah"}
        self.assertTrue(dm.is_dts_mismatch(dev, "bm1688_se9v1_16G"))

    def test_unknown_or_no_target_not_mismatch(self):
        self.assertFalse(dm.is_dts_mismatch({"dts_type": "?", "chip_type": "?"},
                                            "bm1688_se9v1_16G"))
        self.assertFalse(dm.is_dts_mismatch({"dts_type": "bm1688_se9v1_8G",
                                             "chip_type": "bm1688"}, ""))


class TestScanPanel(unittest.TestCase):
    def test_columns_and_clear(self):
        from PyQt5.QtWidgets import QApplication
        from app.widgets.device_scan_panel import DeviceScanPanel
        self.app = QApplication.instance() or QApplication([])
        p = DeviceScanPanel()
        self.assertEqual(p.table.columnCount(), 7)
        p.table.setRowCount(3)
        p._devices = [{}, {}, {}]
        p.clear()
        self.assertEqual(p.table.rowCount(), 0)
        self.assertEqual(p._devices, [])

    def test_default_ip_range_matches_dut_management_link(self):
        from PyQt5.QtWidgets import QApplication
        from app.widgets.device_scan_panel import DeviceScanPanel
        self.app = QApplication.instance() or QApplication([])
        p = DeviceScanPanel()
        self.assertEqual(p.ip_start.text(), "192.168.150.1")
        self.assertEqual(p.ip_end.text(), "192.168.150.254")


if __name__ == "__main__":
    unittest.main()
