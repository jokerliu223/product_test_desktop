"""自动产测 — 持续扫描 + 逐台 DTS 校验/写入 + 测试

产线操作员打开程序后无需手动点「扫描设备」：后台按固定间隔扫描配置的
IP 段，发现设备后**串行**执行「DTS 检查/写入 → 测试 → 结果弹窗 → 冷却 →
同一台再测」。任一时刻最多只有一台设备处于处理中，避免两套流程并发写盘。

线程模型：
- AutoScanWorker  : 循环扫描 IP 段（QThread）；
- AutoDtsWorker   : 单台设备的 SSH 连接 + 读取当前 DTS + 必要时写入/重启；
- AutoTestController(QObject): 串联扫描结果与 DTS 线程，并维护串行状态机。

测试注入点：控制器通过 ``_scan_worker_factory`` / ``_dts_worker_factory``
创建后台对象；单元测试可替换为假 worker，从而不触发真实扫描/SSH/写盘。
"""
import threading
from typing import List

from PyQt5.QtCore import QObject, QThread, QTimer, pyqtSignal

from app.models.device_scanner import DeviceScanner
from app.models.dts_catalog import DtsCatalog
from app.models.dts_manager import (
    apply_one,
    is_dts_mismatch,
    read_current_type,
    reboot,
)
from app.models.ssh_client import SSHClient

# 扫描间隔：太短会频繁 SSH（产线设备多时压力大），太长则发现新设备慢
DEFAULT_SCAN_INTERVAL = 10
# 测试完成后同一台设备的冷却时间；设备保持连接时继续复测
DEFAULT_COOLDOWN_MS = 5000


class AutoScanWorker(QThread):
    """按固定间隔循环扫描 IP 段

    devices_signal(list) 每次扫描完成后发出的完整设备列表
    error_signal(str)    单次扫描异常（下一轮继续，不退出线程）
    """

    devices_signal = pyqtSignal(list)
    error_signal = pyqtSignal(str)

    def __init__(self, scanner_factory=None, parent=None):
        super().__init__(parent)
        self._stop_event = threading.Event()
        self._params = None
        self._interval = DEFAULT_SCAN_INTERVAL
        self._scanner_factory = scanner_factory or DeviceScanner

    def set_params(self, ip_start: str, ip_end: str, user: str,
                   password: str, port: int = 22):
        self._params = (ip_start, ip_end, user, password, port)

    def set_interval(self, seconds: int = DEFAULT_SCAN_INTERVAL):
        # 至少 1 秒，避免误配成 0 造成忙轮询
        self._interval = max(1, int(seconds))

    def stop(self):
        # 只置事件：run() 里的 scan() 结束后会检查该事件，不再发结果
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            params = self._params
            if params is None:
                break
            try:
                scanner = self._scanner_factory(
                    log_callback=lambda m: None)
                devices = scanner.scan(*params)
                if not self._stop_event.is_set():
                    self.devices_signal.emit(devices)
            except Exception as exc:  # 单轮失败不能让扫描循环退出
                if not self._stop_event.is_set():
                    self.error_signal.emit(str(exc))
            # 用 Event.wait 而不是 sleep：stop() 置位后立即唤醒，响应停止按钮
            self._stop_event.wait(self._interval)


class AutoDtsWorker(QThread):
    """对单台设备执行 DTS 检查/写入（后台线程）

    ready_signal(str)        当前 DTS 已与目标一致，可以开始测试
    rebooted_signal(str)     已写入目标 DTS 并下发重启
    error_signal(str, str)   (ip, 原因)；本轮跳过该设备，等下一轮扫描重试
    """

    ready_signal = pyqtSignal(str)
    rebooted_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str, str)

    def __init__(self, dut_ip: str, ssh_cred: dict, platform_name: str,
                 target: str, device: dict, ssh_factory=None, parent=None):
        super().__init__(parent)
        self.dut_ip = dut_ip
        self.ssh_cred = dict(ssh_cred or {})
        self.platform_name = platform_name
        self.target = target
        # 扫描结果只作参考；DTS 以本轮重新读取的值为准
        self.device = dict(device or {})
        self._ssh_factory = ssh_factory or SSHClient
        self._stop_event = threading.Event()
        self._ssh = None

    def stop(self):
        # 关闭 SSH 可打断阻塞中的 recv；run() 在关键节点也会检查事件
        self._stop_event.set()
        ssh = self._ssh
        if ssh is not None:
            try:
                ssh.close()
            except Exception:
                pass

    def run(self):
        ip = self.dut_ip
        try:
            ssh = self._ssh_factory()
            self._ssh = ssh
            user = self.ssh_cred.get("user", "linaro")
            password = self.ssh_cred.get("password", "")
            port = self.ssh_cred.get("port", 22)
            if not ssh.connect(ip, user, password, port=port):
                self._emit_error("SSH 连接失败")
                return
            if self._stop_event.is_set():
                return

            stdout, _, _ = ssh.exec_cmd("id -u", timeout=10)
            is_root = (stdout or "").strip() == "0"

            current = read_current_type(ssh, password)
            if self._stop_event.is_set():
                return
            if not current:
                # 读不到权威值时不猜、不测试：下一轮扫描再试
                self._emit_error("无法读取当前 DTS，本轮跳过")
                return

            device = dict(self.device)
            device["dts_type"] = current
            if not is_dts_mismatch(device, self.target):
                self.ready_signal.emit(ip)
                return

            chip = _resolve_chip(device, current)
            ok, msg = apply_one(ssh, is_root, password, self.target, chip)
            if not ok:
                self._emit_error(msg)
                return
            if self._stop_event.is_set():
                # 已请求停止：不再下发重启，交给下一轮自动产测
                return
            reboot(ssh, is_root, password)
            self.rebooted_signal.emit(ip)
        except Exception as exc:
            self._emit_error("异常：%s" % exc)
        finally:
            ssh = self._ssh
            self._ssh = None
            if ssh is not None:
                try:
                    ssh.close()
                except Exception:
                    pass

    def _emit_error(self, message: str):
        if not self._stop_event.is_set():
            self.error_signal.emit(self.dut_ip, message)


