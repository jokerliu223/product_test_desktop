"""IP 段设备扫描器

并发 ping + SSH 端口检测，对在线设备读取芯片/内存等信息。
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Callable

from .dts_catalog import DtsCatalog
from .dts_manager import read_current_type
from .ssh_client import SSHClient


class DeviceScanner:
    """IP 段并发扫描"""

    def __init__(self, log_callback: Callable[[str], None] = None):
        self._log = log_callback or (lambda msg: None)
        self._ssh_cred = {}

    def scan(self, ip_start: str, ip_end: str,
             user: str, password: str,
             port: int = 22, max_workers: int = 50,
             stop_event=None) -> List[Dict]:
        """扫描 IP 段，返回发现的设备列表

        Args:
            ip_start, ip_end: IP 范围，如 "192.168.1.1", "192.168.1.254"
            user, password, port: SSH 登录信息
            max_workers: 并发线程数
            stop_event: 可选 threading.Event；自动产测停止时用它尽快中断
                        （手动扫描不传，行为不变）

        Returns:
            [{ip, chip_type, dts_type, ddr_size, fw_version, platform, online, ssh_ok}, ...]
        """
        if stop_event is not None and stop_event.is_set():
            return []
        self._ssh_cred = {"user": user, "password": password, "port": port}
        ips = self._gen_ip_range(ip_start, ip_end)
        self._log(f"扫描 {len(ips)} 个 IP ({ip_start}~{ip_end})...")

        # Phase 1: TCP 端口检测（22端口），不用 ping 避免 Windows 防火墙弹窗
        online_ips = self._tcp_scan(ips, max_workers, stop_event)
        if stop_event is not None and stop_event.is_set():
            return []
        self._log(f"在线设备: {len(online_ips)} 台")

        # Phase 2: 并发 SSH 端口检测 + 信息读取
        devices = []
        with ThreadPoolExecutor(max_workers=min(max_workers, 20)) as pool:
            futures = {pool.submit(self._probe_device, ip, stop_event): ip
                       for ip in online_ips}
            for future in as_completed(futures):
                if stop_event is not None and stop_event.is_set():
                    break
                info = future.result()
                if info:
                    devices.append(info)
                    self._log(f"发现: {info['ip']} ({info.get('chip_type','?')})")

        self._log(f"共发现 {len(devices)} 台设备")
        return devices

    # ---- internal ----

    def _gen_ip_range(self, start: str, end: str) -> List[str]:
        """生成 IP 列表"""
        def ip_to_int(s):
            parts = s.split(".")
            return (int(parts[0]) << 24) + (int(parts[1]) << 16) + \
                   (int(parts[2]) << 8) + int(parts[3])

        def int_to_ip(n):
            return f"{(n>>24)&0xff}.{(n>>16)&0xff}.{(n>>8)&0xff}.{n&0xff}"

        a, b = ip_to_int(start), ip_to_int(end)
        if a > b:
            a, b = b, a
        return [int_to_ip(i) for i in range(a, min(b + 1, a + 254))]

    def _tcp_scan(self, ips: List[str], max_workers: int,
                  stop_event=None) -> List[str]:
        """并发 TCP 端口检测（不用 ping，避免 Windows 防火墙弹窗）"""
        online = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(SSHClient.is_ssh_alive, ip, 1): ip for ip in ips}
            for f in as_completed(futures):
                if stop_event is not None and stop_event.is_set():
                    break
                ip = futures[f]
                try:
                    if f.result():
                        online.append(ip)
                except Exception:
                    pass
        return online

    def _probe_device(self, ip: str, stop_event=None) -> Dict:
        """探测单个设备"""
        info = {"ip": ip, "online": True, "ssh_ok": False,
                "chip_type": "?", "ddr_size": "?", "fw_version": "?",
                "platform": "?", "dts_type": "?"}

        def stopped() -> bool:
            return stop_event is not None and stop_event.is_set()

        # SSH 端口检测
        if stopped() or not SSHClient.is_ssh_alive(ip):
            return info

        # 尝试 SSH 连接并读取设备信息
        ssh = SSHClient()
        try:
            ok = ssh.connect(ip, user=self._ssh_cred.get("user", "linaro"),
                            password=self._ssh_cred.get("password", "linaro"),
                            port=self._ssh_cred.get("port", 22),
                            timeout=5, quiet=True)
            if not ok or stopped():
                return info

            info["ssh_ok"] = True

            if stopped():
                return info

            # DTS 类型自带芯片名，比 devmem 读数更可靠（SE13 的 devmem 地址不同），
            # 因此能读到就直接据此判定芯片与平台，读不到才退回 devmem 探测
            dts = read_current_type(ssh, self._ssh_cred.get("password", "linaro"))
            if dts:
                info["dts_type"] = dts
                chip_prefix = DtsCatalog.normalize(dts).split("_")[0]
                if chip_prefix:
                    info["chip_type"] = chip_prefix
                    info["platform"] = ("SE13" if chip_prefix.startswith("cv84x6")
                                        else "SE9")
            else:
                # 芯片型号
                stdout, _, _ = ssh.exec_cmd(
                    "busybox devmem 0x27102014 2>/dev/null", timeout=5,
                    sudo=True, sudo_password=self._ssh_cred.get("password", "linaro"))
                val = stdout.strip().lower()
                if val in ("0x00000000", "0x000001ff"):
                    info["chip_type"] = "bm1688"
                    info["platform"] = "SE9"
                elif val in ("0x000000f9", "0x000000c1"):
                    info["chip_type"] = "cv186ah"
                    info["platform"] = "SE9"
                else:
                    # 可能是 SE13 (cv84x6), devmem 地址可能不同
                    info["chip_type"] = val or "?"

            # DDR (仅 SE9 有效)
            if stopped():
                return info
            stdout, _, _ = ssh.exec_cmd("show_ddr 2>/dev/null", timeout=5,
                                        sudo=True, sudo_password=self._ssh_cred.get("password", "linaro"))
            if stdout:
                import re
                m = re.search(r"SIZE\s*:\s*(\d+)\s*(GB|MB)", stdout, re.IGNORECASE)
                if m:
                    size = int(m.group(1))
                    if m.group(2).upper() == "MB":
                        size //= 1024
                    info["ddr_size"] = f"{size}GB"

            # 固件版本
            if stopped():
                return info
            stdout, _, _ = ssh.exec_cmd("bm_version 2>/dev/null || cat /proc/version 2>/dev/null | head -1",
                                        timeout=5, sudo=True, sudo_password=self._ssh_cred.get("password", "linaro"))
            if stdout.strip():
                info["fw_version"] = stdout.strip().split("\n")[0][:60]

        except Exception as e:
            self._log(f"探测 {ip} 异常: {e}")
        finally:
            ssh.close()

        return info
