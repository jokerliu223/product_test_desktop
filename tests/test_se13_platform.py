"""SE13 平台内容校验（Task 9）

锁定三件事：
1. test_case_config.ini 含 SE13 段，且 enabled 状态被正确解析；
2. 启用的接口脚本已落盘，且不依赖 ../lib/test_common.sh（目录自包含）；
3. 脚本带 PASS 哨兵，执行器才能判定成功。
"""
import os
import subprocess
import unittest

from app.models.config_service import ConfigService
from app.models.script_runner import ScriptRunner

PLATFORMS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platforms")
SCRIPTS = os.path.join(PLATFORMS, "SE13", "scripts")
SE13_CONFIG = os.path.join(PLATFORMS, "SE13", "config")

# 由脚本执行、必须真实输出配置哨兵的 case（否则执行器永远判 timeout/fail）
SENTINEL_CASES = ["rs232_check", "rs485_check", "eth_check", "usb_check",
                  "emmc_check", "drive_check", "ssd_check", "4g_check",
                  "wifi_check", "audio_check", "phoenix_check"]


def _emits_flag(text: str, flag: str) -> bool:
    """脚本是否会输出该哨兵

    部分脚本用 sentinel_pass/sentinel_fail 动态拼接（如 TEST_MODULE="USB"
    → QA_PASS_USB），此时字面量不在文件里，需要识别这种通用写法。
    """
    if flag in text:
        return True
    for prefix, template in (("QA_PASS_", 'echo "QA_PASS_$1"'),
                             ("QA_FAIL_", 'echo "QA_FAIL_$1: $2"')):
        if flag.startswith(prefix):
            module = flag[len(prefix):]
            if (template in text
                    and ('TEST_MODULE="%s"' % module) in text):
                return True
    return False


# 与 SE13 段 enabled 项对应、需要落到 DUT 上执行的接口脚本
ENABLED_SCRIPTS = [
    "test_usb.sh",
    "test_ssd.sh",
    "test_network.sh",
    "check_emmc.sh",
    "test_4g_modem.sh",
    "test_wifi.sh",
    "check_audio_all.sh",
    "check_audio_loopback.sh",
]


