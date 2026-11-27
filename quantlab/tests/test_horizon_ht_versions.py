"""Horizon·T 工厂版本：归档 / 双套 / 启用 / 权重。"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import torch


class TestHorizonHtVersions(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.mkdtemp()
        self._ht_dir = os.path.join(self._tmpdir, "yhat_ht")
        os.makedirs(self._ht_dir, exist_ok=True)
        import core.research.yhat_tf_desk as desk

        self._desk = desk
        self._prev = desk.YHAT_HT_DIR
        desk.YHAT_HT_DIR = self._ht_dir

    def tearDown(self) -> None:
        self._desk.YHAT_HT_DIR = self._prev
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_archive_list_enable_weights(self) -> None:
        from core.research import yhat_factory_versions as ver
        from core.research import yhat_factory_weights as wt

        with self._desk.factory_scope("HT"):
            os.environ[wt.ENV_RUN_ID] = "t30-20260101T120000"
            try:
                ok = wt.save_transformer_pending(
                    {"w": torch.zeros(2)},
                    {
                        "head": "t30",
                        "factory": "HT",
                        "backend": "transformer",
                        "d_seq_in": 2,
                        "d_model": 16,
                        "nlayers": 1,
                        "nhead": 2,
                    },
                )
                self.assertTrue(ok)
                last = {
                    "success": True,
                    "fitted_at": "2026-01-01T12:00:00+00:00",
                    "holdout_trading_days": 20,
                    "oos": {
                        "transformer": {
                            "auc": 0.55,
                            "brier": 0.21,
                            "acc_at_50": 0.53,
                            "n_test": 120,
                        }
                    },
                    "promote_gate": {"ok": True},
                    "log_tail": "ok",
                }
                job = {
                    "run_id": "t30-20260101T120000",
                    "pid": os.getpid(),
                    "started_at": "2026-01-01T12:00:00+00:00",
                    "finished_at": "2026-01-01T12:05:00+00:00",
                    "suite": "research",
                    "params": {"holdout_trading_days": 20},
                }
                vid = ver.archive_factory_run(
                    "t30", job=job, last=last, status="done"
                )
                self.assertTrue(vid)
                listed = ver.list_factory_versions(
                    "t30", factory="HT", suite="research"
                )
                self.assertTrue(listed.get("success"))
                self.assertEqual(len(listed.get("items") or []), 1)
                self.assertIn("AUC", listed["items"][0]["label"])
                en = ver.enable_factory_version(
                    "t30", vid, suite="research", factory="HT"
                )
                self.assertTrue(en.get("success"))
                listed2 = ver.list_factory_versions(
                    "t30", factory="HT", suite="research"
                )
                self.assertEqual(listed2.get("enabled_id"), vid)
                loaded = wt.load_factory_weights("t30", vid, factory="HT")
                self.assertTrue(loaded.get("success"))
                self.assertEqual(loaded.get("backend"), "transformer")
                # live suite empty until Holdout=0 run
                live = ver.list_factory_versions(
                    "t30", factory="HT", suite="live"
                )
                self.assertEqual(live.get("items") or [], [])
            finally:
                os.environ.pop(wt.ENV_RUN_ID, None)

    def test_migrate_skips_without_pending_weights(self) -> None:
        from core.research.horizon_ht_desk import (
            migrate_ht_last_to_versions,
            save_ht_last,
        )
        from core.research.yhat_factory_versions import list_factory_versions

        with self._desk.factory_scope("HT"):
            save_ht_last(
                "t30",
                {
                    "success": True,
                    "fitted_at": "2026-01-01T12:00:00+00:00",
                    "oos": {"transformer": {"auc": 0.55}},
                },
            )
            self.assertIsNone(migrate_ht_last_to_versions("t30"))
            listed = list_factory_versions("t30", factory="HT", suite="research")
            self.assertEqual(listed.get("items") or [], [])

    def test_latest_transformer_pretrain_factory_ht(self) -> None:
        from core.research import yhat_factory_versions as ver
        from core.research import yhat_factory_weights as wt

        vid = None
        with self._desk.factory_scope("HT"):
            os.environ[wt.ENV_RUN_ID] = "t30-20260101T130000-pre"
            try:
                ok = wt.save_transformer_pending(
                    {"w": torch.ones(2)},
                    {
                        "head": "t30",
                        "factory": "HT",
                        "backend": "transformer",
                        "d_seq_in": 2,
                        "d_model": 16,
                        "nlayers": 1,
                        "nhead": 2,
                    },
                )
                self.assertTrue(ok)
                last = {
                    "success": True,
                    "fitted_at": "2026-01-01T13:00:00+00:00",
                    "feature_set": "pool",
                    "train_stage": "pretrain",
                    "oos": {
                        "transformer": {
                            "auc": 0.52,
                            "brier": 0.24,
                            "acc_at_50": 0.51,
                            "n_test": 80,
                        }
                    },
                }
                job = {
                    "run_id": "t30-20260101T130000-pre",
                    "pid": os.getpid(),
                    "started_at": "2026-01-01T13:00:00+00:00",
                    "finished_at": "2026-01-01T13:05:00+00:00",
                    "suite": "research",
                    "params": {
                        "feature_set": "pool",
                        "train_stage": "pretrain",
                        "holdout_trading_days": 10,
                    },
                }
                vid = ver.archive_factory_run(
                    "t30", job=job, last=last, status="done"
                )
                self.assertTrue(vid)
            finally:
                os.environ.pop(wt.ENV_RUN_ID, None)

        loaded = ver.latest_transformer_pretrain("t30", factory="HT")
        self.assertTrue(loaded.get("success"))
        self.assertEqual(loaded.get("pretrain_run_id"), vid)
        self.assertIsInstance(loaded.get("state_dict"), dict)
        # Arm·T 作用域不应读到 HT 权重
        miss = ver.latest_transformer_pretrain("t30", factory="T")
        self.assertFalse(miss.get("success"))

    def test_hub_arms_horizon_default_L(self) -> None:
        from core.research.yhat_hub_arms import (
            HORIZON_HEADS,
            normalize_arm,
            read_hub_arms,
        )

        for h in HORIZON_HEADS:
            self.assertEqual(normalize_arm("T", head=h), "T")
            self.assertEqual(normalize_arm("HT", head=h), "T")
            self.assertEqual(normalize_arm("L", head=h), "L")
            self.assertEqual(normalize_arm("R", head=h), "L")
        arms = read_hub_arms()
        self.assertEqual(arms.get("t30"), "L")


if __name__ == "__main__":
    unittest.main()
