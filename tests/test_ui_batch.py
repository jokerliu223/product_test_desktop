"""GUI 离屏测试：详情弹窗失败原因渲染 + 执行面板日志/结果左右布局"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication, QHBoxLayout, QTextEdit

from app.widgets.result_view_panel import ResultDetailDialog
from app.widgets.test_execution_panel import TestExecutionPanel


class TestResultDetailHtml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_fail_reason_rendered(self):
        detail = {
            "platform": "SE13", "dut_ip": "192.168.150.20", "dut_sn": "SN1",
            "dut_chip": "cv84x6", "status": "failed",
            "pass_count": 0, "total_cases": 1, "fail_count": 1,
            "cases": [{
                "case_name": "eth_check", "case_label": "以太网检查",
                "result": "fail", "duration_ms": 1500,
                "output": "QA_FAIL_ETH:<bad>",
                "fail_reason": "QA_FAIL_ETH: ping failed <x>",
            }],
        }
        dlg = ResultDetailDialog(detail)
        view = dlg.findChild(QTextEdit)
        rendered = view.toPlainText()
        self.assertIn("失败原因: QA_FAIL_ETH: ping failed <x>", rendered)
        # 内容里的尖括号必须转义，不能被当作 HTML 标签吞掉
        self.assertIn("<bad>", rendered)
        self.assertIn("以太网检查", rendered)


class TestDutWidgetLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_log_and_table_side_by_side(self):
        panel = TestExecutionPanel()
        panel._add_dut_widget("192.168.150.20", 3)
        w = panel.dut_layout.itemAt(0).widget()
        body = w.layout().itemAt(1).layout()
        self.assertIsInstance(body, QHBoxLayout)
        widgets = panel._dut_widgets["192.168.150.20"]
        self.assertGreaterEqual(body.indexOf(widgets["log"]), 0)
        self.assertGreaterEqual(body.indexOf(widgets["table"]), 0)


if __name__ == "__main__":
    unittest.main()
