"""Task 11 静态 + 行为校验：SE13 网络脚本适配桌面拓扑

桌面拓扑下 PC 经 eth1 直连 DUT（DUT 192.168.150.1 / PC 192.168.150.223），
SSH/SFTP 上传脚本走的就是这条链路；eth0 是业务口，可能没插线、也可能没有 IP。

除了静态断言，本文件还用 PATH 桩命令真正跑脚本主体（TEST_NETWORK_NO_SUDO=1
旁路 sudo），锁定四条关键行为：
1. eth1 只读不改，且链路断开必须 FAIL；
2. eth0 已有 IP 时不得添加/删除任何地址；
3. 临时静态 IP 在 SIGTERM 中断后仍被删除；
4. 地址删除失败（板子仍残留测试 IP）必须进 FAIL 汇总，不能误报 PASS。
"""
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "platforms", "SE13", "scripts", "test_network.sh")

# 测试专用旁路：非 root 时跳过 sudo 提权，让桩命令环境可以执行脚本主体
TEST_SEAM_ENV = "TEST_NETWORK_NO_SUDO"

STUB_IP = r'''#!/bin/bash
echo "ip $*" >> "$STUB_TRACE"
case "$*" in
  "addr add "*) echo "$3" > "$STUB_STATE/eth0.addr"; exit 0 ;;
  "addr del "*)
      [ "${STUB_DEL_FAIL:-0}" = "1" ] && exit 1
      rm -f "$STUB_STATE/eth0.addr"; exit 0 ;;
  "addr show dev eth0")
      [ -f "$STUB_STATE/eth0.addr" ] && \
          echo "    inet $(cat "$STUB_STATE/eth0.addr") scope global eth0"
      exit 0 ;;
  "addr show dev eth1")
      echo "    inet 192.168.150.1/24 scope global eth1"; exit 0 ;;
esac
exit 0
'''

STUB_PING = r'''#!/bin/bash
echo "ping $*" >> "$STUB_TRACE"
if [ -n "${STUB_PING_FAIL_IF:-}" ]; then
    case "$*" in *"$STUB_PING_FAIL_IF"*) exit 1 ;; esac
fi
if [ -n "${STUB_PING_BLOCK_IF:-}" ]; then
    case "$*" in *"$STUB_PING_BLOCK_IF"*)
        : > "$STUB_STATE/ping.blocked"
        exec /bin/sleep 20 ;;
    esac
fi
exit 0
'''

# carrier 读取按网口分别返回，用来模拟 eth1 断链
STUB_CAT = r'''#!/bin/bash
case "$1" in
  /sys/class/net/eth1/carrier) echo "${STUB_CARRIER_ETH1:-1}"; exit 0 ;;
  /sys/class/net/eth0/carrier) echo "${STUB_CARRIER_ETH0:-1}"; exit 0 ;;
esac
exec /bin/cat "$@"
'''

STUB_ETHTOOL = '#!/bin/bash\necho "Speed: 1000Mb/s"\n'
STUB_FAIL = '#!/bin/bash\nexit 1\n'
STUB_TIMEOUT = '#!/bin/bash\nshift\nexec "$@"\n'
STUB_SLEEP = '#!/bin/bash\nexit 0\n'


