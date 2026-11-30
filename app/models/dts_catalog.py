"""DTS 类型清单（catalog）

解析 platforms/<平台>/config/dts_catalog.ini：

    [组名]
    芯片 = 容量1,容量2,...

DTS 类型串格式为 <chip>_<group>_<size>，如 bm1688_se9v1_16G。
清单静态内置而非实时读设备：弹窗发生在选平台之后、设备连接之前，此时无从读取设备。
"""
import configparser
import os
from typing import List, Optional, Tuple


class DtsCatalog:
    """单个平台的 DTS 可选清单"""

    def __init__(self, path: str):
        self._path = path
        self._parser = configparser.ConfigParser()
        # optionxform=str 保留芯片名大小写，否则 ConfigParser 会全部转小写
        self._parser.optionxform = str
        self._parser.read(path, encoding="utf-8")

    @classmethod
    def for_platform(cls, platforms_dir: str, platform: str) -> Optional["DtsCatalog"]:
        """读取 <platforms_dir>/<platform>/config/dts_catalog.ini；文件不存在返回 None"""
        path = os.path.join(platforms_dir, platform, "config", "dts_catalog.ini")
        if not os.path.isfile(path):
            return None
        return cls(path)

    # ----------------------------------------------------------------
    # 查询
    # ----------------------------------------------------------------

    def groups(self) -> List[str]:
        """按 INI 中出现顺序返回全部组名"""
        return list(self._parser.sections())

    def chips(self, group: str) -> List[str]:
        """指定组下的芯片列表；组不存在返回空列表"""
        if not self._parser.has_section(group):
            return []
        return list(self._parser.options(group))

    def sizes(self, group: str, chip: str) -> List[str]:
        """指定组+芯片的容量列表；缺失返回空列表"""
        if not self._parser.has_section(group):
            return []
        raw = self._parser.get(group, chip, fallback=None)
        if raw is None:
            return []
        return [s.strip() for s in raw.split(",") if s.strip()]

    def all_chips(self) -> List[str]:
        """所有组中去重后的芯片列表（保持首次出现顺序）"""
        chips = []
        for group in self.groups():
            for chip in self.chips(group):
                if chip not in chips:
                    chips.append(chip)
        return chips

    # ----------------------------------------------------------------
    # 类型串转换
    # ----------------------------------------------------------------

    @staticmethod
    def make_type(chip: str, group: str, size: str) -> str:
        return f"{chip}_{group}_{size}"

    @staticmethod
    def normalize(type_str: str) -> str:
        """去掉设备当前值可能携带的 config- 前缀"""
        # 不用 str.lstrip("config-")：其参数是字符集合，会把以 c/o/n/f/i/g 开头的
        # 芯片名一起吃掉（config-cv84x6_... → v84x6_...），导致 SE13 类型解析错误。
        if type_str and type_str.startswith("config-"):
            return type_str[len("config-"):]
        return type_str or ""

    @classmethod
    def parse_type(cls, type_str: str) -> Optional[Tuple[str, str, str]]:
        """把类型串拆成 (chip, group, size)；格式不符返回 None"""
        parts = cls.normalize(type_str).split("_", 2)
        if len(parts) < 3 or not parts[0]:
            return None
        return parts[0], parts[1], parts[2]
