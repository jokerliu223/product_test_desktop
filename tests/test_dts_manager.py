import unittest

from app.models import dts_manager as dm

SAMPLE = """Reading current DTS type from device...
Current DTS type: config-bm1688_se9v1_16G
Please select the DTS type by entering the corresponding number:
---------------------------------------------------------------
[Group: se9v1]
 1) bm1688_se9v1_4G
 2) bm1688_se9v1_8G
 3) bm1688_se9v1_16G [current]
[Group: wevb]
53) bm1688_wevb_8G
54) bm1688_wevb_4G
55) bm1688_wevb_8G
Enter the number (1-55):
"""


class TestParse(unittest.TestCase):
    def test_current_normalized(self):
        parsed = dm.parse_dts_list(SAMPLE)
        self.assertEqual(parsed.current, "bm1688_se9v1_16G")
        self.assertTrue(parsed.entries[2].current)

    def test_entries_index_and_duplicates(self):
        parsed = dm.parse_dts_list(SAMPLE)
        wevb = [e for e in parsed.entries if e.type == "bm1688_wevb_8G"]
        self.assertEqual([e.index for e in wevb], [53, 55])
        # 重复项取首个（index 最小）
        self.assertEqual(dm.find_index(parsed.entries, "config-bm1688_wevb_8G"), 53)
        self.assertEqual(dm.find_index(parsed.entries, "bm1688_wevb_8G"), 53)

    def test_find_index_missing(self):
        parsed = dm.parse_dts_list(SAMPLE)
        self.assertIsNone(dm.find_index(parsed.entries, "cv84x6_se13v1_32G"))

    def test_apply_output_contract(self):
        ok = ("Writing DTS type to device...\n"
              "Success: DTS type verified: bm1688_se9v1_16G\n"
              "DTS type configuration completed successfully.\n")
        self.assertTrue(dm.apply_output_ok(ok, 0))
        self.assertFalse(dm.apply_output_ok(ok, 1))
        self.assertFalse(dm.apply_output_ok("Error: Verification failed.", 1))

    def test_build_cmds_root_and_nonroot(self):
        self.assertEqual(
            dm.build_enum_cmd(True, "linaro"),
            "cd /tmp && /usr/sbin/dts_tool </dev/null; rm -f /tmp/current_dts_type.txt")
        self.assertEqual(
            dm.build_enum_cmd(False, "linaro"),
            "cd /tmp && echo 'linaro' | sudo -S -p '' sh -c '/usr/sbin/dts_tool </dev/null; "
            "rm -f /tmp/current_dts_type.txt'")
        self.assertEqual(
            dm.build_apply_cmd(True, "linaro", 4),
            "cd /tmp && printf '4\\n' | /usr/sbin/dts_tool")
        self.assertEqual(
            dm.build_apply_cmd(False, "linaro", 4),
            "cd /tmp && printf 'linaro\\n4\\n' | sudo -k -S -p '' /usr/sbin/dts_tool")
        # -k 必须存在：sudo 时间戳已缓存时不会读 stdin，密码会被当成编号
        self.assertIn("-k", dm.build_apply_cmd(False, "linaro", 4))
        self.assertEqual(
            dm.build_reboot_cmd(False, "linaro"),
            "echo 'linaro' | sudo -S -p '' reboot")


class FakeSSH:
    def __init__(self, responses):
        self.responses = list(responses)

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        return self.responses.pop(0)


class TestEnumerate(unittest.TestCase):
    def test_enumerate_ignores_exit_code(self):
        ssh = FakeSSH([(SAMPLE, "", 1)])  # 枚举正常返回 1
        parsed = dm.enumerate_types(ssh, True, "linaro")
        self.assertEqual(parsed.current, "bm1688_se9v1_16G")
        self.assertEqual(len(parsed.entries), 6)


if __name__ == "__main__":
    unittest.main()
