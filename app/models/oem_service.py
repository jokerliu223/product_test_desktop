"""OEM 号池与烧录服务（对齐 Web 端 oem_service.py）

与 Web 的差异（桌面版约束）：
- 规则文件用 JSON（platforms/<平台>/oem/oem_rules.json），不引入 PyYAML；
- 号池/绑定与 ResultStore 共用同一个 results.db；
- 号池 CSV 只放在本地运行目录，仓库里只有 sample，真实生产数据不进版本库。

号池按产品线（SE13 / SM13）隔离，产品类型决定产品线；桌面端一个平台目录
（platforms/SE13/oem/）同时服务两条线，因此数据以 line 列区分。
"""
import csv
import io
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from .ssh_client import SSHClient


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DB_FILENAME = "results.db"
RULES_FILENAME = "oem_rules.json"

LINES = ("SE13", "SM13")
POOL_FILES = {"sn": "sn_pool.csv", "mac": "mac_pool.csv"}
SAMPLE_SUFFIX = ".sample.csv"

# 烧录顺序与 Web 完全一致：先写固定信息，再写 SN/MAC（最后写号，失败时不占用号）
BURN_FIELD_ORDER = ("PRODUCT", "VENDER", "CHIP", "HW_VERSION",
                    "PRODUCT_TYPE", "MODULE_TYPE", "DTS_TYPE",
                    "SN0", "SN1", "MAC0", "MAC1")

