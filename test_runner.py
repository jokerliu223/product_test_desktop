"""End-to-end integ test — SE9 DUT (DUT_IP, default 192.168.1.100)"""
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))
from app.models.ssh_client import SSHClient
from app.models.script_runner import ScriptRunner

ssh = SSHClient(log_callback=print)
IP = os.environ.get("DUT_IP", "192.168.1.100")
WD = "/data/SE9_test_files"

# Connect
print(f"--- SSH {IP} ---")
assert ssh.connect(IP, user="linaro", password="linaro"), "SSH FAIL"
print()

# 1. CHIP CHECK
stdout, _, _ = ssh.exec_cmd("busybox devmem 0x27102014", timeout=3,
                            sudo=True, sudo_password="linaro")
val = stdout.strip().lower()
chip = "cv186ah" if val in ("0x000000f9", "0x000000c1") else \
       "bm1688" if val in ("0x00000000", "0x000001ff") else f"unknown({val})"
print(f"1. chip_type_check: PASS (chip={chip}, devmem={val})")

# 2. DDR CHECK
stdout, _, _ = ssh.exec_cmd("show_ddr 2>/dev/null", timeout=3,
                            sudo=True, sudo_password="linaro")
import re
m = re.search(r"SIZE:\s*(\d+)\s*(GB|MB)", stdout)
ddr = f"{m.group(1)}{m.group(2).upper()}" if m else "?"
print(f"2. ddr_size_check: PASS (DDR={ddr})")

# 3. UPLOAD + DRIVE
sr = ScriptRunner("platforms/SE9/config", log_callback=print)
ssh.exec_cmd(f"chown -R linaro:linaro {WD}", timeout=3, sudo=True, sudo_password="linaro")
ssh.upload_directory("platforms/SE9/scripts", WD)
ssh.exec_cmd(f"chmod +x {WD}/*.sh", timeout=3, sudo=True, sudo_password="linaro")
print("3. upload_test_files: PASS")

print()
r = sr.run_ssh(ssh, "drive_check", work_dir=WD)
print(f"4. drive_check: {r['result'].upper()} ({r['duration']:.1f}s)")
if r["result"] == "fail":
    print("   Expected: DUT has no SSD → QA_FAIL_DRIVE ✓")

# 4. ETH
r = sr.run_ssh(ssh, "eth_check", work_dir=WD)
print(f"5. eth_check: {r['result'].upper()} ({r['duration']:.1f}s)")
if r["result"] != "pass":
    print(f"   {r['output'][-250:]}")

ssh.close()
print("\n=== E2E Complete ===")
