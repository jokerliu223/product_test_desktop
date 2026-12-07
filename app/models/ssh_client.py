"""SSH 客户端封装（基于 paramiko）

从 GitHub product_test backend/engine/ssh_client.py 直接适配。
改动：去掉 logging，改用回调；跨平台 ping；recv_exit_status 超时保护；Windows SFTP 路径修复。
"""
import paramiko
import os
import sys
import socket
import subprocess
import posixpath
import threading
from pathlib import Path
from typing import Optional, Callable

# SFTP 通道空闲超时：paramiko 默认无超时，对端卡住时 put 会永久阻塞，
# 自动产测每轮都上传测试文件，必须设一个上界让线程能退出。
SFTP_TIMEOUT_SECONDS = 120


class SSHClient:
    """SSH 客户端

    封装 paramiko 操作：
    - 连接管理：connect(ip, user, password)
    - 命令执行：exec_cmd(cmd, timeout) -> (stdout, stderr, exit_code)
    - 文件传输：upload_file / upload_directory
    - 设备存活检测：is_ssh_alive / is_ip_alive
    """

    def __init__(self, log_callback: Callable[[str], None] = None):
        self._client: Optional[paramiko.SSHClient] = None
        self._sftp: Optional[paramiko.SFTPClient] = None
        self.ip: str = ""
        self._log = log_callback or (lambda msg: print(msg, file=sys.stderr))

    @property
    def is_connected(self) -> bool:
        return (self._client is not None
                and self._client.get_transport() is not None
                and self._client.get_transport().is_active())

    def connect(self, ip: str, user: str, password: str,
                port: int = 22, timeout: int = 10, quiet: bool = False) -> bool:
        """建立 SSH 连接（已有连接则先关闭，支持 reconnect）"""
        self._close_inner()

        self.ip = ip
        self._client = paramiko.SSHClient()
        self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self._client.connect(ip, port=port, username=user,
                                password=password, timeout=timeout)
            transport = self._client.get_transport()
            if transport:
                transport.set_keepalive(30)
            self._log(f"SSH 连接 {ip} 成功")
            return True
        except Exception:
            if not quiet:
                self._log(f"SSH 连接 {ip} 失败")
            # P1-1 fix: 确保 connect 失败的 transport/socket 被关闭
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
            return False

    def _recv_exit_status_timeout(self, channel, timeout: int) -> int:
        """在独立线程中等待 recv_exit_status，支持整体超时。

        P0-1 fix: paramiko 的 recv_exit_status 内部用 status_event.wait()
        无限阻塞。这里用线程 + join(timeout) 防止命令超时后线程挂死。
        """
        result = [-1]  # mutable container

        def waiter():
            try:
                result[0] = channel.recv_exit_status()
            except Exception:
                pass

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        t.join(timeout=timeout + 5)  # 额外 5s 缓冲
        if t.is_alive():
            # 超时：强行关闭 channel 让远程进程终止
            try:
                channel.close()
            except Exception:
                pass
            return -1
        return result[0]

    def exec_cmd(self, cmd: str, timeout: int = 30,
                 sudo: bool = False, sudo_password: str = "") -> tuple:
        """执行命令 -> (stdout: str, stderr: str, exit_code: int)"""
        if not self.is_connected:
            raise RuntimeError(f"SSH 未连接到 {self.ip}")

        if sudo and sudo_password:
            # 注意：产线环境 DUT 密码固定为 linaro，此方式适用于受控环境
            cmd = f"echo '{sudo_password}' | sudo -S {cmd}"

        stdin = stdout = stderr = None
        try:
            stdin, stdout, stderr = self._client.exec_command(
                cmd, timeout=timeout)
            stdout_str = stdout.read().decode(errors="ignore")
            stderr_str = stderr.read().decode(errors="ignore")
            exit_code = self._recv_exit_status_timeout(
                stdout.channel, timeout)
            return stdout_str, stderr_str, exit_code
        except Exception as e:
            self._log(f"SSH 执行命令失败 [{self.ip}]: {e}")
            return "", str(e), -1
        finally:
            # 清理 channel（防止资源泄漏）
            for obj in (stdin, stdout, stderr):
                if obj is not None:
                    try:
                        obj.channel.close()
                    except Exception:
                        pass

    def open_sftp(self) -> Optional[paramiko.SFTPClient]:
        """打开 SFTP 通道"""
        if not self.is_connected:
            return None
        if self._sftp:
            return self._sftp
        try:
            self._sftp = self._client.open_sftp()
            # 给 SFTP 通道设置 socket 超时，避免 upload 卡死拖住整个测试线程
            try:
                self._sftp.get_channel().settimeout(SFTP_TIMEOUT_SECONDS)
            except Exception:
                pass
        except Exception as e:
            self._log(f"打开 SFTP 失败: {e}")
            return None
        return self._sftp

    def pipe_file_to_cmd(self, local_file: str, remote_cmd: str,
                         timeout: int = 600,
                         on_progress: Callable = None) -> tuple:
        """管道传输：本地文件 stdin -> 远程命令（不占用 DUT 磁盘）

        注意: 大量文件建议用 SFTP upload_directory。
        Returns: (stdout, stderr, exit_code)
        """
        if not self.is_connected:
            raise RuntimeError(f"SSH 未连接到 {self.ip}")

        total_bytes = os.path.getsize(local_file)
        stdin = stdout = stderr = None
        try:
            stdin, stdout, stderr = self._client.exec_command(
                remote_cmd, timeout=timeout)
            with open(local_file, "rb") as f:
                chunk_size = 1024 * 1024
                total = 0
                while True:
                    chunk = f.read(chunk_size)
                    if not chunk:
                        break
                    stdin.write(chunk)
                    total += len(chunk)
                    if on_progress:
                        on_progress(total, total_bytes)
            if stdin is not None:
                stdin.close()
                stdin.channel.shutdown_write()
            if on_progress:
                on_progress(total, total_bytes)
            stdout_str = stdout.read().decode(errors="ignore") if stdout else ""
            stderr_str = stderr.read().decode(errors="ignore") if stderr else ""
            exit_code = self._recv_exit_status_timeout(
                stdout.channel, timeout) if stdout else -1
            return stdout_str, stderr_str, exit_code
        except Exception as e:
            self._log(f"管道传输失败: {e}")
            return "", str(e), -1
        finally:
            for obj in (stdin, stdout, stderr):
                if obj is not None:
                    try:
                        obj.channel.close()
                    except Exception:
                        pass

    def upload_file(self, local_file: str, remote_file: str) -> bool:
        """通过 SFTP 上传单个文件"""
        sftp = self.open_sftp()
        if not sftp:
            self._log("SFTP 通道不可用")
            return False
        try:
            sftp.put(local_file, remote_file)
            return True
        except Exception as e:
            self._log(f"SFTP 上传单文件失败: {e}")
            return False

    def upload_directory(self, local_dir: str, remote_dir: str) -> bool:
        """通过 SFTP 上传整个目录（递归）

        P0-3 fix: 远程路径使用 posixpath（Linux DUT），不用 os.path（Windows 下会产反斜杠）。
        """
        sftp = self.open_sftp()
        if not sftp:
            self._log("SFTP 通道不可用")
            return False

        local_path = Path(local_dir)
        if not local_path.is_dir():
            self._log(f"本地目录不存在: {local_dir}")
            return False

        try:
            for root, dirs, files in os.walk(str(local_path)):
                rel_root = Path(root).relative_to(local_path)
                # 远程路径用 posixpath 拼接（DUT 是 Linux）
                if str(rel_root) != ".":
                    remote_root = posixpath.join(remote_dir, str(rel_root).replace("\\", "/"))
                else:
                    remote_root = remote_dir

                try:
                    sftp.stat(remote_root)
                except FileNotFoundError:
                    sftp.mkdir(remote_root)

                for fname in files:
                    local_file = str(Path(root) / fname)
                    remote_file = posixpath.join(remote_root, fname)
                    sftp.put(local_file, remote_file)

            self._log(f"目录上传完成: {local_dir} -> {remote_dir}")
            return True
        except Exception as e:
            self._log(f"SFTP 上传失败: {e}")
            return False

    def exec_cmd_remote(self, cmd: str, timeout: int = 30,
                        sudo: bool = False, sudo_password: str = "") -> tuple:
        """exec_cmd 别名"""
        return self.exec_cmd(cmd, timeout=timeout,
                             sudo=sudo, sudo_password=sudo_password)

    def close(self):
        """关闭连接"""
        if not (self._sftp or self._client):
            return  # P2-4 fix: 避免重复日志
        self._close_inner()
        self._log(f"SSH 连接 {self.ip} 已关闭")

    def _close_inner(self):
        """内部清理，不打印日志"""
        if self._sftp:
            try:
                self._sftp.close()
            except Exception:
                pass
            self._sftp = None
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    @staticmethod
    def is_ssh_alive(ip: str, timeout: int = 1) -> bool:
        """检测 22 端口 TCP 连通性（不验证是否真的 SSH 服务）"""
        try:
            with socket.create_connection((ip, 22), timeout=timeout):
                return True
        except Exception:
            return False

    @staticmethod
    def is_ip_alive(ip: str, timeout: int = 3) -> bool:
        """检测 IP 是否可达（跨平台：Linux ping -c / Windows ping -n）"""
        try:
            if sys.platform == "win32":
                result = subprocess.run(
                    ["ping", "-n", "1", "-w", str(timeout * 1000), ip],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                result = subprocess.run(
                    ["ping", "-c", "1", "-W", str(timeout), ip],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return result.returncode == 0
        except Exception:
            return False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
