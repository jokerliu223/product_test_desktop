"""测试执行引擎 — QThread 版

从 GitHub product_test backend/services/test_executor.py 重构。
改动：去掉 asyncio，改用 QThread；每 DUT 一线程独立执行。
"""
import hashlib
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from PyQt5.QtCore import QThread, QObject, pyqtSignal

from .ssh_client import SSHClient
from .script_runner import ScriptRunner
from .config_service import ConfigService
from .dts_catalog import DtsCatalog
from .result_store import ResultStore


INTERACTIVE_CASES = {
    "led_check", "hdmi_check", "power_key_check", "reset_key_check",
    "rtc_cell_check",
}
BURN_CASES_REQUIRING_INPUT = {"burn_board_sn", "burn_device_sn", "burn_mac"}

# 人工确认项等待操作员的时长。自动产测是「有人值守」的，操作员可能离开一会儿
# 再回来点确认；90 秒太短会误判为失败，因此放到 30 分钟（stop 仍可立即打断）。
INTERACTIVE_TIMEOUT_SECONDS = 30 * 60
# SN/MAC 文本输入同样是人工操作，沿用同一等待上限，避免操作员慢慢填写时被误判失败
INPUT_TIMEOUT_SECONDS = 30 * 60

# OEM 已烧录记忆：key=(SN, oem_profile)。
# - 模块级集合保证同一应用会话内不重复烧录；
# - DUT 上的 marker 文件让重启/重连后仍能识别，避免同一块板被反复烧写。
_OEM_BURNED_MEMO = set()
_OEM_MEMO_LOCK = threading.Lock()


def _oem_memo_key(sn: str, profile: str) -> tuple:
    return ((sn or "").strip(), (profile or "").strip())


def reset_oem_memo():
    """清空内存中的 OEM 烧录记忆（测试/操作员强制复位用）"""
    with _OEM_MEMO_LOCK:
        _OEM_BURNED_MEMO.clear()


def is_oem_burned(sn: str, profile: str) -> bool:
    with _OEM_MEMO_LOCK:
        return _oem_memo_key(sn, profile) in _OEM_BURNED_MEMO


def remember_oem_burned(sn: str, profile: str):
    key = _oem_memo_key(sn, profile)
    # SN 未知时无法区分板子，宁可不记忆也不能误跳过后续烧录
    if not key[0] or not key[1]:
        return
    with _OEM_MEMO_LOCK:
        _OEM_BURNED_MEMO.add(key)


def _oem_marker_path(sn: str, profile: str) -> str:
    """DUT 侧已烧录标记路径；SN+模板变化即换新 marker（换批次会重新烧录）"""
    raw = "%s|%s" % _oem_memo_key(sn, profile)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return "/data/.oem_burned_%s" % digest


# SE13 的 SN/MAC 由 burn_oem 统一写入，Web 端同样跳过这两个独立烧录项
SE13_SKIP_CASES = {"burn_sn", "burn_mac"}

# show_ddr 输出里的实际容量，如 "SIZE : 32 GB" / "SIZE : 16384 MB"
_DDR_SIZE_RE = re.compile(r"SIZE\s*:\s*(\d+)\s*(MB|GB)", re.IGNORECASE)
# OEMconfig.ini 里的 DTS 类型行
_DTS_TYPE_RE = re.compile(r"DTS_TYPE\s*=\s*(\S+)")
# 类型串第三段的 DDR 容量，如 16G；必须是纯容量，emmc / emmc_64G 都不是 DDR 容量
_DTS_SIZE_RE = re.compile(r"^(\d+)G$", re.IGNORECASE)


def parse_ddr_actual_gb(show_ddr_output: str) -> Optional[int]:
    """从 show_ddr 输出解析实际 DDR 容量（GB）；解析不到返回 None"""
    m = _DDR_SIZE_RE.search(show_ddr_output or "")
    if not m:
        return None
    size = int(m.group(1))
    if m.group(2).upper() == "MB":
        size //= 1024
    return size


