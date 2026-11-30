import os
import unittest

from app.models.dts_catalog import DtsCatalog

PLATFORMS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platforms")


class TestDtsCatalog(unittest.TestCase):
    def test_se13_groups_and_sizes(self):
        c = DtsCatalog(os.path.join(PLATFORMS, "SE13", "config", "dts_catalog.ini"))
        self.assertEqual(c.groups(), ["wevb", "se13v1", "sm13v1"])
        self.assertEqual(c.chips("se13v1"), ["cv84x6"])
        self.assertEqual(c.sizes("se13v1", "cv84x6"), ["8G", "16G", "24G", "32G", "64G"])
        self.assertEqual(c.sizes("wevb", "cv84x6"), ["emmc", "emmc_64G"])

    def test_se9_has_nine_groups_and_per_chip_sizes(self):
        c = DtsCatalog(os.path.join(PLATFORMS, "SE9", "config", "dts_catalog.ini"))
        self.assertEqual(c.groups(), ["se9v1", "se9b1", "se9b2", "se9b3", "se9b4",
                                      "sm9v1", "sm9v2", "wevb", "nvrv1"])
        self.assertEqual(c.sizes("sm9v2", "bm1688"), ["8G", "16G"])
        self.assertEqual(c.sizes("sm9v2", "cv186ah"), ["4G", "8G"])

    def test_make_and_parse_type(self):
        self.assertEqual(DtsCatalog.make_type("cv84x6", "wevb", "emmc_64G"),
                         "cv84x6_wevb_emmc_64G")
        self.assertEqual(DtsCatalog.parse_type("config-bm1688_se9v1_16G"),
                         ("bm1688", "se9v1", "16G"))
        self.assertEqual(DtsCatalog.parse_type("cv84x6_wevb_emmc_64G"),
                         ("cv84x6", "wevb", "emmc_64G"))
        self.assertIsNone(DtsCatalog.parse_type("garbage"))

    def test_missing_catalog_returns_none(self):
        self.assertIsNone(DtsCatalog.for_platform(PLATFORMS, "EVB"))


if __name__ == "__main__":
    unittest.main()
