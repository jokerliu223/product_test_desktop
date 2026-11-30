"""测试执行面板 — 实时进度 + 日志 + 结果汇总"""
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar,
    QTextEdit, QPushButton, QMessageBox, QInputDialog,
    QTableWidget, QTableWidgetItem, QHeaderView,
)
from PyQt5.QtGui import QColor, QFont

from ..models.test_executor import TestManager


class TestExecutionPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._manager = TestManager()
        self._platform_name = ""
        self._platform_dir = ""
        self._dut_widgets = {}  # ip -> {progress, log, table}
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)

        # 顶部控制
        top = QHBoxLayout()
        self.status_label = QLabel("就绪")
        top.addWidget(self.status_label)
        top.addStretch()
        btn_abort = QPushButton("中止测试")
        btn_abort.clicked.connect(self._abort)
        top.addWidget(btn_abort)
        layout.addLayout(top)

        # 多 DUT 进度区域
        self.dut_layout = QVBoxLayout()
        layout.addLayout(self.dut_layout)
        layout.addStretch()

    def set_platform(self, name: str, platform_dir: str):
        self._platform_name = name
        self._platform_dir = platform_dir

    def start(self, ips: list, platform: str, platform_dir: str,
              enabled_cases: list, ssh_cred: dict, write_oem: bool):
        if not ips:
            QMessageBox.warning(self, "提示", "请先扫描并选择至少一台设备")
            return

        self._platform_name = platform
        self._platform_dir = platform_dir
        self._clear_dut_widgets()

        # 为每个 DUT 创建进度面板
        total_cases = len(enabled_cases)
        for ip in ips:
            self._add_dut_widget(ip, total_cases)

        self._manager.start_tests(ips, platform, platform_dir,
                                  enabled_cases, ssh_cred, write_oem)

        # 连接信号 (每个 thread 独立)
        for ip, thread in self._manager._threads.items():
            thread.log_signal.connect(self._on_log)
            thread.case_start_signal.connect(self._on_case_start)
            thread.case_result_signal.connect(self._on_case_result)
            thread.finished_signal.connect(self._on_dut_finished)
            thread.interaction_signal.connect(self._on_interaction)
            thread.input_signal.connect(self._on_input_request)

    def _add_dut_widget(self, ip: str, total: int = 100):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(4, 2, 4, 2)

        # 标题 + 进度条
        title = QHBoxLayout()
        title.addWidget(QLabel(f"DUT {ip}"))
        progress = QProgressBar()
        progress.setValue(0)
        progress.setMaximum(100)
        title.addWidget(progress)
        # 保存 total 供百分比计算
        if not hasattr(self, '_total_map'):
            self._total_map = {}
        self._total_map[ip] = total
        vl.addLayout(title)

        # 日志
        log = QTextEdit()
        log.setReadOnly(True)
        log.setMaximumHeight(120)
        log.setFont(QFont("monospace", 9))
        vl.addWidget(log)

        # 结果表
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["测试项", "结果", "耗时"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.setMaximumHeight(200)
        vl.addWidget(table)

        self.dut_layout.addWidget(w)
        self._dut_widgets[ip] = {"progress": progress, "log": log, "table": table}

    def _clear_dut_widgets(self):
        while self.dut_layout.count():
            item = self.dut_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(None)
        self._dut_widgets.clear()

    # ---- signal handlers ----

    def _on_log(self, ip: str, msg: str):
        if ip in self._dut_widgets:
            self._dut_widgets[ip]["log"].append(msg)

    def _on_case_start(self, ip: str, case_name: str, label: str):
        if ip in self._dut_widgets:
            table = self._dut_widgets[ip]["table"]
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, QTableWidgetItem(label))
            table.setItem(row, 1, QTableWidgetItem("运行中..."))
            table.setItem(row, 2, QTableWidgetItem(""))

    def _on_case_result(self, ip: str, case_name: str,
                        result: str, detail: str, duration: float):
        if ip not in self._dut_widgets:
            return
        table = self._dut_widgets[ip]["table"]
        # 更新最后一行
        row = table.rowCount() - 1
        if row < 0:
            return
        status_text = "PASS" if result == "pass" else "FAIL" if result == "fail" else "SKIP"
        item = QTableWidgetItem(status_text)
        if result == "pass":
            item.setForeground(QColor("green"))
        elif result == "fail":
            item.setForeground(QColor("red"))
            item.setToolTip(detail)
        else:
            item.setForeground(QColor("gray"))
        table.setItem(row, 1, item)
        table.setItem(row, 2, QTableWidgetItem(f"{duration:.1f}s"))

        progress = self._dut_widgets[ip]["progress"]
        total = self._get_total_cases(ip)
        if total > 0:
            progress.setValue(int((row + 1) / total * 100))

    def _on_dut_finished(self, ip: str, summary: dict):
        if ip in self._dut_widgets:
            self._dut_widgets[ip]["log"].append(
                f"=== 完成: 通过{summary['pass']}/{summary['total']}, 失败{summary['fail']} ===")

    def _on_interaction(self, ip: str, case_name: str, message: str):
        reply = QMessageBox.question(
            self, case_name, message,
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Ignore,
            QMessageBox.Yes)
        if reply == QMessageBox.Yes:
            self._manager.set_interaction(ip, 0)   # pass
        elif reply == QMessageBox.Ignore:
            self._manager.set_interaction(ip, 2)   # skip
        else:
            self._manager.set_interaction(ip, 1)   # fail

    def _on_input_request(self, ip: str, case_name: str, prompt: str):
        """P0-1 fix: 文本输入对话框（SN/MAC 烧录场景）"""
        val, ok = QInputDialog.getText(self, case_name, prompt)
        if ok:
            self._manager.set_interaction(ip, val)   # 传字符串
        else:
            self._manager.set_interaction(ip, 1)      # cancel=fail

    def _get_total_cases(self, ip: str) -> int:
        return getattr(self, '_total_map', {}).get(ip, 1)

    def _abort(self):
        self._manager.stop_all()
