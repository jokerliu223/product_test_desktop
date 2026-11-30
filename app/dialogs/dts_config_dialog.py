"""DTS 配置弹窗（SE9 三栏 / SE13 两栏）

选项来自静态目录 DtsCatalog 而非设备：弹窗发生在扫描/连接设备之前，此时读不到
设备上的 dts_tool 清单；写盘前会由 dts_manager 再用设备清单二次校验。
"""
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QVBoxLayout,
)

from ..models.dts_catalog import DtsCatalog

# 产线操作员常用触摸/远距大屏点选，版本栏字号需要明显放大
_LIST_STYLE = "QListWidget::item { padding: 10px; font-size: 20px; }"


class DtsConfigDialog(QDialog):
    """选择目标 DTS 类型（芯片 + 版本组 + 容量）"""

    def __init__(self, platform: str, catalog: DtsCatalog,
                 current_type: str = "", parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.platform = platform
        self.setWindowTitle("DTS 配置 — %s" % platform)

        layout = QVBoxLayout(self)
        columns = QHBoxLayout()

        self.version_list = self._make_list("选择 DTS 版本", columns)
        for group in catalog.groups():
            self.version_list.addItem(group)

        # 单芯片平台（如 SE13 只有 cv84x6）不创建芯片栏：没有可选值，只会引入误操作
        self.chip_list = None
        if len(catalog.all_chips()) > 1:
            self.chip_list = self._make_list("选择芯片类型", columns)
            # 未选版本前不能选芯片：与 capacity 栏一致，右侧面板初始禁用
            self.chip_list.setEnabled(False)

        self.size_list = self._make_list("选择内存大小", columns)
        self.size_list.setEnabled(False)

        layout.addLayout(columns)
        self.resize(900 if self.chip_list is not None else 620, 560)

        self.lbl_preview = QLabel("目标 DTS：（未选择）")
        layout.addWidget(self.lbl_preview)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.btn_ok = buttons.button(QDialogButtonBox.Ok)
        self.btn_ok.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # 信号在初始填充完成后再连，避免构造期触发联动
        self.version_list.currentItemChanged.connect(self._on_group_changed)
        if self.chip_list is not None:
            self.chip_list.currentItemChanged.connect(self._on_chip_changed)
        self.size_list.currentItemChanged.connect(self._update_preview)

        parsed = self.catalog.parse_type(current_type) if current_type else None
        if parsed is not None:
            self._prefill(*parsed)

    # ----------------------------------------------------------------
    # 对外
    # ----------------------------------------------------------------

    def selected_type(self) -> str:
        """完整类型串 <chip>_<group>_<size>；任一项未选返回空串"""
        group = self._current_text(self.version_list)
        chip = (self._current_text(self.chip_list) if self.chip_list is not None
                else self._single_chip(group))
        size = self._current_text(self.size_list)
        if not (group and chip and size):
            return ""
        return self.catalog.make_type(chip, group, size)

    # ----------------------------------------------------------------
    # 布局
    # ----------------------------------------------------------------

    def _make_list(self, title: str, columns: QHBoxLayout) -> QListWidget:
        box = QGroupBox(title)
        box_layout = QVBoxLayout(box)
        widget = QListWidget()
        widget.setStyleSheet(_LIST_STYLE)
        box_layout.addWidget(widget)
        columns.addWidget(box, 1)
        return widget

    # ----------------------------------------------------------------
    # 联动
    # ----------------------------------------------------------------

    def _on_group_changed(self, current, _previous):
        group = current.text() if current is not None else ""
        if self.chip_list is not None:
            # 换组后原芯片/容量可能已不合法，必须清空并等用户重新选择
            self._fill_chips(group)
            self._fill_sizes("", "")
        else:
            self._fill_sizes(group, self._single_chip(group))
        self._update_preview()

    def _on_chip_changed(self, current, _previous):
        chip = current.text() if current is not None else ""
        group = self._current_text(self.version_list)
        self._fill_sizes(group, chip)
        self._update_preview()

    def _fill_chips(self, group: str) -> None:
        chips = self.catalog.chips(group) if group else []
        self.chip_list.blockSignals(True)
        self.chip_list.clear()
        for chip in chips:
            self.chip_list.addItem(chip)
        # 不自动选中首项：避免用户未确认芯片就被默认值带入后续写盘
        self.chip_list.setCurrentRow(-1)
        self.chip_list.setEnabled(bool(chips))
        self.chip_list.blockSignals(False)

    def _fill_sizes(self, group: str, chip: str) -> None:
        sizes = self.catalog.sizes(group, chip) if group and chip else []
        self.size_list.blockSignals(True)
        self.size_list.clear()
        for size in sizes:
            self.size_list.addItem(size)
        self.size_list.setCurrentRow(-1)
        self.size_list.setEnabled(bool(sizes))
        self.size_list.blockSignals(False)

    def _update_preview(self, *_args) -> None:
        value = self.selected_type()
        self.lbl_preview.setText("目标 DTS：%s" % value if value else "目标 DTS：（未选择）")
        self.btn_ok.setEnabled(bool(value))

    # ----------------------------------------------------------------
    # 预填
    # ----------------------------------------------------------------

    def _prefill(self, chip: str, group: str, size: str) -> None:
        """按已保存目标依次选中三栏；任一栏不存在则停在已选到的层级"""
        row = self._row_of(self.version_list, group)
        if row < 0:
            return
        self.version_list.setCurrentRow(row)

        if self.chip_list is not None:
            row = self._row_of(self.chip_list, chip)
            if row < 0:
                return
            self.chip_list.setCurrentRow(row)

        row = self._row_of(self.size_list, size)
        if row >= 0:
            self.size_list.setCurrentRow(row)

    # ----------------------------------------------------------------
    # 工具
    # ----------------------------------------------------------------

    @staticmethod
    def _current_text(widget) -> str:
        item = widget.currentItem() if widget is not None else None
        return item.text() if item is not None else ""

    def _single_chip(self, group: str) -> str:
        """两栏平台没有芯片栏，芯片取自当前组；组内芯片不唯一则视为无效"""
        chips = self.catalog.chips(group) if group else []
        return chips[0] if len(chips) == 1 else ""

    @staticmethod
    def _row_of(widget, text: str) -> int:
        for row in range(widget.count()):
            if widget.item(row).text() == text:
                return row
        return -1