# 规则文件缺失时的安全默认值：宁可烧不出去，也不能凭空猜产品类型/前缀
DEFAULT_RULES = {
    "product_types": [
        {"code": "0x01", "line": "SE13", "label": "SE13 S64-A0-A3-10",
         "product": "SE13", "chip": "CV84X6", "hw_version": "V1.0",
         "module_type": "S64-A0-A3-10"},
        {"code": "0x16", "line": "SM13", "label": "SM13",
         "product": "SM13", "chip": "CV84X6", "hw_version": "V1.0",
         "module_type": ""},
    ],
    "fixed": {"vender": "SOPHGO"},
    "dts_groups": {
        "wevb": ["cv84x6_wevb_emmc", "cv84x6_wevb_emmc_64G"],
        "se13v1": ["cv84x6_se13v1_8G", "cv84x6_se13v1_16G",
                   "cv84x6_se13v1_24G", "cv84x6_se13v1_32G",
                   "cv84x6_se13v1_64G"],
        "sm13v1": ["cv84x6_sm13v1_16G", "cv84x6_sm13v1_24G",
                   "cv84x6_sm13v1_32G", "cv84x6_sm13v1_64G"],
    },
    "default_dts": "cv84x6_se13v1_32G",
    "mac_prefix": "E0",
    "reserve_ttl_seconds": 600,
    "csv_columns": {"sn": ["sn0", "sn1"], "mac": ["mac0", "mac1"]},
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_rules(platform_dir) -> dict:
    """读取 <platform_dir>/oem/oem_rules.json；缺失/损坏时返回默认规则"""
    path = Path(platform_dir) / "oem" / RULES_FILENAME
    rules = json.loads(json.dumps(DEFAULT_RULES))  # 深拷贝，避免调用方改到默认值
    if not path.is_file():
        return rules
    try:
        with open(str(path), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return rules
    if not isinstance(data, dict):
        return rules
    for key, value in data.items():
        rules[key] = value
    return rules


def resolve_product(rules: dict, code: str, module_type: str = "") -> dict:
    """产品类型码 → 产品定义（校验未知类型与 SM13 的 MODULE_TYPE）"""
    code = (code or "").strip()
    pdef = next((p for p in rules.get("product_types", [])
                 if str(p.get("code", "")).lower() == code.lower()), None)
    if not pdef:
        raise ValueError("未知产品类型: %s" % (code or "(空)"))
    line = pdef.get("line") or "SE13"
    module_type = (module_type or pdef.get("module_type") or "").strip()
    if not module_type:
        raise ValueError("MODULE_TYPE 不能为空（SM13 请手工填写）")
    return {
        "code": str(pdef.get("code", code)),
        "line": line,
        "label": pdef.get("label", ""),
        "product": pdef.get("product", "SE13"),
        "chip": pdef.get("chip", "CV84X6"),
        "hw_version": pdef.get("hw_version", "V1.0"),
        "module_type": module_type,
        "vender": (rules.get("fixed") or {}).get("vender", "SOPHGO"),
    }


def _normalize_mac(value: str) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", value or "").strip().upper()


class OemStore:
    """OEM 号池/绑定持久化（SQLite，与 ResultStore 同库）"""

    def __init__(self, db_path: str = None, reserve_ttl: int = 600,
                 mac_prefix: str = "E0"):
        if db_path is None:
            db_path = str(PROJECT_ROOT / DB_FILENAME)
        self.db_path = str(db_path)
        self.reserve_ttl = int(reserve_ttl or 600)
        self.mac_prefix = (mac_prefix or "E0").upper()
        self.ensure_tables()

    # ------------------------------------------------------------------
    # 连接/建表
    # ------------------------------------------------------------------

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        return conn

    def ensure_tables(self):
        conn = self._connect()
        try:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS oem_sn_pool(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                line TEXT NOT NULL DEFAULT 'SE13',
                sn0 TEXT NOT NULL,
                sn1 TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unused',
                batch TEXT DEFAULT '', reserved_at TEXT, used_at TEXT,
                reserve_token TEXT, test_id TEXT, device_ip TEXT,
                UNIQUE(line, sn0), UNIQUE(line, sn1)
            );
            CREATE TABLE IF NOT EXISTS oem_mac_pool(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                line TEXT NOT NULL DEFAULT 'SE13',
                mac0 TEXT NOT NULL,
                mac1 TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unused',
                batch TEXT DEFAULT '', reserved_at TEXT, used_at TEXT,
                reserve_token TEXT, test_id TEXT, device_ip TEXT,
                UNIQUE(line, mac0), UNIQUE(line, mac1)
            );
            CREATE TABLE IF NOT EXISTS oem_bindings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                line TEXT NOT NULL DEFAULT 'SE13',
                sn0 TEXT, sn1 TEXT, mac0 TEXT, mac1 TEXT,
                product_type TEXT, module_type TEXT, dts_type TEXT,
                hw_version TEXT, product TEXT, chip TEXT, vender TEXT,
                test_id TEXT, device_ip TEXT, operator TEXT,
                burned_at TEXT, result TEXT, message TEXT
            );
            CREATE TABLE IF NOT EXISTS oem_settings(
                key TEXT PRIMARY KEY, value TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_oem_bind_sn ON oem_bindings(sn0);
            CREATE INDEX IF NOT EXISTS idx_oem_bind_mac ON oem_bindings(mac0);
            """)
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 导入
    # ------------------------------------------------------------------

    def import_pool_file(self, kind: str, path, line: str) -> dict:
        """导入号池 CSV；按号唯一，重复行跳过（可重复执行）"""
        if kind not in ("sn", "mac"):
            raise ValueError("kind 必须为 sn 或 mac")
        line = line if line in LINES else "SE13"
        path = Path(path)
        if not path.is_file():
            raise ValueError("号池文件不存在: %s" % path)
        with open(str(path), "rb") as fh:
            content = fh.read()
        text = content.decode("utf-8-sig", errors="ignore")
        rows = [r for r in csv.reader(io.StringIO(text))
                if any((c or "").strip() for c in r)]
        result = {"kind": kind, "line": line, "inserted": 0, "skipped": 0,
                  "errors": [], "source": str(path)}
        if not rows:
            result["errors"].append({"line": 0, "reason": "空文件"})
            return result
        if rows[0][0].strip().lower() in ("sn0", "mac0"):
            rows = rows[1:]

        batch = ("SAMPLE" if ".sample." in path.name
                 else "FILE-%s" % path.name)
        conn = self._connect()
        seen = set()
        try:
            for index, row in enumerate(rows, start=1):
                if len(row) < 2:
                    result["errors"].append(
                        {"line": index, "reason": "列数不足（需要 2 列）"})
                    continue
                a, b = (row[0] or "").strip(), (row[1] or "").strip()
                if kind == "sn":
                    if (not a or not b or len(a) > 32 or len(b) > 32
                            or " " in a or " " in b):
                        result["errors"].append(
                            {"line": index, "reason": "SN 为空/超长/含空格"})
                        continue
                    if a.upper() in seen:
                        result["errors"].append(
                            {"line": index, "reason": "文件内重复"})
                        continue
                    seen.add(a.upper())
                    try:
                        conn.execute(
                            "INSERT INTO oem_sn_pool(line,sn0,sn1,status,batch) "
                            "VALUES(?,?,?,'unused',?)", (line, a, b, batch))
                        result["inserted"] += 1
                    except sqlite3.IntegrityError:
                        result["skipped"] += 1
                        result["errors"].append(
                            {"line": index, "reason": "SN 已存在（库内重复）"})
                else:
                    m0, m1 = _normalize_mac(a), _normalize_mac(b)
                    pattern = r"%s[0-9A-F]{10}" % self.mac_prefix
                    if (not re.fullmatch(pattern, m0)
                            or not re.fullmatch(pattern, m1)):
                        result["errors"].append(
                            {"line": index,
                             "reason": "MAC 需 12 位十六进制且以 %s 开头"
                                       % self.mac_prefix})
                        continue
                    if m0 in seen:
                        result["errors"].append(
                            {"line": index, "reason": "文件内重复"})
                        continue
                    seen.add(m0)
                    try:
                        conn.execute(
                            "INSERT INTO oem_mac_pool(line,mac0,mac1,status,batch) "
                            "VALUES(?,?,?,'unused',?)", (line, m0, m1, batch))
                        result["inserted"] += 1
                    except sqlite3.IntegrityError:
                        result["skipped"] += 1
                        result["errors"].append(
                            {"line": index, "reason": "MAC 已存在（库内重复）"})
            conn.execute(
                "INSERT OR REPLACE INTO oem_settings(key,value) VALUES(?,?)",
                ("last_%s_file:%s" % (kind, line), path.name))
            conn.commit()
        finally:
            conn.close()
        result["errors"] = result["errors"][:50]
        return result

    def _pool_row_count(self, kind: str, line: str) -> int:
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        conn = self._connect()
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM %s WHERE line=?" % table,
                (line,)).fetchone()[0]
        finally:
            conn.close()

    def ensure_imported(self, line: str, platform_dir) -> dict:
        """该产品线号池为空时，从平台 oem 目录导入（只导一次）

        真实号池优先于样例。若先导入过样例、之后才放入真实 CSV，则清掉
        尚未使用的样例行再导入真实号池，避免把 DEMO 号当成生产号烧出去。
        """
        line = line if line in LINES else "SE13"
        oem_dir = Path(platform_dir) / "oem"
        imported = {}
        for kind in ("sn", "mac"):
            real = oem_dir / POOL_FILES[kind]
            sample = oem_dir / (POOL_FILES[kind][:-len(".csv")]
                                + SAMPLE_SUFFIX)
            last = self._get_setting("last_%s_file:%s" % (kind, line))
            rows = self._pool_row_count(kind, line)
            if real.is_file():
                if rows > 0 and last == real.name:
                    continue
                self._drop_unused_batch(kind, line, "SAMPLE")
                imported[kind] = self.import_pool_file(kind, real, line)
            elif sample.is_file() and rows == 0:
                imported[kind] = self.import_pool_file(kind, sample, line)
        return imported

    def _get_setting(self, key: str, default: str = "") -> str:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM oem_settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else default
        finally:
            conn.close()

    def _drop_unused_batch(self, kind: str, line: str, batch: str) -> int:
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM %s WHERE line=? AND batch=? AND status='unused'"
                % table, (line, batch))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def _cleanup_expired(self, conn):
        cutoff = (datetime.now() - timedelta(
            seconds=self.reserve_ttl)).isoformat(timespec="seconds")
        for table in ("oem_sn_pool", "oem_mac_pool"):
            conn.execute(
                "UPDATE %s SET status='unused', reserve_token=NULL, "
                "reserved_at=NULL WHERE status='reserved' "
                "AND (reserved_at IS NULL OR reserved_at < ?)" % table,
                (cutoff,))

    @staticmethod
    def _counts_for(conn, kind: str, line: str) -> dict:
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        return {row["status"]: row["c"] for row in conn.execute(
            "SELECT status, COUNT(*) c FROM %s WHERE line=? GROUP BY status"
            % table, (line,))}

    def counts(self, line: str) -> dict:
        line = line if line in LINES else "SE13"
        conn = self._connect()
        try:
            self._cleanup_expired(conn)
            conn.commit()
            sn_counts = self._counts_for(conn, "sn", line)
            mac_counts = self._counts_for(conn, "mac", line)
        finally:
            conn.close()
        return {"line": line, "sn": sn_counts, "mac": mac_counts,
                "sn_total": sum(sn_counts.values()),
                "mac_total": sum(mac_counts.values())}

    def list_pool(self, kind: str, line: str, status: str = "",
                  q: str = "", limit: int = 1000) -> List[Dict]:
        if kind not in ("sn", "mac"):
            raise ValueError("kind 必须为 sn 或 mac")
        line = line if line in LINES else "SE13"
        table, col = (("oem_sn_pool", "sn0") if kind == "sn"
                      else ("oem_mac_pool", "mac0"))
        other = "sn1" if kind == "sn" else "mac1"
        conn = self._connect()
        try:
            self._cleanup_expired(conn)
            conn.commit()
            where, args = ["line = ?"], [line]
            if q:
                where.append("(%s LIKE ? OR %s LIKE ?)" % (col, other))
                args += ["%%%s%%" % q, "%%%s%%" % q]
            if status in ("unused", "reserved", "used"):
                where.append("status = ?")
                args.append(status)
            args.append(int(limit))
            rows = conn.execute(
                "SELECT * FROM %s WHERE %s ORDER BY id LIMIT ?"
                % (table, " AND ".join(where)), args).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def next_free(self, line: str) -> dict:
        """取每个池最早一个未占用行；任一池为空则对应值为 None"""
        line = line if line in LINES else "SE13"
        out = {"line": line, "sn": None, "mac": None}
        conn = self._connect()
        try:
            self._cleanup_expired(conn)
            conn.commit()
            for kind, table in (("sn", "oem_sn_pool"), ("mac", "oem_mac_pool")):
                row = conn.execute(
                    "SELECT * FROM %s WHERE line=? AND status='unused' "
                    "ORDER BY id LIMIT 1" % table, (line,)).fetchone()
                out[kind] = dict(row) if row else None
        finally:
            conn.close()
        return out

    # ------------------------------------------------------------------
    # 占用/释放
    # ------------------------------------------------------------------

    def reserve(self, kind: str, ids: List[int], ttl: int = None) -> dict:
        """原子占用：任一 id 不可占用则整体失败（不留下半占用号）"""
        if kind not in ("sn", "mac"):
            raise ValueError("kind 必须为 sn 或 mac")
        ids = [int(i) for i in (ids or [])]
        if not ids:
            raise ValueError("ids 不能为空")
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        token = uuid.uuid4().hex
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._cleanup_expired(conn)
            marks = ",".join("?" for _ in ids)
            cur = conn.execute(
                "UPDATE %s SET status='reserved', reserve_token=?, "
                "reserved_at=? WHERE status='unused' AND id IN (%s)"
                % (table, marks), [token, _now()] + ids)
            if cur.rowcount != len(ids):
                conn.rollback()
                raise ValueError("部分号已被占用，请刷新后重选")
            conn.commit()
            return {"token": token, "kind": kind, "ids": ids}
        finally:
            conn.close()

    def release(self, kind: str, ids: List[int], token: str = "") -> dict:
        if kind not in ("sn", "mac"):
            raise ValueError("kind 必须为 sn 或 mac")
        ids = [int(i) for i in (ids or [])]
        if not ids:
            return {"released": 0}
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        marks = ",".join("?" for _ in ids)
        sql = ("UPDATE %s SET status='unused', reserve_token=NULL, "
               "reserved_at=NULL WHERE status='reserved' AND id IN (%s)"
               % (table, marks))
        args = list(ids)
        if token:
            sql += " AND reserve_token=?"
            args.append(token)
        conn = self._connect()
        try:
            cur = conn.execute(sql, args)
            conn.commit()
            return {"released": cur.rowcount}
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 绑定
    # ------------------------------------------------------------------

    def record_binding(self, line: str, sn_row: Optional[dict],
                       mac_row: Optional[dict], product_type: str = "",
                       module_type: str = "", dts_type: str = "",
                       hw_version: str = "", product: str = "",
                       chip: str = "", vender: str = "",
                       test_id: str = "", device_ip: str = "",
                       operator: str = "", result: str = "ok",
                       message: str = "") -> int:
        sn_row = sn_row or {}
        mac_row = mac_row or {}
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO oem_bindings(line,sn0,sn1,mac0,mac1,product_type,"
                "module_type,dts_type,hw_version,product,chip,vender,test_id,"
                "device_ip,operator,burned_at,result,message) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (line, sn_row.get("sn0", ""), sn_row.get("sn1", ""),
                 mac_row.get("mac0", ""), mac_row.get("mac1", ""),
                 product_type, module_type, dts_type, hw_version, product,
                 chip, vender, test_id, device_ip, operator, _now(),
                 result, message))
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def list_bindings(self, line: str = "", q: str = "",
                      limit: int = 500) -> List[Dict]:
        where, args = [], []
        if line:
            where.append("line = ?")
            args.append(line)
        if q:
            where.append("(sn0 LIKE ? OR sn1 LIKE ? OR mac0 LIKE ? OR mac1 LIKE ?)")
            args += ["%%%s%%" % q] * 4
        sql = "SELECT * FROM oem_bindings"
        if where:
            sql += " WHERE " + " AND ".join(where)
        args.append(int(limit))
        sql += " ORDER BY id DESC LIMIT ?"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 内部：号池行读取/状态更新（供 burner 用）
    # ------------------------------------------------------------------

    def get_pool_row(self, kind: str, row_id: int, line: str = "") -> Optional[dict]:
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        sql = "SELECT * FROM %s WHERE id=?" % table
        args = [int(row_id)]
        if line:
            sql += " AND line=?"
            args.append(line)
        conn = self._connect()
        try:
            row = conn.execute(sql, args).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def mark_used(self, kind: str, ids: List[int], test_id: str = "",
                  device_ip: str = ""):
        if not ids:
            return
        table = "oem_sn_pool" if kind == "sn" else "oem_mac_pool"
        marks = ",".join("?" for _ in ids)
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE %s SET status='used', used_at=?, reserve_token=NULL, "
                "reserved_at=NULL, test_id=?, device_ip=? WHERE id IN (%s)"
                % (table, marks), [_now(), test_id, device_ip] + list(ids))
            conn.commit()
        finally:
            conn.close()


class OemBurner:
    """读取/烧录设备 OEM 信息（真实设备走 SSH，测试可注入假 SSH）"""

    def __init__(self, store: OemStore, platform_dir, rules: dict = None,
                 ssh_factory=None, log_cb=None):
        self.store = store
        self.platform_dir = Path(platform_dir)
        self.rules = rules if rules is not None else load_rules(platform_dir)
        self.ssh_factory = ssh_factory or SSHClient
        self._log_cb = log_cb

    # ------------------------------------------------------------------

    def _log(self, message: str, log_cb=None):
        cb = log_cb or self._log_cb
        if cb:
            try:
                cb(message)
            except Exception:
                pass

    def local_script(self) -> Path:
        return self.platform_dir / "scripts" / "burn_oem.sh"

    @staticmethod
    def _exec(ssh, cmd, timeout=90, sudo=False, password="linaro"):
        try:
            return ssh.exec_cmd(cmd, timeout=timeout, sudo=sudo,
                                sudo_password=password)
        except TypeError:
            # 假 SSH 可能不支持 sudo 关键字，退化为两参数调用
            return ssh.exec_cmd(cmd, timeout)

    def read_device_oem(self, ssh) -> dict:
        """读取板上 OEMconfig.ini → 归一化字段（SN0 对应 SN，SN1 对应 DEVICE_SN）"""
        out, _, _ = self._exec(
            ssh, "/usr/sbin/read_oem.sh >/dev/null 2>&1; "
                 "cat /factory/OEMconfig.ini", timeout=20, sudo=True)
        fields = {}
        for line in (out or "").splitlines():
            match = re.match(r"^\s*(\w+)\s*=\s*(.*)$", line)
            if match:
                fields[match.group(1)] = match.group(2).strip()
        return {
            "sn0": fields.get("SN", ""),
            "sn1": fields.get("DEVICE_SN", ""),
            "mac0": fields.get("MAC0", ""),
            "mac1": fields.get("MAC1", ""),
            "product_type": fields.get("PRODUCT_TYPE", ""),
            "module_type": fields.get("MODULE_TYPE", ""),
            "dts_type": fields.get("DTS_TYPE", ""),
            "vender": fields.get("VENDER", ""),
            "hw_version": fields.get("HW_VERSION", ""),
            "product": fields.get("PRODUCT", ""),
            "chip": fields.get("CHIP", ""),
            "fields": fields,
        }

    def read_device_oem_ip(self, device_ip: str, ssh_cred: dict = None) -> dict:
        ssh, owned = self._open_ssh(device_ip, ssh_cred)
        try:
            info = self.read_device_oem(ssh)
            info["device_ip"] = device_ip
            return info
        finally:
            if owned:
                try:
                    ssh.close()
                except Exception:
                    pass

    def _open_ssh(self, device_ip: str, ssh_cred: dict = None):
        """优先复用调用方已有连接（测试注入/执行器复用），否则新建"""
        cred = dict(ssh_cred or {})
        injected = cred.get("ssh")
        if injected is not None:
            return injected, False
        ssh = self.ssh_factory()
        user = cred.get("user", "linaro")
        password = cred.get("password", "linaro")
        port = int(cred.get("port", 22))
        if not ssh.connect(device_ip, user=user, password=password,
                           port=port, timeout=10):
            raise RuntimeError("SSH 连接 %s 失败" % device_ip)
        return ssh, True

    # ------------------------------------------------------------------

    def _upload_script(self, ssh, password: str) -> str:
        local = self.local_script()
        if not local.is_file():
            raise RuntimeError("本地缺少烧录脚本: %s" % local)
        remote = "/tmp/burn_oem.sh"
        if not ssh.upload_file(str(local), remote):
            raise RuntimeError("上传 burn_oem.sh 失败")
        self._exec(ssh, "chmod +x %s" % remote, timeout=10,
                   sudo=True, password=password)
        return remote

    def _burn_field(self, ssh, script: str, name: str, value: str,
                    password: str) -> dict:
        stdout, stderr, code = self._exec(
            ssh, "%s %s %s" % (script, name, value), timeout=90,
            sudo=True, password=password)
        output = (stdout or "") + "\n" + (stderr or "")
        return {"field": name, "ok": "QA_PASS_OEM" in output, "code": code,
                "tail": output.strip()[-600:]}

    def _resolve_row(self, kind: str, row, line: str) -> dict:
        """若给的是库内行（带 id）则按 id 重新读取，避免用到过期状态"""
        if not isinstance(row, dict):
            raise ValueError("SN/MAC 号不能为空")
        row_id = row.get("id")
        if row_id is None:
            return dict(row)
        fresh = self.store.get_pool_row(kind, int(row_id), line)
        if fresh is None:
            raise ValueError("所选 %s 不属于产品线 %s 或不存在"
                             % (kind.upper(), line))
        return fresh

    def _release_rows(self, sn_row: dict, mac_row: dict):
        for kind, row in (("sn", sn_row), ("mac", mac_row)):
            if row and row.get("id") is not None:
                try:
                    self.store.release(kind, [int(row["id"])])
                except Exception:
                    pass

    def burn(self, device_ip: str, product_type: str, module_type: str,
             dts_type: str, sn_row: dict, mac_row: dict, force: bool = False,
             ssh_cred: dict = None, log_cb=None, test_id: str = "",
             operator: str = "") -> dict:
        """烧录一组 SN/MAC；失败/已有 SN 时释放占用并返回明确原因"""
        device_ip = (device_ip or "").strip()
        if not device_ip:
            raise ValueError("device_ip 不能为空")
        product = resolve_product(self.rules, product_type, module_type)
        line = product["line"]
        dts_type = (dts_type or "").strip() or self.rules.get("default_dts", "")
        if not dts_type:
            raise ValueError("DTS_TYPE 不能为空")

        sn = self._resolve_row("sn", sn_row, line)
        mac = self._resolve_row("mac", mac_row, line)
        for kind, row in (("SN", sn), ("MAC", mac)):
            if row.get("status") == "used":
                raise ValueError("所选 %s 已被使用，请刷新重选" % kind)

        cred = dict(ssh_cred or {})
        password = cred.get("password", "linaro")
        field_values = {
            "PRODUCT": product["product"],
            "VENDER": product["vender"],
            "CHIP": product["chip"],
            "HW_VERSION": product["hw_version"],
            "PRODUCT_TYPE": product["code"],
            "MODULE_TYPE": product["module_type"],
            "DTS_TYPE": dts_type,
            "SN0": sn.get("sn0", ""), "SN1": sn.get("sn1", ""),
            "MAC0": mac.get("mac0", ""), "MAC1": mac.get("mac1", ""),
        }
        fields_plan = [(name, field_values[name]) for name in BURN_FIELD_ORDER]

        results, success, message, code = [], False, "", ""
        ssh, owned = None, False
        try:
            ssh, owned = self._open_ssh(device_ip, cred)
            self._log("读取设备 %s 现有 OEM 信息" % device_ip, log_cb)
            existing = self.read_device_oem(ssh)
            existing_sn = (existing.get("sn0") or "").strip()
            existing_sn1 = (existing.get("sn1") or "").strip()
            if not force and (existing_sn or existing_sn1):
                # 重复烧录会覆盖唯一号且不可逆，必须由操作员显式确认
                self._release_rows(sn, mac)
                return {
                    "success": False, "code": "already_burned", "line": line,
                    "device_ip": device_ip,
                    "existing_sn": existing_sn, "existing_sn1": existing_sn1,
                    "message": "该设备已烧录过 SN（%s / %s），请确认是否换板；"
                               "如确需重烧，请勾选「强制重烧」"
                               % (existing_sn or "-", existing_sn1 or "-"),
                }

            script = self._upload_script(ssh, password)
            for name, value in fields_plan:
                self._log("烧录 %s=%s" % (name, value), log_cb)
                result = self._burn_field(ssh, script, name, str(value),
                                          password)
                results.append(result)
                if not result["ok"]:
                    message = "烧录 %s 失败" % name
                    break
            success = (len(results) == len(fields_plan)
                       and all(r["ok"] for r in results))
            if success:
                message = "全部字段烧录并回读校验通过"
        except Exception as exc:
            message = str(exc)
            self._log("OEM 烧录异常: %s" % exc, log_cb)
        finally:
            if owned and ssh is not None:
                try:
                    ssh.close()
                except Exception:
                    pass

        if success:
            if sn.get("id") is not None:
                self.store.mark_used("sn", [int(sn["id"])], test_id, device_ip)
            if mac.get("id") is not None:
                self.store.mark_used("mac", [int(mac["id"])], test_id, device_ip)
        else:
            self._release_rows(sn, mac)

        # 失败也要留痕（含连接失败/字段失败），便于产线追溯坏板与坏号
        self.store.record_binding(
            line=line, sn_row=sn, mac_row=mac,
            product_type=product["code"],
            module_type=product["module_type"], dts_type=dts_type,
            hw_version=product["hw_version"], product=product["product"],
            chip=product["chip"], vender=product["vender"],
            test_id=test_id, device_ip=device_ip, operator=operator,
            result="ok" if success else "fail", message=message)

        return {"success": success, "message": message, "code": code,
                "line": line, "device_ip": device_ip,
                "sn0": sn.get("sn0", ""), "sn1": sn.get("sn1", ""),
                "mac0": mac.get("mac0", ""), "mac1": mac.get("mac1", ""),
                "product_type": product["code"],
                "module_type": product["module_type"],
                "dts_type": dts_type, "fields": results}

    def allocate_and_burn(self, device_ip: str, product_type: str,
                          module_type: str = "", dts_type: str = "",
                          force: bool = False, test_id: str = "",
                          ssh_cred: dict = None, log_cb=None,
                          operator: str = "") -> dict:
        """从号池取下一对 SN/MAC → 占用 → 烧录；失败自动释放"""
        product = resolve_product(self.rules, product_type, module_type)
        line = product["line"]
        self.store.ensure_imported(line, self.platform_dir)
        pair = self.store.next_free(line)
        if not pair.get("sn") or not pair.get("mac"):
            raise RuntimeError("产品线 %s 的 SN/MAC 号池为空或已用尽，"
                               "请先导入号池 CSV" % line)
        sn, mac = pair["sn"], pair["mac"]
        self.store.reserve("sn", [sn["id"]])
        try:
            self.store.reserve("mac", [mac["id"]])
        except Exception:
            self.store.release("sn", [sn["id"]])
            raise
        try:
            return self.burn(device_ip, product_type,
                             product["module_type"], dts_type,
                             sn, mac, force=force, ssh_cred=ssh_cred,
                             log_cb=log_cb, test_id=test_id,
                             operator=operator)
        except Exception:
            self._release_rows(sn, mac)
            raise


class OemService:
    """桌面端 OEM 门面：规则 + 号池 + 烧录（UI/执行器只依赖这一层）"""

    def __init__(self, platform_dir, db_path: str = None, rules: dict = None,
                 store: OemStore = None, burner: OemBurner = None,
                 ssh_factory=None):
        self.platform_dir = Path(platform_dir)
        self.rules = rules if rules is not None else load_rules(self.platform_dir)
        ttl = int(self.rules.get("reserve_ttl_seconds", 600) or 600)
        prefix = self.rules.get("mac_prefix", "E0")
        self.store = store or OemStore(db_path, reserve_ttl=ttl,
                                       mac_prefix=prefix)
        self.burner = burner or OemBurner(
            self.store, self.platform_dir, rules=self.rules,
            ssh_factory=ssh_factory)

    def ensure_imported(self, line: str) -> dict:
        return self.store.ensure_imported(line, self.platform_dir)

    def counts(self, line: str) -> dict:
        self.ensure_imported(line)
        return self.store.counts(line)

    def list_pool(self, kind: str, line: str, status: str = "",
                  q: str = "") -> List[Dict]:
        self.ensure_imported(line)
        return self.store.list_pool(kind, line, status=status, q=q)

    def next_free(self, line: str) -> dict:
        self.ensure_imported(line)
        return self.store.next_free(line)

    def reserve(self, kind: str, ids: List[int], ttl: int = None) -> dict:
        return self.store.reserve(kind, ids, ttl=ttl)

    def release(self, kind: str, ids: List[int], token: str = "") -> dict:
        return self.store.release(kind, ids, token=token)

    def list_bindings(self, line: str = "", q: str = "",
                      limit: int = 500) -> List[Dict]:
        return self.store.list_bindings(line=line, q=q, limit=limit)

    def read_device_oem(self, device_ip: str, ssh_cred: dict = None) -> dict:
        return self.burner.read_device_oem_ip(device_ip, ssh_cred)

    def read_oem_from_ssh(self, ssh) -> dict:
        return self.burner.read_device_oem(ssh)

    def burn(self, device_ip: str, product_type: str, module_type: str,
             dts_type: str, sn_row: dict, mac_row: dict, force: bool = False,
             ssh_cred: dict = None, log_cb=None, test_id: str = "",
             operator: str = "") -> dict:
        return self.burner.burn(
            device_ip, product_type, module_type, dts_type, sn_row, mac_row,
            force=force, ssh_cred=ssh_cred, log_cb=log_cb,
            test_id=test_id, operator=operator)

    def allocate_and_burn(self, device_ip: str, product_type: str,
                          module_type: str = "", dts_type: str = "",
                          force: bool = False, test_id: str = "",
                          ssh_cred: dict = None, log_cb=None,
                          operator: str = "") -> dict:
        return self.burner.allocate_and_burn(
            device_ip, product_type, module_type, dts_type, force=force,
            test_id=test_id, ssh_cred=ssh_cred, log_cb=log_cb,
            operator=operator)
