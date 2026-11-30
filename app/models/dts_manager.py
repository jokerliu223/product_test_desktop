"""dts_tool 输出解析与命令构建

dts_tool 是设备上的 DTS 类型配置工具（/usr/sbin/dts_tool）：
- 不带参数且 stdin 为空时，它打印 DTS 类型清单后以退出码 1 结束（正常行为，
  调用方必须忽略退出码，只看输出）；
- 写入类型时通过 stdin 传入编号，成功时打印
  "DTS type configuration completed successfully." 且退出码为 0。

本模块负责"解析 + 拼命令 + 批量应用"，其中应用线程（DtsApplyWorker）
依赖 PyQt5 的 QThread；单台写入/重启逻辑仍接受任意 duck-typing 的 ssh 对象，
便于用假 SSH 做单元测试。
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PyQt5.QtCore import QThread, pyqtSignal

from app.models.dts_catalog import DtsCatalog
from app.models.ssh_client import SSHClient

DTS_TOOL = "/usr/sbin/dts_tool"

# 成功写入的唯一可信标志（配合退出码 0 使用）
APPLY_SUCCESS_MARKER = "DTS type configuration completed successfully."

# 设备当前 DTS 类型写在 boot1 分区偏移 160 处；读 boot 分区需要 root
BOOT1_READ_CMD = ("dd if=/dev/mmcblk0boot1 bs=1 count=32 skip=160 "
                  "2>/dev/null | tr -d '\\000'")
# 兜底：出厂配置文件普通用户可读，值形如 DTS_TYPE = config-bm1688_se9v1_16G
OEMCONFIG_DTS_CMD = "grep -i DTS_TYPE /factory/OEMconfig.ini"

# 清单条目： 3) bm1688_se9v1_16G [current]
_ENTRY_RE = re.compile(r"^\s*(\d+)\)\s+(\S+)(?:\s+\[current\])?\s*$")
# 当前值行： Current DTS type: config-bm1688_se9v1_16G
_CURRENT_RE = re.compile(r"Current DTS type:\s*(\S*)")
# OEMconfig.ini 行： DTS_TYPE = config-cv84x6_se13v1_32G
# 与 grep -i 保持一致，避免配置项大小写变化时兜底失效
_OEM_DTS_RE = re.compile(r"DTS_TYPE\s*=\s*(\S+)", re.IGNORECASE)


@dataclass
class DtsEntry:
    index: int
    type: str
    current: bool = False


@dataclass
class DtsList:
    current: str
    entries: List[DtsEntry] = field(default_factory=list)


def parse_dts_list(output: str) -> DtsList:
    """解析 dts_tool 的清单输出

    重复条目全部保留：设备清单里确实存在同名类型（不同分组下同名），
    由 find_index 按首次出现（即编号最小）选取。
    """
    current = ""
    entries: List[DtsEntry] = []

    for line in (output or "").splitlines():
        m_current = _CURRENT_RE.search(line)
        if m_current:
            current = DtsCatalog.normalize(m_current.group(1))
            continue

        m_entry = _ENTRY_RE.match(line)
        if m_entry:
            entries.append(DtsEntry(
                index=int(m_entry.group(1)),
                type=m_entry.group(2),
                current="[current]" in line,
            ))

    return DtsList(current=current, entries=entries)


def enumerate_types(ssh, is_root: bool, password: str) -> DtsList:
    """在设备上枚举 DTS 类型

    枚举命令按设计返回退出码 1，因此这里刻意不看 exit_code，只解析输出。
    """
    stdout, stderr, _ = ssh.exec_cmd(build_enum_cmd(is_root, password), timeout=20)
    return parse_dts_list("%s\n%s" % (stdout or "", stderr or ""))


def read_current_type(ssh, sudo_password: str) -> str:
    """读取设备当前 DTS 类型，返回归一化后的类型串；读不到返回 ""

    优先读 boot1 分区（权威值，需 root）；失败再读 OEMconfig.ini（普通用户可读，
    但可能是出厂值而非实际烧录值，故只作兜底）。
    """
    try:
        stdout, _, code = ssh.exec_cmd(
            BOOT1_READ_CMD, timeout=10, sudo=True, sudo_password=sudo_password)
    except Exception:
        stdout, code = "", -1
    value = (stdout or "").strip()
    if code == 0 and value:
        return DtsCatalog.normalize(value)

    try:
        stdout, _, _ = ssh.exec_cmd(OEMCONFIG_DTS_CMD, timeout=10)
    except Exception:
        return ""
    m = _OEM_DTS_RE.search(stdout or "")
    if m:
        return DtsCatalog.normalize(m.group(1))
    return ""


def is_dts_mismatch(device: dict, target_type: str) -> bool:
    """设备当前 DTS 是否与目标不符

    芯片都不一致时直接判不符：类型串后半段版本/容量在不同芯片间没有可比性。
    当前值未知（"?"）不算不符，避免把读取失败误报成配置错误。
    """
    if not target_type:
        return False
    current = device.get("dts_type", "?")
    if current in ("", "?"):
        return False

    parsed = DtsCatalog.parse_type(target_type)
    if parsed:
        target_chip = parsed[0]
        dev_chip = device.get("chip_type", "")
        if dev_chip and dev_chip != "?" and dev_chip != target_chip:
            return True

    return (DtsCatalog.normalize(current)
            != DtsCatalog.normalize(target_type))


def find_index(entries: List[DtsEntry], target_type: str) -> Optional[int]:
    """按类型串查找编号；比较前统一去 config- 前缀

    返回第一个匹配项，重复条目因此取编号最小者。
    """
    target = DtsCatalog.normalize(target_type)
    for entry in entries:
        if DtsCatalog.normalize(entry.type) == target:
            return entry.index
    return None


def _quote(value: str) -> str:
    """单引号包裹 shell 参数，避免密码含特殊字符时被解释"""
    return "'" + str(value).replace("'", "'\\''") + "'"


def build_enum_cmd(is_root: bool, password: str) -> str:
    """枚举命令

    cd /tmp 是为了让工具写出的 current_dts_type.txt 落在可预测位置，
    命令末尾顺手清理，避免污染设备 /tmp。
    """
    tool = "%s </dev/null" % DTS_TOOL
    if is_root:
        return "cd /tmp && %s; rm -f /tmp/current_dts_type.txt" % tool
    # 清理必须也在 sudo sh -c 内：工具以 root 写出文件，sticky /tmp 下 linaro
    # 无法 unlink root-owned 文件，放在外部等于没清理
    return ("cd /tmp && echo %s | sudo -S -p '' sh -c '%s; "
            "rm -f /tmp/current_dts_type.txt'" % (_quote(password), tool))


def build_apply_cmd(is_root: bool, password: str, index: int) -> str:
    """写入命令：通过 stdin 传编号（root 只传编号，非 root 先传 sudo 密码）"""
    if is_root:
        return "cd /tmp && printf '%d\\n' | %s" % (index, DTS_TOOL)
    # 密码被塞进 printf 的 format 串：反斜杠和 % 都会被 printf 解释，必须先转义
    escaped = (password.replace("\\", "\\\\")
               .replace("%", "%%")
               .replace("'", "'\\''"))
    # -k 先作废 sudo 时间戳：紧邻的枚举命令可能已缓存凭据，此时 sudo 不再读
    # stdin，密码行就会被 dts_tool 当成编号而写错 DTS。强制重新认证后，stdin
    # 恰好消耗第一行（密码），编号行完整留给 dts_tool。
    return ("cd /tmp && printf '%s\\n%d\\n' | sudo -k -S -p '' %s"
            % (escaped, index, DTS_TOOL))


def build_reboot_cmd(is_root: bool, password: str) -> str:
    if is_root:
        return "reboot"
    return "echo %s | sudo -S -p '' reboot" % _quote(password)


def apply_output_ok(output: str, exit_code: int) -> bool:
    """写入是否成功：退出码 0 且出现成功标志，二者缺一不可"""
    return exit_code == 0 and APPLY_SUCCESS_MARKER in (output or "")


def _device_chip(device: dict) -> str:
    """解析设备芯片：chip_type 未知时回退到 dts_type 的芯片段

    SE9 同一镜像的 dts_tool 清单同时包含 bm1688 与 cv186ah 类型，且工具本身
    不校验芯片，所以不能因为探测失败就放行写入——写错芯片会让设备无法启动。
    """
    chip = (device.get("chip_type") or "").strip()
    if chip in ("", "?"):
        parsed = DtsCatalog.parse_type(device.get("dts_type", ""))
        chip = parsed[0] if parsed else ""
    return chip


def find_dts_mismatches(devices: List[dict], target_type: str) -> List[dict]:
    """筛选出目标 DTS 与实际不一致的设备

    返回 [{"ip", "current", "reason"}]，reason 为 chip（设备芯片与目标芯片不同，
    必须单独选对应芯片的 DTS）或 diff（仅类型/容量不同，可直接重写）。
    当前值读不到（"?"）不计入：把读取失败当成配置错误会误导操作员。
    """
    if not target_type:
        return []

    parsed = DtsCatalog.parse_type(target_type)
    target_chip = parsed[0] if parsed else ""
    mismatches = []
    for device in devices or []:
        if not is_dts_mismatch(device, target_type):
            continue
        dev_chip = _device_chip(device)
        chip_known = dev_chip not in ("", "?") and target_chip and dev_chip != target_chip
        mismatches.append({
            "ip": device.get("ip", ""),
            "current": DtsCatalog.normalize(device.get("dts_type", "?")),
            "reason": "chip" if chip_known else "diff",
        })
    return mismatches


def apply_one(ssh, is_root: bool, password: str, target_type: str,
              device_chip: str) -> Tuple[bool, str]:
    """给单台设备写入 DTS 类型（不重启），返回 (是否成功, 说明)

    顺序是硬约束：芯片守卫 → 枚举校验 → 写入。
    芯片守卫必须发生在任何枚举/写盘之前：把 bm1688 的 DTS 写进 cv186ah 设备
    会直接导致设备无法启动，代价远高于"少配一台"。芯片无法识别时同样拒绝，
    不能把"探测失败"当成"芯片可能匹配"。
    """
    parsed = DtsCatalog.parse_type(target_type)
    if not parsed:
        return False, "目标 DTS 类型格式无效：%s" % target_type
    target_chip = parsed[0]

    chip = (device_chip or "").strip()
    if chip in ("", "?"):
        return False, "无法识别芯片，拒绝写入 %s" % target_type
    if chip != target_chip:
        return False, ("芯片不符（目标 %s，设备 %s），请为该芯片单独配置"
                       % (target_chip, chip))

    # 枚举命令按设计以退出码 1 结束，这里刻意丢弃退出码，只按输出判断清单内容
    stdout, stderr, _ = ssh.exec_cmd(
        build_enum_cmd(is_root, password), timeout=20)
    parsed_list = parse_dts_list("%s\n%s" % (stdout or "", stderr or ""))
    index = find_index(parsed_list.entries, target_type)
    if index is None:
        # 设备清单里没有目标类型：绝不能再尝试按编号写入（编号可能对应别的芯片）
        return False, "当前镜像不支持 %s" % target_type

    stdout, stderr, code = ssh.exec_cmd(
        build_apply_cmd(is_root, password, index), timeout=60)
    output = "%s\n%s" % (stdout or "", stderr or "")
    if not apply_output_ok(output, code):
        detail = output.strip() or "exit=%s" % code
        return False, "写入失败：%s" % detail[:200]
    return True, "已写入 %s" % target_type


def reboot(ssh, is_root: bool, password: str) -> None:
    """下发重启命令

    重启会立即断开当前 SSH，超时或异常都说明命令已经下发，因此吞掉异常；
    不在这里等待重连，也不做回滚（DTS 已落盘，回滚反而更危险）。
    """
    try:
        ssh.exec_cmd(build_reboot_cmd(is_root, password), timeout=10)
    except Exception:
        pass


class DtsApplyWorker(QThread):
    """逐台配置 DTS 并重启的后台线程

    log_signal(str, str)  -> (ip, 消息)
    done_signal(list)     -> [{"ip", "ok", "msg", "rebooted"}]
    """

    log_signal = pyqtSignal(str, str)
    done_signal = pyqtSignal(list)

    def __init__(self, devices: List[dict], target_type: str, ssh_cred: dict):
        super().__init__()
        self.devices = list(devices or [])
        self.target_type = target_type
        self.ssh_cred = dict(ssh_cred or {})

    def run(self):
        user = self.ssh_cred.get("user", "linaro")
        password = self.ssh_cred.get("password", "")
        port = self.ssh_cred.get("port", 22)
        results = []
        try:
            for device in self.devices:
                ip = device.get("ip", "")
                result = {"ip": ip, "ok": False, "msg": "", "rebooted": False}
                ssh = None
                try:
                    ssh = SSHClient(
                        log_callback=lambda m, _ip=ip: self.log_signal.emit(_ip, m))
                    if not ssh.connect(ip, user, password, port=port):
                        result["msg"] = "SSH 连接失败"
                        self.log_signal.emit(ip, result["msg"])
                    else:
                        stdout, _, _ = ssh.exec_cmd("id -u", timeout=10)
                        is_root = (stdout or "").strip() == "0"
                        ok, msg = apply_one(ssh, is_root, password,
                                            self.target_type,
                                            _device_chip(device))
                        result["ok"], result["msg"] = ok, msg
                        self.log_signal.emit(ip, msg)
                        if ok:
                            # 只有写入成功才重启：失败设备保持现状，避免白断一次网
                            self.log_signal.emit(ip, "正在重启...")
                            reboot(ssh, is_root, password)
                            result["rebooted"] = True
                except Exception as exc:
                    result["msg"] = "异常：%s" % exc
                    self.log_signal.emit(ip, result["msg"])
                finally:
                    if ssh is not None:
                        try:
                            ssh.close()
                        except Exception:
                            pass
                results.append(result)
        finally:
            # 无论中途发生什么都要发 done，否则模态进度框永远不会关闭
            self.done_signal.emit(results)
