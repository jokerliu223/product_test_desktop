"""测试脚本执行器

从 GitHub product_test backend/engine/script_runner.py 直接适配。
改动：去掉 logging 、去掉串口路径、去掉 Config 依赖，接收目录路径。
"""
import configparser
import time
from pathlib import Path
from typing import Dict, Callable


# 测试类型 → 脚本子目录映射
TEST_TYPE_TO_CFG_SUBDIR = {
    "se9_interface_test": "SE9_cfg",
    "se9_aging_test": "SE9_cfg",
    "evb_interface_test": "EVB_cfg",
    "evb_aging_test": "EVB_cfg",
    "se13_interface_test": "SE13_cfg",
}

# case_name (test_case_config.ini key) → section_name (script_cmd_cfg.ini section)
CASE_TO_SECTION = {
    "audio_check": "AUDIO",
    "usb_check": "USB",
    "eth_check": "ETH",
    "4g_check": "4G",
    "5g_check": "5G",
    "wifi_check": "WIFI",
    "bluetooth_check": "BLUETOOTH",
    "emmc_check": "EMMC",
    "drive_check": "DRIVE",
    "phoenix_check": "PHOENIX",
    "burn_board_sn": "SN",
    "burn_device_sn": "SN",
    "burn_mac": "MAC",
    "burn_oem": "OEM",
    "set_interface_flag": "INTERFACE_FLAG",
    "rs232_check": "RS232",
    "rs485_check": "RS485",
    "io_check": "IO",
    # SE13 新增（对齐 Web script_cmd_cfg.ini 的 section 名）
    "can_check": "CAN",
    "ssd_check": "SSD",
    "hdmi_resolution_check": "HDMI_RESOLUTION",
    "usb_flash_check": "USB_FLASH",
    "memory_storage_check": "MEMORY_STORAGE",
    "hw_status_check": "HW_STATUS",
}


class ScriptRunner:
    """测试脚本执行器 — 从 GitHub 直接适配

    读取 platforms/<name>/config/script_cmd_cfg.ini，
    通过 SSH 执行命令，检查 PASS/FAIL 哨兵标志。

    script_cmd_cfg.ini 格式：
    [ETH]
    exec_cmd = ./test_eth.sh
    pass_flag = QA_PASS_ETH
    fail_flag = QA_FAIL_ETH
    case_timeout = 120
    """

    def __init__(self, config_dir: str,
                 log_callback: Callable[[str], None] = None):
        self._config_dir = Path(config_dir)
        self._log = log_callback or (lambda msg: None)
        self._config = self._load_config()

    def _load_config(self) -> configparser.ConfigParser:
        """加载 script_cmd_cfg.ini"""
        cfg_path = self._config_dir / "script_cmd_cfg.ini"
        parser = configparser.ConfigParser()
        parser.optionxform = str  # 保留原始大小写
        if cfg_path.exists():
            parser.read(str(cfg_path), encoding="utf-8")
        else:
            self._log(f"配置未找到: {cfg_path}")
        return parser

    def get_test_cases(self) -> Dict[str, dict]:
        """获取所有测试用例配置

        Returns:
            {section_name: {cmd, pass_flag, fail_flag, timeout, sudo, sudo_password}}
        """
        cases = {}
        for section in self._config.sections():
            cases[section] = {
                "cmd": self._config.get(section, "exec_cmd", fallback="").strip('"'),
                "pass_flag": self._config.get(section, "pass_flag", fallback="PASS"),
                "fail_flag": self._config.get(section, "fail_flag", fallback="FAIL"),
                "timeout": self._config.getint(section, "case_timeout", fallback=30),
                "sudo": self._config.getboolean(section, "sudo", fallback=False),
                "sudo_password": self._config.get(section, "sudo_password", fallback=""),
            }
        return cases

    def get_case_name(self, case_name: str) -> str:
        """case_name → section_name 映射"""
        return CASE_TO_SECTION.get(case_name, case_name)

    def run_ssh(self, ssh_client, case_name: str,
                work_dir: str = "/data/SE9_test_files",
                timeout: int = None,
                extra_args: str = "") -> dict:
        """通过 SSH 执行单个测试用例

        Args:
            ssh_client: SSHClient 实例
            case_name: 测试用例名称（test_case_config.ini 中的 key）
            work_dir: DUT 上的测试脚本目录
            timeout: 超时（秒），默认从配置读取
            extra_args: 额外的命令行参数（如 SN 号、MAC 地址等）

        Returns:
            {result: "pass"/"fail"/"timeout", output: str, duration: float}
        """
        section_name = CASE_TO_SECTION.get(case_name, case_name)
        case = self.get_test_cases().get(section_name)
        if not case:
            return {
                "result": "fail",
                "output": f"未找到测试用例: {case_name} (section={section_name})",
                "duration": 0,
            }

        cmd = case["cmd"]
        if cmd.startswith("./"):
            cmd = f"cd {work_dir} && {cmd}"
        if extra_args:
            cmd += f" {extra_args}"
        timeout = timeout or case.get("timeout", 30)
        pass_flag = case.get("pass_flag", "PASS")
        fail_flag = case.get("fail_flag", "FAIL")
        use_sudo = case.get("sudo", False)
        sudo_password = case.get("sudo_password", "")

        self._log(f"执行 [{case_name}]: {cmd} (timeout={timeout}s)")
        start = time.time()

        try:
            stdout, stderr, exit_code = ssh_client.exec_cmd(
                cmd, timeout=timeout, sudo=use_sudo, sudo_password=sudo_password
            )
            output = stdout + "\n" + stderr
        except Exception as e:
            return {"result": "fail", "output": str(e),
                    "duration": time.time() - start}

        duration = time.time() - start

        if pass_flag in output:
            result = "pass"
        elif fail_flag in output:
            result = "fail"
        else:
            result = "timeout"  # 无匹配哨兵（超时或输出异常）

        self._log(f"结果 [{case_name}]: {result}, 耗时 {duration:.1f}s")
        return {"result": result, "output": output, "duration": duration}
