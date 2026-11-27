"""Horizon·T desk：序列窗与落盘契约。"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np


class HorizonHtDeskTests(unittest.TestCase):
    def test_build_day_sequences_groups_by_code_tau(self):
        from core.research.horizon_ht_desk import build_day_sequences

        n_days = 25
        dates = [f"2024-01-{i+1:02d}" for i in range(n_days)]
        X = np.arange(n_days * 3, dtype=np.float32).reshape(n_days, 3)
        ys = [float(i % 3 - 1) for i in range(n_days)]
        metas = [{"stock_code": "000001.SZ", "tau": "10:30"} for _ in range(n_days)]
        compact = {"X": X, "ys": ys, "dates": dates, "metas": metas}
        out = build_day_sequences(compact, seq_len=10)
        self.assertEqual(out["seq_len"], 10)
        self.assertEqual(out["feat_dim"], 3)
        self.assertEqual(int(out["X_seq"].shape[0]), n_days - 9)
        self.assertEqual(int(out["X_seq"].shape[1]), 10)
        self.assertEqual(int(out["X_seq"].shape[2]), 3)
        self.assertEqual(len(out["y"]), n_days - 9)

    def test_slim_meta_keeps_stock_code_for_sequences(self):
        """as_matrix stitch 的 slim meta 若丢票码 → 每行 __row_i → 序列 n=0。"""
        from core.research.horizon_ht_desk import build_day_sequences
        from core.research.horizon_l1 import slim_price_meta

        slim = slim_price_meta(
            {"stock_code": "000001", "tau": "10:00", "price_tau": 10.5, "l1_hit": True},
            tau="10:00",
            code="000001",
        )
        self.assertEqual(slim.get("stock_code"), "000001")
        self.assertEqual(slim.get("tau"), "10:00")
        self.assertEqual(slim.get("price_tau"), 10.5)
        self.assertNotIn("l1_hit", slim)

        n_days = 20
        dates = [f"2024-02-{i+1:02d}" for i in range(n_days)]
        X = np.ones((n_days, 2), dtype=np.float32)
        ys = [0.1] * n_days
        metas = [
            slim_price_meta({}, tau="10:00", code="600519") for _ in range(n_days)
        ]
        out = build_day_sequences(
            {"X": X, "ys": ys, "dates": dates, "metas": metas}, seq_len=10
        )
        self.assertGreaterEqual(int(out["X_seq"].shape[0]), 10)

    def test_sequences_empty_when_slim_meta_drops_code(self):
        """回归：无票码时旧行为会 n=0（每行独立成组）。"""
        from core.research.horizon_ht_desk import build_day_sequences

        n_days = 20
        dates = [f"2024-02-{i+1:02d}" for i in range(n_days)]
        X = np.ones((n_days, 2), dtype=np.float32)
        ys = [0.1] * n_days
        # 仅有 tau、无 stock_code → build_day_sequences 退化为 __row_i
        metas = [{"tau": "10:00"} for _ in range(n_days)]
        out = build_day_sequences(
            {"X": X, "ys": ys, "dates": dates, "metas": metas}, seq_len=10
        )
        self.assertEqual(int(out["X_seq"].shape[0]), 0)

    def test_save_load_ht_last(self):
        from core.research import horizon_ht_desk as desk

        with tempfile.TemporaryDirectory() as td:
            with patch.object(desk, "YHAT_HT_DIR", td):
                path = desk.save_ht_last(
                    "t30",
                    {
                        "success": True,
                        "oos": {"auc": 0.61, "recommended_backend": "transformer"},
                        "backend": "transformer",
                    },
                )
                self.assertTrue(os.path.isfile(path))
                loaded = desk.load_ht_last("t30")
                self.assertIsNotNone(loaded)
                self.assertTrue(loaded.get("success"))
                self.assertEqual(loaded.get("structure"), "T")
                self.assertEqual(
                    (loaded.get("persisted") or {}).get("reason"), "horizon_t_phase1"
                )

    def test_fit_report_torch_missing_message(self):
        from core.research.horizon_ht_desk import fit_horizon_ht_report

        # 空面板应在样本不足处失败，不依赖 torch
        seen = []
        out = fit_horizon_ht_report(
            "t30",
            [],
            compact_panel={
                "X": np.zeros((5, 2), dtype=np.float64),
                "ys": [0.1] * 5,
                "dates": ["2024-01-01"] * 5,
                "metas": [{"stock_code": "x", "tau": "10:30"}] * 5,
                "names": ["a", "b"],
                "stock_count": 1,
            },
            seq_len=20,
            holdout_trading_days=2,
            log_cb=seen.append,
        )
        self.assertFalse(out.get("success"))
        self.assertIn("样本不足", str(out.get("error") or ""))
        log = str(out.get("log_tail") or "")
        self.assertIn("HorizonT seq", log)
        self.assertIn("样本不足", log)
        self.assertTrue(any(str(line).startswith("HorizonT seq") for line in seen))


if __name__ == "__main__":
    unittest.main()
