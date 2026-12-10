"""主题日按票权重（回归）；排序头不打样本权；NDCG 默认对齐 truncation。"""

from __future__ import annotations

import unittest
from unittest import mock

import numpy as np


class TestTauThemeRowWeights(unittest.TestCase):
    def test_matrix_boosts_theme_rows_only(self):
        from core.research.tau_theme import theme_row_weights_from_matrix

        names = ["z_τc_gap_pct", "z_τc_theme_day"]
        x = np.zeros((4, 2), dtype=np.float64)
        x[0, 1] = 1.0
        x[2, 1] = 1.0
        w = theme_row_weights_from_matrix(x, names, boost=1.5)
        self.assertIsNotNone(w)
        assert w is not None
        self.assertEqual(list(w), [1.5, 1.0, 1.5, 1.0])
        self.assertIsNone(
            theme_row_weights_from_matrix(np.zeros((3, 1)), ["z_τc_gap_pct"])
        )


def _day_pack(date: str, n: int = 12, theme_n: int = 3):
    names = ["z_τc_theme_day", "z_τc_gap_pct"]
    x = np.zeros((n, 2), dtype=np.float64)
    x[:theme_n, 0] = 1.0
    x[:, 1] = 0.1
    return {
        "date": date,
        "codes": [f"{i:06d}" for i in range(n)],
        "ys": list(np.linspace(-0.05, 0.05, n)),
        "X": x,
        "names": names,
    }


class TestRollGateThemeWiring(unittest.TestCase):
    def test_fit_tc_lgb_passes_sample_weights(self):
        from core.research import roll_gate as rg

        names = ["z_τc_gap_pct", "z_τc_theme_day"]
        n = 90
        x = np.ones((n, 2), dtype=np.float64)
        x[:, 1] = 0.0
        x[:10, 1] = 1.0
        y = np.linspace(-0.1, 0.1, n)
        dates = [f"2024-01-{i:02d}" for i in range(1, 21)]
        days = [
            {
                "date": d,
                "codes": [f"{i:06d}" for i in range(n)],
                "ys": list(y),
                "X": x.copy(),
                "names": names,
            }
            for d in dates
        ]
        train = set(dates)
        captured = {}

        def _fit(*_a, **kw):
            captured["sample_weights"] = kw.get("sample_weights")
            return {"ok": True}, {"success": True}

        with mock.patch.object(
            rg,
            "_stack_days",
            return_value=(x, y, names, ["2024-01-01"] * n),
        ), mock.patch(
            "core.research.tc_lgb.fit_tc_lgb_matrix", side_effect=_fit
        ):
            out = rg._fit_tc_lgb(days, train, fit_end="2024-01-20")
        self.assertIsNotNone(out)
        w = captured.get("sample_weights")
        self.assertIsNotNone(w)
        assert w is not None
        self.assertEqual(w[:10], [1.5] * 10)
        self.assertEqual(w[10:12], [1.0, 1.0])

    def test_fit_rank_lambda_does_not_stamp_theme_weights(self):
        from core.research import roll_gate as rg

        dates = [f"2024-01-{i:02d}" for i in range(1, 21)]
        days_tc = [_day_pack(d) for d in dates]
        train = set(dates)
        names = days_tc[0]["names"]

        def _fit(days, **_kw):
            return {
                "success": True,
                "has_w_rows": any(d.get("w_rows") is not None for d in days),
            }

        with mock.patch(
            "core.research.oo_rank_lambdarank._collect_feature_names",
            return_value=names,
        ), mock.patch(
            "core.research.oo_rank_lambdarank.fit_lambdarank", side_effect=_fit
        ):
            fit_tc = rg._fit_rank_lambda(days_tc, train, embargo_days=0)
        self.assertIsNotNone(fit_tc)
        assert fit_tc is not None
        self.assertFalse(fit_tc.get("has_w_rows"))
        self.assertTrue(all(d.get("w_rows") is None for d in days_tc))


class TestDefaultNdcgK(unittest.TestCase):
    def test_oos_default_matches_truncation(self):
        from core.research.oo_rank_lambdarank import (
            DEFAULT_NDCG_K,
            LAMBDARANK_TRUNCATION_LEVEL,
        )
        from core.research.tc_rank import DEFAULT_NDCG_K as TC_NDCG

        self.assertEqual(DEFAULT_NDCG_K, 30)
        self.assertEqual(TC_NDCG, 30)
        self.assertEqual(DEFAULT_NDCG_K, LAMBDARANK_TRUNCATION_LEVEL)


if __name__ == "__main__":
    unittest.main()
