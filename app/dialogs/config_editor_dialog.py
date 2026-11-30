"""配置编辑器 — 表格化编辑，隐藏 INI 细节"""
from pathlib import Path

from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QCheckBox, QMessageBox, QComboBox,
)
from PyQt5.QtCore import Qt
import configparser


class ConfigEditorDialog(QDialog):
    def __init__(self, platforms_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("测试项配置")
        self.resize(900, 550)
        self._platforms_dir = Path(platforms_dir)
        self._platform_name = ""

        layout = QVBoxLayout(self)

        # 顶部选择平台
        top = QHBoxLayout()
        top.addWidget(QLabel("平台:"))
        self.platform_combo = QComboBox()
        self.platform_combo.currentTextChanged.connect(self._load_platform)
        top.addWidget(self.platform_combo)
        top.addStretch()
        top.addWidget(QLabel("提示: 双击单元格可编辑命令/超时"))
        layout.addLayout(top)

        # 表格
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["启用", "测试项", "脚本命令", "超时(秒)"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.horizontalHeader().resizeSection(0, 50)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().resizeSection(3, 80)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.table)

        # 底部
        bottom = QHBoxLayout()
        self.lbl_info = QLabel("")
        bottom.addWidget(self.lbl_info)
        bottom.addStretch()
        btn_save = QPushButton("保存配置")
        btn_save.clicked.connect(self._save)
        bottom.addWidget(btn_save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(btn_cancel)
        layout.addLayout(bottom)

        self._populate_platforms()
        self._load_platform(self.platform_combo.currentText())

    def _populate_platforms(self):
        self.platform_combo.clear()
        for d in sorted(self._platforms_dir.iterdir()):
            if d.is_dir() and (d / "config").is_dir():
                self.platform_combo.addItem(d.name)

    @property
    def _config_dir(self) -> Path:
        return self._platforms_dir / self.platform_combo.currentText() / "config"

    @property
    def _test_case_path(self) -> Path:
        return self._config_dir / "test_case_config.ini"

    @property
    def _script_cfg_path(self) -> Path:
        return self._config_dir / "script_cmd_cfg.ini"

    def _load_platform(self, name: str):
        if not name:
            return
        self._platform_name = name
        self.table.setRowCount(0)

        # 读 test_case_config.ini
        tc_parser = configparser.ConfigParser()
        tc_parser.optionxform = str
        tc_path = self._test_case_path
        if tc_path.exists():
            tc_parser.read(str(tc_path), encoding="utf-8")

        sections = tc_parser.sections()
        if not sections:
            self.lbl_info.setText("配置文件为空")
            return

        # 选匹配的 section
        matched = self._match_section(tc_parser, sections)

        # 读 script_cmd_cfg.ini
        sc_parser = configparser.ConfigParser()
        sc_parser.optionxform = str
        sc_path = self._script_cfg_path
        if sc_path.exists():
            sc_parser.read(str(sc_path), encoding="utf-8")

        # 遍历 test_case_config 中的 key，从 script_cmd_cfg 取命令
        from ..models.script_runner import CASE_TO_SECTION

        row = 0
        for key, value in tc_parser[matched].items():
            enabled = value.strip() == "1"
            section = CASE_TO_SECTION.get(key, key.upper())

            # 从 script_cmd_cfg.ini 取脚本命令和超时
            cmd = sc_parser.get(section, "exec_cmd", fallback="") if section in sc_parser else ""
            timeout = sc_parser.getint(section, "case_timeout", fallback=30) if section in sc_parser else 30

            self.table.insertRow(row)

            # 列 0: 启用复选框
            cb = QCheckBox()
            cb.setChecked(enabled)
            self.table.setCellWidget(row, 0, cb)

            # 列 1: 测试项名 (不可编辑)
            label_item = QTableWidgetItem(key)
            label_item.setFlags(label_item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row, 1, label_item)

            # 列 2: 脚本命令
            if cmd:
                self.table.setItem(row, 2, QTableWidgetItem(cmd))
            else:
                item2 = QTableWidgetItem("(内置)")
                item2.setFlags(item2.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, 2, item2)

            # 列 3: 超时
            if cmd:
                self.table.setItem(row, 3, QTableWidgetItem(str(timeout)))
            else:
                item3 = QTableWidgetItem(str(timeout))
                item3.setFlags(item3.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, 3, item3)

            row += 1

        self.lbl_info.setText(f"{self._platform_name}: {row} 项")

    def _match_section(self, parser, sections):
        from ..models.config_service import PLATFORM_TO_SECTION
        target = PLATFORM_TO_SECTION.get(self._platform_name.upper(), "")
        for sec in sections:
            if sec.lower() == target.lower():
                return sec
        return sections[0]

    def _save(self):
        """将表格内容写回 test_case_config.ini 和 script_cmd_cfg.ini"""
        from ..models.script_runner import CASE_TO_SECTION

        # 1. 更新 test_case_config.ini
        tc_parser = configparser.ConfigParser()
        tc_parser.optionxform = str
        tc_path = self._test_case_path
        if tc_path.exists():
            tc_parser.read(str(tc_path), encoding="utf-8")

        sections = tc_parser.sections()
        if not sections:
            QMessageBox.warning(self, "错误", "配置为空，无法保存")
            return
        matched = self._match_section(tc_parser, sections)

        # 2. 更新 script_cmd_cfg.ini
        sc_parser = configparser.ConfigParser()
        sc_parser.optionxform = str
        sc_path = self._script_cfg_path
        if sc_path.exists():
            sc_parser.read(str(sc_path), encoding="utf-8")

        # 3. 逐行读表格
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            key = self.table.item(row, 1).text()
            cmd = self.table.item(row, 2).text().strip() if self.table.item(row, 2) else ""
            timeout = self.table.item(row, 3).text().strip() if self.table.item(row, 3) else "30"

            # 写 test_case_config
            enabled = "1" if (cb and cb.isChecked()) else "0"
            tc_parser.set(matched, key, enabled)

            # 写 script_cmd_cfg (跳过 (内置) 项，它们由代码处理)
            if cmd and cmd != "(内置)":
                section = CASE_TO_SECTION.get(key, key.upper())
                if section not in sc_parser:
                    sc_parser.add_section(section)
                sc_parser.set(section, "exec_cmd", f'"{cmd}"')
                sc_parser.set(section, "case_timeout", timeout)
                if "pass_flag" not in sc_parser[section]:
                    sc_parser.set(section, "pass_flag", f"QA_PASS_{section}")
                if "fail_flag" not in sc_parser[section]:
                    sc_parser.set(section, "fail_flag", f"QA_FAIL_{section}")

        # 写入文件
        try:
            with open(str(tc_path), "w", encoding="utf-8") as f:
                tc_parser.write(f)
            with open(str(sc_path), "w", encoding="utf-8") as f:
                sc_parser.write(f)
            self.lbl_info.setText(f"已保存: {self._platform_name}")
            QMessageBox.information(self, "保存成功", "配置已保存，需重新选择平台刷新测试项列表。")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))
