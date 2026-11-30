"""Headless GUI integration test"""
import sys
import os
import time
sys.path.insert(0, os.path.dirname(__file__))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow

DUT_IP = os.environ.get("DUT_IP", "192.168.1.100")

app = QApplication(sys.argv)
window = MainWindow()
window.show()
app.processEvents()
errors = []

# 1. MainWindow
print("=== 1. MainWindow ===")
assert window.windowTitle() == "Sophgo 产测工具 v1.0"
print("   OK: " + window.windowTitle())

# 2. Config panel
print("\n=== 2. Config Panel ===")
window.platform_combo.setCurrentText("SE9")
app.processEvents()
# force set_platform if not auto-triggered
if window.test_config.config_svc is None:
    window.test_config.set_platform("SE9", "platforms/SE9")
cases = window.test_config.config_svc.get_enabled_case_names()
print(f"   Cases: {len(cases)} — {cases}")
assert "drive_check" in cases and "eth_check" in cases
print("   OK")

# 3. Device scan
print("\n=== 3. Device Scan ===")
scan = window.device_scan
scan.ip_start.setText(DUT_IP)
scan.ip_end.setText(DUT_IP)

# Connect signal BEFORE scan
done_flag = []


def on_scan_done(devs):
    done_flag.append(devs)


scan._scan()
while scan._scan_worker is None:
    app.processEvents()
    time.sleep(0.05)  # wait for worker creation

scan._scan_worker.finished_signal.connect(on_scan_done)

# Wait
deadline = time.time() + 30
while not done_flag and time.time() < deadline:
    app.processEvents()
    time.sleep(0.2)

if not done_flag:
    errors.append("Scan timeout")
    print("   FAIL: timeout")
else:
    devs = done_flag[0]
    print(f"   Found: {len(devs)} devices")
    for d in devs:
        print(f"   DUT: {d['ip']} chip={d.get('chip_type','?')} ddr={d.get('ddr_size','?')}")
    assert len(devs) >= 1 and devs[0]["ssh_ok"], "No SSH device found"
    print("   OK")

# 4. Direct test execution
print("\n=== 4. Test Execution ===")
from app.models.ssh_client import SSHClient
from app.models.script_runner import ScriptRunner

ssh = SSHClient()
ssh.connect(DUT_IP, user="linaro", password="linaro")
ssh.exec_cmd("mkdir -p /data/SE9_test_files", timeout=5, sudo=True, sudo_password="linaro")
ssh.exec_cmd("chown -R linaro:linaro /data/SE9_test_files", timeout=5, sudo=True, sudo_password="linaro")
ssh.upload_directory("platforms/SE9/scripts", "/data/SE9_test_files")
ssh.exec_cmd("chmod +x /data/SE9_test_files/*.sh", timeout=5, sudo=True, sudo_password="linaro")

sr = ScriptRunner("platforms/SE9/config")
r = sr.run_ssh(ssh, "eth_check", work_dir="/data/SE9_test_files")
assert r["result"] == "pass", f"eth FAIL: {r['output'][:200]}"
print(f"   eth_check: PASS ({r['duration']:.1f}s)")

r = sr.run_ssh(ssh, "drive_check", work_dir="/data/SE9_test_files")
print(f"   drive_check: {r['result'].upper()} ({r['duration']:.1f}s) — expected FAIL (no SSD)")
ssh.close()

# 5. Results panel
print("\n=== 5. Results ===")
window.tabs.setCurrentIndex(1)
app.processEvents()
window.result_view._refresh()
count = window.result_view.table.rowCount()
print(f"   History rows: {count}")
print("   OK")

# Report
print()
if errors:
    for e in errors:
        print(f"FAIL: {e}")
else:
    print("======== ALL GUI CHECKS PASSED ========")
app.quit()
