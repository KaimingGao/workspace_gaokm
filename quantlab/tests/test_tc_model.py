"""ŷ_τc：close[T]/price(τ)−1 标签与展示字段。"""

from __future__ import annotations

import inspect
import unittest


class YRPctTests(unittest.TestCase):
    def test_y_r_pct_matches_geometry(self):
        from core.research.tau_panel import y_r_pct

        self.assertAlmostEqual(y_r_pct(69.20, 68.12), (68.12 / 69.20 - 1.0) * 100.0, places=6)
        self.assertIsNone(y_r_pct(0, 68.12))
        self.assertIsNone(y_r_pct(69.20, None))

class YRDisplayOnlyTests(unittest.TestCase):
    def test_scores_from_item_prefers_y_τc(self):
        from core.t0.score_policy import scores_from_item

        sc = scores_from_item({"y_τc": 1.2, "y_tau": 0.3, "r_realized": 0.4})
        self.assertAlmostEqual(sc.get("y_tau"), 1.2)
        self.assertAlmostEqual(sc.get("y_τc"), 1.2)
        self.assertAlmostEqual(sc.get("r_realized"), 0.4)

    def test_scores_from_item_falls_back_to_y_tau_field(self):
        from core.t0.score_policy import scores_from_item

        sc = scores_from_item({"y_tau": -0.8})
        self.assertAlmostEqual(sc.get("y_tau"), -0.8, places=6)

    def test_close_band_enter_does_not_read_y_r(self):
        from core.t0 import close_band

        src = inspect.getsource(close_band.close_band_y_tw_skip_reason)
        self.assertNotIn("y_r", src)
        src2 = inspect.getsource(close_band.blend_y_tw_from_scores)
        self.assertNotIn("y_r", src2)

class TestTcFiniteLabels(unittest.TestCase):
    def test_ic_and_sign_hit_drop_nan_labels(self):
        from core.research.tc_model import _ic, _oos_sign_buckets, _residual_var, _sign_hit

        preds = [0.2, -0.4, 0.8, -0.3, 0.6, 1.1]
        ys = [0.1, -0.2, 0.5, -0.4, 0.3, 0.9]
        self.assertEqual(_ic(preds, ys), _ic(preds + [0.7], ys + [float("nan")]))
        self.assertIsNone(_ic([1.0] * 5, [float("nan")] * 5))
        self.assertAlmostEqual(
            _sign_hit([1.0] * 6, [1.0, 1.0, 1.0, 1.0, 1.0, float("nan")]),
            1.0,
            places=4,
        )
        self.assertEqual(
            _residual_var(preds, ys),
            _residual_var(preds + [9.0], ys + [float("nan")]),
        )
        buckets = _oos_sign_buckets([1.0] * 6, [1.0, 1.0, 1.0, 1.0, 1.0, float("nan")])
        self.assertEqual(buckets.get("n_valid"), 5)


class TestTcOosLabelCsZ(unittest.TestCase):
    def test_fit_report_zscores_holdout_ys(self):
        """训练已 z-label 时，OOS 评估 y 也须日截面 z（对齐 Arm·L/T）。"""
        from unittest import mock

        from core.research.feature_standardize import cross_section_zscore_y
        from core.research.tc_model import fit_tau_model_report

        # 训练 4 + Holdout 6（residual_var 要 ≥5 有效点）
        dates = ["2024-01-02"] * 4 + ["2024-01-03"] * 6
        ys_raw = [0.0, 2.0, 4.0, 6.0, 0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
        # 预测故意做成「按日 z」后的真值，raw y 会把 residual_var 打飞。
        z_te, _ = cross_section_zscore_y(ys_raw[4:], dates[4:])
        preds_te = [float(v) for v in z_te]
        packed = {
            "success": True,
            "tau_key": "open",
            "use_minute": False,
            "grid": None,
            "target": "tau_to_close_z",
            "n_stocks": 4,
            "ys": list(ys_raw),
            "ys_use": list(ys_raw),
            "dates_use": list(dates),
            "metas_use": [{"theme_day": 0} for _ in dates],
            "ys_tr": list(ys_raw[:4]),
            "ys_te": list(ys_raw[4:]),
            "metas_tr": [{"theme_day": 0}] * 4,
            "metas_te": [{"theme_day": 0}] * 6,
            "preds_te": preds_te,
            "train_idx": list(range(4)),
            "test_idx": list(range(4, 10)),
            "split_meta": {"holdout_trading_days": 1},
            "hold_n": 1,
            "feat_names": ["z_a"],
            "fill_keys": ["z_a"],
            "feature_fill": {},
            "use_cs": True,
            "y_cross_section_zscore": True,
            "theme_boost": 1.0,
            "use_theme_weights": False,
            "research_model": {
                "feature_names": ["z_a"],
                "backend": "lightgbm",
                "schema": "tau_lgb_v1",
            },
            "model": {
                "feature_names": ["z_a"],
                "backend": "lightgbm",
                "schema": "tau_lgb_v1",
            },
            "minute_attached": False,
        }
        with mock.patch(
            "core.research.tc_model.fit_tau_model_matrices",
            return_value=packed,
        ), mock.patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            side_effect=lambda groups, **_kw: (
                __import__("numpy").ones(len(groups or []), dtype=bool),
                [],
            ),
        ):
            report = fit_tau_model_report([{"code": "A", "bars": []}])
        self.assertTrue(report.get("success"), report.get("error"))
        oos = report.get("oos") or {}
        self.assertTrue(oos.get("y_cross_section_zscore"))
        self.assertTrue(report.get("y_cross_section_zscore"))
        # z-pred vs z-y → residual≈0；若误用 raw y，残差会很大。
        self.assertIsNotNone(oos.get("residual_var"))
        self.assertLess(float(oos["residual_var"]), 1e-6)


if __name__ == "__main__":
    unittest.main()
