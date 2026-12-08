"""OEM 烧录弹窗（对齐 Web OemBurnDialog）

流程：选设备/产品类型 → 从号池选一对 SN/MAC → （可选）允许重烧 → 烧录。
号池与绑定写入 results.db；真实号池 CSV 只在本地，界面读到的是导入后的库数据。
"""
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QStandardItem, QStandardItemModel
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..models.oem_service import load_rules


def _product_lines(rules: dict) -> list:
    lines = []
    for product in rules.get("product_types", []):
        line = product.get("line") or "SE13"
        if line not in lines:
            lines.append(line)
    return lines


class OemBurnDialog(QDialog):
    """从号池分配 SN/MAC 并烧录 OEM；测试可注入 fake service"""

    def __init__(self, platform: str, platform_dir: str, devices=None,
                 current_ip: str = "", service=None, parent=None):
        super().__init__(parent)
        self.platform = platform
        self.platform_dir = platform_dir
        self.service = service
        self._rules = {}
        self._selected_sn = None
        self._selected_mac = None
        self.result = None
        self._existing = {}
        self.setWindowTitle("OEM 烧录 — %s" % platform)
        self.resize(1000, 720)
        self._setup_ui()
        self._load_rules()
        self._fill_devices(devices or [], current_ip)
        self._refresh_all()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _setup_ui(self):
        layout = QVBoxLayout(self)

        grid = QGridLayout()
        grid.addWidget(QLabel("设备:"), 0, 0)
        self.device_combo = QComboBox()
        self.device_combo.setEditable(True)
        self.device_combo.setMinimumWidth(200)
        grid.addWidget(self.device_combo, 0, 1)

        grid.addWidget(QLabel("产品线:"), 0, 2)
        self.line_combo = QComboBox()
        grid.addWidget(self.line_combo, 0, 3)

        grid.addWidget(QLabel("产品类型:"), 1, 0)
        self.product_combo = QComboBox()
        self.product_combo.setMinimumWidth(260)
        grid.addWidget(self.product_combo, 1, 1)

        grid.addWidget(QLabel("MODULE_TYPE:"), 1, 2)
        self.module_edit = QLineEdit()
        self.module_edit.setPlaceholderText("SM13 请手工填写")
        grid.addWidget(self.module_edit, 1, 3)

        grid.addWidget(QLabel("DTS_TYPE:"), 2, 0)
        self.dts_combo = QComboBox()
        self.dts_combo.setMinimumWidth(260)
        grid.addWidget(self.dts_combo, 2, 1)

        self.lbl_fixed = QLabel("")
        self.lbl_fixed.setStyleSheet("color: gray; font-size: 12px;")
        grid.addWidget(self.lbl_fixed, 3, 0, 1, 4)

        grid.addWidget(QLabel("当前 OEM:"), 4, 0)
        self.existing_view = QPlainTextEdit()
        self.existing_view.setReadOnly(True)
        self.existing_view.setFixedHeight(96)
        grid.addWidget(self.existing_view, 4, 1, 1, 3)
        layout.addLayout(grid)

        pools = QHBoxLayout()
        pools.addWidget(self._make_pool_box("sn"), 1)
        pools.addWidget(self._make_pool_box("mac"), 1)
        layout.addLayout(pools)

        self.lbl_selected = QLabel("已选：SN - / MAC -")
        self.lbl_selected.setStyleSheet("font-family: monospace;")
        layout.addWidget(self.lbl_selected)

        self.lbl_hint = QLabel("")
        self.lbl_hint.setStyleSheet("color: #c47f00;")
        layout.addWidget(self.lbl_hint)

        actions = QHBoxLayout()
        self.chk_force = QCheckBox("强制重烧（该设备已有 SN）")
        actions.addWidget(self.chk_force)
        actions.addStretch()
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self._refresh_all)
        actions.addWidget(self.btn_refresh)
        self.btn_burn = QPushButton("烧录")
        self.btn_burn.clicked.connect(self._on_burn)
        actions.addWidget(self.btn_burn)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.reject)
        actions.addWidget(self.btn_close)
        layout.addLayout(actions)

        # 信号在控件填充完成后连接，避免构造期触发半初始化状态
        self.line_combo.currentIndexChanged.connect(self._on_line_changed)
        self.product_combo.currentIndexChanged.connect(
            self._on_product_changed)

    def _make_pool_box(self, kind: str) -> QGroupBox:
        box = QGroupBox("SN 池" if kind == "sn" else "MAC 池")
        box_layout = QVBoxLayout(box)
        head = QHBoxLayout()
        head.addWidget(QLabel("搜索:"))
        search = QLineEdit()
        search.setPlaceholderText("SN" if kind == "sn" else "MAC")
        head.addWidget(search, 1)
        count_label = QLabel("")
        head.addWidget(count_label)
        box_layout.addLayout(head)

        table = QTableWidget(0, 3)
        if kind == "sn":
            table.setHorizontalHeaderLabels(["SN0", "SN1", "状态"])
        else:
            table.setHorizontalHeaderLabels(["MAC0", "MAC1", "状态"])
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        box_layout.addWidget(table)
        search.textChanged.connect(lambda _text: self._refresh_pools())

        if kind == "sn":
            self.sn_table, self.sn_count, self.sn_search = table, count_label, search
            table.itemSelectionChanged.connect(
                lambda: self._on_pool_selected("sn"))
        else:
            self.mac_table, self.mac_count, self.mac_search = table, count_label, search
            table.itemSelectionChanged.connect(
                lambda: self._on_pool_selected("mac"))
        return box

    # ------------------------------------------------------------------
    # 规则/设备
    # ------------------------------------------------------------------

    def _load_rules(self):
        if self.service is not None and getattr(self.service, "rules", None):
            self._rules = self.service.rules
        else:
            self._rules = load_rules(self.platform_dir)
        lines = _product_lines(self._rules)
        self.line_combo.blockSignals(True)
        self.line_combo.clear()
        for line in lines:
            self.line_combo.addItem(line, line)
        # 默认优先当前平台（SE13），否则第一项
        index = self.line_combo.findData(self.platform)
        self.line_combo.setCurrentIndex(index if index >= 0 else 0)
        self.line_combo.blockSignals(False)
        self._rebuild_products()
        self._rebuild_dts()

    def _fill_devices(self, devices, current_ip: str):
        ips = []
        for device in devices:
            ip = device.get("ip") if isinstance(device, dict) else str(device)
            if ip and ip not in ips:
                ips.append(ip)
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItems(ips)
        if current_ip:
            self.device_combo.setCurrentText(current_ip)
        else:
            self.device_combo.setCurrentIndex(-1)
            self.device_combo.setEditText("")
        self.device_combo.blockSignals(False)

    def device_ip(self) -> str:
        return self.device_combo.currentText().strip()

    def current_line(self) -> str:
        return self.line_combo.currentData() or self.platform

    def _products_for_line(self) -> list:
        line = self.current_line()
        return [p for p in self._rules.get("product_types", [])
                if (p.get("line") or "SE13") == line]

    def _rebuild_products(self):
        previous = self.product_type()
        self.product_combo.blockSignals(True)
        self.product_combo.clear()
        for product in self._products_for_line():
            code = str(product.get("code", ""))
            label = "%s %s" % (code, product.get("label") or code)
            self.product_combo.addItem(label, code)
        index = self.product_combo.findData(previous)
        self.product_combo.setCurrentIndex(index if index >= 0 else 0)
        self.product_combo.blockSignals(False)
        self._on_product_changed()

    def _rebuild_dts(self):
        self.dts_combo.blockSignals(True)
        self.dts_combo.clear()
        model = self.dts_combo.model()
        if not isinstance(model, QStandardItemModel):
            model = QStandardItemModel(self.dts_combo)
            self.dts_combo.setModel(model)
        for group, items in (self._rules.get("dts_groups") or {}).items():
            # 分组标题设为不可选，避免把组名当成 DTS 类型烧进去
            header = QStandardItem("【%s】" % group)
            header.setEnabled(False)
            model.appendRow(header)
            for dts in items:
                self.dts_combo.addItem(dts, dts)
        default = self._rules.get("default_dts", "")
        index = self.dts_combo.findData(default)
        if index >= 0:
            self.dts_combo.setCurrentIndex(index)
        self.dts_combo.blockSignals(False)

    def product_type(self) -> str:
        return self.product_combo.currentData() or ""

    def module_type(self) -> str:
        return self.module_edit.text().strip()

    def dts_type(self) -> str:
        return self.dts_combo.currentData() or ""

    def current_product(self) -> dict:
        code = self.product_type()
        return next((p for p in self._products_for_line()
                     if str(p.get("code", "")) == code), {})

    def _on_line_changed(self, *_args):
        self._selected_sn = None
        self._selected_mac = None
        self._rebuild_products()
        self._refresh_all()

    def _on_product_changed(self, *_args):
        product = self.current_product()
        self.module_edit.setText(product.get("module_type", "") or "")
        # SM13 的 MODULE_TYPE 待定，必须由操作员填写；这里只改提示不改值
        self.module_edit.setPlaceholderText(
            "SM13 请手工填写" if product.get("line") == "SM13"
            else "默认取产品类型配置")
        fixed = self._rules.get("fixed") or {}
        self.lbl_fixed.setText(
            "固定值：VENDER %s · HW_VERSION %s · PRODUCT %s · CHIP %s" % (
                fixed.get("vender", "SOPHGO"),
                product.get("hw_version", "V1.0"),
                product.get("product", "SE13"),
                product.get("chip", "CV84X6")))

    # ------------------------------------------------------------------
    # 数据刷新
    # ------------------------------------------------------------------

    def _refresh_all(self):
        self._refresh_existing()
        self._refresh_pools()

    def _refresh_existing(self):
        ip = self.device_ip()
        self._existing = {}
        if not ip or self.service is None:
            self.existing_view.setPlainText("（未选择设备或服务不可用）")
            return
        try:
            self._existing = self.service.read_device_oem(ip) or {}
        except Exception as exc:
            self.existing_view.setPlainText("读取失败：%s" % exc)
            return
        info = self._existing
        lines = [
            "SN0: %s" % (info.get("sn0") or "-"),
            "SN1: %s" % (info.get("sn1") or "-"),
            "MAC0/MAC1: %s / %s" % (info.get("mac0") or "-",
                                   info.get("mac1") or "-"),
            "PRODUCT_TYPE: %s  MODULE_TYPE: %s" % (
                info.get("product_type") or "-", info.get("module_type") or "-"),
            "DTS_TYPE: %s" % (info.get("dts_type") or "-"),
        ]
        self.existing_view.setPlainText("\n".join(lines))

    def _refresh_pools(self):
        line = self.current_line()
        self._fill_pool("sn", line)
        self._fill_pool("mac", line)
        self._update_selected_label()

    def _fill_pool(self, kind: str, line: str):
        table = self.sn_table if kind == "sn" else self.mac_table
        count_label = self.sn_count if kind == "sn" else self.mac_count
        query = (self.sn_search if kind == "sn" else self.mac_search).text().strip()
        rows = []
        counts = {}
        if self.service is not None:
            try:
                rows = self.service.list_pool(kind, line, q=query)
                counts = (self.service.counts(line) or {}).get(kind, {})
            except Exception:
                rows = []
        table.blockSignals(True)
        table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = ([row.get("sn0", ""), row.get("sn1", "")]
                      if kind == "sn"
                      else [row.get("mac0", ""), row.get("mac1", "")])
            for col, value in enumerate(values + [row.get("status", "")]):
                item = QTableWidgetItem(str(value))
                # 行数据挂到首列，选中时无需再查库
                if col == 0:
                    item.setData(Qt.UserRole, row)
                if row.get("status") != "unused":
                    item.setForeground(Qt.gray)
                table.setItem(index, col, item)
        table.blockSignals(False)
        count_label.setText("unused %d / total %d" % (
            counts.get("unused", 0), sum(counts.values())))

    # ------------------------------------------------------------------
    # 选择
    # ------------------------------------------------------------------

    def _row_at(self, table, row_index: int):
        if row_index < 0:
            return None
        item = table.item(row_index, 0)
        return item.data(Qt.UserRole) if item else None

    def _on_pool_selected(self, kind: str):
        table = self.sn_table if kind == "sn" else self.mac_table
        row = self._row_at(table, table.currentRow())
        if row is None:
            return
        if row.get("status") != "unused":
            # 已占用/已使用的号不可选，避免把别台设备的号烧到本板
            self.lbl_hint.setText(
                "该 %s 状态为 %s，不可选择" % (kind.upper(), row.get("status")))
            table.clearSelection()
            if kind == "sn":
                self._selected_sn = None
            else:
                self._selected_mac = None
            self._update_selected_label()
            return
        self.lbl_hint.setText("")
        if kind == "sn":
            self._selected_sn = row
        else:
            self._selected_mac = row
        self._update_selected_label()

    def selected_pair(self) -> dict:
        return {"sn": self._selected_sn, "mac": self._selected_mac}

    def _update_selected_label(self):
        sn = self._selected_sn or {}
        mac = self._selected_mac or {}
        self.lbl_selected.setText(
            "已选：SN %s / %s   MAC %s / %s" % (
                sn.get("sn0") or "-", sn.get("sn1") or "-",
                mac.get("mac0") or "-", mac.get("mac1") or "-"))

    def clear_selection(self):
        self._selected_sn = None
        self._selected_mac = None
        self.sn_table.clearSelection()
        self.mac_table.clearSelection()
        self._update_selected_label()

    # ------------------------------------------------------------------
    # 烧录
    # ------------------------------------------------------------------

    def has_existing_sn(self) -> bool:
        return bool((self._existing.get("sn0") or "").strip()
                    or (self._existing.get("sn1") or "").strip())

    def _warn(self, text: str):
        QMessageBox.warning(self, "OEM 烧录", text)

    def _on_burn(self):
        ip = self.device_ip()
        if not ip:
            self._warn("请先选择设备")
            return
        if not self._selected_sn or not self._selected_mac:
            self._warn("请先在 SN 池和 MAC 池各选择一个未使用的号")
            return
        if self.has_existing_sn() and not self.chk_force.isChecked():
            self._warn("该设备已烧录过 SN；如确需重烧，请勾选「强制重烧」")
            return
        if self.service is None:
            self._warn("OEM 服务不可用")
            return

        sn, mac = self._selected_sn, self._selected_mac
        tokens = {}
        try:
            tokens["sn"] = self.service.reserve("sn", [sn["id"]])
            tokens["mac"] = self.service.reserve("mac", [mac["id"]])
        except Exception as exc:
            for kind, token in tokens.items():
                try:
                    self.service.release(
                        kind, [(sn if kind == "sn" else mac)["id"]],
                        token.get("token", ""))
                except Exception:
                    pass
            self._warn("占用号失败：%s" % exc)
            self._refresh_pools()
            return

        try:
            self.result = self.service.burn(
                ip, self.product_type(), self.module_type(), self.dts_type(),
                sn, mac, force=self.chk_force.isChecked())
        except Exception as exc:
            for kind, token in tokens.items():
                try:
                    self.service.release(
                        kind, [(sn if kind == "sn" else mac)["id"]],
                        token.get("token", ""))
                except Exception:
                    pass
            self._warn("烧录失败：%s" % exc)
            self._refresh_all()
            return

        self._refresh_all()
        self._show_result(self.result or {})
        if self.result and self.result.get("success"):
            self.clear_selection()

    def _show_result(self, result: dict):
        fields = result.get("fields") or []
        detail = "\n".join(
            "%s: %s" % (f.get("field", ""), "PASS" if f.get("ok") else "FAIL")
            for f in fields)
        text = result.get("message") or ""
        if detail:
            text = "%s\n\n%s" % (text, detail)
        if result.get("success"):
            QMessageBox.information(self, "OEM 烧录成功", text)
        else:
            QMessageBox.warning(self, "OEM 烧录失败", text)
