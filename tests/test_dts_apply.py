import unittest

from app.models import dts_manager as dm

ENUM_OUT = """Current DTS type: bm1688_se9v1_8G
 1) bm1688_se9v1_4G
 2) bm1688_se9v1_8G
 3) bm1688_se9v1_16G
 4) cv186ah_se9v1_16G
"""

OK_OUT = ("Success: DTS type verified: bm1688_se9v1_16G\n"
          "DTS type configuration completed successfully.\n")


class FakeSSH:
    def __init__(self, responses):
        self.responses = list(responses)
        self.commands = []

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        self.commands.append(cmd)
        return self.responses.pop(0)


class TestMismatches(unittest.TestCase):
    def test_mixed_chip_and_diff(self):
        devices = [
            {"ip": "1.1.1.1", "dts_type": "bm1688_se9v1_8G", "chip_type": "bm1688"},
            {"ip": "1.1.1.2", "dts_type": "cv186ah_se9v1_16G", "chip_type": "cv186ah"},
            {"ip": "1.1.1.3", "dts_type": "?", "chip_type": "?"},
            {"ip": "1.1.1.4", "dts_type": "bm1688_se9v1_16G", "chip_type": "bm1688"},
        ]
        out = dm.find_dts_mismatches(devices, "bm1688_se9v1_16G")
        self.assertEqual([m["ip"] for m in out], ["1.1.1.1", "1.1.1.2"])
        self.assertEqual([m["reason"] for m in out], ["diff", "chip"])

    def test_empty_target_returns_empty(self):
        self.assertEqual(dm.find_dts_mismatches(
            [{"ip": "1.1.1.1", "dts_type": "x", "chip_type": "y"}], ""), [])

    def test_chip_derived_from_dts_type_when_chip_unknown(self):
        # 芯片探测失败时用 dts_type 前缀判定，仍要标成芯片不符而非普通 diff
        devices = [
            {"ip": "1.1.1.9", "dts_type": "cv186ah_se9v1_16G", "chip_type": "?"},
        ]
        out = dm.find_dts_mismatches(devices, "bm1688_se9v1_16G")
        self.assertEqual([m["reason"] for m in out], ["chip"])


class TestApplyOne(unittest.TestCase):
    def test_chip_guard_blocks_before_any_write(self):
        ssh = FakeSSH([])
        ok, msg = dm.apply_one(ssh, True, "linaro", "bm1688_se9v1_16G", "cv186ah")
        self.assertFalse(ok)
        self.assertIn("芯片不符", msg)
        self.assertEqual(ssh.commands, [])

    def test_unknown_chip_refuses_write(self):
        # 芯片无法识别时必须拒绝，不能把“未知”当成“可能匹配”放行
        for chip in ("", "?", "  "):
            ssh = FakeSSH([])
            ok, msg = dm.apply_one(ssh, True, "linaro", "bm1688_se9v1_16G", chip)
            self.assertFalse(ok)
            self.assertIn("无法识别芯片", msg)
            self.assertEqual(ssh.commands, [])

    def test_target_not_in_list(self):
        ssh = FakeSSH([(ENUM_OUT, "", 1)])
        ok, msg = dm.apply_one(ssh, True, "linaro", "bm1688_se9v1_12G", "bm1688")
        self.assertFalse(ok)
        self.assertIn("不支持", msg)
        self.assertEqual(len(ssh.commands), 1)  # 只枚举，未写

    def test_apply_success(self):
        ssh = FakeSSH([(ENUM_OUT, "", 1), (OK_OUT, "", 0)])
        ok, msg = dm.apply_one(ssh, True, "linaro", "bm1688_se9v1_16G", "bm1688")
        self.assertTrue(ok)
        self.assertIn("printf '3\\n'", ssh.commands[1])


