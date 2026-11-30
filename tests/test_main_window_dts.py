import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication, QPushButton

from app.main_window import MainWindow
from app.models.result_store import ResultStore


class FakeDialog:
    calls = []

    def __init__(self, platform, catalog, current_type="", parent=None):
        FakeDialog.calls.append((platform, current_type))
        self._value = "cv84x6_se13v1_16G"

    def exec_(self):
        return 1  # accepted

    def selected_type(self):
        return self._value


class TestMainWindowDts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeDialog.calls = []
        # 类级 seam 是全局状态：必须保存原值并在用例结束后恢复，
        # 否则会泄漏到其他测试文件（它们可能期待真实/别的假弹窗）
        self._orig_dialog_factory = MainWindow._dts_dialog_factory
        MainWindow._dts_dialog_factory = FakeDialog
        self.addCleanup(self._restore_dialog_factory)
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.win = MainWindow(result_store=ResultStore(self.db_path))

    def _restore_dialog_factory(self):
        MainWindow._dts_dialog_factory = self._orig_dialog_factory

    def tearDown(self):
        self.win.close()
        os.unlink(self.db_path)

    def test_button_exists(self):
        texts = [b.text() for b in self.win.findChildren(QPushButton)]
        self.assertIn("DTS配置", texts)

    def test_platform_change_opens_dialog_and_saves(self):
        self.win._on_platform_changed("SE13", show_dts=True)
        self.assertEqual(self.win.result_store.get_setting("dts_target_SE13"),
                         "cv84x6_se13v1_16G")
        self.assertEqual(FakeDialog.calls[-1][0], "SE13")

    def test_no_dialog_when_disabled(self):
        self.win._on_platform_changed("SE13", show_dts=False)
        self.assertEqual(FakeDialog.calls, [])

    def test_existing_target_is_prefilled(self):
        self.win.result_store.set_setting("dts_target_SE13", "cv84x6_se13v1_32G")
        self.win._on_platform_changed("SE13", show_dts=True)
        self.assertEqual(FakeDialog.calls[-1][1], "cv84x6_se13v1_32G")

    def test_platform_change_prompts_rescan(self):
        self.win._on_platform_changed("SE13", show_dts=False)
        self.assertIn("重新扫描",
                      self.win.status_bar.currentMessage())


if __name__ == "__main__":
    unittest.main()
