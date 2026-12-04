"""配置服务

从 GitHub product_test backend/services/config_service.py 提取桌面版需要的核心方法。
改动：去掉 FastAPI/uvicorn 依赖，去掉 profiles/create_product_model 等 Web 专属功能。
"""
import configparser
from pathlib import Path
from typing import List, Dict, Callable, Tuple


# 平台名 → 对应的 test_case_config.ini section 名（显式映射，避免依赖文件顺序）
PLATFORM_TO_SECTION = {
    "SE9": "SE9_interface_test",
    "EVB": "EVB_interface_test",
    "SE13": "SE13_interface_test",
}


class ConfigService:
    """配置服务 — 加载 platforms/<name>/config/ 下的 INI 文件"""

    def __init__(self, platform_dir: str,
                 log_callback: Callable[[str], None] = None):
        self._platform_dir = Path(platform_dir)
        self._config_dir = self._platform_dir / "config"
        self._platform_name = self._platform_dir.name.upper()
        self._log = log_callback or (lambda msg: None)

    @property
    def config_dir(self) -> Path:
        return self._config_dir

    # ----------------------------------------------------------------
    # oem/*.ini — OEM 烧录模板
    # ----------------------------------------------------------------

    def get_oem_profiles(self) -> List[str]:
        """列出 platforms/<平台>/oem/ 下的配置模板名（不含 .ini，排序）

        没有 oem 目录或目录为空时返回 []，UI 据此禁用模板下拉框。
        """
        oem_dir = self._platform_dir / "oem"
        if not oem_dir.is_dir():
            return []
        return sorted(p.stem for p in oem_dir.glob("*.ini") if p.is_file())

    def get_oem_pairs(self, profile: str) -> List[Tuple[str, str]]:
        """解析 oem/<profile>.ini → 有序 (key, value) 列表

        跳过空行、#/; 注释和 [section] 行；文件缺失或读取失败返回 []。
        顺序即 burn_oem.sh 的调用顺序（SN0 → SN1 → ...）。
        """
        if not profile:
            return []
        path = self._platform_dir / "oem" / ("%s.ini" % profile)
        if not path.is_file():
            self._log(f"OEM 模板未找到: {path}")
            return []
        pairs = []
        try:
            with open(str(path), encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line[0] in "#;[" or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key, value = key.strip(), value.strip()
                    if key:
                        pairs.append((key, value))
        except OSError as e:
            self._log(f"OEM 模板读取失败: {path} — {e}")
            return []
        return pairs

    # ----------------------------------------------------------------
    # INI 读取（带异常保护）
    # ----------------------------------------------------------------

    def _read_ini(self, filename: str) -> configparser.ConfigParser:
        """统一 INI 读取：异常保护，返回空 parser 不崩溃"""
        cfg_path = self._config_dir / filename
        parser = configparser.ConfigParser()
        parser.optionxform = str
        if not cfg_path.exists():
            self._log(f"配置文件未找到: {cfg_path}")
            return parser
        try:
            parser.read(str(cfg_path), encoding="utf-8")
        except configparser.Error as e:
            self._log(f"配置文件解析失败: {cfg_path} — {e}")
            return configparser.ConfigParser()  # 返回空 parser
        return parser

    # ----------------------------------------------------------------
    # test_case_config.ini — 测试项开关
    # ----------------------------------------------------------------

    def get_test_cases(self, section: str = None) -> Dict[str, bool]:
        """读取 test_case_config.ini 中指定 section 的 case 列表

        Args:
            section: 如 "SE9_interface_test"；
                     不传则用 PLATFORM_TO_SECTION 显式映射

        Returns:
            {case_name: enabled(bool), ...}  保持 INI 中原始顺序
        """
        parser = self._read_ini("test_case_config.ini")
        sections = parser.sections()
        if not sections:
            return {}

        # 选择 section：显式映射优先
        if section is None:
            section = PLATFORM_TO_SECTION.get(self._platform_name)
            if section is None:
                self._log(f"无平台映射: {self._platform_name}")
                return {}

        # 大小写不敏感匹配
        matched = None
        for sec in sections:
            if sec.lower() == section.lower():
                matched = sec
                break
        if not matched:
            self._log(f"Section 未找到: {section}")
            return {}

        cases = {}
        for key, value in parser[matched].items():
            v = value.strip()
            if v in ("1", "yes", "true", "on"):
                cases[key] = True
            elif v in ("0", "no", "false", "off"):
                cases[key] = False
            else:
                cases[key] = (v == "1")  # fallback
        return cases

    def get_enabled_case_names(self, section: str = None) -> List[str]:
        """返回启用的 case_name 列表，保持 INI 中原始顺序"""
        cases = self.get_test_cases(section)
        return [name for name, enabled in cases.items() if enabled]

    def update_case_enabled(self, case_name: str, enabled: bool,
                            section: str = None) -> bool:
        """更新 test_case_config.ini 中指定 case 的启用状态

        Returns: True 成功 / False 失败
        """
        cfg_path = self._config_dir / "test_case_config.ini"
        if not cfg_path.exists():
            self._log(f"配置文件不存在: {cfg_path}")
            return False

        parser = self._read_ini("test_case_config.ini")  # P1-2 fix: 异常保护
        sections = parser.sections()

        # P1-1 fix: 空文件/无 section 时明确定义
        if not sections:
            self._log("配置为空，无法更新")
            return False

        # 找匹配的 section
        if section is None:
            section = PLATFORM_TO_SECTION.get(self._platform_name)
            if section is None:
                self._log(f"无平台映射: {self._platform_name}")
                return False

        matched = None
        for sec in sections:
            if sec.lower() == section.lower():
                matched = sec
                break
        if not matched:
            self._log(f"Section 未找到: {section}")
            return False

        if case_name not in parser[matched]:
            self._log(f"Case 未找到: {case_name} in [{matched}]")
            return False

        parser.set(matched, case_name, "1" if enabled else "0")
        try:
            with open(str(cfg_path), "w", encoding="utf-8") as f:
                parser.write(f)
            return True
        except Exception as e:
            self._log(f"写入配置失败: {e}")
            return False

    def get_case_groups(self) -> Dict[str, List[str]]:
        """返回分组信息: {"烧录": ["burn_board_sn", ...], ...}

        严格对齐 Web 界面的 7 组与顺序。配置里存在但不在这些分组中的
        case（ssd/hdmi_resolution/usb_flash/memory_storage/hw_status）
        不展示——Web 面板也不展示，改动此处会导致两端项数不一致。
        """
        return {
            "烧录": ["burn_emmc", "burn_oem", "burn_board_sn", "burn_device_sn",
                     "burn_sn", "burn_mac", "set_interface_flag"],
            "基础检查": ["chip_type_check", "ddr_size_check",
                        "firmware_version_check", "emmc_check"],
            "外设自动检查": ["phoenix_check", "audio_check", "usb_check"],
            "外设人工检查": ["led_check", "hdmi_check", "power_key_check",
                           "reset_key_check", "rtc_cell_check"],
            "网络检查": ["eth_check", "4g_check", "5g_check",
                        "wifi_check", "bluetooth_check"],
            "存储/文件": ["drive_check", "upload_test_files",
                         "remove_test_files"],
            "凤凰端子IO测试": ["rs232_check", "rs485_check", "io_check",
                              "can_check"],
        }

    def get_case_label(self, case_name: str) -> str:
        """case_name → 中文标签"""
        labels = {
            "burn_emmc": "烧录eMMC系统",
            "burn_sn": "烧录SN",
            "chip_type_check": "芯片型号检查",
            "ddr_size_check": "DDR容量检查",
            "firmware_version_check": "固件版本检查",
            "upload_test_files": "上传测试文件",
            "burn_oem": "烧录OEM信息",
            "led_check": "LED指示灯检查",
            "hdmi_check": "HDMI接口检查",
            "phoenix_check": "Phoenix端子检查",
            "power_key_check": "电源键检查",
            "reset_key_check": "复位键检查",
            "rtc_cell_check": "RTC电池检查",
            "rs232_check": "RS232检查",
            "rs485_check": "RS485检查",
            "io_check": "GPIO检查",
            "audio_check": "音频检查",
            "usb_check": "USB检查",
            "drive_check": "硬盘检查",
            "eth_check": "以太网检查",
            "4g_check": "4G模块检查",
            "5g_check": "5G模块检查",
            "wifi_check": "WiFi检查",
            "bluetooth_check": "蓝牙检查",
            "emmc_check": "eMMC分区检查",
            "burn_board_sn": "烧录主板SN",
            "burn_device_sn": "烧录设备SN",
            "burn_mac": "烧录MAC地址",
            "set_interface_flag": "设置接口标志",
            "remove_test_files": "清理测试文件",
            "ddr_test": "DDR压测",
            # EVB
            "mcu_uart_check": "MCU串口检查",
            "pcie_check": "PCIE检查",
            "sata_check": "SATA检查",
            "sdcard_check": "SD卡检查",
            "uart_check": "UART回环检查",
            # SE13 新增（与 Web 的中文名一致）
            "can_check": "CAN检查",
            "ssd_check": "SSD检查",
            "hdmi_resolution_check": "HDMI分辨率检查",
            "usb_flash_check": "U盘读写检查",
            "memory_storage_check": "内存/存储检查",
            "hw_status_check": "硬件状态采集",
            # 老化
            "check_inter_flag": "检查接口标志",
            "upload_aging_files": "上传老化文件",
            "run_aging_test": "执行老化测试",
            "set_aging_flag": "设置老化标志",
            "remove_aging_files": "清理老化文件",
        }
        return labels.get(case_name, case_name.replace("_", " ").title())
