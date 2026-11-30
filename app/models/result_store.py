"""SQLite 结果存储

桌面版使用 sqlite3 直接操作（无 SQLAlchemy，减小 exe 体积）。
"""
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional


DB_FILENAME = "results.db"


class ResultStore:
    """本地 SQLite 结果存储

    表结构:
    - test_runs: 测试运行记录
    - test_results: 每个 case 的详细结果
    - app_settings: 应用设置
    """

    def __init__(self, db_path: str = None):
        if db_path is None:
            db_path = str(Path(__file__).resolve().parent.parent.parent / DB_FILENAME)
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        """创建连接（P1-4 fix: 并发写 timeout + WAL mode）"""
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        """创建表结构"""
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS test_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                dut_ip TEXT NOT NULL,
                dut_chip TEXT DEFAULT '',
                dut_sn TEXT DEFAULT '',
                start_time TEXT NOT NULL,
                end_time TEXT,
                total_cases INTEGER DEFAULT 0,
                pass_count INTEGER DEFAULT 0,
                fail_count INTEGER DEFAULT 0,
                skip_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'running'
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS test_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL,
                case_name TEXT NOT NULL,
                case_label TEXT DEFAULT '',
                result TEXT NOT NULL,
                duration_ms INTEGER DEFAULT 0,
                output TEXT DEFAULT '',
                fail_reason TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime')),
                FOREIGN KEY (run_id) REFERENCES test_runs(id)
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )""")
            conn.commit()

    # ---- Test Runs ----

    def save_test_run(self, run_data: dict) -> int:
        """保存测试运行记录，返回 run_id"""
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO test_runs
                   (platform, dut_ip, dut_chip, start_time, total_cases,
                    pass_count, fail_count, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_data.get("platform", ""),
                 run_data.get("dut_ip", ""),
                 run_data.get("dut_chip", ""),
                 run_data.get("start_time", datetime.now().isoformat()),
                 run_data.get("total", 0),
                 run_data.get("pass_count", 0),
                 run_data.get("fail_count", 0),
                 run_data.get("status", "running"),
                 ))
            conn.commit()
            return cur.lastrowid

    def update_test_run(self, run_id: int, **kwargs):
        """更新测试运行记录"""
        allowed = {"end_time", "total_cases", "pass_count", "fail_count",
                   "skip_count", "status"}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return
        sets = ", ".join(f"{k}=?" for k in updates)
        vals = list(updates.values())
        with self._connect() as conn:
            conn.execute(f"UPDATE test_runs SET {sets} WHERE id=?", vals + [run_id])
            conn.commit()

    def query_runs(self, platform: str = None, dut_ip: str = None,
                   date_from: str = None, date_to: str = None,
                   limit: int = 100) -> List[Dict]:
        """查询测试运行记录"""
        where = []
        params = []
        if platform:
            where.append("platform=?")
            params.append(platform)
        if dut_ip:
            where.append("dut_ip=?")
            params.append(dut_ip)
        if date_from:
            where.append("start_time>=?")
            params.append(date_from)
        if date_to:
            where.append("start_time<=?")
            params.append(date_to)

        sql = "SELECT * FROM test_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY start_time DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    # ---- Test Results ----

    def save_case_result(self, run_id: int, case_name: str,
                         case_label: str = "", result: str = "pass",
                         duration_ms: int = 0, output: str = "",
                         fail_reason: str = ""):
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO test_results
                   (run_id, case_name, case_label, result, duration_ms,
                    output, fail_reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (run_id, case_name, case_label, result, duration_ms,
                 output, fail_reason))
            conn.commit()

    def query_results(self, run_id: int) -> List[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM test_results WHERE run_id=? ORDER BY id",
                (run_id,)).fetchall()
            return [dict(r) for r in rows]

    def get_run_detail(self, run_id: int) -> Optional[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            run = conn.execute(
                "SELECT * FROM test_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                return None
            results = conn.execute(
                "SELECT * FROM test_results WHERE run_id=? ORDER BY id",
                (run_id,)).fetchall()
            d = dict(run)
            d["cases"] = [dict(r) for r in results]
            return d

    # ---- Settings ----

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key: str, value: str):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                (key, value))
            conn.commit()

    # ---- Export ----

    def export_csv(self, run_id: int, filepath: str):
        import csv
        detail = self.get_run_detail(run_id)
        if not detail:
            return
        with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["Case", "Result", "Duration(ms)", "Fail Reason"])
            for c in detail.get("cases", []):
                w.writerow([c["case_name"], c["result"],
                           c.get("duration_ms", 0), c.get("fail_reason", "")])

    def get_statistics(self, platform: str = None) -> dict:
        with self._connect() as conn:
            where = "WHERE platform=?" if platform else ""
            params = (platform,) if platform else ()
            row = conn.execute(
                f"SELECT COUNT(*), SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END),"
                f" SUM(pass_count), SUM(fail_count) FROM test_runs {where}",
                params).fetchone()
            total = row[0] or 0
            completed = row[1] or 0
            passed = row[2] or 0
            failed = row[3] or 0
            return {
                "total_runs": total, "completed": completed,
                "total_pass": passed, "total_fail": failed,
                "pass_rate": f"{completed/total*100:.1f}%" if total > 0 else "N/A",
            }
