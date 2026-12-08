"""OEM 烧录弹窗测试（offscreen；不触网、不烧录）"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from app.dialogs.oem_burn_dialog import OemBurnDialog
from app.models.oem_service import load_rules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SE13_DIR = os.path.join(ROOT, "platforms", "SE13")


class FakeOemService:
    """只提供弹窗需要的读写接口，绝不连接设备"""

    def __init__(self):
        self.rules = load_rules(SE13_DIR)
        self.burned = []
        self.reserved = []
        self.released = []
        self._sn_rows = [
            {"id": 1, "sn0": "DEMOSE13A0000001",
             "sn1": "DEMOSE13B0000001", "status": "unused"},
            {"id": 2, "sn0": "DEMOSE13A0000002",
             "sn1": "DEMOSE13B0000002", "status": "unused"},
            {"id": 3, "sn0": "DEMOSE13A0000003",
             "sn1": "DEMOSE13B0000003", "status": "used"},
        ]
        self._mac_rows = [
            {"id": 11, "mac0": "E0A5D0000000",
             "mac1": "E0A5D0000001", "status": "unused"},
            {"id": 12, "mac0": "E0A5D0000002",
             "mac1": "E0A5D0000003", "status": "unused"},
        ]

    def list_pool(self, kind, line, status="", q=""):
        rows = self._sn_rows if kind == "sn" else self._mac_rows
        if q:
            rows = [r for r in rows
                    if q.lower() in (r.get("sn0") or r.get("mac0") or "").lower()]
        return list(rows)

    def counts(self, line):
        return {"sn": {"unused": 2, "used": 1},
                "mac": {"unused": 2}}

    def read_device_oem(self, ip):
        return {"sn0": "OLD-SN", "sn1": "OLD-SN1", "mac0": "", "mac1": "",
                "product_type": "0x01", "module_type": "S64-A0-A3-10",
                "dts_type": "cv84x6_se13v1_32G"}

    def reserve(self, kind, ids, ttl=None):
        self.reserved.append((kind, list(ids)))
        return {"token": "tok-%s" % kind}

    def release(self, kind, ids, token=""):
        self.released.append((kind, list(ids), token))
        return {"released": len(ids)}

    def burn(self, *args, **kwargs):
        self.burned.append((args, kwargs))
        return {"success": True, "message": "ok", "fields": []}


class TestOemBurnDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.service = FakeOemService()
        self.dialog = OemBurnDialog(
            "SE13", SE13_DIR,
            devices=[{"ip": "1.1.1.1"}, {"ip": "2.2.2.2"}],
            current_ip="2.2.2.2", service=self.service)

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()

    def test_fields_are_prefilled_from_rules(self):
        self.assertEqual(self.dialog.device_ip(), "2.2.2.2")
        self.assertEqual(self.dialog.current_line(), "SE13")
        self.assertEqual(self.dialog.product_type(), "0x01")
        self.assertEqual(self.dialog.module_type(), "S64-A0-A3-10")
        self.assertEqual(self.dialog.dts_type(), "cv84x6_se13v1_32G")
        # 产品线 SE13 只展示 0x01；0x16 在切到 SM13 后出现（见下个用例）
        codes = [self.dialog.product_combo.itemData(i)
                 for i in range(self.dialog.product_combo.count())]
        self.assertEqual(codes, ["0x01"])

    def test_existing_oem_is_read_only_displayed(self):
        text = self.dialog.existing_view.toPlainText()
        self.assertIn("OLD-SN", text)
        self.assertIn("OLD-SN1", text)
        self.assertTrue(self.dialog.existing_view.isReadOnly())
        self.assertTrue(self.dialog.has_existing_sn())

    def test_pool_tables_populate_and_selection_preview(self):
        self.assertEqual(self.dialog.sn_table.rowCount(), 3)
        self.assertEqual(self.dialog.mac_table.rowCount(), 2)
        self.assertIn("unused 2", self.dialog.sn_count.text())

        self.dialog.sn_table.selectRow(0)
        self.dialog._on_pool_selected("sn")
        self.dialog.mac_table.selectRow(0)
        self.dialog._on_pool_selected("mac")
        pair = self.dialog.selected_pair()
        self.assertEqual(pair["sn"]["sn0"], "DEMOSE13A0000001")
        self.assertEqual(pair["mac"]["mac0"], "E0A5D0000000")
        self.assertIn("DEMOSE13A0000001", self.dialog.lbl_selected.text())

    def test_used_row_cannot_be_selected(self):
        self.dialog.sn_table.selectRow(2)
        self.dialog._on_pool_selected("sn")
        self.assertIsNone(self.dialog.selected_pair()["sn"])
        self.assertIn("不可选择", self.dialog.lbl_hint.text())

    def test_sm13_line_rebuilds_products_and_module(self):
        index = self.dialog.line_combo.findData("SM13")
        self.dialog.line_combo.setCurrentIndex(index)
        self.assertEqual(self.dialog.current_line(), "SM13")
        self.assertEqual(self.dialog.product_type(), "0x16")
        self.assertEqual(self.dialog.module_type(), "")

    def test_dialog_does_not_burn_on_open(self):
        self.assertEqual(self.service.burned, [])
        self.assertEqual(self.service.reserved, [])


if __name__ == "__main__":
    unittest.main()
