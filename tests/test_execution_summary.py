"""批次汇总文案与完成弹窗注入点测试"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.widgets.test_execution_panel import TestExecutionPanel, summarize_batch


def _label(case):
    return {"usb_check": "USB检查", "eth_check": "以太网检查"}.get(case, case)


class TestSummarizeBatch(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(summarize_batch({}, _label), (False, ""))

    def test_all_pass(self):
        summaries = {
            "10.0.0.1": {"pass": 3, "fail": 0, "fail_list": []},
            "10.0.0.2": {"pass": 2, "fail": 0, "fail_list": [], "error": ""},
        }
        self.assertEqual(summarize_batch(summaries, _label),
                         (True, "接口测试完成，全部通过"))

    def test_mixed_fail_and_error(self):
        summaries = {
            "10.0.0.1": {"pass": 1, "fail": 1, "fail_list": ["usb_check"]},
            "10.0.0.2": {"pass": 0, "fail": 0, "fail_list": [],
                         "error": "SSH连接失败"},
        }
        all_pass, text = summarize_batch(summaries, _label)
        self.assertFalse(all_pass)
        self.assertIn("失败项", text)
        self.assertIn("10.0.0.1: USB检查", text)
        self.assertIn("10.0.0.2: SSH连接失败", text)

    def test_fail_count_without_list_still_reported(self):
        summaries = {"10.0.0.3": {"pass": 0, "fail": 2, "fail_list": []}}
        all_pass, text = summarize_batch(summaries, _label)
        self.assertFalse(all_pass)
        self.assertIn("失败 2 项", text)


class TestFinishNotifier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_notify_all_pass_and_fail(self):
        panel = TestExecutionPanel()
        calls = []
        panel._finish_notifier = lambda all_pass, text: calls.append(
            (all_pass, text))

        panel._on_all_finished({"10.0.0.1": {"pass": 1, "fail": 0,
                                            "fail_list": []}})
        panel._on_all_finished({"10.0.0.1": {"pass": 0, "fail": 1,
                                            "fail_list": ["usb_check"]}})
        panel._on_all_finished({})  # 没有任何结果：不弹窗

        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0][0])
        self.assertEqual(calls[0][1], "接口测试完成，全部通过")
        self.assertFalse(calls[1][0])
        self.assertIn("USB检查", calls[1][1])


if __name__ == "__main__":
    unittest.main()