def parse_ddr_expected_gb(oemconfig_text: str) -> Optional[int]:
    """从 OEMconfig.ini 的 DTS_TYPE 解析 DDR 期望容量（GB）

    复用 DtsCatalog.parse_type 拆成 (chip, group, size)，只认第三段形如 `16G`
    的纯容量。`cv84x6_wevb_emmc` / `cv84x6_wevb_emmc_64G` 的第 64G 是 eMMC
    容量而不是 DDR —— 必须返回 None（→ SKIP），否则会把正常板卡误判为容量不符。
    """
    m = _DTS_TYPE_RE.search(oemconfig_text or "")
    if not m:
        return None
    parsed = DtsCatalog.parse_type(m.group(1))
    if not parsed:
        return None
    size_m = _DTS_SIZE_RE.match(parsed[2])
    return int(size_m.group(1)) if size_m else None


def ddr_verdict(actual: Optional[int], expected: Optional[int]) -> str:
    """DDR 比对判定 → "pass" | "fail" | "skip"

    实际值读不到一律判失败（连板子容量都拿不到，不能放过）；
    只有期望值缺失才判 SKIP —— wevb 类型本身不含容量，判失败会误杀正常板卡。
    """
    if actual is None:
        return "fail"
    if expected is None:
        return "skip"
    return "pass" if actual == expected else "fail"


def build_oem_pairs(profile_pairs: List[tuple],
                    dts_target: str = "") -> List[tuple]:
    """OEM 模板对 → 实际写入对：DTS_TYPE 以当前 DTS 目标为准

    DTS_TYPE 与「DTS配置」写同一 boot1 偏移（160）。若模板里的值与选中的
    DTS 目标不同，烧完 OEM 后设备 DTS 会被改回模板值，且与扫描表/比对结果
    矛盾。因此只要选了 DTS 目标，就用它覆盖模板中的 DTS_TYPE（键名大小写
    不敏感），其余键原样保留。
    """
    if not dts_target:
        return list(profile_pairs)
    pairs = []
    for key, value in profile_pairs:
        if key.upper() == "DTS_TYPE":
            pairs.append((key, dts_target))
        else:
            pairs.append((key, value))
    return pairs


def is_case_skipped(platform: str, case_name: str) -> bool:
    """该平台上该 case 是否整体跳过（SE13: SN/MAC 由 burn_oem 统一写入）"""
    return ((platform or "").upper() == "SE13"
            and case_name in SE13_SKIP_CASES)


def order_cases(cases: List[str]) -> List[str]:
    """重排 case 执行顺序：上传测试文件最先，清理测试文件最后

    面板/配置给出的是插入顺序，upload_test_files 排在最后。但全新 DUT 上
    /data/<platform>_test_files 尚不存在，脚本类 case 会先于上传执行而全部
    失败，所以上传必须先跑。其余 case 保持原相对顺序（稳定），不增不减。
    """
    upload = [c for c in cases if c == "upload_test_files"]
    remove = [c for c in cases if c == "remove_test_files"]
    middle = [c for c in cases if c not in ("upload_test_files", "remove_test_files")]
    return upload + middle + remove


