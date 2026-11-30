"""执行器纯函数测试（TC-014 ~ TC-016、TC-018）

这些函数刻意做成模块级、不依赖 SSH/QThread，便于直接锁定判定规则：
DDR 实际值 vs OEMconfig 的 DTS_TYPE 容量；SE13 跳过 burn_sn/burn_mac。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.models import test_executor as te
from app.models.script_runner import ScriptRunner

PLATFORMS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platforms")


class TestDdrAndSkip(unittest.TestCase):
    def test_actual(self):
        self.assertEqual(te.parse_ddr_actual_gb("SIZE : 32 GB"), 32)
        self.assertEqual(te.parse_ddr_actual_gb("SIZE : 16384 MB"), 16)
        self.assertIsNone(te.parse_ddr_actual_gb("nothing"))

    def test_expected(self):
        self.assertEqual(te.parse_ddr_expected_gb("DTS_TYPE = config-bm1688_se9v1_16G"), 16)
        self.assertEqual(te.parse_ddr_expected_gb("DTS_TYPE = bm1688_se9v1_16G"), 16)
        self.assertEqual(te.parse_ddr_expected_gb("DTS_TYPE = cv84x6_wevb_emmc"), None)
        # emmc_64G 的 64G 是 eMMC 容量，不是 DDR：必须判 SKIP 而不是拿 64 去比
        self.assertEqual(te.parse_ddr_expected_gb("DTS_TYPE = cv84x6_wevb_emmc_64G"), None)
        self.assertEqual(te.ddr_verdict(8, te.parse_ddr_expected_gb(
            "DTS_TYPE = cv84x6_wevb_emmc_64G")), "skip")

    def test_verdict(self):
        self.assertEqual(te.ddr_verdict(16, 16), "pass")
        self.assertEqual(te.ddr_verdict(8, 16), "fail")
        self.assertEqual(te.ddr_verdict(32, None), "skip")
        self.assertEqual(te.ddr_verdict(None, 16), "fail")
        # 实际值读不到时优先判失败，不能因期望值也缺失而放过
        self.assertEqual(te.ddr_verdict(None, None), "fail")

    def test_skip(self):
        self.assertTrue(te.is_case_skipped("SE13", "burn_sn"))
        self.assertTrue(te.is_case_skipped("se13", "burn_mac"))
        self.assertFalse(te.is_case_skipped("SE9", "burn_sn"))


class TestOrderCases(unittest.TestCase):
    """全新 DUT 上 upload_test_files 必须先于脚本类 case 执行"""

    def test_upload_first_remove_last(self):
        cases = ["chip_type_check", "remove_test_files", "usb_check",
                 "upload_test_files"]
        self.assertEqual(
            te.order_cases(cases),
            ["upload_test_files", "chip_type_check", "usb_check",
             "remove_test_files"])

    def test_stable_when_no_special_cases(self):
        cases = ["chip_type_check", "usb_check", "eth_check"]
        self.assertEqual(te.order_cases(cases), cases)

    def test_no_duplicates_or_loss(self):
        cases = ["chip_type_check", "upload_test_files", "remove_test_files",
                 "usb_check", "upload_test_files"]
        ordered = te.order_cases(cases)
        self.assertEqual(len(ordered), len(cases))
        self.assertEqual(sorted(ordered), sorted(cases))
        # 特殊项相对顺序也保持：两个 upload 都排在前面
        self.assertEqual(ordered[:2],
                         ["upload_test_files", "upload_test_files"])

    def test_empty(self):
        self.assertEqual(te.order_cases([]), [])


class TestSe9ChipFwSections(unittest.TestCase):
    """chip/fw 改为配置驱动后，SE9 的哨兵段必须存在且值正确（TC-014）"""

    def setUp(self):
        self.cases = ScriptRunner(os.path.join(PLATFORMS, "SE9", "config")
                                  ).get_test_cases()

    def test_chip_type_section(self):
        c = self.cases.get("chip_type_check")
        self.assertIsNotNone(c)
        self.assertEqual(c["cmd"], "busybox devmem 0x27102014")
        self.assertEqual(c["pass_flag"], "0x00000")
        self.assertTrue(c["sudo"])
        self.assertEqual(c["sudo_password"], "linaro")

    def test_firmware_version_section(self):
        c = self.cases.get("firmware_version_check")
        self.assertIsNotNone(c)
        self.assertEqual(c["cmd"], "bm_version")
        self.assertEqual(c["pass_flag"], "SophonSDK")
        self.assertTrue(c["sudo"])
        self.assertEqual(c["sudo_password"], "linaro")


if __name__ == "__main__":
    unittest.main()