class TestSe13Platform(unittest.TestCase):
    def test_section_exists(self):
        svc = ConfigService(os.path.join(PLATFORMS, "SE13"))
        cases = svc.get_test_cases()
        self.assertIn("eth_check", cases)
        self.assertTrue(cases["eth_check"])

    def test_enabled_scripts_exist(self):
        for f in ENABLED_SCRIPTS:
            self.assertTrue(os.path.exists(os.path.join(SCRIPTS, f)), f)

    def test_referenced_scripts_self_contained(self):
        for f in ENABLED_SCRIPTS:
            with open(os.path.join(SCRIPTS, f), encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("../lib/test_common.sh", text, f)

    def test_sentinel_present(self):
        with open(os.path.join(SCRIPTS, "test_network.sh"),
                  encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("QA_PASS_NETWORK", text)

    def test_audio_reference_wav_exists(self):
        ref = os.path.join(SCRIPTS, "audio_test", "ref",
                           "promise_16k_32bit_8ch_12s.wav")
        self.assertTrue(os.path.exists(ref), ref)
        self.assertGreater(os.path.getsize(ref), 1024 * 1024)


class TestSe13SentinelFlags(unittest.TestCase):
    """配置里的 pass_flag/fail_flag 必须真的由对应脚本输出"""

    def setUp(self):
        self.runner = ScriptRunner(SE13_CONFIG)
        self.cases = self.runner.get_test_cases()

    def test_configured_flags_present_in_scripts(self):
        for case_name in SENTINEL_CASES:
            section = self.runner.get_case_name(case_name)
            cfg = self.cases[section]
            script = cfg["cmd"].split()[0].lstrip("./")
            path = os.path.join(SCRIPTS, script)
            self.assertTrue(os.path.exists(path), path)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for flag in (cfg["pass_flag"], cfg["fail_flag"]):
                self.assertTrue(
                    _emits_flag(text, flag),
                    "%s: 哨兵 %s 未在 %s 中输出" % (case_name, flag, script))

    # 关键接口用例 → 脚本的显式映射（rs232/rs485/network/usb/emmc/ssd/4g/wifi）
    KEY_CASE_SCRIPTS = {
        "rs232_check": "test_rs232.sh",
        "rs485_check": "test_rs485.sh",
        "eth_check": "test_network.sh",
        "usb_check": "test_usb.sh",
        "emmc_check": "check_emmc.sh",
        "drive_check": "test_ssd.sh",
        "ssd_check": "test_ssd.sh",
        "4g_check": "test_4g_modem.sh",
        "wifi_check": "test_wifi.sh",
        "audio_check": "check_audio_all.sh",
        "phoenix_check": "test_phoenix.sh",
    }

    def test_key_interface_flags_present(self):
        for case_name, script in self.KEY_CASE_SCRIPTS.items():
            section = self.runner.get_case_name(case_name)
            cfg = self.cases[section]
            self.assertEqual(cfg["cmd"].split()[0].lstrip("./"), script,
                             case_name)
            with open(os.path.join(SCRIPTS, script), encoding="utf-8") as fh:
                text = fh.read()
            for flag in (cfg["pass_flag"], cfg["fail_flag"]):
                self.assertTrue(
                    _emits_flag(text, flag),
                    "%s: 哨兵 %s 未在 %s 中输出" % (case_name, flag, script))


class TestSe13PhoenixScript(unittest.TestCase):
    """Phoenix 端子（CAN ↔ RS232/RS485 互转）脚本与默认开关"""

    SCRIPT = os.path.join(SCRIPTS, "test_phoenix.sh")

    def test_script_exists_and_emits_sentinels(self):
        self.assertTrue(os.path.exists(self.SCRIPT), self.SCRIPT)
        with open(self.SCRIPT, encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(_emits_flag(text, "QA_PASS_PHOENIX"))
        self.assertTrue(_emits_flag(text, "QA_FAIL_PHOENIX"))

    def test_script_syntax(self):
        result = subprocess.run(["sh", "-n", self.SCRIPT],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0,
                         result.stderr.decode("utf-8", "replace"))

    def test_disabled_by_default(self):
        # 与 Web 默认一致：需接好端子跳线后由操作员手动启用
        svc = ConfigService(os.path.join(PLATFORMS, "SE13"))
        self.assertFalse(svc.get_test_cases()["phoenix_check"])


class TestSe13HardwarePolicy(unittest.TestCase):
    """产品决策：选中用例的硬件缺失 = FAIL；裸盘 SSD 自动分区/格式化"""

    def _read(self, name):
        with open(os.path.join(SCRIPTS, name), encoding="utf-8") as fh:
            return fh.read()

    def test_missing_hardware_is_fail(self):
        markers = {
            "test_4g_modem.sh": '"4G模块检测" "FAIL"',
            "test_wifi.sh": '"WiFi模块检测" "FAIL"',
            "test_usb.sh": '"USB 存储检测" "FAIL"',
        }
        for script, marker in markers.items():
            text = self._read(script)
            self.assertIn(marker, text, script)
            # 缺失分支不得再以 SKIP 放过
            self.assertNotIn(marker.replace('"FAIL"', '"SKIP"'), text, script)

    def test_ssd_missing_is_fail_not_skip(self):
        text = self._read("test_ssd.sh")
        self.assertIn('"SSD 检测" "FAIL"', text)
        self.assertNotIn('"SSD 检测" "SKIP"', text)
        self.assertNotIn("QA_SKIP_SSD", text)

    def test_ssd_blank_disk_partition_and_mkfs(self):
        text = self._read("test_ssd.sh")
        self.assertIn("printf 'n\\np\\n1", text)
        self.assertIn("mkfs.ext4", text)
        self.assertIn("nvme0n1p1", text)
        self.assertNotIn(
            'echo -e "n\\np\\n1\\n\\n\\nw" | run_sudo fdisk', text)


if __name__ == "__main__":
    unittest.main()
