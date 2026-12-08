"""主窗口"""
from pathlib import Path

from PyQt5.QtWidgets import (
    QMainWindow, QTabWidget, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QComboBox, QPushButton, QStatusBar, QCheckBox,
    QMessageBox, QProgressDialog,
)
from PyQt5.QtCore import Qt, QTimer

from .widgets.device_scan_panel import DeviceScanPanel
from .widgets.test_config_panel import TestConfigPanel
from .widgets.test_execution_panel import TestExecutionPanel
from .widgets.result_view_panel import ResultViewPanel
from .dialogs.settings_dialog import SettingsDialog
from .dialogs.config_editor_dialog import ConfigEditorDialog
from .dialogs.dts_config_dialog import DtsConfigDialog
from .dialogs.oem_burn_dialog import OemBurnDialog
from .models.result_store import ResultStore
from .models.dts_catalog import DtsCatalog
from .models.dts_manager import find_dts_mismatches, DtsApplyWorker
from .models.oem_service import OemService
from .models.auto_runner import AutoTestController


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLATFORMS_DIR = PROJECT_ROOT / "platforms"
PLATFORM_NAMES = ["SE9", "SE13"]


class _DtsProgressDialog(QProgressDialog):
    """写入 DTS 期间的模态忙碌框

    只有 worker 真正结束（finish()）才允许关闭：写盘/重启尚未完成时如果被
    Esc、标题栏 X 或 Alt+F4 关掉，exec_() 会先返回，调用方误以为流程结束，
    操作员可能再次发起写盘/测试。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._finished = False

    def finish(self):
        self._finished = True
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if not self._finished:
            event.ignore()
            return
        super().closeEvent(event)


class MainWindow(QMainWindow):
    # 测试可替换为返回固定 selected_type() 的 fake，避免真实弹窗阻塞
    _dts_dialog_factory = DtsConfigDialog
    # OEM 烧录弹窗/服务工厂：测试替换为空实现，避免真实号池/设备
    _oem_dialog_factory = OemBurnDialog
    _oem_service_factory = OemService

    # 类级测试 seam：替换真实模态框/后台线程，覆盖「点开始测试 → 是否写盘重启」这条
    # 安全门径。取值放在 type(self) 上而不是 self 上，避免普通函数被绑定成方法。
    _mismatch_asker = None      # callable(mismatches, target) -> apply/ignore/cancel
    _dts_ok_notifier = None     # callable(unknown_ips: list) -> None
    _apply_confirmer = None     # callable(mismatches, target) -> bool
    _oem_confirmer = None       # callable(target) -> bool
    _dts_apply_runner = None    # callable(devices, target, ssh_cred) -> results
    _dts_apply_reporter = None  # callable(results) -> None
    _failure_notifier = None    # callable(ip, reason)：连续失败模态告警
    _watchdog_notifier = None   # callable(message)：busy 超时模态告警

    def __init__(self, result_store: ResultStore = None):
        super().__init__()
        self.setWindowTitle("Sophgo 产测工具 v1.0")
        self.resize(1100, 750)

        self.result_store = result_store or ResultStore()
        # 初始化期间恢复平台配置会触发 currentTextChanged，必须先置位；
        # 否则启动时会被当成用户切平台而弹出 DTS 配置框
        self._initializing = True
        self._setup_ui()
        self._setup_auto_controller()
        self._load_settings()
        self._initializing = False
        # 延迟到事件循环启动后再自动开始：构造期间弹模态框/起扫描线程会阻塞启动。
        # 用挂在窗口上的 QTimer，窗口关闭/销毁时自动失效，不会残留定时回调。
        self._auto_start_timer = QTimer(self)
        self._auto_start_timer.setSingleShot(True)
        self._auto_start_timer.timeout.connect(self._maybe_start_auto)
        self._auto_start_timer.start(0)

    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)

        # ---- 顶部工具栏 ----
        top = QHBoxLayout()
        top.addWidget(QLabel("平台:"))
        self.platform_combo = QComboBox()
        self.platform_combo.addItems(PLATFORM_NAMES)
        self.platform_combo.currentTextChanged.connect(self._on_platform_changed)
        top.addWidget(self.platform_combo)

        # 自动产测：默认开启，启动后持续扫描并逐台测试
        self.chk_auto = QCheckBox("自动产测")
        self.chk_auto.setChecked(True)
        self.chk_auto.setToolTip("启动后自动扫描 IP 段，逐台校验 DTS 并测试")
        self.chk_auto.stateChanged.connect(self._on_auto_toggled)
        top.addWidget(self.chk_auto)
        self.btn_stop_auto = QPushButton("停止自动产测")
        self.btn_stop_auto.clicked.connect(self._stop_auto)
        top.addWidget(self.btn_stop_auto)
        self.auto_status = QLabel("自动产测：待启动")
        top.addWidget(self.auto_status)

        top.addStretch()
        self.btn_dts = QPushButton("DTS配置")
        self.btn_dts.setToolTip("选择该平台要烧录/校验的 DTS 类型")
        # 用 lambda 丢弃 clicked(bool)：_open_dts_config 的第一个参数是平台名
        self.btn_dts.clicked.connect(lambda: self._open_dts_config())
        top.addWidget(self.btn_dts)
        self.btn_oem = QPushButton("OEM烧录")
        self.btn_oem.setToolTip("从 SN/MAC 号池分配并烧录 OEM 信息")
        self.btn_oem.clicked.connect(lambda: self._open_oem_burn())
        top.addWidget(self.btn_oem)
        btn_config = QPushButton("编辑配置")
        btn_config.setToolTip("查看/编辑测试项配置文件和脚本命令")
        btn_config.clicked.connect(self._open_config_editor)
        top.addWidget(btn_config)
        btn_settings = QPushButton("设置")
        btn_settings.clicked.connect(self._open_settings)
        top.addWidget(btn_settings)
        layout.addLayout(top)

        # ---- 标签页 ----
        self.tabs = QTabWidget()

        # 接口测试页
        self.test_page = QWidget()
        test_layout = QVBoxLayout(self.test_page)
        self.device_scan = DeviceScanPanel()
        self.test_config = TestConfigPanel()
        self.test_execution = TestExecutionPanel()
        test_layout.addWidget(self.device_scan)
        test_layout.addWidget(self.test_config)
        test_layout.addWidget(self.test_execution)
        self.tabs.addTab(self.test_page, "接口测试")

        # 结果查询页
        self.result_view = ResultViewPanel(self.result_store)
        self.tabs.addTab(self.result_view, "结果查询")

        layout.addWidget(self.tabs)

        # ---- 底部状态栏 ----
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("就绪")

        # ---- 连线 ----
        self.test_config.test_start_requested.connect(self._start_tests)

    # ---- 自动产测 ----

    def _setup_auto_controller(self):
        self.auto_controller = AutoTestController(self)
        self.auto_controller.run_test_signal.connect(self._on_auto_run_test)
        self.auto_controller.status_signal.connect(self._on_auto_status)
        self.auto_controller.need_dts_signal.connect(self._on_auto_need_dts)
        self.auto_controller.devices_signal.connect(self.device_scan.set_devices)
        self.auto_controller.failure_signal.connect(self._on_auto_ip_failed)
        self.auto_controller.watchdog_signal.connect(self._on_auto_watchdog)
        # 完成弹窗由执行面板负责；必须先等弹窗关闭（finished_acknowledged），
        # 再推进冷却/复测，否则模态框会把自动循环永久卡住
        self.test_execution.finished_acknowledged.connect(
            self.auto_controller.notify_test_finished)

    def _maybe_start_auto(self):
        if not self.chk_auto.isChecked():
            return
        if self.auto_controller.is_running():
            return
        platform = self.platform_combo.currentText()
        target = self.result_store.get_setting("dts_target_%s" % platform, "")
        if not target:
            # DTS 是第一步：没有目标绝不启动扫描/测试，先让操作员配置
            self._open_dts_config(platform)
            target = self.result_store.get_setting(
                "dts_target_%s" % platform, "")
            if not target:
                self._set_auto_status("未配置 DTS，自动产测暂停")
                return
        self._start_auto(platform, target)

    def _start_auto(self, platform: str, target: str):
        if self.auto_controller.is_running():
            return
        platform_dir = str(PLATFORMS_DIR / platform)
        self.auto_controller.set_platform(platform, platform_dir, target)
        self.auto_controller.set_enabled_cases(
            self.test_config.enabled_cases(),
            self.test_config.write_oem(),
            self.test_config.product_type(),
            self.test_config.module_type(),
            self.test_config.force_oem())
        self.auto_controller.start(self.device_scan.scan_params())
        self._set_auto_status("自动产测：扫描设备中")

    def _sync_auto_config(self):
        """平台/目标/测试项变化时同步给运行中的控制器"""
        ctrl = getattr(self, "auto_controller", None)
        if ctrl is None or not ctrl.is_running():
            return
        platform = self.platform_combo.currentText()
        target = self.result_store.get_setting(
            "dts_target_%s" % platform, "")
        ctrl.set_platform(platform, str(PLATFORMS_DIR / platform), target)
        ctrl.set_enabled_cases(
            self.test_config.enabled_cases(),
            self.test_config.write_oem(),
            self.test_config.product_type(),
            self.test_config.module_type(),
            self.test_config.force_oem())
        if not target:
            self._set_auto_status("未配置 DTS，自动产测暂停")

    def _on_auto_toggled(self, state: int):
        if state:
            self._maybe_start_auto()
        else:
            self._stop_auto()

    def _stop_auto(self):
        # 按钮和取消勾选都会走到这里；屏蔽信号避免 setChecked 递归触发
        self.chk_auto.blockSignals(True)
        self.chk_auto.setChecked(False)
        self.chk_auto.blockSignals(False)
        self.auto_controller.stop()
        # 停止自动产测必须同时中断正在运行的测试/写盘
        self.test_execution.abort()
        self._set_auto_status("自动产测：已停止")

    def _set_auto_status(self, text: str):
        self.auto_status.setText(text)
        self.status_bar.showMessage(text, 8000)

    def _on_auto_status(self, text: str):
        self._set_auto_status(text)

    def _on_auto_run_test(self, ip: str):
        platform = self.platform_combo.currentText()
        platform_dir = str(PLATFORMS_DIR / platform)
        self.test_execution.start(
            [ip], platform, platform_dir,
            self.test_config.enabled_cases(),
            self.device_scan.ssh_cred(),
            self.test_config.write_oem(),
            self.test_config.product_type(),
            self.test_config.module_type(),
            self.test_config.force_oem())
        self._set_auto_status("自动产测：测试 %s" % ip)

    def _on_auto_ip_failed(self, ip: str, reason: str):
        """同一 IP 连续失败 3 次：模态告警后继续处理下一台设备"""
        notify = type(self)._failure_notifier
        if notify is not None:
            notify(ip, reason)
        else:
            QMessageBox.warning(
                self, "设备连续失败",
                "设备 %s %s" % (ip, reason))

    def _on_auto_watchdog(self, message: str):
        """busy 超时：模态告警并停止自动产测，避免在旧线程可能仍在跑时再启动"""
        notify = type(self)._watchdog_notifier
        if notify is not None:
            notify(message)
        else:
            QMessageBox.warning(self, "自动产测超时", message)
        self._stop_auto()

    def _on_auto_need_dts(self):
        platform = self.platform_combo.currentText()
        self._open_dts_config(platform)
        target = self.result_store.get_setting(
            "dts_target_%s" % platform, "")
        if target:
            self.auto_controller.set_platform(
                platform, str(PLATFORMS_DIR / platform), target)
            self._set_auto_status("自动产测：继续扫描")
        else:
            self._set_auto_status("未配置 DTS，自动产测暂停")

    def closeEvent(self, event):
        # 关窗时必须回收所有后台线程：探测/测试/写盘线程若仍在 run()，
        # 窗口析构会触发 “QThread: Destroyed while thread is still running”
        self._auto_start_timer.stop()
        try:
            self.auto_controller.stop()
        except Exception:
            pass
        # 先中止再等待：SSH/交互等待都会因 stop 事件尽快返回
        try:
            self.test_execution.shutdown()
        except Exception:
            pass
        try:
            self.device_scan.shutdown()
        except Exception:
            pass
        super().closeEvent(event)

    # ---- slots ----

    def _on_platform_changed(self, name: str, show_dts: bool = True):
        # 启动恢复平台时不允许弹窗：用户并未主动切换
        if self._initializing:
            show_dts = False
        platform_dir = str(PLATFORMS_DIR / name)
        self.device_scan.set_platform(name)
        # 换平台后旧扫描结果的芯片/DTS 已无意义，必须清空表格
        self.device_scan.clear()
        # 启动恢复平台不算“切换”，不提示；用户主动切换才提醒重新扫描
        if not self._initializing:
            self.status_bar.showMessage("已切换平台，请重新扫描设备", 8000)
        self.device_scan.set_dts_target(
            self.result_store.get_setting("dts_target_%s" % name, ""))
        self.test_config.set_platform(name, platform_dir)
        self.test_execution.set_platform(name, platform_dir)
        self.result_store.set_setting("last_platform", name)

        # 无 dts_catalog.ini 的平台不提供 DTS 配置入口
        catalog = DtsCatalog.for_platform(str(PLATFORMS_DIR), name)
        self.btn_dts.setEnabled(catalog is not None)
        # 只有提供 OEM 规则的平台才支持号池烧录（SE9 目前没有）
        self.btn_oem.setEnabled(
            (PLATFORMS_DIR / name / "oem" / "oem_rules.json").is_file())
        if show_dts:
            self._open_dts_config(name)
            # 弹窗可能刚保存了新目标，同步给扫描表用于标红
            self.device_scan.set_dts_target(
                self.result_store.get_setting("dts_target_%s" % name, ""))
        # 运行中切平台/改目标时，让自动产测使用新配置；目标为空则暂停
        self._sync_auto_config()

    def _open_dts_config(self, platform: str = None):
        name = platform or self.platform_combo.currentText()
        catalog = DtsCatalog.for_platform(str(PLATFORMS_DIR), name)
        if catalog is None:
            return
        key = "dts_target_%s" % name
        saved = self.result_store.get_setting(key, "")
        dlg = self._dts_dialog_factory(name, catalog, saved, self)
        if dlg.exec_():
            selected = dlg.selected_type()
            if selected:
                self.result_store.set_setting(key, selected)
            # 直接点「DTS配置」改目标时也要同步，否则扫描表仍按旧目标标红
            if name == self.platform_combo.currentText():
                self.device_scan.set_dts_target(
                    self.result_store.get_setting(key, ""))
                # 自动产测因缺少 DTS 暂停后，操作员补配目标应立即恢复
                target = self.result_store.get_setting(key, "")
                if target and self.chk_auto.isChecked():
                    if self.auto_controller.is_running():
                        self._sync_auto_config()
                    else:
                        self._maybe_start_auto()

    def _open_oem_burn(self):
        """打开 OEM 烧录弹窗：设备取自扫描表，默认带当前选中的 IP"""
        name = self.platform_combo.currentText()
        platform_dir = str(PLATFORMS_DIR / name)
        selected = self.device_scan.selected_devices()
        devices = selected or self.device_scan.devices()
        ips = self.device_scan.selected_ips()
        service = type(self)._oem_service_factory(
            platform_dir, db_path=getattr(self.result_store, "db_path", None))
        dialog = type(self)._oem_dialog_factory(
            name, platform_dir, devices=devices,
            current_ip=ips[0] if ips else "", service=service,
            parent=self)
        dialog.exec_()

    def _start_tests(self, enabled_cases: list, write_oem: bool,
                     product_type: str = "", module_type: str = "",
                     force_oem: bool = False):
        # 手动开始测试优先：先退出自动产测，避免两套流程同时占用设备
        if self.auto_controller.is_running():
            self._stop_auto()
            self.status_bar.showMessage("已退出自动产测，转为手动测试", 8000)
        ips = self.device_scan.selected_ips()
        ssh_cred = self.device_scan.ssh_cred()
        platform = self.platform_combo.currentText()
        platform_dir = str(PLATFORMS_DIR / platform)

        target = self.result_store.get_setting("dts_target_%s" % platform, "")
        if ips and target:
            devices = self.device_scan.selected_devices()
            # 读不到 DTS 只是信息缺失，不能当不一致：提示操作员但放行测试
            unknown = [d.get("ip", "") for d in devices
                       if (d.get("dts_type") or "?") in ("", "?")]
            if unknown:
                self.status_bar.showMessage(
                    "无法读取 DTS：%s（已跳过比对，不视为不一致）"
                    % ", ".join(unknown), 8000)
            mismatches = find_dts_mismatches(devices, target)
            if not mismatches:
                notify = type(self)._dts_ok_notifier or self._notify_dts_ok
                notify(unknown)
            if mismatches:
                ask = type(self)._mismatch_asker or self._ask_dts_mismatch
                action = ask(mismatches, target)
                if action == "cancel":
                    return
                if action == "apply":
                    confirm = (type(self)._apply_confirmer
                               or self._confirm_dts_apply)
                    if not confirm(mismatches, target):
                        return
                    # find_dts_mismatches 只返回展示字段，芯片守卫需要完整设备字典
                    by_ip = {d.get("ip"): d for d in devices}
                    apply_devices = [by_ip.get(m["ip"]) for m in mismatches]
                    if any(d is None for d in apply_devices):
                        # 二者同源于 selected_devices()，查不到说明列表在流程中变了；
                        # 绝不能伪造空芯片字典放行写入
                        QMessageBox.warning(
                            self, "DTS 配置中止",
                            "设备列表已变化，无法确认待配置设备的芯片信息，"
                            "本次未写入任何设备，请重新扫描后再试")
                        return
                    run = (type(self)._dts_apply_runner
                           or self._run_dts_apply)
                    results = run(apply_devices, target, ssh_cred)
                    report = (type(self)._dts_apply_reporter
                              or self._report_dts_apply)
                    report(results)
                    # 设备即将重启，本次不启动测试（不自动等待重连）
                    return
                # 忽略并继续：在状态栏留痕，便于事后追溯
                self.status_bar.showMessage(
                    "DTS 与目标不一致，已按操作员选择忽略并继续测试", 8000)

            if write_oem:
                oem_confirm = (type(self)._oem_confirmer
                               or self._confirm_write_oem)
                if not oem_confirm(target):
                    return

        self.test_execution.start(ips, platform, platform_dir,
                                  enabled_cases, ssh_cred, write_oem,
                                  product_type, module_type, force_oem)

    # ---- DTS 比对 / 配置流程 ----

    def _notify_dts_ok(self, unknown):
        if unknown:
            QMessageBox.information(
                self, "DTS 检查",
                "%d 台设备无法读取 DTS，已跳过比对，可直接测试" % len(unknown))
        else:
            QMessageBox.information(self, "DTS 检查", "DTS 正常，可直接测试")

    def _ask_dts_mismatch(self, mismatches: list, target: str) -> str:
        """三选一：apply（配置并重启）/ ignore（忽略并继续）/ cancel"""
        box = QMessageBox(self)
        box.setWindowTitle("DTS 不一致")
        box.setIcon(QMessageBox.Warning)
        lines = ["%d 台设备 DTS 与目标 %s 不一致："
                 % (len(mismatches), target), ""]
        for m in mismatches:
            tag = "  [芯片不符，将跳过]" if m["reason"] == "chip" else ""
            lines.append("%s: %s → %s%s" % (m["ip"], m["current"], target, tag))
        box.setText("\n".join(lines))
        box.setInformativeText(
            "「配置并重启」会逐台写入 DTS 并重启，写入成功后本次不会开始测试。")

        # 显式指定按钮与默认项：绝不能默认落在“配置并重启”上误触写盘
        btn_apply = box.addButton("配置并重启", QMessageBox.AcceptRole)
        btn_ignore = box.addButton("忽略并继续", QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.setEscapeButton(btn_cancel)
        box.exec_()

        clicked = box.clickedButton()
        if clicked is btn_apply:
            return "apply"
        if clicked is btn_ignore:
            return "ignore"
        return "cancel"

    def _confirm_dts_apply(self, mismatches: list, target: str) -> bool:
        """二次确认：把即将写入并重启的 IP 清单完整摆给操作员"""
        ips = [m["ip"] for m in mismatches]
        text = ("即将向以下设备写入 DTS %s 并重启：\n\n%s\n\n"
                "芯片不符的设备会被跳过（不写入、不重启）。是否继续？"
                % (target, "\n".join(ips)))
        box = QMessageBox(self)
        box.setWindowTitle("确认配置 DTS")
        box.setIcon(QMessageBox.Warning)
        box.setText(text)
        btn_ok = box.addButton("确认配置并重启", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.setEscapeButton(btn_cancel)
        box.exec_()
        return box.clickedButton() is btn_ok

    def _run_dts_apply(self, devices: list, target: str, ssh_cred: dict) -> list:
        """后台逐台写入 + 模态进度框，返回每台结果"""
        worker = DtsApplyWorker(devices, target, ssh_cred)
        progress = _DtsProgressDialog("正在配置 DTS...", "取消", 0, 0, self)
        progress.setWindowTitle("配置 DTS")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        # 去掉标题栏关闭按钮；Esc 也在 keyPressEvent 里拦掉
        progress.setWindowFlags(
            progress.windowFlags() & ~Qt.WindowCloseButtonHint)
        # 不提供“取消”：写盘/重启已经开始，中途中断只会留下半完成状态
        progress.setCancelButton(None)

        results = []
        done = {"value": False}

        def _on_done(items):
            results.extend(items)
            done["value"] = True
            # 先置“已结束”再关闭；否则 closeEvent 会按“流程未完成”忽略本次关闭
            progress.finish()

        worker.log_signal.connect(
            lambda ip, msg: progress.setLabelText("%s: %s" % (ip, msg)))
        worker.done_signal.connect(_on_done)
        worker.start()
        # 若 done 在进入事件循环前已同步到达，exec_ 会再次显示已关闭的框并永久阻塞
        if not done["value"]:
            progress.exec_()  # 模态事件循环，done_signal 到达后由 _on_done 关闭
        worker.wait(5000)  # 收尾，确保线程真正退出
        return results

    def _report_dts_apply(self, results: list):
        if not results:
            # 没拿到任何结果时绝不能提示“已配置”：那意味着写盘状态未知
            QMessageBox.warning(self, "DTS 配置完成",
                                "未收到设备配置结果，请检查设备连接后重试")
            return
        ok = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        if not failed:
            QMessageBox.information(
                self, "DTS 配置完成",
                "DTS 已配置，设备正在重启，请等待约 30 秒后重新扫描并连接设备，再进行测试")
            return

        detail = "\n".join("%s: %s" % (r.get("ip", ""), r.get("msg", ""))
                           for r in failed)
        tail = ("成功设备的 DTS 已配置，设备正在重启，请等待约 30 秒后重新扫描并连接设备；"
                "失败设备请修正后重试。")
        QMessageBox.warning(
            self, "DTS 配置完成",
            "成功 %d 台，失败/跳过 %d 台：\n%s\n\n%s"
            % (len(ok), len(failed), detail, tail))

    def _confirm_write_oem(self, target: str) -> bool:
        """写入 OEM 与 DTS 同址互斥告警，默认取消"""
        box = QMessageBox(self)
        box.setWindowTitle("写入OEM 与 DTS 冲突")
        box.setIcon(QMessageBox.Warning)
        box.setText("本次勾选了写入OEM，烧录可能覆盖已配置的 DTS（%s）。\n"
                    "建议先完成 OEM 烧录，再重新配置 DTS。是否继续？" % target)
        btn_ok = box.addButton("继续", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.setEscapeButton(btn_cancel)
        box.exec_()
        return box.clickedButton() is btn_ok

    def _open_config_editor(self):
        dlg = ConfigEditorDialog(str(PLATFORMS_DIR), self)
        dlg.exec_()
        # 刷新配置面板
        name = self.platform_combo.currentText()
        self.test_config.set_platform(name, str(PLATFORMS_DIR / name))

    def _open_settings(self):
        dlg = SettingsDialog(self.result_store, self)
        dlg.exec_()

    def _load_settings(self):
        last = self.result_store.get_setting("last_platform", "SE9")
        idx = self.platform_combo.findText(last)
        if idx >= 0:
            self.platform_combo.setCurrentIndex(idx)
        # 确保 config_svc 初始化（combo初始值不触发 signal）
        if self.test_config.config_svc is None:
            self._on_platform_changed(self.platform_combo.currentText(),
                                      show_dts=False)
