"""测试配置面板 — 网格并列布局 + 可编辑配置"""
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QGroupBox, QCheckBox, QPushButton, QLabel,
    QScrollArea, QFrame, QComboBox,
)
from PyQt5.QtCore import pyqtSignal

from ..models.config_service import ConfigService


class TestConfigPanel(QWidget):
    # (enabled_cases, write_oem, oem_profile)
    test_start_requested = pyqtSignal(list, bool, str)

    def __init__(self):
        super().__init__()
        self.config_svc = None
        self._checkboxes = {}
        self._oem_profiles = []
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)

        # 工具栏
        toolbar = QHBoxLayout()
        btn_select_all = QPushButton("全选")
        btn_select_all.clicked.connect(lambda: self._toggle_group(None, True))
        toolbar.addWidget(btn_select_all)
        btn_deselect_all = QPushButton("取消全选")
        btn_deselect_all.clicked.connect(lambda: self._toggle_group(None, False))
        toolbar.addWidget(btn_deselect_all)
        toolbar.addStretch()
        self.lbl_info = QLabel("")
        toolbar.addWidget(self.lbl_info)
        layout.addLayout(toolbar)

        # 滚动区域 — 网格布局
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        container = QWidget()
        self.groups_layout = QGridLayout(container)
        self.groups_layout.setSpacing(8)
        scroll.setWidget(container)
        layout.addWidget(scroll)

        # 底部按钮
        btn_row = QHBoxLayout()
        self.chk_write_oem = QCheckBox("写入OEM")
        self.chk_write_oem.setToolTip("首次测试或更换eMMC后必须勾选")
        btn_row.addWidget(self.chk_write_oem)
        btn_row.addWidget(QLabel("模板:"))
        self.oem_combo = QComboBox()
        self.oem_combo.setMinimumWidth(140)
        self.oem_combo.setToolTip("选择 platforms/<平台>/oem/ 下的 OEM 配置模板")
        self.oem_combo.setEnabled(False)
        btn_row.addWidget(self.oem_combo)
        # 默认按「一块板只烧一次」跳过已烧过的板；换批次/复用芯片时勾选强制重烧
        self.chk_force_oem = QCheckBox("强制重烧OEM")
        self.chk_force_oem.setToolTip(
            "忽略本板已烧录记录，重新写入 OEM（换批次或复用芯片时勾选）")
        self.chk_force_oem.setEnabled(False)
        btn_row.addWidget(self.chk_force_oem)
        # 只有勾选写入OEM 才允许选模板，避免误以为会写入
        self.chk_write_oem.stateChanged.connect(self._update_oem_enabled)
        btn_row.addStretch()
        btn_start = QPushButton("开始测试")
        btn_start.setMinimumHeight(36)
        btn_start.setStyleSheet("font-weight: bold; font-size: 14px;")
        btn_start.clicked.connect(self._on_start)
        btn_row.addWidget(btn_start)
        layout.addLayout(btn_row)

    def set_platform(self, name: str, platform_dir: str):
        self.config_svc = ConfigService(platform_dir)
        self._populate_oem_profiles()
        self._build_groups(name)

    def _populate_oem_profiles(self):
        """切换平台时重建模板列表；当前选择能保留就保留"""
        previous = self.oem_combo.currentData()
        self.oem_combo.clear()
        self._oem_profiles = (self.config_svc.get_oem_profiles()
                              if self.config_svc else [])
        for profile in self._oem_profiles:
            self.oem_combo.addItem(profile, profile)
        if not self._oem_profiles:
            self.oem_combo.addItem("无OEM模板")
        else:
            idx = self.oem_combo.findData(previous)
            if idx >= 0:
                self.oem_combo.setCurrentIndex(idx)
        self._update_oem_enabled()

    def _update_oem_enabled(self):
        enabled = self.chk_write_oem.isChecked()
        self.oem_combo.setEnabled(bool(self._oem_profiles) and enabled)
        # 未勾选写入OEM 时强制重烧没有意义
        self.chk_force_oem.setEnabled(enabled)
        if not enabled:
            self.chk_force_oem.setChecked(False)

    def _build_groups(self, platform_name: str):
        # 清空
        while self.groups_layout.count():
            item = self.groups_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(None)
        self._checkboxes.clear()

        all_cases = self.config_svc.get_test_cases()
        groups = self.config_svc.get_case_groups()

        col = 0
        row = 0
        max_cols = 3  # 每行 3 列

        for group_name, case_names in groups.items():
            # 只显示在配置文件中有定义的 case
            visible = [cn for cn in case_names if cn in all_cases]
            if not visible:
                continue

            grp = QGroupBox(group_name)
            grp_layout = QVBoxLayout(grp)
            grp_layout.setSpacing(2)

            for cn in visible:
                label = self.config_svc.get_case_label(cn)
                enabled = all_cases.get(cn, False)
                cb = QCheckBox(f"{label}")
                cb.setChecked(enabled)
                cb.stateChanged.connect(
                    lambda state, n=cn: self._on_case_toggled(n, state))
                self._checkboxes[cn] = cb
                grp_layout.addWidget(cb)

            self.groups_layout.addWidget(grp, row, col)
            col += 1
            if col >= max_cols:
                col = 0
                row += 1

        self.groups_layout.setRowStretch(row + 1, 1)
        self._update_info()

    def _toggle_group(self, group_name=None, enable=True):
        if group_name is None:
            # 全部
            for cb in self._checkboxes.values():
                cb.setChecked(enable)
        self._update_info()

    def _on_case_toggled(self, case_name: str, state: int):
        if self.config_svc:
            self.config_svc.update_case_enabled(case_name, state == 2)
        self._update_info()

    def _update_info(self):
        total = len(self._checkboxes)
        enabled = sum(1 for cb in self._checkboxes.values() if cb.isChecked())
        self.lbl_info.setText(f"已选 {enabled}/{total}")

    def enabled_cases(self) -> list:
        """当前勾选的测试项（自动产测与手动开始共用同一份判定）"""
        return [cn for cn, cb in self._checkboxes.items() if cb.isChecked()]

    def write_oem(self) -> bool:
        return self.chk_write_oem.isChecked()

    def oem_profile(self) -> str:
        return self.oem_combo.currentData() or ""

    def force_oem(self) -> bool:
        return self.chk_force_oem.isChecked()

    def _on_start(self):
        self.test_start_requested.emit(
            self.enabled_cases(), self.write_oem(), self.oem_profile())
