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
import time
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
# 自动流程 busy（DTS/测试/等待人工确认）的安全上限：超过即认为流程挂死。
# 必须严格大于人工等待上限（INTERACTIVE_TIMEOUT_SECONDS / INPUT_TIMEOUT_SECONDS
# 均为 30 分钟），否则操作员正在确认/输入时会被看门狗误判为超时。
DEFAULT_BUSY_TIMEOUT_MS = 60 * 60 * 1000
# 同一 IP 连续失败次数上限：达到后告警并跳过该 IP，处理下一台
MAX_CONSECUTIVE_FAILURES = 3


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
                # 把停止事件传给扫描器，stop() 才能在扫描过程中尽快返回；
                # 兼容不支持 stop_event 的旧 scanner/测试替身。
                try:
                    devices = scanner.scan(
                        *params, stop_event=self._stop_event)
                except TypeError:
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
                if not self._stop_event.is_set():
                    self.ready_signal.emit(ip)
                return

            # 芯片判定必须以本轮重读的 DTS 为准；扫描缓存仅作兜底。
            # 两者冲突时不能猜：写错芯片的 DTS 会让板子无法启动。
            chip, chip_error = _resolve_chip(device, current)
            if chip_error:
                self._emit_error(chip_error)
                return
            ok, msg = apply_one(ssh, is_root, password, self.target, chip)
            if not ok:
                self._emit_error(msg)
                return
            if self._stop_event.is_set():
                # 已请求停止：不再下发重启，交给下一轮自动产测
                return
            reboot(ssh, is_root, password)
            if not self._stop_event.is_set():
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