def _resolve_chip(device: dict, current_type: str) -> str:
    """写入前确定设备芯片

    优先用扫描到的 chip_type；未知时再从（刚重读的）DTS 类型串派生。
    与 dts_manager._device_chip 同义，但这里以重读值为准，避免扫描缓存过期。
    """
    chip = (device.get("chip_type") or "").strip()
    if chip not in ("", "?"):
        return chip
    parsed = DtsCatalog.parse_type(current_type or device.get("dts_type", ""))
    return parsed[0] if parsed else ""


class AutoTestController(QObject):
    """自动产测串行状态机

    信号：
      devices_signal(list)   扫描结果（供界面刷新设备表）
      run_test_signal(str)   请求对某 IP 启动测试
      status_signal(str)     状态文案（工具栏/状态栏）
      need_dts_signal()      未配置目标 DTS，需要操作员先配置
      stopped_signal()       已停止
    """

    devices_signal = pyqtSignal(list)
    run_test_signal = pyqtSignal(str)
    status_signal = pyqtSignal(str)
    need_dts_signal = pyqtSignal()
    stopped_signal = pyqtSignal()

    # 类级测试 seam：单元测试替换为假 worker，不产生真实网络/SSH
    _scan_worker_factory = AutoScanWorker
    _dts_worker_factory = AutoDtsWorker

    def __init__(self, parent=None, cooldown_ms: int = DEFAULT_COOLDOWN_MS,
                 scan_interval: int = DEFAULT_SCAN_INTERVAL):
        super().__init__(parent)
        self._cooldown_ms = max(0, int(cooldown_ms))
        self._scan_interval = scan_interval

        self._scan_worker = None
        self._dts_worker = None
        # 已完成但可能尚未退出的线程要保留引用，防止 QThread 在运行中被回收
        self._retired_workers = []

        self._running = False
        self._busy = False
        self._cooldown = False
        self._paused = False
        self._repeat_pending = False
        self._pending_device = None

        self._scan_params = None
        self._ssh_cred = {}
        self._platform_name = ""
        self._platform_dir = ""
        self._target = ""
        self._cases: List[str] = []
        self._write_oem = False
        self._oem_profile = ""

        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setSingleShot(True)
        self._cooldown_timer.timeout.connect(self._on_cooldown_done)

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------

    def is_running(self) -> bool:
        return self._running

    def is_busy(self) -> bool:
        return self._busy

    def start(self, params):
        """开始自动产测；params 为 (start,end,user,password,port) 或 dict"""
        if self._running:
            return
        self._apply_params(params)
        self._running = True
        self._busy = False
        self._cooldown = False
        self._repeat_pending = False
        self._pending_device = None
        # 由第一轮扫描结果触发 need_dts（只提示一次）
        self._paused = False
        self._start_scan_worker()
        self.status_signal.emit("自动产测：扫描设备中")

    def stop(self):
        """停止扫描并终止进行中的 DTS 操作"""
        self._running = False
        self._busy = False
        self._cooldown = False
        self._repeat_pending = False
        self._paused = False
        self._cooldown_timer.stop()

        scan, self._scan_worker = self._scan_worker, None
        dts, self._dts_worker = self._dts_worker, None
        for worker in (scan, dts):
            if worker is None:
                continue
            try:
                worker.stop()
            except Exception:
                pass
            try:
                worker.wait(3000)
            except Exception:
                pass
            self._retire(worker)
        self.status_signal.emit("自动产测：已停止")
        self.stopped_signal.emit()

    def set_platform(self, name: str, platform_dir: str, target: str):
        self._platform_name = name or ""
        self._platform_dir = platform_dir or ""
        self._target = target or ""
        # 配置到目标后解除暂停；目标被清空则重新暂停
        self._paused = not bool(self._target)

    def set_enabled_cases(self, cases: list, write_oem: bool,
                          oem_profile: str):
        self._cases = list(cases or [])
        self._write_oem = bool(write_oem)
        self._oem_profile = oem_profile or ""

    def enabled_cases(self) -> list:
        return list(self._cases)

    def notify_test_finished(self):
        """由测试执行面板在整批结束后调用：进入冷却，随后复测同一台"""
        if not self._running:
            return
        self._busy = False
        self._repeat_pending = True
        self.status_signal.emit(
            "测试完成，%d 秒后重新检测" % (self._cooldown_ms // 1000))
        self._start_cooldown()

    # ------------------------------------------------------------------
    # 扫描
    # ------------------------------------------------------------------

    def _apply_params(self, params):
        if isinstance(params, dict):
            start = params.get("ip_start", "")
            end = params.get("ip_end", "")
            user = params.get("user", "linaro")
            password = params.get("password", "")
            port = int(params.get("port", 22))
        else:
            start, end, user, password, port = params
        self._scan_params = (start, end, user, password, int(port))
        self._ssh_cred = {"user": user, "password": password,
                          "port": int(port)}

    def _start_scan_worker(self):
        worker = self._scan_worker_factory()
        worker.set_params(*self._scan_params)
        worker.set_interval(self._scan_interval)
        worker.devices_signal.connect(self._on_devices)
        worker.error_signal.connect(self._on_scan_error)
        self._scan_worker = worker
        worker.start()

    def _on_scan_error(self, message: str):
        if self._running:
            self.status_signal.emit("扫描异常：%s" % message)

    def _on_devices(self, devices):
        devices = list(devices or [])
        # 即使暂停/忙碌也要刷新设备表，让操作员看到扫描仍在进行
        self.devices_signal.emit(devices)
        if not self._running or self._busy or self._cooldown:
            return
        if not self._target:
            # 没有目标 DTS 时绝不启动测试：先让操作员配置（只提示一次）
            if not self._paused:
                self._paused = True
                self.need_dts_signal.emit()
            return
        if self._paused:
            return
        for device in devices:
            if device.get("ssh_ok"):
                self._start_dts_worker(device)
                return

    # ------------------------------------------------------------------
    # 单台 DTS
    # ------------------------------------------------------------------

    def _start_dts_worker(self, device: dict):
        ip = device.get("ip", "")
        if not ip:
            return
        self._busy = True
        self._pending_device = dict(device)
        worker = self._dts_worker_factory(
            ip, dict(self._ssh_cred), self._platform_name,
            self._target, dict(device))
        worker.ready_signal.connect(self._on_dts_ready)
        worker.rebooted_signal.connect(self._on_dts_rebooted)
        worker.error_signal.connect(self._on_dts_error)
        self._dts_worker = worker
        self.status_signal.emit("%s：检查 DTS" % ip)
        worker.start()

    def _on_dts_ready(self, ip: str):
        if not self._running:
            return
        # busy 保持为 True：测试进行中，扫描结果全部忽略，保证串行
        self._busy = True
        self.status_signal.emit("%s：DTS 正常，开始测试" % ip)
        self.run_test_signal.emit(ip)

    def _on_dts_rebooted(self, ip: str):
        if not self._running:
            return
        self._busy = False
        self._repeat_pending = False
        self.status_signal.emit("等待设备重启：%s" % ip)
        # 短暂冷却：避免重启前已发出的那轮扫描结果立刻把设备再抓一次
        self._start_cooldown()

    def _on_dts_error(self, ip: str, message: str):
        if not self._running:
            return
        self._busy = False
        self.status_signal.emit("DTS 处理失败 %s：%s" % (ip, message))

    # ------------------------------------------------------------------
    # 冷却 / 复测
    # ------------------------------------------------------------------

    def _start_cooldown(self):
        self._cooldown = True
        self._cooldown_timer.start(self._cooldown_ms)

    def _on_cooldown_done(self):
        self._cooldown_timer.stop()
        self._cooldown = False
        if not self._running:
            return
        if self._repeat_pending:
            self._repeat_pending = False
            device = self._pending_device
            if device and device.get("ssh_ok"):
                # 同一台设备保持连接：冷却结束立即复测，不等下一轮扫描
                self.status_signal.emit(
                    "%s：冷却结束，重新检测" % device.get("ip", ""))
                self._start_dts_worker(device)
                return
        self.status_signal.emit("自动产测：等待设备")

    def _retire(self, worker):
        """保留已停止 worker 的引用，直到其线程真正退出"""
        self._retired_workers.append(worker)
        try:
            worker.finished.connect(self._on_worker_finished)
        except Exception:
            # 假 worker / 非 QThread 对象没有 finished 信号，忽略即可
            pass

    def _on_worker_finished(self):
        sender = self.sender()
        if sender in self._retired_workers:
            self._retired_workers.remove(sender)
        try:
            sender.deleteLater()
        except Exception:
            pass
