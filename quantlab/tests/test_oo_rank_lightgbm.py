"""ŷ_oo_rank LambdaMART 截面名次测试。

未安装 lightgbm 时全部 skip。
"""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import patch

import numpy as np

from tests.conftest import _has_lightgbm
from tests.conftest import _pack_cross_section_day as _pack_day


def _l2_as_batch_cs(x, names, groups, **_kw):
    from core.research.feature_standardize import cross_section_zscore_matrix

    z = cross_section_zscore_matrix(x, groups)
    z = np.asarray(z)
    return np.where(np.isfinite(z), z, np.array(0, dtype=z.dtype)), {"ok": True}


@contextmanager
def _patch_rank_l2_as_batch():
    def _all_days_have_cube(groups, **_kw):
        n = len(groups or [])
        return np.ones(n, dtype=bool), []

    with patch(
        "core.research.materialize.cube_z.apply_day_cube_mu_sigma_matrix",
        side_effect=_l2_as_batch_cs,
    ), patch(
        "core.research.materialize.cube_z.groups_with_day_cube",
        side_effect=_all_days_have_cube,
    ):
        yield


def _synth_days(n_days: int = 30, n_names: int = 20, seed: int = 0):
    """特征与 y 正相关的合成截面日（mom3 强正、vol_penalty 负）。"""
    days = []
    day = date(2024, 1, 2)
    made = 0
    d = 0
    while made < n_days:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        xs = []
        ys = []
        codes = []
        for i in range(n_names):
            signal = (i - (n_names - 1) / 2.0) / float(n_names)
            noise = (((i + 1) * (d + 3 + seed) * 17) % 11) / 100.0 - 0.05
            y = signal * 8.0 + noise * 3.0
            xs.append(
                {
                    "mom3": 50.0 + signal * 40.0,
                    "volume_ratio": 50.0 + signal * 20.0,
                    "vol_penalty_score": 50.0 - signal * 15.0,
                }
            )
            ys.append(y)
            codes.append(f"{i:06d}")
        days.append(_pack_day(day.isoformat(), codes, xs, ys))
        day += timedelta(days=1)
        made += 1
        d += 1
    return days

@unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
class TestOoRankLightgbmLambda(unittest.TestCase):
    def test_fit_lambdarank_success(self):
        from core.research.oo_rank_lambdarank import fit_lambdarank

        days = _synth_days(30, 20)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=30,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
                early_stopping_rounds=0,
            )
        self.assertTrue(fit.get("success"), fit.get("error"))
        self.assertEqual(fit.get("solver"), "lambdarank")
        self.assertIn("booster_b64", fit)
        self.assertTrue(fit.get("booster_b64"))
        self.assertFalse(fit.get("early_stopping"))
        self.assertEqual(fit.get("bagging_freq"), 0)
        # coefficients 为 feature importance
        coefs = fit.get("coefficients") or {}
        self.assertIn("mom3", coefs)
        active = fit.get("active_features") or []
        self.assertIn("mom3", active)

    def test_defaults_trees300_bagging_and_early_stop(self):
        from core.research.oo_rank_lambdarank import (
            LAMBDARANK_BAGGING_FREQ,
            LAMBDARANK_EARLY_STOPPING_ROUNDS,
            LAMBDARANK_N_ESTIMATORS,
        )

        self.assertEqual(LAMBDARANK_N_ESTIMATORS, 300)
        self.assertEqual(LAMBDARANK_BAGGING_FREQ, 1)
        self.assertGreater(LAMBDARANK_EARLY_STOPPING_ROUNDS, 0)

    def test_fit_enables_bagging_and_early_stop(self):
        import lightgbm as lgb

        from core.research.oo_rank_lambdarank import (
            LAMBDARANK_EARLY_STOPPING_ROUNDS,
            fit_lambdarank,
        )

        # 验证 bagging + NDCG@30 早停；不得触发全窗二次重训
        self.assertGreater(LAMBDARANK_EARLY_STOPPING_ROUNDS, 0)
        days = _synth_days(40, 16, seed=9)
        with _patch_rank_l2_as_batch(), patch(
            "lightgbm.train", wraps=lgb.train
        ) as train_mock:
            fit = fit_lambdarank(
                days,
                n_estimators=80,
                max_depth=3,
                learning_rate=0.08,
                subsample=0.75,
                min_child_samples=2,
                bagging_freq=1,
                early_stopping_rounds=50,
            )
        self.assertTrue(fit.get("success"), fit.get("error"))
        self.assertEqual(fit.get("bagging_freq"), 1)
        self.assertTrue(fit.get("early_stopping"), fit.get("internal_valid"))
        self.assertGreaterEqual(int(fit.get("best_iteration") or 0), 1)
        self.assertLessEqual(int(fit.get("trees_used") or 0), 80)
        self.assertEqual(fit.get("trees_used"), fit.get("best_iteration"))
        self.assertIn("best_iteration_collapsed", fit)
        self.assertEqual(
            fit.get("best_iteration_collapsed"),
            int(fit.get("best_iteration") or 0) < 8,
        )
        valid_meta = fit.get("internal_valid") or {}
        self.assertLessEqual(valid_meta.get("n_valid_days"), 20)
        self.assertEqual(fit.get("n_groups_train"), valid_meta.get("n_train_days"))
        self.assertEqual(fit.get("sample_count"), valid_meta.get("n_train_days") * 16)
        self.assertNotIn("full_window_refit", fit)

        train_mock.assert_called_once()
        params = train_mock.call_args.args[0]
        self.assertEqual(params.get("eval_at"), [30])
        self.assertEqual(params.get("lambdarank_truncation_level"), 30)
        self.assertIn("valid_sets", train_mock.call_args.kwargs)

    def test_collapsed_model_is_invalid_for_promote(self):
        from core.research.oo_rank_lambdarank import (
            _oo_rank_model_collapsed,
            _oo_rank_model_valid,
        )

        ok = {
            "booster_b64": "x",
            "solver": "lambdarank",
            "best_iteration": 40,
            "best_iteration_collapsed": False,
        }
        bad = {
            "booster_b64": "x",
            "solver": "lambdarank",
            "best_iteration": 3,
            "best_iteration_collapsed": True,
        }
        self.assertFalse(_oo_rank_model_collapsed(ok))
        self.assertTrue(_oo_rank_model_valid(ok))
        self.assertTrue(_oo_rank_model_collapsed(bad))
        self.assertFalse(_oo_rank_model_valid(bad))
        self.assertTrue(
            _oo_rank_model_collapsed(
                {"booster_b64": "x", "solver": "lambdarank", "best_iteration": 2}
            )
        )

    def test_fit_refuses_all_nan_theme_column(self):
        from core.research.oo_rank_lambdarank import fit_lambdarank

        days = _synth_days(8, 12)
        for day in days:
            extra = np.full((day["X"].shape[0], 1), np.nan)
            day["X"] = np.hstack([day["X"], extra])
            day["names"] = list(day["names"]) + ["z_τc_theme_day"]
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(days, n_estimators=5, min_child_samples=2)
        self.assertFalse(fit.get("success"))
        self.assertIn("z_τc_theme_day", str(fit.get("error")))

    def test_predict_round_trip(self):
        """训练后同日截面上高 mom3 得分应高于低 mom3。"""
        from core.research.oo_rank_lambdarank import (
            _predict_oo_rank_matrix,
            fit_lambdarank,
        )

        days = _synth_days(30, 20, seed=1)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=40,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
                early_stopping_rounds=0,
            )
            self.assertTrue(fit.get("success"), fit.get("error"))
            day = days[-1]
            scored = _predict_oo_rank_matrix(fit, day)
        self.assertEqual(len(scored), len(day.get("ys") or []))
        # _synth_days：codes 按 i 升序，mom3 随 i 升 → 末名应高于首名
        self.assertGreater(float(scored[-1]), float(scored[0]))

    def test_predict_handles_missing_features(self):
        """缺特征时按 z=0 填补，不返回 None。"""
        from core.research.oo_rank_lambdarank import (
            fit_lambdarank,
            predict_oo_rank_from_features,
        )

        days = _synth_days(30, 20, seed=2)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=30,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
        self.assertTrue(fit.get("success"), fit.get("error"))
        # 缺 volume_ratio
        out = predict_oo_rank_from_features({"mom3": 50.0}, fit=fit)
        self.assertIsNotNone(out)

    def test_day_scores_use_booster(self):
        from core.research.oo_rank_lambdarank import _day_scores, fit_lambdarank

        days = _synth_days(30, 20, seed=4)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=30,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
            self.assertTrue(fit.get("success"), fit.get("error"))
            day = days[-1]
            preds, _ys = _day_scores(day, fit)
            from core.research.oo_rank_lambdarank import _z_day_cross_section

            names = list((fit.get("coefficients") or {}).keys())
            z = _z_day_cross_section(day, names)
            self.assertIsNotNone(z)
            z = np.where(np.isfinite(z), z, 0.0)
            import base64

            import lightgbm as lgb

            text = base64.b64decode(str(fit.get("booster_b64") or "")).decode("utf-8")
            raw = lgb.Booster(model_str=text).predict(z)
            self.assertIsNotNone(preds[0])
            self.assertAlmostEqual(float(preds[0]), round(float(raw[0]), 6), places=5)

@unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
class TestOoRankReportLightgbmBackend(unittest.TestCase):
    def test_fit_oo_rank_report_backend_lightgbm(self):
        """fit_oo_rank_report(backend='lambdarank') 全流程 smoke。"""
        from core.research.oo_rank_lambdarank import fit_oo_rank_report

        days = _synth_days(40, 24, seed=3)
        with _patch_rank_l2_as_batch():
            report = fit_oo_rank_report(
                [],  # stock_bars 空，用 day_panels
                day_panels=days,
                horizon_days=1,
                min_names=8,
                holdout_trading_days=8,
                backend="lambdarank",
                lightgbm_params={
                    "n_estimators": 20,
                    "max_depth": 3,
                    "learning_rate": 0.08,
                    "subsample": 1.0,
                    "min_child_samples": 2,
                },
            )
        self.assertTrue(report.get("success"), report.get("error"))
        self.assertEqual(report.get("backend"), "lambdarank")
        self.assertEqual(report.get("recommended_backend"), "lambdarank")
        self.assertIn("lambdarank", (report.get("backends") or {}))
        self.assertEqual(report.get("solver"), "lambdarank")

if __name__ == "__main__":
    unittest.main()
