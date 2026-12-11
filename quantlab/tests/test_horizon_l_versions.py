"""Horizon·L 研究草稿版本库：归档 / 列表 / 回看 / 删除 / KEEP。"""

from __future__ import annotations

import os
import tempfile
import unittest

from core.research import horizon_l_versions as ver


class HorizonLVersionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = ver.HL_VERSIONS_DIR
        ver.HL_VERSIONS_DIR = self._tmp.name

    def tearDown(self) -> None:
        ver.HL_VERSIONS_DIR = self._old
        self._tmp.cleanup()

    @staticmethod
    def _report(stamp: str, auc: float = 0.5) -> dict:
        return {
            "success": True,
            "fitted_at": stamp,
            "return_model": {"booster": "x" * 32},
            "backends": {"tree": {"return_model": {"booster": "y" * 32}}},
            "feature_importance": {"a": 1.0},
            "feature_names": ["a"],
            "log_tail": "line1\nline2\n",
            "label_mode": "relative_median",
            "holdout_trading_days": 10,
            "sample_count": 300000,
            "oos": {"auc": auc - 0.01, "n_test": 48600, "tree": {"auc": auc, "n_test": 48600}},
            "promote_gate": {"ok": False, "blockers": ["auc"]},
        }

    def test_archive_list_preview_delete(self) -> None:
        vid = ver.archive_horizon_l_report("t75", self._report("2026-12-11T07:35:22Z", 0.483))
        self.assertTrue(vid)

        listed = ver.list_horizon_l_versions("t75")
        self.assertEqual(listed["count"], 1)
        item = listed["items"][0]
        self.assertEqual(item["id"], vid)
        self.assertEqual(item["fitted_at"], "2026-12-11T07:35:22Z")
        self.assertAlmostEqual(float(item["auc"]), 0.483)
        self.assertAlmostEqual(float(item["n_test"]), 48600)
        self.assertFalse(item["gate_ok"])
        self.assertEqual(item["label_mode"], "relative_median")

        snap = ver.preview_horizon_l_version("t75", vid)
        self.assertTrue(snap["success"])
        self.assertEqual(snap["version_id"], vid)
        self.assertEqual(snap["head"], "t75")
        self.assertNotIn("return_model", snap)
        self.assertNotIn("backends", snap)
        self.assertNotIn("feature_importance", snap)

        deleted = ver.delete_horizon_l_version("t75", vid)
        self.assertEqual(deleted["count"], 0)
        with self.assertRaises(FileNotFoundError):
            ver.preview_horizon_l_version("t75", vid)

    def test_same_fit_overwrites(self) -> None:
        rep = self._report("2026-12-11T07:35:22Z", 0.48)
        vid = ver.archive_horizon_l_report("t75", rep)
        ver.archive_horizon_l_report("t75", {**rep, "oos": {"auc": 0.52, "n_test": 48600}})
        listed = ver.list_horizon_l_versions("t75")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["items"][0]["id"], vid)
        self.assertAlmostEqual(float(listed["items"][0]["auc"]), 0.52)

    def test_keep_prunes_oldest(self) -> None:
        for day in ("2026-12-01T01:00:00Z", "2026-12-02T01:00:00Z", "2026-12-03T01:00:00Z"):
            ver.archive_horizon_l_report("t30", self._report(day), keep=2)
        listed = ver.list_horizon_l_versions("t30")
        self.assertEqual(listed["count"], 2)
        self.assertEqual(listed["items"][0]["fitted_at"], "2026-12-03T01:00:00Z")
        self.assertFalse(
            os.path.exists(os.path.join(ver._versions_root("t30"), "2026-12-01T01_00_00Z.json"))
        )

    def test_skips_failed_and_tiny_samples(self) -> None:
        bad = self._report("2026-12-11T07:35:22Z")
        bad["success"] = False
        self.assertIsNone(ver.archive_horizon_l_report("t75", bad))

        tiny = self._report("2026-12-11T07:35:22Z")
        tiny["oos"] = {"n_test": 10}
        self.assertIsNone(ver.archive_horizon_l_report("t75", tiny))

    def test_unknown_head_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ver.list_horizon_l_versions("t10")


if __name__ == "__main__":
    unittest.main()
