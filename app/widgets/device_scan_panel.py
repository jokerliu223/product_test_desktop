"""设备扫描面板"""
import threading

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
    QCheckBox,
)
from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QColor

from ..models.device_scanner import DeviceScanner
from ..models.dts_manager import is_dts_mismatch


class ScanWorker(QThread):
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(list)

    def __init__(self, ip_start, ip_end, user, password, port):
        super().__init__()
        self.params = (ip_start, ip_end, user, password, port)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        devices = []
        try:
            scanner = DeviceScanner(log_callback=lambda m: self.log_signal.emit(m))
            # 手动扫描行为不变；stop_event 只在关窗/停止时生效
            devices = scanner.scan(*self.params, stop_event=self._stop_event)
        except Exception as exc:
            # 异常也必须发 finished，否则「扫描设备」按钮会永久禁用
            self.log_signal.emit("扫描失败: %s" % exc)
        self.finished_signal.emit(devices)


class DeviceScanPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._devices = []
        self._scan_worker = None
        self._dts_target = ""
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)

        # 扫描控制行
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("IP 范围:"))
        # 默认对齐 DUT eth1 管理口网段（192.168.150.x），减少每次手改
        self.ip_start = QLineEdit("192.168.150.1")
        self.ip_start.setFixedWidth(110)
        ctrl.addWidget(self.ip_start)
        ctrl.addWidget(QLabel("~"))
        self.ip_end = QLineEdit("192.168.150.254")
        self.ip_end.setFixedWidth(110)
        ctrl.addWidget(self.ip_end)
        ctrl.addWidget(QLabel("用户:"))
        self.user_edit = QLineEdit("linaro")
        self.user_edit.setFixedWidth(80)
        ctrl.addWidget(self.user_edit)
        ctrl.addWidget(QLabel("密码:"))
        self.pass_edit = QLineEdit("linaro")
        self.pass_edit.setEchoMode(QLineEdit.Password)
        self.pass_edit.setFixedWidth(80)
        ctrl.addWidget(self.pass_edit)

        self.btn_scan = QPushButton("扫描设备")
        self.btn_scan.clicked.connect(self._scan)
        ctrl.addWidget(self.btn_scan)
        ctrl.addStretch()
        layout.addLayout(ctrl)

        # 选择控制行
        sel_row = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._toggle_all(True))
        sel_row.addWidget(btn_all)
        btn_none = QPushButton("取消全选")
        btn_none.clicked.connect(lambda: self._toggle_all(False))
        sel_row.addWidget(btn_none)
        sel_row.addStretch()
        layout.addLayout(sel_row)

        # 设备列表
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["", "IP", "芯片型号", "DDR", "固件版本", "平台", "当前DTS"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.table)

    def _scan(self):
        self.btn_scan.setEnabled(False)
        self.clear()

        self._scan_worker = ScanWorker(*self.scan_params())
        self._scan_worker.finished_signal.connect(self._on_scan_done)
        self._scan_worker.start()

    def _on_scan_done(self, devices):
        self.btn_scan.setEnabled(True)
        self.set_devices(devices)

    def shutdown(self, timeout_ms: int = 3000):
        """关窗用：停止手动扫描线程并等待其退出"""
        worker = self._scan_worker
        if worker is None:
            return
        try:
            worker.stop()
        except Exception:
            pass
        try:
            worker.wait(timeout_ms)
        except Exception:
            pass
        self._scan_worker = None

    def set_devices(self, devices):
        """刷新设备表（自动产测/手动扫描共用）

        自动扫描每 10 秒刷新一次，必须保留操作员已勾选的 IP，否则手动选择
        会被后台刷新冲掉。
        """
        checked = set(self.selected_ips())
        self._devices = [d for d in devices if d.get("ssh_ok")]
        self.table.setRowCount(len(self._devices))
        for row, dev in enumerate(self._devices):
            cb = QCheckBox()
            cb.setChecked(dev.get("ip") in checked)
            self.table.setCellWidget(row, 0, cb)
            self.table.setItem(row, 1, QTableWidgetItem(dev["ip"]))
            self.table.setItem(row, 2, QTableWidgetItem(dev.get("chip_type", "?")))
            self.table.setItem(row, 3, QTableWidgetItem(dev.get("ddr_size", "?")))
            self.table.setItem(row, 4, QTableWidgetItem(dev.get("fw_version", "?")))
            self.table.setItem(row, 5, QTableWidgetItem(dev.get("platform", "?")))
            self.table.setItem(row, 6, QTableWidgetItem(dev.get("dts_type", "?")))

            # 目标为空或当前值未知时 is_dts_mismatch 返回 False，不会误标红
            if is_dts_mismatch(dev, self._dts_target):
                for col in range(1, 7):
                    item = self.table.item(row, col)
                    if item:
                        item.setForeground(QColor("red"))

    def scan_params(self) -> tuple:
        """扫描参数 (ip_start, ip_end, user, password, 22)，手动/自动共用"""
        return (self.ip_start.text(), self.ip_end.text(),
                self.user_edit.text(), self.pass_edit.text(), 22)

    def _toggle_all(self, checked: bool):
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if cb:
                cb.setChecked(checked)

    def selected_ips(self) -> list:
        ips = []
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if cb and cb.isChecked():
                ips.append(self._devices[row]["ip"])
        return ips

    def selected_devices(self) -> list:
        """返回勾选的设备完整信息"""
        devs = []
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if cb and cb.isChecked():
                devs.append(self._devices[row])
        return devs

    def devices(self) -> list:
        """返回当前扫描到的全部（SSH 可用）设备，供 OEM 弹窗选择"""
        return list(self._devices)

    def ssh_cred(self) -> dict:
        return {
            "user": self.user_edit.text(),
            "password": self.pass_edit.text(),
            "port": 22,
        }

    def clear(self):
        """清空扫描结果；切平台时必须调用，否则旧平台的设备会残留在表格里"""
        self.table.setRowCount(0)
        self._devices = []

    def set_dts_target(self, target_type: str):
        self._dts_target = target_type or ""

    def set_platform(self, name: str):
        pass
