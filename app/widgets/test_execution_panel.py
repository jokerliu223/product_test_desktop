"""测试执行面板 — 实时进度 + 日志 + 结果汇总"""
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar,
    QTextEdit, QPushButton, QMessageBox, QInputDialog,
    QTableWidget, QTableWidgetItem, QHeaderView,
)
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtGui import QColor, QFont

from ..models.test_executor import TestManager
from ..models.config_service import ConfigService


def summarize_batch(summaries: dict, label_fn) -> tuple:
    """汇总整批 DUT 的 summary → (all_pass, 弹窗文案)

    summaries: {dut_ip: {"pass", "fail", "fail_list", "error", ...}}
    text 为空表示无事可报（例如还没跑出任何结果）。
    """
    if not summaries:
        return False, ""

    failed_lines = []
    for ip, s in summaries.items():
        fails = s.get("fail_list") or []
        err = (s.get("error") or "").strip()
        if s.get("fail", 0) == 0 and not err:
            continue
        parts = [label_fn(cn) for cn in fails]
        if err:
            parts.append(err)
        if not parts:
            parts.append(f"失败 {s.get('fail', 0)} 项")
        failed_lines.append(f"{ip}: {'; '.join(parts)}")

    if not failed_lines:
        return True, "接口测试完成，全部通过"
    return False, "接口测试完成，失败项：\n" + "\n".join(failed_lines)


class TestExecutionPanel(QWidget):
    # 测试注入点：headless 用例不应弹出真实模态框
    _finish_notifier = None

    # 完成弹窗真正关闭（含 X/Esc）后发出，自动产测据此推进状态机。
    # 必须与 all_finished_signal 分开：后者在弹窗之前同步发出，用它推进会让
    # notify_test_finished 排在模态框之前，无人点确定时自动流程永久停摆。
    finished_acknowledged = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._manager = TestManager()
        self._platform_name = ""
        self._platform_dir = ""
        self._dut_widgets = {}  # ip -> {progress, log, table}
        # 在这里连一次即可；放到 start() 会因多批次重复连接而重复弹窗
        self._manager.all_finished_signal.connect(self._on_all_finished)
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
              enabled_cases: list, ssh_cred: dict, write_oem: bool,
              product_type: str = "", module_type: str = "",
              force_oem: bool = False):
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

        threads = self._manager.start_tests(
            ips, platform, platform_dir,
            enabled_cases, ssh_cred, write_oem,
            product_type, module_type, force_oem)

        # 只连接本批次新线程，避免遍历 _threads 时碰到上一批已析构的对象
        for thread in threads:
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

        # 日志与结果表左右并排：纵向堆叠时两者高度都太小，日志反而被挤没
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)

        log = QTextEdit()
        log.setReadOnly(True)
        log.setMinimumHeight(160)
        log.setFont(QFont("monospace", 9))
        body.addWidget(log, 2)

        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["测试项", "结果", "耗时"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.setMinimumHeight(160)
        body.addWidget(table, 3)

        vl.addLayout(body, 1)

        self.dut_layout.addWidget(w)
        self._dut_widgets[ip] = {"progress": progress, "log": log, "table": table}

    def _clear_dut_widgets(self):
        while self.dut_layout.count():
            item = self.dut_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(None)
        self._dut_widgets.clear()
        if hasattr(self, "_total_map"):
            self._total_map.clear()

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

    def _on_all_finished(self, summaries: dict):
        summaries = dict(summaries or {})
        label_fn = ConfigService(self._platform_dir).get_case_label
        all_pass, text = summarize_batch(summaries, label_fn)
        try:
            if text:
                if self._finish_notifier is not None:
                    self._finish_notifier(all_pass, text)
                elif all_pass:
                    QMessageBox.information(self, "接口测试完成", text)
                else:
                    QMessageBox.warning(self, "接口测试完成", text)
        finally:
            # 弹窗是模态的，这里执行到说明已被操作员关闭（确定 / X / Esc）；
            # 无论弹窗是否被正常确认都通知自动产测，避免循环卡死。
            self.finished_acknowledged.emit(summaries)

    def abort(self):
        """中止当前批次（自动产测停止时也需要中断正在运行的测试）"""
        self._manager.stop_all()

    def shutdown(self, timeout_ms: int = 5000):
        """关窗用：停止并等待线程真正退出，避免 QThread 运行中被析构"""
        self._manager.stop_all()
        self._manager.wait_all(timeout_ms)

    def _abort(self):
        self.abort()
