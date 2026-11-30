"""结果存储测试：失败原因必须能落库并通过 get_run_detail 读回"""
import os
import tempfile
import unittest

from app.models.result_store import ResultStore


class TestFailReason(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ResultStore(os.path.join(self._tmp.name, "results.db"))
        self.run_id = self.store.save_test_run({
            "platform": "SE13", "dut_ip": "192.168.150.20",
            "total": 1, "status": "failed",
        })

    def tearDown(self):
        self._tmp.cleanup()

    def test_fail_reason_persisted(self):
        reason = "QA_FAIL_ETH: ping failed"
        self.store.save_case_result(
            self.run_id, "eth_check", case_label="以太网检查",
            result="fail", duration_ms=1200, fail_reason=reason)

        detail = self.store.get_run_detail(self.run_id)
        self.assertEqual(len(detail["cases"]), 1)
        case = detail["cases"][0]
        self.assertEqual(case["fail_reason"], reason)
        self.assertEqual(case["result"], "fail")
        self.assertEqual(case["duration_ms"], 1200)
        self.assertEqual(case["case_label"], "以太网检查")


if __name__ == "__main__":
    unittest.main()
