"""OEM 号池/烧录服务测试（不触网、不烧真实设备）

覆盖：规则加载、样例号池导入幂等、计数/下一对、占用/释放、绑定记录，
以及用假 SSH 验证烧录顺序、已有 SN 拦截、强制重烧、失败释放。
"""
import os
import tempfile
import unittest

from app.models.oem_service import (
    OemBurner,
    OemService,
    OemStore,
    load_rules,
    resolve_product,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SE13_DIR = os.path.join(ROOT, "platforms", "SE13")
SN_SAMPLE = os.path.join(SE13_DIR, "oem", "sn_pool.sample.csv")
MAC_SAMPLE = os.path.join(SE13_DIR, "oem", "mac_pool.sample.csv")

FIELDS = ["PRODUCT", "VENDER", "CHIP", "HW_VERSION", "PRODUCT_TYPE",
          "MODULE_TYPE", "DTS_TYPE", "SN0", "SN1", "MAC0", "MAC1"]


class FakeSSH:
    """按命令内容返回固定结果，不产生网络访问"""

    def __init__(self, existing=None, fail_on=None):
        self.existing = dict(existing or {})
        self.fail_on = fail_on
        self.commands = []
        self.uploads = []
        self.connected = False
        self.closed = False

    def connect(self, ip, user="", password="", port=22, timeout=10):
        self.connected = True
        return True

    def upload_file(self, local_file, remote_file):
        self.uploads.append((local_file, remote_file))
        return True

    def exec_cmd(self, cmd, timeout=30, sudo=False, sudo_password=""):
        self.commands.append(cmd)
        if "OEMconfig.ini" in cmd:
            text = "".join("%s = %s\n" % (k, v)
                           for k, v in self.existing.items())
            return text, "", 0
        if cmd.startswith("chmod +x"):
            return "", "", 0
        if cmd.startswith("/tmp/burn_oem.sh "):
            parts = cmd.split()
            field = parts[1] if len(parts) > 1 else ""
            if field == self.fail_on:
                return "QA_FAIL_OEM", "", 1
            return "QA_PASS_OEM", "", 0
        return "", "", 0

    def close(self):
        self.closed = True

    def burned_fields(self):
        return [cmd.split()[1] for cmd in self.commands
                if cmd.startswith("/tmp/burn_oem.sh ")]


class TestLoadRules(unittest.TestCase):
    def test_rules_from_platform(self):
        rules = load_rules(SE13_DIR)
        codes = [p["code"] for p in rules["product_types"]]
        self.assertEqual(codes, ["0x01", "0x16"])
        self.assertEqual(rules["product_types"][0]["line"], "SE13")
        self.assertEqual(rules["product_types"][0]["module_type"],
                         "S64-A0-A3-10")
        self.assertEqual(rules["product_types"][1]["module_type"], "")
        self.assertEqual(rules["default_dts"], "cv84x6_se13v1_32G")
        self.assertEqual(rules["mac_prefix"], "E0")
        self.assertEqual(rules["csv_columns"]["sn"], ["sn0", "sn1"])
        self.assertIn("sm13v1", rules["dts_groups"])

    def test_missing_rules_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules = load_rules(tmp)
        self.assertEqual([p["code"] for p in rules["product_types"]],
                         ["0x01", "0x16"])
        self.assertEqual(rules["fixed"]["vender"], "SOPHGO")

    def test_unknown_product_type(self):
        rules = load_rules(SE13_DIR)
        with self.assertRaises(ValueError):
            resolve_product(rules, "0x99", "")

    def test_sm13_requires_module_type(self):
        rules = load_rules(SE13_DIR)
        with self.assertRaises(ValueError):
            resolve_product(rules, "0x16", "")
        product = resolve_product(rules, "0x16", "SM13-MOD")
        self.assertEqual(product["line"], "SM13")
        self.assertEqual(product["module_type"], "SM13-MOD")


class OemStoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = OemStore(os.path.join(self.tmp.name, "oem.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def import_samples(self, line="SE13"):
        self.store.import_pool_file("sn", SN_SAMPLE, line)
        self.store.import_pool_file("mac", MAC_SAMPLE, line)


class TestPoolImport(OemStoreBase):
    def test_sample_import_is_idempotent(self):
        first = self.store.import_pool_file("sn", SN_SAMPLE, "SE13")
        self.assertEqual(first["inserted"], 8)
        self.assertEqual(first["skipped"], 0)

        second = self.store.import_pool_file("sn", SN_SAMPLE, "SE13")
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(second["skipped"], 8)

    def test_ensure_imported_prefers_sample_when_real_missing(self):
        imported = self.store.ensure_imported("SE13", SE13_DIR)
        self.assertEqual(imported["sn"]["inserted"], 8)
        self.assertEqual(imported["mac"]["inserted"], 8)
        # 已有数据时不重复导入
        self.assertEqual(self.store.ensure_imported("SE13", SE13_DIR), {})

    def test_real_pool_preferred_over_sample(self):
        # 真实号池就该覆盖样例：本机放 sn_pool.csv 后不再用 sample 数据
        with tempfile.TemporaryDirectory() as tmp:
            oem_dir = os.path.join(tmp, "oem")
            os.makedirs(oem_dir)
            with open(os.path.join(oem_dir, "sn_pool.csv"), "w",
                      encoding="utf-8") as fh:
                fh.write("sn0,sn1\nREALSN0-0001,REALSN1-0001\n")
            with open(os.path.join(oem_dir, "mac_pool.csv"), "w",
                      encoding="utf-8") as fh:
                fh.write("mac0,mac1\nE0A5DEAD0000,E0A5DEAD0001\n")
            store = OemStore(os.path.join(tmp, "db.sqlite"))
            store.ensure_imported("SE13", tmp)
            rows = store.list_pool("sn", "SE13")
            self.assertEqual([r["sn0"] for r in rows], ["REALSN0-0001"])

    def test_real_pool_replaces_unused_sample_rows(self):
        # 先用样例跑通，再放入真实号池：未使用的 DEMO 行必须被清掉
        with tempfile.TemporaryDirectory() as tmp:
            oem_dir = os.path.join(tmp, "oem")
            os.makedirs(oem_dir)
            with open(os.path.join(oem_dir, "sn_pool.sample.csv"), "w",
                      encoding="utf-8") as fh:
                fh.write("sn0,sn1\nDEMO0-0001,DEMO1-0001\n")
            store = OemStore(os.path.join(tmp, "db.sqlite"))
            store.ensure_imported("SE13", tmp)
            self.assertEqual(len(store.list_pool("sn", "SE13")), 1)

            with open(os.path.join(oem_dir, "sn_pool.csv"), "w",
                      encoding="utf-8") as fh:
                fh.write("sn0,sn1\nREALSN0-0001,REALSN1-0001\n")
            store.ensure_imported("SE13", tmp)
            rows = store.list_pool("sn", "SE13")
            self.assertEqual([r["sn0"] for r in rows], ["REALSN0-0001"])

    def test_mac_normalized_and_validated(self):
        path = os.path.join(self.tmp.name, "mac.csv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("mac0,mac1\n"
                     "e0:a5:d0:00:00:01,e0a5d0000002\n"
                     "11:22:33:44:55:66,e0a5d0000004\n")
        result = self.store.import_pool_file("mac", path, "SE13")
        self.assertEqual(result["inserted"], 1)
        rows = self.store.list_pool("mac", "SE13")
        self.assertEqual(rows[0]["mac0"], "E0A5D0000001")

    def test_counts_and_next_free(self):
        self.import_samples()
        counts = self.store.counts("SE13")
        self.assertEqual(counts["sn"]["unused"], 8)
        self.assertEqual(counts["mac"]["unused"], 8)
        pair = self.store.next_free("SE13")
        self.assertEqual(pair["sn"]["sn0"], "DEMOSE13A0000001")
        self.assertEqual(pair["mac"]["mac0"], "E0A5D0000000")


class TestReserveRelease(OemStoreBase):
    def setUp(self):
        super().setUp()
        self.import_samples()
        self.pair = self.store.next_free("SE13")

    def test_reserve_marks_rows_and_blocks_double_reserve(self):
        token = self.store.reserve("sn", [self.pair["sn"]["id"]])
        self.assertTrue(token["token"])
        row = self.store.get_pool_row("sn", self.pair["sn"]["id"])
        self.assertEqual(row["status"], "reserved")
        with self.assertRaises(ValueError):
            self.store.reserve("sn", [self.pair["sn"]["id"]])

    def test_release_requires_matching_token(self):
        token = self.store.reserve("sn", [self.pair["sn"]["id"]])
        self.assertEqual(
            self.store.release("sn", [self.pair["sn"]["id"]], "wrong")[
                "released"], 0)
        self.assertEqual(
            self.store.release("sn", [self.pair["sn"]["id"]],
                               token["token"])["released"], 1)
        self.assertEqual(
            self.store.get_pool_row("sn", self.pair["sn"]["id"])["status"],
            "unused")

    def test_record_and_list_binding(self):
        self.store.record_binding(
            "SE13", self.pair["sn"], self.pair["mac"],
            product_type="0x01", module_type="S64-A0-A3-10",
            dts_type="cv84x6_se13v1_32G", device_ip="1.1.1.1",
            result="ok", message="done")
        rows = self.store.list_bindings(line="SE13")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sn0"], self.pair["sn"]["sn0"])
        self.assertEqual(rows[0]["result"], "ok")


class TestBurnerWithFakeSSH(OemStoreBase):
    def setUp(self):
        super().setUp()
        self.import_samples()
        self.rules = load_rules(SE13_DIR)
        self.pair = self.store.next_free("SE13")
        self.store.reserve("sn", [self.pair["sn"]["id"]])
        self.store.reserve("mac", [self.pair["mac"]["id"]])

    def _burner(self, ssh):
        return OemBurner(self.store, SE13_DIR, rules=self.rules,
                         ssh_factory=lambda: ssh)

    def _burn(self, ssh, force=False):
        burner = self._burner(ssh)
        return burner.burn(
            "1.1.1.1", "0x01", "S64-A0-A3-10", "cv84x6_se13v1_32G",
            self.pair["sn"], self.pair["mac"], force=force)

    def test_existing_sn_blocks_and_releases(self):
        ssh = FakeSSH(existing={"SN": "OLD-SN", "DEVICE_SN": "OLD-SN1"})
        result = self._burn(ssh)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "already_burned")
        self.assertIn("已烧录过 SN", result["message"])
        self.assertEqual(ssh.burned_fields(), [])
        self.assertEqual(
            self.store.get_pool_row("sn", self.pair["sn"]["id"])["status"],
            "unused")
        self.assertEqual(self.store.list_bindings(), [])

    def test_force_overrides_and_uses_web_field_order(self):
        ssh = FakeSSH(existing={"SN": "OLD-SN", "DEVICE_SN": "OLD-SN1"})
        result = self._burn(ssh, force=True)
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(ssh.burned_fields(), FIELDS)
        self.assertEqual(ssh.uploads[0][1], "/tmp/burn_oem.sh")
        self.assertEqual(
            self.store.get_pool_row("sn", self.pair["sn"]["id"])["status"],
            "used")
        rows = self.store.list_bindings()
        self.assertEqual(rows[0]["result"], "ok")
        self.assertEqual(rows[0]["product_type"], "0x01")

    def test_failure_releases_and_records_failed_binding(self):
        ssh = FakeSSH(fail_on="SN0")
        result = self._burn(ssh)
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "烧录 SN0 失败")
        self.assertEqual(
            self.store.get_pool_row("sn", self.pair["sn"]["id"])["status"],
            "unused")
        self.assertEqual(
            self.store.get_pool_row("mac", self.pair["mac"]["id"])["status"],
            "unused")
        rows = self.store.list_bindings()
        self.assertEqual(rows[0]["result"], "fail")

    def test_unknown_product_type_raises_before_burning(self):
        ssh = FakeSSH()
        burner = self._burner(ssh)
        with self.assertRaises(ValueError):
            burner.burn("1.1.1.1", "0x99", "", "dts", {}, {})

    def test_sm13_requires_module_type(self):
        ssh = FakeSSH()
        burner = self._burner(ssh)
        with self.assertRaises(ValueError):
            burner.burn("1.1.1.1", "0x16", "", "dts", {}, {})

    def test_allocate_and_burn_uses_next_free(self):
        # 释放 setUp 里的占用，让 allocate 自己取下一对
        self.store.release("sn", [self.pair["sn"]["id"]])
        self.store.release("mac", [self.pair["mac"]["id"]])
        ssh = FakeSSH()
        burner = self._burner(ssh)
        result = burner.allocate_and_burn(
            "1.1.1.1", "0x01", "S64-A0-A3-10", "cv84x6_se13v1_32G")
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["sn0"], "DEMOSE13A0000001")
        self.assertEqual(ssh.burned_fields(), FIELDS)

    def test_read_device_oem_parses_fields(self):
        ssh = FakeSSH(existing={"SN": "SN0V", "DEVICE_SN": "SN1V",
                                "MAC0": "E0A5D0000000",
                                "PRODUCT_TYPE": "0x01",
                                "MODULE_TYPE": "MOD", "DTS_TYPE": "dts"})
        info = self._burner(ssh).read_device_oem(ssh)
        self.assertEqual(info["sn0"], "SN0V")
        self.assertEqual(info["sn1"], "SN1V")
        self.assertEqual(info["product_type"], "0x01")
        self.assertEqual(info["module_type"], "MOD")


class TestOemServiceFacade(unittest.TestCase):
    def test_service_uses_given_store_and_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OemStore(os.path.join(tmp, "db.sqlite"))
            service = OemService(SE13_DIR, store=store)
            counts = service.counts("SE13")
            self.assertEqual(counts["sn"]["unused"], 8)
            rows = service.list_pool("sn", "SE13")
            self.assertEqual(len(rows), 8)


if __name__ == "__main__":
    unittest.main()
