"""配置层对齐 Web（spec §5.9 / TC-017）

锁定三件事：新增 case→section 映射；7 个分组的名与顺序及成员；
新增 case 的中文标签。分组外的 case（ssd/hdmi_resolution/usb_flash/
memory_storage/hw_status）不得出现在任何分组里——与 Web 界面一致。
"""
import os
import unittest

from app.models.config_service import ConfigService
from app.models.script_runner import CASE_TO_SECTION

PLATFORMS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platforms")

# Web 界面的 7 个分组（顺序即显示顺序）
EXPECTED_GROUPS = {
    "烧录": ["burn_emmc", "burn_oem", "burn_board_sn", "burn_device_sn",
             "burn_sn", "burn_mac", "set_interface_flag"],
    "基础检查": ["chip_type_check", "ddr_size_check",
                 "firmware_version_check", "emmc_check"],
    "外设自动检查": ["phoenix_check", "audio_check", "usb_check"],
    "外设人工检查": ["led_check", "hdmi_check", "power_key_check",
                     "reset_key_check", "rtc_cell_check"],
    "网络检查": ["eth_check", "4g_check", "5g_check",
                 "wifi_check", "bluetooth_check"],
    "存储/文件": ["drive_check", "upload_test_files", "remove_test_files"],
    "凤凰端子IO测试": ["rs232_check", "rs485_check", "io_check", "can_check"],
}

# 配置里存在但按 Web 不在界面展示的 case
HIDDEN_CASES = ["ssd_check", "hdmi_resolution_check", "usb_flash_check",
                "memory_storage_check", "hw_status_check"]


class TestWebAlignment(unittest.TestCase):

    def setUp(self):
        self.svc = ConfigService(os.path.join(PLATFORMS, "SE13"))

    def test_case_to_section_new(self):
        for name, section in {
                "can_check": "CAN",
                "ssd_check": "SSD",
                "hdmi_resolution_check": "HDMI_RESOLUTION",
                "usb_flash_check": "USB_FLASH",
                "memory_storage_check": "MEMORY_STORAGE",
                "hw_status_check": "HW_STATUS"}.items():
            self.assertEqual(CASE_TO_SECTION[name], section)

    def test_group_order(self):
        self.assertEqual(list(self.svc.get_case_groups().keys()),
                         list(EXPECTED_GROUPS.keys()))

    def test_group_members(self):
        self.assertEqual(self.svc.get_case_groups(), EXPECTED_GROUPS)

    def test_hidden_cases_not_grouped(self):
        shown = [cn for cases in self.svc.get_case_groups().values()
                 for cn in cases]
        for name in HIDDEN_CASES:
            self.assertNotIn(name, shown)

    def test_labels(self):
        for name, label in {
                "can_check": "CAN检查",
                "ssd_check": "SSD检查",
                "hdmi_resolution_check": "HDMI分辨率检查",
                "usb_flash_check": "U盘读写检查",
                "memory_storage_check": "内存/存储检查",
                "hw_status_check": "硬件状态采集"}.items():
            self.assertEqual(self.svc.get_case_label(name), label)


if __name__ == "__main__":
    unittest.main()