def _resolve_chip(device: dict, current_type: str) -> tuple:
    """写入前确定设备芯片 → (chip, error)

    以本轮重读的 DTS 类型串为权威（自带芯片前缀），扫描缓存只作兜底。
    若扫描缓存与重读值冲突，一律拒绝写入并返回「芯片信息不一致」：
    长时间运行时同一 IP 可能被换成另一块芯片的板，缓存不能骗过芯片守卫。
    """
    parsed = DtsCatalog.parse_type(current_type or "")
    fresh = parsed[0] if parsed else ""
    cached = (device.get("chip_type") or "").strip()
    if cached in ("", "?"):
        cached = ""
    if fresh and cached and fresh != cached:
        return "", "芯片信息不一致（扫描 %s，重读 %s），拒绝写入" % (cached, fresh)
    chip = fresh or cached
    if not chip:
        return "", "无法识别芯片，拒绝写入"
    return chip, ""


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
    # 同一 IP 连续失败 3 次：由主窗口弹模态告警，控制器继续处理下一台
    failure_signal = pyqtSignal(str, str)
    # busy 超时看门狗：由主窗口弹模态告警并停止自动产测
    watchdog_signal = pyqtSignal(str)

    # 类级测试 seam：单元测试替换为假 worker，不产生真实网络/SSH
    _scan_worker_factory = AutoScanWorker
    _dts_worker_factory = AutoDtsWorker

    def __init__(self, parent=None, cooldown_ms: int = DEFAULT_COOLDOWN_MS,
                 scan_interval: int = DEFAULT_SCAN_INTERVAL,
                 busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS):
        super().__init__(parent)
        self._cooldown_ms = max(0, int(cooldown_ms))
        self._scan_interval = scan_interval
        self._busy_timeout_ms = max(0, int(busy_timeout_ms))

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
        # 最近一轮扫描结果（按 IP 查最新设备信息，冷却复测不再用陈旧缓存）
        self._latest_devices = []
        # 每 IP 连续失败计数 / 已跳过集合（连续 3 次失败后停止处理该 IP）
        self._failure_counts = {}
        self._failed_ips = set()
        self._last_failure_reason = {}

        self._scan_params = None
        self._ssh_cred = {}
        self._platform_name = ""
        self._platform_dir = ""
        self._target = ""
        self._cases: List[str] = []
        self._write_oem = False
        self._product_type = ""
        self._module_type = ""
        self._force_oem = False

        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setSingleShot(True)
        self._cooldown_timer.timeout.connect(self._on_cooldown_done)

        # busy 看门狗：任一环节挂死/信号丢失时兜底告警并停止，避免静默停摆
        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setSingleShot(True)
        self._watchdog_timer.timeout.connect(self._on_watchdog_timeout)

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
        # 操作员重新启动自动产测：清空失败记忆，重新给每块板机会
        self._latest_devices = []
        self._failure_counts.clear()
        self._failed_ips.clear()
        self._last_failure_reason.clear()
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
        self._watchdog_timer.stop()

        scan, self._scan_worker = self._scan_worker, None
        dts, self._dts_worker = self._dts_worker, None
        workers = [w for w in (scan, dts) if w is not None]
        # 先连接 finished 再 stop/wait：否则线程在 wait 期间结束，finished
        # 早已发出，之后再 connect 永远不会触发，worker 会永久滞留
        for worker in workers:
            self._retire(worker)
        for worker in workers:
            try:
                worker.stop()
            except Exception:
                pass
        deadline = time.monotonic() + 5.0
        for worker in workers:
            remaining_ms = int(max(0, deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                break
            try:
                worker.wait(remaining_ms)
            except Exception:
                pass
        # 已结束的 worker 立即出列并析构，避免每次停止都泄漏对象
        self._purge_finished_workers()
        self.status_signal.emit("自动产测：已停止")
        self.stopped_signal.emit()

    def set_platform(self, name: str, platform_dir: str, target: str):
        self._platform_name = name or ""
        self._platform_dir = platform_dir or ""
        self._target = target or ""
        # 配置到目标后解除暂停；目标被清空则重新暂停
        self._paused = not bool(self._target)

    def set_enabled_cases(self, cases: list, write_oem: bool,
                          product_type: str = "", module_type: str = "",
                          force_oem: bool = False):
        self._cases = list(cases or [])
        self._write_oem = bool(write_oem)
        self._product_type = product_type or ""
        self._module_type = module_type or ""
        self._force_oem = bool(force_oem)

    def enabled_cases(self) -> list:
        return list(self._cases)

    def notify_test_finished(self, summaries=None):
        """整批测试完成（结果弹窗已关闭）后调用：结算失败次数并进入冷却

        summaries 来自 `all_finished_signal`：{ip: {"pass/fail/error"}}。
        测试失败与 DTS 失败一样计入同一 IP 的连续失败次数。
        """
        if not self._running:
            return
        self._busy = False
        self._disarm_watchdog()
        for ip, summary in dict(summaries or {}).items():
            summary = summary or {}
            fail = int(summary.get("fail", 0) or 0)
            error = (summary.get("error") or "").strip()
            if fail or error:
                fail_list = summary.get("fail_list") or []
                reason = error
                if not reason:
                    reason = ("失败项：%s" % ", ".join(fail_list)
                              if fail_list else "失败 %d 项" % fail)
                self._record_failure(ip, reason)
            else:
                self._record_success(ip)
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
        self._latest_devices = [dict(d) for d in devices
                                if isinstance(d, dict)]
        # IP 从扫描结果中消失 → 视为换板/离场，清空其失败记忆；
        # 重新出现时重新计数（避免一台坏板永久占住队列）
        present = {d.get("ip") for d in self._latest_devices if d.get("ip")}
        for ip in list(self._failure_counts):
            if ip not in present:
                self._failure_counts.pop(ip, None)
        for ip in list(self._failed_ips):
            if ip not in present:
                self._failed_ips.discard(ip)
                self._last_failure_reason.pop(ip, None)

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
        skipped = len([d for d in self._latest_devices
                       if d.get("ip") in self._failed_ips])
        if not self._start_next_device() and skipped:
            self.status_signal.emit(
                "自动产测：跳过 %d 台连续失败设备，等待其它设备" % skipped)

    def _start_next_device(self) -> bool:
        """从最新扫描结果中选第一台未跳过的 SSH 可用设备"""
        for device in self._latest_devices:
            if not device.get("ssh_ok"):
                continue
            if device.get("ip") in self._failed_ips:
                continue
            self._start_dts_worker(device)
            return True
        return False

    def _find_latest_device(self, ip: str):
        for device in self._latest_devices:
            if device.get("ip") == ip:
                return dict(device)
        return None

    # ------------------------------------------------------------------
    # 单台 DTS
    # ------------------------------------------------------------------

    def _start_dts_worker(self, device: dict):
        ip = device.get("ip", "")
        if not ip:
            return
        self._busy = True
        self._pending_device = dict(device)
        self._arm_watchdog()
        worker = self._dts_worker_factory(
            ip, dict(self._ssh_cred), self._platform_name,
            self._target, dict(device))
        worker.ready_signal.connect(self._on_dts_ready)
        worker.rebooted_signal.connect(self._on_dts_rebooted)
        worker.error_signal.connect(self._on_dts_error)
        self._dts_worker = worker
        self.status_signal.emit("%s：检查 DTS" % ip)
        worker.start()

    def _is_current_worker(self) -> bool:
        """丢弃旧 worker 的迟到信号，避免停止/重启后出现并发流程"""
        worker = self._dts_worker
        if worker is None:
            return False
        try:
            return self.sender() is worker
        except Exception:
            return True

    def _on_dts_ready(self, ip: str):
        if not self._running or not self._is_current_worker():
            return
        # busy 保持为 True：测试进行中，扫描结果全部忽略，保证串行
        self._busy = True
        self._arm_watchdog()
        self.status_signal.emit("%s：DTS 正常，开始测试" % ip)
        self.run_test_signal.emit(ip)

    def _on_dts_rebooted(self, ip: str):
        if not self._running or not self._is_current_worker():
            return
        self._busy = False
        self._disarm_watchdog()
        self._repeat_pending = False
        # 写盘成功说明本板身份正常，清空此前累计的失败次数
        self._record_success(ip)
        self.status_signal.emit("等待设备重启：%s" % ip)
        # 短暂冷却：避免重启前已发出的那轮扫描结果立刻把设备再抓一次
        self._start_cooldown()

    def _on_dts_error(self, ip: str, message: str):
        if not self._running or not self._is_current_worker():
            return
        self._busy = False
        self._disarm_watchdog()
        self.status_signal.emit("DTS 处理失败 %s：%s" % (ip, message))
        self._record_failure(ip, message)

    # ---- 失败计数 ----

    def _record_failure(self, ip: str, reason: str):
        if not ip:
            return
        count = self._failure_counts.get(ip, 0) + 1
        self._failure_counts[ip] = count
        self._last_failure_reason[ip] = reason
        if count < MAX_CONSECUTIVE_FAILURES:
            return
        # 连续 3 次失败：标记跳过，弹一次模态告警，然后处理下一台
        self._failed_ips.add(ip)
        self.status_signal.emit(
            "%s：连续失败 %d 次，跳过该设备" % (ip, count))
        self.failure_signal.emit(
            ip, "连续失败 %d 次，已跳过该 IP。\n最近原因：%s"
            % (count, reason))

    def _record_success(self, ip: str):
        if ip:
            self._failure_counts.pop(ip, None)
            self._last_failure_reason.pop(ip, None)

    # ---- busy 看门狗 ----

    def _arm_watchdog(self):
        if self._busy_timeout_ms <= 0:
            return
        self._watchdog_timer.start(self._busy_timeout_ms)

    def _disarm_watchdog(self):
        self._watchdog_timer.stop()

    def _on_watchdog_timeout(self):
        if not self._running or not self._busy:
            return
        message = ("自动产测超时：超过 %d 分钟仍处于忙碌状态（可能测试线程挂死），"
                   "已停止自动产测。" % (self._busy_timeout_ms // 60000))
        self.status_signal.emit(message)
        self.watchdog_signal.emit(message)
        self.stop()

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
        # 目标被清空/暂停时绝不能带着空目标或旧配置启动 DTS
        if self._paused or not self._target:
            self.status_signal.emit("自动产测：已暂停（未配置 DTS）")
            return
        if self._repeat_pending:
            self._repeat_pending = False
            pending_ip = (self._pending_device or {}).get("ip", "")
            # 复测必须用最新扫描结果，不能沿用测试开始时缓存的设备 dict
            device = self._find_latest_device(pending_ip)
            if (device and device.get("ssh_ok")
                    and pending_ip not in self._failed_ips):
                self.status_signal.emit(
                    "%s：冷却结束，重新检测" % pending_ip)
                self._start_dts_worker(device)
                return
            # 该 IP 已连续失败被跳过：直接处理下一台可用设备
            if pending_ip in self._failed_ips and self._start_next_device():
                return
            # 设备只是暂时离线：等待下一轮扫描，不贸然换板
        self.status_signal.emit("自动产测：等待设备")

    def _retire(self, worker):
        """保留已停止 worker 的引用，直到其线程真正退出"""
        try:
            worker.finished.connect(self._on_worker_finished)
        except Exception:
            # 假 worker / 非 QThread 对象没有 finished 信号，忽略即可
            pass
        self._retired_workers.append(worker)

    def _purge_finished_workers(self):
        """清掉已经结束的 worker（不依赖 finished 信号是否来得及送达）"""
        alive = []
        for worker in self._retired_workers:
            running = True
            try:
                running = bool(worker.isRunning())
            except Exception:
                # 已析构/假对象：直接丢弃
                running = False
            if running:
                alive.append(worker)
                continue
            try:
                worker.deleteLater()
            except Exception:
                pass
        self._retired_workers = alive

    def _on_worker_finished(self):
        sender = self.sender()
        if sender in self._retired_workers:
            self._retired_workers.remove(sender)
        try:
            sender.deleteLater()
        except Exception:
            pass