class FakeSSHClient:
    """替换 dts_manager.SSHClient 的假客户端，按命令内容返回脚本化结果"""

    instances = []

    def __init__(self, log_callback=None):
        self.commands = []
        self.ip = ""
        FakeSSHClient.instances.append(self)

    def connect(self, ip, user, password, port=22, timeout=10, quiet=False):
        self.ip = ip
        return True

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        self.commands.append(cmd)
        if cmd == "id -u":
            return "0\n", "", 0
        if "</dev/null" in cmd:
            return ENUM_OUT, "", 1  # 枚举正常返回 1
        if "/usr/sbin/dts_tool" in cmd:
            return OK_OUT, "", 0
        if "reboot" in cmd:
            return "", "", -1  # 重启后连接断开
        return "", "", 0

    def close(self):
        pass


class TestWorker(unittest.TestCase):
    def setUp(self):
        self._orig_client = dm.SSHClient
        dm.SSHClient = FakeSSHClient
        FakeSSHClient.instances = []

    def tearDown(self):
        dm.SSHClient = self._orig_client

    def _run(self, devices):
        results = []
        worker = dm.DtsApplyWorker(
            devices, "bm1688_se9v1_16G",
            {"user": "linaro", "password": "linaro", "port": 22})
        worker.done_signal.connect(results.extend)
        worker.run()  # 直接同步执行，避免线程调度带来的不确定性
        return results

    def test_success_applies_then_reboots(self):
        results = self._run([{"ip": "1.1.1.1", "chip_type": "bm1688"}])
        self.assertTrue(results[0]["ok"])
        cmds = FakeSSHClient.instances[0].commands
        apply_at = [i for i, c in enumerate(cmds) if "/usr/sbin/dts_tool" in c
                    and "</dev/null" not in c]
        reboot_at = [i for i, c in enumerate(cmds) if "reboot" in c]
        self.assertEqual(len(apply_at), 1)
        self.assertEqual(len(reboot_at), 1)
        self.assertLess(apply_at[0], reboot_at[0])

    def test_chip_mismatch_never_writes_or_reboots(self):
        results = self._run([{"ip": "1.1.1.2", "chip_type": "cv186ah"}])
        self.assertFalse(results[0]["ok"])
        cmds = FakeSSHClient.instances[0].commands
        self.assertEqual(cmds, ["id -u"])  # 芯片守卫在枚举前拦截
        self.assertFalse(any("reboot" in c for c in cmds))

    def test_unknown_chip_type_derived_from_dts_type_blocks_chip_mismatch(self):
        # chip_type 探测失败但 dts_type 已知时，用类型前缀推导出 cv186ah 并拦截
        results = self._run([{"ip": "1.1.1.4", "chip_type": "?",
                              "dts_type": "cv186ah_se9v1_16G"}])
        self.assertFalse(results[0]["ok"])
        self.assertIn("芯片不符", results[0]["msg"])
        cmds = FakeSSHClient.instances[0].commands
        self.assertEqual(cmds, ["id -u"])
        self.assertFalse(any("reboot" in c for c in cmds))

    def test_unknown_chip_type_derived_from_matching_dts_type_allows_write(self):
        results = self._run([{"ip": "1.1.1.5", "chip_type": "?",
                              "dts_type": "bm1688_se9v1_8G"}])
        self.assertTrue(results[0]["ok"])
        cmds = FakeSSHClient.instances[0].commands
        self.assertTrue(any("</dev/null" in c for c in cmds))
        self.assertTrue(any("reboot" in c for c in cmds))

    def test_unidentifiable_chip_refuses_before_enum(self):
        results = self._run([{"ip": "1.1.1.6", "chip_type": "?",
                              "dts_type": "?"}])
        self.assertFalse(results[0]["ok"])
        self.assertIn("无法识别芯片", results[0]["msg"])
        cmds = FakeSSHClient.instances[0].commands
        self.assertEqual(cmds, ["id -u"])
        self.assertFalse(any("reboot" in c for c in cmds))


if __name__ == "__main__":
    unittest.main()
