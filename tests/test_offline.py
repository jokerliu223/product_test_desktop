"""离线可运行性回归（Task 10）

锁定三件事：
1. 仓库内 md/py/sh/ini 不残留公司内网 IP；
2. app/ 不引入任何联网客户端（产线环境无外网）；
3. platform 脚本不在运行时下载/安装依赖，README 明确说明离线运行。
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(path):
    with open(path, encoding="utf-8", errors="ignore") as fh:
        return fh.read()


class TestOffline(unittest.TestCase):
    # 本测试文件自身也在此扫描范围内，故把待查 IP 拆成两段拼接，避免自报
    COMPANY_IP_PREFIX = "10.80" + ".40."

    def test_no_company_ip(self):
        bad = []
        for base, _, files in os.walk(ROOT):
            if ".git" in base or "__pycache__" in base:
                continue
            for f in files:
                if not f.endswith((".py", ".sh", ".ini", ".md")):
                    continue
                path = os.path.join(base, f)
                text = _read(path)
                if self.COMPANY_IP_PREFIX in text:
                    bad.append(os.path.relpath(path, ROOT))
        self.assertEqual(bad, [])

    def test_app_has_no_internet_client(self):
        banned = ("requests", "urllib", "http://", "https://")
        bad = []
        for base, _, files in os.walk(os.path.join(ROOT, "app")):
            for f in files:
                if not f.endswith(".py"):
                    continue
                text = _read(os.path.join(base, f))
                for token in banned:
                    if token in text:
                        bad.append((os.path.join(base, f), token))
        self.assertEqual(bad, [])

    def test_scripts_do_not_fetch(self):
        pat = re.compile(r"\b(curl|wget|apt-get|pip install)\b")
        bad = []
        for base, _, files in os.walk(os.path.join(ROOT, "platforms")):
            for f in files:
                if not f.endswith(".sh"):
                    continue
                text = _read(os.path.join(base, f))
                if pat.search(text):
                    bad.append(os.path.join(base, f))
        self.assertEqual(bad, [])

    def test_readme_documents_offline(self):
        text = _read(os.path.join(ROOT, "README.md"))
        self.assertIn("离线", text)


if __name__ == "__main__":
    unittest.main()
