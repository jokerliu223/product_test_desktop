"""结果查询面板"""
import html

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
    QDialog, QTextEdit, QComboBox,
)
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor

from ..models.result_store import ResultStore


class ResultDetailDialog(QDialog):
    def __init__(self, run_detail: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"测试详情 — {run_detail.get('dut_ip','')}")
        self.resize(750, 480)
        layout = QVBoxLayout(self)

        info = QLabel(
            f"平台: {run_detail.get('platform','')}  "
            f"IP: {run_detail.get('dut_ip','')}  "
            f"SN: {run_detail.get('dut_sn','?')}  "
            f"芯片: {run_detail.get('dut_chip','')}  "
            f"状态: {run_detail.get('status','')}\n"
            f"通过: {run_detail.get('pass_count',0)}/{run_detail.get('total_cases',0)}  "
            f"失败: {run_detail.get('fail_count',0)}"
        )
        # 这些字段来自 DUT/配置，按纯文本显示，避免内容里的尖括号被当成富文本
        info.setTextFormat(Qt.PlainText)
        layout.addWidget(info)

        text = QTextEdit()
        text.setReadOnly(True)
        text.setFontFamily("Courier New")
        rows = []
        for c in run_detail.get("cases", []):
            result = str(c.get("result", ""))
            if result == "pass":
                color, icon = "#1a7f37", "PASS"
            elif result == "fail":
                color, icon = "#cf222e", "FAIL"
            else:
                color, icon = "#6e7781", "SKIP"
            name = c.get("case_label") or c.get("case_name", "")
            rows.append(
                f'<div style="color:{color}">[{icon}] {html.escape(str(name))} '
                f'({int(c.get("duration_ms", 0))}ms)</div>')
            if c.get("output"):
                # 截取关键部分
                out = str(c["output"])
                if len(out) > 500:
                    out = "..." + out[-500:]
                rows.append(
                    f'<div style="color:#57606a">'
                    f'{html.escape(out.strip()[:200])}</div>')
            if c.get("fail_reason"):
                rows.append(
                    f'<div style="color:#cf222e">失败原因: '
                    f'{html.escape(str(c["fail_reason"]))}</div>')
        text.setHtml("\n".join(rows) if rows else "<div>暂无详情</div>")
        layout.addWidget(text)


class ResultViewPanel(QWidget):
    def __init__(self, result_store: ResultStore = None):
        super().__init__()
        self.store = result_store or ResultStore()
        self._setup_ui()
        self._refresh()

    def _setup_ui(self):
        layout = QVBoxLayout(self)

        # 筛选行
        flt = QHBoxLayout()
        flt.addWidget(QLabel("平台:"))
        self.platform_combo = QComboBox()
        self.platform_combo.addItems(["全部", "SE9", "SE13"])
        flt.addWidget(self.platform_combo)
        flt.addWidget(QLabel("IP:"))
        self.ip_edit = QLineEdit()
        self.ip_edit.setFixedWidth(120)
        flt.addWidget(self.ip_edit)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self._refresh)
        flt.addWidget(btn_refresh)
        btn_export = QPushButton("导出")
        btn_export.clicked.connect(self._export)
        flt.addWidget(btn_export)
        flt.addStretch()
        layout.addLayout(flt)

        # 表格
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["ID", "平台", "SN", "IP", "芯片", "时间", "通过/总数", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self.table)

    def _refresh(self):
        platform = self.platform_combo.currentText()
        platform = None if platform == "全部" else platform
        ip = self.ip_edit.text().strip() or None
        runs = self.store.query_runs(platform=platform, dut_ip=ip)

        self.table.setRowCount(len(runs))
        for row, r in enumerate(runs):
            self.table.setItem(row, 0, QTableWidgetItem(str(r["id"])))
            self.table.setItem(row, 1, QTableWidgetItem(r.get("platform", "")))
            self.table.setItem(row, 2, QTableWidgetItem(r.get("dut_sn", "?")))
            self.table.setItem(row, 3, QTableWidgetItem(r.get("dut_ip", "")))
            self.table.setItem(row, 4, QTableWidgetItem(r.get("dut_chip", "")))
            self.table.setItem(row, 5, QTableWidgetItem(r.get("start_time", "")))
            self.table.setItem(row, 6, QTableWidgetItem(
                f"{r.get('pass_count',0)}/{r.get('total_cases',0)}"))
            status = r.get("status", "")
            status_item = QTableWidgetItem(status)
            # 状态列直接标色，扫一眼就能区分完成/失败，不用逐行读文字
            if status == "completed":
                status_item.setForeground(QColor("green"))
            elif status == "failed":
                status_item.setForeground(QColor("red"))
            self.table.setItem(row, 7, status_item)

    def _on_double_click(self, row: int, col: int):
        run_id = int(self.table.item(row, 0).text())
        detail = self.store.get_run_detail(run_id)
        if detail:
            dlg = ResultDetailDialog(detail, self)
            dlg.exec_()

    def _export(self):
        from PyQt5.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, "导出CSV", "", "CSV (*.csv)")
        if path and self.table.currentRow() >= 0:
            run_id = int(self.table.item(self.table.currentRow(), 0).text())
            self.store.export_csv(run_id, path)