class TestSe13NetworkScript(unittest.TestCase):
    def setUp(self):
        with open(SCRIPT, encoding="utf-8") as fh:
            self.text = fh.read()
        self.tmp = tempfile.TemporaryDirectory()
        self.stub_dir = os.path.join(self.tmp.name, "stub")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.stub_dir)
        os.makedirs(self.state_dir)
        self.trace = os.path.join(self.tmp.name, "trace.log")
        open(self.trace, "w").close()
        self._install_stubs()

    def tearDown(self):
        self.tmp.cleanup()

    # --- 静态断言 ---

    def test_syntax(self):
        r = subprocess.run(["bash", "-n", SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_eth0_ip_configuration_present(self):
        self.assertIn("--eth0-ip", self.text)
        self.assertIn("udhcpc", self.text)
        self.assertIn("ip addr add", self.text)

    def test_dhclient_fallback_present(self):
        # DHCP 第二方案：板子上可能只装了 dhclient
        self.assertIn("dhclient", self.text)

    def test_no_default_gateway_hard_fail(self):
        self.assertNotIn("无法获取默认网关", self.text)

    def test_eth1_pc_ip_kept(self):
        self.assertIn("192.168.150.223", self.text)
        self.assertIn("--pc-ip", self.text)
        self.assertRegex(self.text, r"ping\s+[^\n]*-I\s+eth1")

    def test_eth1_never_modified(self):
        # 上传链路不能被脚本改动：不允许对 eth1 做添加/删除/清空地址或 down
        self.assertIsNone(
            re.search(r"ip addr (add|del|flush)[^\n]*\beth1\b", self.text),
            "脚本不应修改 eth1 地址")
        self.assertIsNone(
            re.search(r"ip link set eth1 (down|up)", self.text),
            "脚本不应改动 eth1 链路状态")
        self.assertNotIn("ip addr flush", self.text)

    def test_restore_eth0(self):
        self.assertIn("ip addr del", self.text)
        # 清理必须挂在 trap 上，保证异常/中断退出也能恢复
        self.assertRegex(self.text, r"trap\s+\w+\s+EXIT")

    def test_eth0_args_and_defaults(self):
        self.assertIn("--eth0-peer", self.text)
        self.assertIn("--eth0-gw", self.text)
        self.assertIn("192.168.1.100", self.text)
        self.assertIn("--help", self.text)

    def test_sentinel_output(self):
        self.assertIn("QA_PASS_NETWORK", self.text)
        self.assertIn("print_summary", self.text)

    # --- 行为断言（桩命令，真跑脚本） ---

    def test_eth0_with_existing_ip_adds_no_address(self):
        self._set_eth0_addr("192.168.1.50/24")
        r = self._run()
        trace = self._read_trace()
        self.assertNotIn("addr add", trace)
        self.assertNotIn("addr del", trace)
        self.assertIn("SKIP: eth0 连通性", r.stdout)   # 无对端只校验链路
        self.assertIn("QA_PASS_NETWORK", r.stdout)

    def test_eth1_link_down_fails(self):
        r = self._run(STUB_CARRIER_ETH1="0")
        self.assertIn("FAIL: eth1 连通性", r.stdout)
        self.assertIn("QA_FAIL_NETWORK", r.stdout)
        self.assertNotIn("QA_PASS_NETWORK", r.stdout)

    def test_eth0_is_brought_up_before_link_check(self):
        # admin-down 时 carrier 读取报 EINVAL，必须先 up 再判载波，否则 eth0 永远测不到
        self._run()
        lines = self._read_trace().splitlines()
        up = next(i for i, ln in enumerate(lines) if ln == "ip link set eth0 up")
        show = next(i for i, ln in enumerate(lines)
                    if ln == "ip addr show dev eth0")
        self.assertLess(up, show)

    def test_sigterm_after_static_add_still_deletes_ip(self):
        env = self._env(STUB_PING_BLOCK_IF="eth0")
        # 指定对端，脚本才会真的 ping eth0，从而停在桩命令里等待被中断
        proc = subprocess.Popen(
            ["bash", SCRIPT, "--eth0-peer", "192.168.1.1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=env, start_new_session=True)
        marker = os.path.join(self.state_dir, "ping.blocked")
        out = None
        reached = False
        try:
            deadline = time.time() + 10
            while time.time() < deadline and not os.path.exists(marker):
                time.sleep(0.05)
            reached = os.path.exists(marker)
            if reached:
                self.assertTrue(os.path.exists(
                    os.path.join(self.state_dir, "eth0.addr")))
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                out = proc.communicate(timeout=10)[0]
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.communicate()

        self.assertTrue(reached, "脚本未走到 eth0 ping 阶段")
        trace = self._read_trace()
        self.assertIn("ip addr add", trace)
        self.assertIn("ip addr del", trace)
        self.assertFalse(os.path.exists(
            os.path.join(self.state_dir, "eth0.addr")))
        self.assertNotIn("QA_PASS_NETWORK", out)

    def test_cleanup_failure_is_reported_as_fail(self):
        # 删除命令失败且地址仍在：必须记 FAIL 进汇总，不能残留测试 IP 还报 PASS
        r = self._run(STUB_DEL_FAIL="1")
        self.assertIn("ip addr del", self._read_trace())
        self.assertIn("FAIL: eth0 地址恢复", r.stdout)
        self.assertIn("QA_FAIL_NETWORK", r.stdout)
        self.assertNotIn("QA_PASS_NETWORK", r.stdout)

    # --- 桩环境辅助 ---

    def _install_stubs(self):
        stubs = {
            "ip": STUB_IP,
            "ping": STUB_PING,
            "cat": STUB_CAT,
            "ethtool": STUB_ETHTOOL,
            "udhcpc": STUB_FAIL,
            "dhclient": STUB_FAIL,
            "timeout": STUB_TIMEOUT,
            "sleep": STUB_SLEEP,
        }
        for name, body in stubs.items():
            path = os.path.join(self.stub_dir, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR
                     | stat.S_IXGRP | stat.S_IXOTH
                     | stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    def _env(self, **extra):
        env = os.environ.copy()
        env["PATH"] = self.stub_dir + os.pathsep + env.get("PATH", "")
        env[TEST_SEAM_ENV] = "1"
        env["STUB_TRACE"] = self.trace
        env["STUB_STATE"] = self.state_dir
        env.update(extra)
        return env

    def _run(self, **extra):
        return subprocess.run(
            ["bash", SCRIPT], capture_output=True, text=True,
            env=self._env(**extra), timeout=30)

    def _read_trace(self):
        with open(self.trace, encoding="utf-8") as fh:
            return fh.read()

    def _set_eth0_addr(self, cidr):
        with open(os.path.join(self.state_dir, "eth0.addr"), "w",
                  encoding="utf-8") as fh:
            fh.write(cidr)


if __name__ == "__main__":
    unittest.main()
