import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.dialogs.dts_config_dialog import DtsConfigDialog
from app.models.dts_catalog import DtsCatalog

PLATFORMS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platforms")


class TestDtsConfigDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _catalog(self, platform):
        return DtsCatalog(os.path.join(PLATFORMS, platform, "config", "dts_catalog.ini"))

    def test_se13_has_two_columns(self):
        dlg = DtsConfigDialog("SE13", self._catalog("SE13"))
        self.assertIsNone(dlg.chip_list)
        self.assertEqual(dlg.version_list.count(), 3)
        self.assertEqual(dlg.size_list.count(), 0)  # 未选版本前为空且禁用
        self.assertFalse(dlg.size_list.isEnabled())

    def test_se9_has_three_columns(self):
        dlg = DtsConfigDialog("SE9", self._catalog("SE9"))
        self.assertIsNotNone(dlg.chip_list)
        self.assertEqual(dlg.version_list.count(), 9)
        # 未选版本前，芯片/容量两栏都必须禁用（brief Step 3 的下游禁用要求）
        self.assertFalse(dlg.chip_list.isEnabled())
        self.assertFalse(dlg.size_list.isEnabled())

    def test_sizes_filter_by_chip(self):
        dlg = DtsConfigDialog("SE9", self._catalog("SE9"))
        dlg.version_list.setCurrentRow(dlg.catalog.groups().index("sm9v2"))
        dlg.chip_list.setCurrentRow(dlg.catalog.chips("sm9v2").index("cv186ah"))
        sizes = [dlg.size_list.item(i).text() for i in range(dlg.size_list.count())]
        self.assertEqual(sizes, ["4G", "8G"])

    def test_selected_type(self):
        dlg = DtsConfigDialog("SE13", self._catalog("SE13"))
        dlg.version_list.setCurrentRow(dlg.catalog.groups().index("se13v1"))
        dlg.size_list.setCurrentRow(dlg.catalog.sizes("se13v1", "cv84x6").index("16G"))
        self.assertEqual(dlg.selected_type(), "cv84x6_se13v1_16G")

    def test_cancel_keeps_empty(self):
        dlg = DtsConfigDialog("SE13", self._catalog("SE13"))
        self.assertEqual(dlg.selected_type(), "")

    def test_prefill_from_current_type(self):
        # 已保存目标需回填三栏，否则重开弹窗会丢失当前配置
        dlg = DtsConfigDialog("SE9", self._catalog("SE9"),
                              current_type="config-bm1688_sm9v2_16G")
        self.assertEqual(dlg.selected_type(), "bm1688_sm9v2_16G")
        self.assertTrue(dlg.btn_ok.isEnabled())


if __name__ == "__main__":
    unittest.main()