class DutTestThread(QThread):
    """每个 DUT 一个测试线程"""

    # Signals
    log_signal = pyqtSignal(str, str)             # (dut_ip, message)
    case_start_signal = pyqtSignal(str, str, str)  # (dut_ip, case_name, label)
    case_result_signal = pyqtSignal(str, str, str, str, float)  # (ip, case, result, detail, dur)
    progress_signal = pyqtSignal(str, int, int)   # (ip, current, total)
    finished_signal = pyqtSignal(str, dict)       # (ip, summary)
    interaction_signal = pyqtSignal(str, str, str)   # plain confirm
    input_signal = pyqtSignal(str, str, str)      # (ip, case_name, prompt) needs text input

    def __init__(self, dut_ip: str, platform_name: str,
                 platform_dir: str, enabled_cases: List[str],
                 ssh_cred: dict, write_oem: bool = False,
                 oem_profile: str = "", force_oem: bool = False):
        super().__init__()
        self.dut_ip = dut_ip
        self.platform_name = platform_name
        self.platform_dir = Path(platform_dir)
        self.enabled_cases = enabled_cases
        self.ssh_cred = ssh_cred
        self.write_oem = write_oem
        self.oem_profile = oem_profile
        self.force_oem = bool(force_oem)

        self._stop_event = threading.Event()       # P1-1 fix: threading.Event
        self._interaction_event = threading.Event()
        self._interaction_value = None
        # 逐条 case 结果缓存：_finish 落库时带上具体失败原因和耗时
        self._case_records = []
        # finished_signal 必须恰好发一次：自动产测靠它释放 busy，漏发会永久卡住
        self._finished_emitted = False
        self._summary = None
        self._oem_skipped_this_run = False

        self.ssh = SSHClient(log_callback=lambda msg: self.log_signal.emit(self.dut_ip, msg))
        self.config_svc = ConfigService(platform_dir)
        self.runner = ScriptRunner(str(self.config_svc.config_dir),
                                   log_callback=lambda msg: self.log_signal.emit(self.dut_ip, msg))
        self.result_store = ResultStore()

    def run(self):
        """主执行流程 (fail-fast: 关键步骤失败立即终止)

        外层 try/finally 是硬保证：无论内部抛什么异常，线程结束时一定发出
        finished_signal，否则自动产测的 busy 永远不复位、流程静默停摆。
        """
        self._finished_emitted = False
        self._summary = None
        try:
            self._run_body()
        except Exception as exc:
            self.log_signal.emit(self.dut_ip, "测试线程异常: %s" % exc)
            try:
                self._finish(self._error_summary("异常：%s" % exc))
            except Exception:
                pass
        finally:
            # 异常路径兜底：_finish 本身失败时也要补发，且只发一次
            self._emit_finished_once(
                self._summary or self._error_summary("测试线程异常结束"))

    def _run_body(self):
        cases = order_cases(self.enabled_cases)
        total = len(cases)
        self.log_signal.emit(self.dut_ip, f"=== 开始测试 {self.platform_name} DUT={self.dut_ip} 共 {total} 项 ===")

        if not self._connect_ssh():
            return self._finish(self._error_summary("SSH连接失败"))

        chip = self._read_chip_type()
        work_dir = f"/data/{self.platform_name}_test_files"
        pass_list, fail_list, skip_list = [], [], []

        for i, case_name in enumerate(cases):
            if self._stop_event.is_set():
                skip_list.append(case_name)
                # 中止后剩余 case 不发信号（没有 case_start 行会被误写成上一条结果），
                # 但要落库，避免查询结果里出现“凭空消失”的测试项
                self._case_records.append({
                    "case": case_name, "result": "skip",
                    "detail": "未执行（已中止）", "duration": 0.0,
                })
                continue

            label = self.config_svc.get_case_label(case_name)
            self.case_start_signal.emit(self.dut_ip, case_name, label)
            self.progress_signal.emit(self.dut_ip, i + 1, total)

            # SE13 的 SN/MAC 由 burn_oem 统一写入：直接记 SKIP，不发命令也不判 FAIL。
            # 仍需先发 case_start，执行面板按“最后一行”更新结果，否则会覆盖上一条。
            if is_case_skipped(self.platform_name, case_name):
                self.log_signal.emit(self.dut_ip, f"跳过 {label}: SE13 由 burn_oem 统一写入")
                self._emit_case_result(case_name, "skip", "SE13 由 burn_oem 统一写入", 0)
                skip_list.append(case_name)
                continue

            ok, detail = self._execute_case(case_name, label, work_dir)

            if detail in ("skip",):
                # 显式 skip 优先于 ok：OEM 已烧过/人工跳过都应计入汇总的 skip
                skip_list.append(case_name)
            elif ok:
                pass_list.append(case_name)
            else:
                fail_list.append(case_name)
                # P2-6 fix: fail-fast — 关键步骤(case 列表前几项)失败不继续
                if case_name in ("upload_test_files", "chip_type_check"):
                    self.log_signal.emit(self.dut_ip, f"关键步骤 {label} 失败, 终止测试")
                    break

        summary = {
            "pass": len(pass_list), "fail": len(fail_list),
            "skip": len(skip_list), "total": total,
            "pass_list": pass_list, "fail_list": fail_list,
            "chip": chip,
        }
        self._finish(summary)

    @staticmethod
    def _error_summary(error: str) -> dict:
        return {"pass": 0, "fail": 1, "skip": 0, "total": 0,
                "pass_list": [], "fail_list": [], "chip": "?",
                "error": error}

    def _emit_finished_once(self, summary: dict):
        if self._finished_emitted:
            return
        self._finished_emitted = True
        try:
            self.finished_signal.emit(self.dut_ip, summary)
        except Exception:
            pass

    def stop(self):
        self._stop_event.set()
        # P1-1+P1-2 fix: 主动关闭 SSH 打断阻塞的 recv
        try:
            self.ssh.close()
        except Exception:
            pass

    def set_interaction_result(self, value):
        """value 可以是: 0=pass, 1=fail, 2=skip, 或任意字符串(烧录输入值)"""
        self._interaction_value = value
        self._interaction_event.set()

    def _emit_case_result(self, case_name: str, result: str,
                         detail: str = "", duration: float = 0.0):
        """上报单条结果，同时缓存给 _finish 落库（失败原因/耗时只在这里有）"""
        self.case_result_signal.emit(self.dut_ip, case_name, result, detail, duration)
        self._case_records.append({
            "case": case_name, "result": result,
            "detail": detail, "duration": duration,
        })

    # ---- case dispatcher ----

    def _execute_case(self, case_name: str, label: str,
                      work_dir: str) -> tuple:
        """执行单个 case → (ok: bool, detail: str)"""
        # P1-2 fix: SSH 断连检测
        if not self.ssh.is_connected:
            self.log_signal.emit(self.dut_ip, "SSH 连接已断开, 终止测试")
            self._stop_event.set()
            return False, "SSH断开"

        if case_name == "upload_test_files":
            return self._handle_upload(work_dir), ""
        elif case_name == "remove_test_files":
            return self._handle_remove(work_dir), ""
        elif case_name == "ddr_size_check":
            return self._handle_ddr_check()
        elif case_name == "burn_oem":
            ok = self._handle_burn_oem(work_dir)
            return ok, ("skip" if self._oem_skipped_this_run else "")
        elif case_name == "burn_board_sn":
            return self._handle_burn_sn(work_dir, "board_sn")
        elif case_name == "burn_device_sn":
            return self._handle_burn_sn(work_dir, "device_sn")
        elif case_name == "burn_mac":
            return self._handle_burn_mac(work_dir)
        elif case_name in INTERACTIVE_CASES:
            return self._handle_interactive(case_name, label)
        else:
            # chip_type_check / firmware_version_check 也走这里：
            # 判定交给 script_cmd_cfg.ini 的哨兵，与 Web 一致，不再硬编码芯片表。
            return self._exec_script(case_name, work_dir), ""

    # ---- burn handlers (P0-1 fix: 两个参数) ----

    def _handle_burn_sn(self, work_dir: str, which: str) -> tuple:
        prompt = "请输入主板SN(空格)设备SN" if which == "board_sn" else "请输入序列号"
        self.input_signal.emit(self.dut_ip, f"burn_{which}", prompt)
        val = self._wait_for_input(INPUT_TIMEOUT_SECONDS)
        if not val:
            self._emit_case_result(f"burn_{which}", "fail", "未输入SN", 0)
            return False, "未输入"
        # burn_sn.sh 期望两个参数: board_sn device_sn
        # burn_board_sn 传过去的值是 "<board_sn> <device_sn>"
        args = val.strip()
        # 共用 SN section
        ok = self._exec_script("burn_board_sn", work_dir,
                               extra_arg=args)
        if ok:
            self._emit_case_result("burn_board_sn", "pass", args, 0)
        else:
            self._emit_case_result("burn_board_sn", "fail", "烧录失败", 0)
        return ok, ""

    def _handle_burn_mac(self, work_dir: str) -> tuple:
        self.input_signal.emit(self.dut_ip, "burn_mac", "请输入MAC(空格)MAC2")
        val = self._wait_for_input(INPUT_TIMEOUT_SECONDS)
        if not val:
            self._emit_case_result("burn_mac", "fail", "未输入MAC", 0)
            return False, "未输入"
        ok = self._exec_script("burn_mac", work_dir, extra_arg=val.strip())
        self._emit_case_result("burn_mac", "pass" if ok else "fail", "", 0)
        return ok, ""

    # ---- script exec ----

    def _exec_script(self, case_name: str, work_dir: str,
                     extra_arg: str = "") -> bool:
        """SSH 执行脚本 + 哨兵匹配 → True/False"""
        result = self.runner.run_ssh(self.ssh, case_name,
                                     work_dir=work_dir,
                                     extra_args=extra_arg)
        ok = result["result"] == "pass"
        detail = ""
        if not ok:
            # P1-2 fix: 检查 SSH 是否已断导致无输出
            if not self.ssh.is_connected:
                detail = "SSH 连接断开"
            else:
                output = result.get("output", "")
                lines = [line.strip() for line in output.split("\n") if line.strip()]
                fail_lines = [line for line in lines
                              if "QA_FAIL" in line or "fail" in line.lower()]
                detail = "; ".join(fail_lines[-3:]) if fail_lines else "无哨兵匹配"

        self._emit_case_result(
            case_name, "pass" if ok else "fail",
            detail, result.get("duration", 0))
        return ok

    # ---- special handlers ----

    def _handle_upload(self, work_dir: str) -> bool:
        scripts_dir = self.platform_dir / "scripts"
        if not scripts_dir.is_dir():
            self.log_signal.emit(self.dut_ip, f"脚本目录不存在: {scripts_dir}")
            self._emit_case_result("upload_test_files", "fail", "本地脚本目录不存在", 0)
            return False
        self.log_signal.emit(self.dut_ip, "开始上传测试文件...")
        try:
            self.ssh.exec_cmd(f"mkdir -p {work_dir}", timeout=5,
                              sudo=True, sudo_password=self._sudo_pwd)
            self.ssh.exec_cmd(f"chown linaro:linaro {work_dir}", timeout=5,
                              sudo=True, sudo_password=self._sudo_pwd)
            ok = self.ssh.upload_directory(str(scripts_dir), work_dir)
            if ok:
                self.ssh.exec_cmd(f"chmod +x {work_dir}/*.sh", timeout=5,
                                  sudo=True, sudo_password=self._sudo_pwd)
                self.log_signal.emit(self.dut_ip, "测试文件上传完成")
            self._emit_case_result(
                "upload_test_files", "pass" if ok else "fail",
                "" if ok else "SFTP上传失败", 0)
            return ok
        except Exception as e:
            self._emit_case_result("upload_test_files", "fail", str(e), 0)
            return False

    def _handle_remove(self, work_dir: str) -> bool:
        try:
            self.ssh.exec_cmd(f"rm -rf {work_dir}", timeout=5,
                              sudo=True, sudo_password=self._sudo_pwd)
            self._emit_case_result("remove_test_files", "pass", "", 0)
            return True
        except Exception as e:
            self._emit_case_result("remove_test_files", "fail", str(e), 0)
            return False

    def _handle_ddr_check(self) -> tuple:
        try:
            stdout, _, _ = self.ssh.exec_cmd("show_ddr 2>/dev/null", timeout=10,
                                             sudo=True, sudo_password=self._sudo_pwd)
        except Exception as e:
            self._emit_case_result("ddr_size_check", "fail", str(e), 0)
            return False, str(e)

        actual = parse_ddr_actual_gb(stdout)
        if actual is None:
            self._emit_case_result("ddr_size_check", "fail", "show_ddr 无 SIZE", 0)
            return False, "无SIZE"

        # 期望容量取自 OEMconfig.ini 的 DTS_TYPE（开机时由 bmrt_setup 从 boot1 同步）
        expected = None
        try:
            oem, _, _ = self.ssh.exec_cmd(
                "grep DTS_TYPE /factory/OEMconfig.ini 2>/dev/null", timeout=5)
            expected = parse_ddr_expected_gb(oem)
        except Exception as e:
            self.log_signal.emit(self.dut_ip, f"读取 OEMconfig 失败: {e}")

        verdict = ddr_verdict(actual, expected)
        if verdict == "skip":
            self._emit_case_result("ddr_size_check", "skip", "DTS_TYPE 无容量", 0)
            return False, "skip"
        if verdict == "fail":
            detail = f"DDR {actual}GB ≠ DTS_TYPE {expected}GB"
            self._emit_case_result("ddr_size_check", "fail", detail, 0)
            return False, "容量不符"
        self._emit_case_result("ddr_size_check", "pass", f"DDR: {actual}GB", 0)
        return True, ""

    def _handle_burn_oem(self, work_dir: str) -> bool:
        self._oem_skipped_this_run = False
        if not self.write_oem:
            self._oem_skipped_this_run = True
            self._emit_case_result("burn_oem", "skip", "未启用写入OEM", 0)
            return True

        if not self.oem_profile:
            self._emit_case_result("burn_oem", "fail", "未选择 OEM 配置模板", 0)
            return False

        pairs = self.config_svc.get_oem_pairs(self.oem_profile)
        if not pairs:
            self._emit_case_result(
                "burn_oem", "fail",
                "OEM 配置模板为空或不存在: %s" % self.oem_profile, 0)
            return False

        # OEM 每块板只烧一次：同一 (SN, 模板) 已烧过则跳过。
        # 产线可能频繁复测同一块板，重复烧 eMMC 既伤存储又浪费时间；
        # 换模板/换批次（SN 或 profile 变化）或勾选「强制重烧」时必须重烧。
        sn = self._read_device_sn()
        if not self.force_oem and sn and self._oem_already_burned(sn):
            self.log_signal.emit(
                self.dut_ip, "本板 OEM 已烧录（SN=%s, 模板=%s），跳过" % (sn, self.oem_profile))
            self._oem_skipped_this_run = True
            self._emit_case_result("burn_oem", "skip", "本板 OEM 已烧录", 0)
            return True

        # 模板里的 DTS_TYPE 必须跟当前选中的 DTS 目标一致，见 build_oem_pairs
        dts_target = self.result_store.get_setting(
            "dts_target_%s" % self.platform_name, "")
        pairs = build_oem_pairs(pairs, dts_target)

        duration = 0.0
        failures = []
        for key, value in pairs:
            result = self.runner.run_ssh(
                self.ssh, "burn_oem", work_dir=work_dir,
                extra_args="%s %s" % (key, value))
            duration += result.get("duration", 0)
            if result["result"] != "pass":
                failures.append("%s: %s" % (key, self._oem_fail_reason(result)))

        if failures:
            self._emit_case_result("burn_oem", "fail",
                                   "；".join(failures), duration)
            return False

        # 烧录成功才记忆：失败不能标记，否则下次会误跳过
        if not sn:
            # 有些模板不在 OEMconfig 里留 SN，烧完后再读一次（boot1 已写入）
            sn = self._read_device_sn()
        if sn:
            remember_oem_burned(sn, self.oem_profile)
            self._write_oem_marker(sn)
        self._emit_case_result("burn_oem", "pass", "", duration)
        return True

    def _read_device_sn(self) -> str:
        """读取本板 SN：优先 boot1 原始区（烧录后立即可读），再退回 OEMconfig

        自动复测不重启时 OEMconfig 可能还是旧值，boot1 才是权威。
        """
        try:
            stdout, _, code = self.ssh.exec_cmd(
                "dd if=/dev/mmcblk0boot1 bs=1 count=64 skip=0 2>/dev/null | tr -d '\\000'",
                timeout=5, sudo=True, sudo_password=self._sudo_pwd)
            if code == 0 and (stdout or "").strip():
                return (stdout or "").strip()
        except Exception:
            pass
        try:
            out, _, _ = self.ssh.exec_cmd(
                "grep -i sn /factory/OEMconfig.ini 2>/dev/null | head -1",
                timeout=5, sudo=True, sudo_password=self._sudo_pwd)
            if out and "=" in out:
                return out.strip().split("=", 1)[1].strip()
        except Exception:
            pass
        return ""

    def _oem_already_burned(self, sn: str) -> bool:
        if is_oem_burned(sn, self.oem_profile):
            return True
        # DUT marker 让重启/换连接后仍能识别；读不到就当作未烧，不能误跳过
        try:
            stdout, _, _ = self.ssh.exec_cmd(
                "test -f %s && echo yes || echo no" % _oem_marker_path(sn, self.oem_profile),
                timeout=5)
            return "yes" in (stdout or "").lower()
        except Exception:
            return False

    def _write_oem_marker(self, sn: str):
        try:
            self.ssh.exec_cmd(
                "touch %s" % _oem_marker_path(sn, self.oem_profile),
                timeout=5, sudo=True, sudo_password=self._sudo_pwd)
        except Exception:
            # marker 写失败不影响本轮结果，内存记忆仍可避免会话内重复烧录
            pass

    @staticmethod
    def _oem_fail_reason(result: dict) -> str:
        """从单次 burn_oem 输出提取失败原因；提取不到时退回执行结果"""
        output = result.get("output", "") or ""
        lines = [line.strip() for line in output.split("\n") if line.strip()]
        hits = [line for line in lines
                if "QA_FAIL" in line or "fail" in line.lower()]
        return hits[-1] if hits else (result.get("result") or "失败")

    def _handle_interactive(self, case_name: str, label: str) -> tuple:
        self.interaction_signal.emit(self.dut_ip, case_name,
                                     f"请检查: {label} 是否正常?")
        # 有人值守：等操作员确认，最长 30 分钟；停止/中止可立即打断
        val = self._wait_for_interaction(INTERACTIVE_TIMEOUT_SECONDS)
        if val == "pass":
            self._emit_case_result(case_name, "pass", "操作员确认", 0)
            return True, ""
        elif val == "skip":
            self._emit_case_result(case_name, "skip", "操作员跳过", 0)
            return True, "skip"
        else:
            self._emit_case_result(case_name, "fail", "操作员确认为失败", 0)
            return False, "确认失败"

    # ---- helpers ----

    @property
    def _sudo_pwd(self) -> str:
        return self.ssh_cred.get("password", "linaro")

    def _connect_ssh(self) -> bool:
        self.log_signal.emit(self.dut_ip, f"正在连接 {self.dut_ip}...")
        ok = self.ssh.connect(self.dut_ip,
                              user=self.ssh_cred.get("user", "linaro"),
                              password=self.ssh_cred.get("password", "linaro"),
                              port=self.ssh_cred.get("port", 22))
        if not ok:
            self.log_signal.emit(self.dut_ip, f"SSH 连接 {self.dut_ip} 失败")
        return ok

    def _read_chip_type(self) -> str:
        try:
            stdout, _, _ = self.ssh.exec_cmd(
                "busybox devmem 0x27102014 2>/dev/null", timeout=5,
                sudo=True, sudo_password=self._sudo_pwd)
            val = stdout.strip().lower()
            if val in ("0x00000000", "0x000001ff"):
                return "bm1688"
            elif val in ("0x000000f9", "0x000000c1"):
                return "cv186ah"
            elif val:
                return f"unknown({val})"
        except Exception:
            pass
        return "?"

    def _wait_event(self, event: threading.Event, timeout: int) -> bool:
        """等待事件，同时响应 stop，避免中止时还要等满超时"""
        deadline = time.monotonic() + max(0, timeout)
        while True:
            if self._stop_event.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # 分片等待：30 分钟的超时也能在停止后 0.2 秒内退出
            if event.wait(min(0.2, remaining)):
                return True

    def _wait_for_interaction(self, timeout: int = INTERACTIVE_TIMEOUT_SECONDS) -> Optional[str]:
        """等待确认对话框(dut线程阻塞,主线程处理UI)"""
        self._interaction_event.clear()
        self._interaction_value = None
        if self._wait_event(self._interaction_event, timeout):
            val = self._interaction_value
            if val in (0, "pass"):
                return "pass"
            if val in (1, "fail"):
                return "fail"
            if val in (2, "skip"):
                return "skip"
            return str(val)
        return None  # timeout / stopped

    def _wait_for_input(self, timeout: int = INPUT_TIMEOUT_SECONDS) -> Optional[str]:
        """等待文本输入对话框（SN/MAC 人工填写，同样 30 分钟且可被 stop 打断）"""
        self._interaction_event.clear()
        self._interaction_value = None
        if self._wait_event(self._interaction_event, timeout):
            val = self._interaction_value
            if isinstance(val, str):
                return val.strip()
            return None
        return None

    def _finish(self, summary: dict, error: str = ""):
        if error:
            summary["error"] = error
        self._summary = summary
        try:
            # 读取 SN
            sn = "?"
            try:
                out, _, _ = self.ssh.exec_cmd(
                    "cat /factory/OEMconfig.ini 2>/dev/null | grep -i sn | head -1",
                    timeout=3, sudo=True, sudo_password=self._sudo_pwd)
                if out and "=" in out:
                    sn = out.strip().split("=", 1)[1].strip()
            except Exception:
                pass

            run_id = self.result_store.save_test_run({
                "platform": self.platform_name,
                "dut_ip": self.dut_ip,
                "dut_chip": summary.get("chip", "?"),
                "dut_sn": sn,
                "pass_count": summary["pass"],
                "fail_count": summary["fail"],
                "total": summary["total"],
                "status": "completed" if summary["fail"] == 0 else "failed",
            })
            # 逐条保存 case 结果（带标签、失败原因、耗时）；同 case 重复上报时保留最后一次
            by_case = {}
            for rec in self._case_records:
                by_case[rec["case"]] = rec
            for cn, rec in by_case.items():
                label = self.config_svc.get_case_label(cn)
                self.result_store.save_case_result(
                    run_id, cn, case_label=label, result=rec["result"],
                    fail_reason=rec["detail"] if rec["result"] == "fail" else "",
                    duration_ms=int(rec.get("duration", 0) * 1000))
        except Exception as e:
            self.log_signal.emit(self.dut_ip, f"保存结果失败: {e}")
        self.log_signal.emit(self.dut_ip,
            f"=== 完成: 通过 {summary['pass']}/{summary['total']}, 失败 {summary['fail']} ===")
        try:
            self.ssh.close()
        except Exception:
            pass
        self._emit_finished_once(summary)


