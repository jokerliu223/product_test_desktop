"""设置对话框"""
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QFormLayout, QLineEdit,
    QSpinBox, QDialogButtonBox,
)
from ..models.result_store import ResultStore


class SettingsDialog(QDialog):
    def __init__(self, result_store: ResultStore, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(350, 200)
        self._store = result_store

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.ssh_user = QLineEdit(self._store.get_setting("ssh_user", "linaro"))
        form.addRow("SSH 用户名:", self.ssh_user)

        self.ssh_pass = QLineEdit(self._store.get_setting("ssh_pass", "linaro"))
        self.ssh_pass.setEchoMode(QLineEdit.Password)
        form.addRow("SSH 密码:", self.ssh_pass)

        self.ssh_port = QSpinBox()
        self.ssh_port.setRange(1, 65535)
        self.ssh_port.setValue(int(self._store.get_setting("ssh_port", "22")))
        form.addRow("SSH 端口:", self.ssh_port)

        layout.addLayout(form)

        btn = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btn.accepted.connect(self._save_and_close)
        btn.rejected.connect(self.reject)
        layout.addWidget(btn)

    def _save_and_close(self):
        self._store.set_setting("ssh_user", self.ssh_user.text())
        self._store.set_setting("ssh_pass", self.ssh_pass.text())
        self._store.set_setting("ssh_port", str(self.ssh_port.value()))
        self.accept()