class TestManager(QObject):
    """管理多个 DutTestThread"""

    all_finished_signal = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._threads: Dict[str, DutTestThread] = {}
        self._batch_ips: List[str] = []
        self._summaries: Dict[str, dict] = {}

    def start_test(self, dut_ip: str, **kwargs):
        old = self._threads.get(dut_ip)
        if old is not None:
            # 同一 IP 重复启动：先停旧线程并等待，避免两套流程并发占用同一块板
            try:
                old.stop()
                old.wait(2000)
            except Exception:
                pass
        thread = DutTestThread(dut_ip, **kwargs)
        thread.finished_signal.connect(self._on_thread_finished)
        # QThread.finished 在 run() 真正返回后才发出，用它做字典清理/析构最安全
        try:
            thread.finished.connect(
                lambda ip=dut_ip, t=thread: self._on_thread_stopped(ip, t))
        except Exception:
            pass
        self._threads[dut_ip] = thread
        thread.start()
        return thread

    def start_tests(self, dut_ips: List[str], platform_name: str,
                    platform_dir: str, enabled_cases: List[str],
                    ssh_cred: dict, write_oem: bool = False,
                    oem_profile: str = "", force_oem: bool = False):
        self._batch_ips = list(dut_ips)
        self._summaries = {}
        threads = []
        for ip in dut_ips:
            threads.append(self.start_test(
                ip, platform_name=platform_name,
                platform_dir=platform_dir,
                enabled_cases=enabled_cases,
                ssh_cred=ssh_cred, write_oem=write_oem,
                oem_profile=oem_profile, force_oem=force_oem))
        # 返回本次批次新线程：面板只连接它们，不遍历可能残留旧对象的字典
        return threads

    def stop_all(self):
        for t in list(self._threads.values()):
            try:
                t.stop()
            except RuntimeError:
                # 底层 C++ 对象已析构：忽略这条，继续停后续线程
                pass
            except Exception:
                pass

    def wait_all(self, timeout_ms: int = 5000):
        """有界等待所有测试线程退出（关窗/停止时用）"""
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        for t in list(self._threads.values()):
            remaining_ms = int(max(0, deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                break
            try:
                t.wait(remaining_ms)
            except Exception:
                pass

    def set_interaction(self, dut_ip: str, value):
        thread = self._threads.get(dut_ip)
        if thread is None:
            return
        try:
            thread.set_interaction_result(value)
        except RuntimeError:
            pass

    def _on_thread_finished(self, dut_ip: str, summary: dict):
        self._summaries[dut_ip] = summary
        # 用 summary 是否到齐判断，而不是 isRunning：信号发出后线程还要收尾，
        # 按 isRunning 判断最后一条可能永远等不到 all_finished
        all_done = all(ip in self._summaries for ip in self._batch_ips)
        if all_done and self._batch_ips:
            summaries = dict(self._summaries)
            self.all_finished_signal.emit(summaries)
            self._summaries.clear()
            self._batch_ips = []

    def _on_thread_stopped(self, dut_ip: str, thread):
        """QThread.finished：真正退出后才从字典移除并安排析构"""
        if self._threads.get(dut_ip) is thread:
            self._threads.pop(dut_ip, None)
        try:
            thread.deleteLater()
        except Exception:
            pass
