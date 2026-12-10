"""ŷ_oo LightGBM：包识别与晋级门。"""

from __future__ import annotations

import unittest

from core.research.oo_lgb import (
    SCHEMA_OO_LGB,
    OoLightgbmScorer,
    is_oo_lightgbm_blob,
    oo_model_feature_names,
)


class TestOoLightgbmBlob(unittest.TestCase):
    def test_detect_booster(self):
        blob = {
            "feature_names": ["z_oo_momentum", "raw_aoo_GAP"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_OO_LGB,
            "zscore_scope": "cross_section",
        }
        self.assertTrue(is_oo_lightgbm_blob(blob))
        scorer = OoLightgbmScorer.from_dict(blob)
        self.assertIsNotNone(scorer)
        self.assertEqual(scorer.solver, "lightgbm")
        self.assertEqual(scorer.zscore_scope, "cross_section")
        self.assertIn("z_oo_momentum", scorer.feature_names)

    def test_reject_ridge(self):
        self.assertFalse(
            is_oo_lightgbm_blob(
                {"coefficients": {"z_oo_momentum": 0.1}, "intercept": 0.0}
            )
        )

    def test_feature_names_prefer_lgb_over_empty_coefs(self):
        scorer = OoLightgbmScorer(
            {
                "feature_names": ["z_oo_momentum", "raw_aoo_GAP"],
                "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
                "schema": SCHEMA_OO_LGB,
            }
        )
        self.assertEqual(scorer.coefficients, {})
        self.assertEqual(
            oo_model_feature_names(scorer),
            ["z_oo_momentum", "raw_aoo_GAP"],
        )

    def test_feature_names_legacy_ridge_coefs(self):
        class _R:
            coefficients = {"momentum": 0.2}
            feature_names = []

        self.assertEqual(oo_model_feature_names(_R()), ["momentum"])


class TestPromoteRequiresLgb(unittest.TestCase):
    def test_usable_and_hydrate_refuse_ridge_blob(self):
        """草稿探测与 hydrate 一致：旧 Ridge 当缺，只认 LightGBM。"""
        from core.research.oo_model import _hydrate_oo_scorer, _usable_oo_model_blob

        ridge = {"coefficients": {"a": 1.0}, "intercept": 0.0}
        self.assertFalse(_usable_oo_model_blob(ridge))
        self.assertIsNone(_hydrate_oo_scorer(ridge, suite="live"))
        self.assertTrue(
            _usable_oo_model_blob(
                {
                    "feature_names": ["a"],
                    "booster": {
                        "format": "lightgbm_string",
                        "payload_b64": "YQ==",
                    },
                }
            )
        )


class TestOoLgbCsZInfer(unittest.TestCase):
    def test_tree_cs_impute_is_zero_not_raw_mean(self):
        from core.research.horizon_tree import _tree_impute_means

        means = _tree_impute_means(
            {
                "feature_names": ["a"],
                "impute_means": {"a": 99.0},
                "zscore_scope": "cross_section",
            }
        )
        self.assertEqual(means, {})

    def test_matrix_cs_without_dates_refuses(self):
        import numpy as np

        from core.research.oo_lgb import predict_oo_lgb_matrix

        blob = {
            "feature_names": ["f1"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_OO_LGB,
            "zscore_scope": "cross_section",
        }
        out = predict_oo_lgb_matrix(
            blob, np.ones((2, 1)), ["f1"], [0, 1], row_dates=None
        )
        self.assertEqual(out, [None, None])

    def test_fit_watching_default_horizon_is_one(self):
        import inspect

        from core.research import oo_model

        sig = inspect.signature(oo_model.fit_watching_return_model)
        self.assertEqual(sig.parameters["horizon_days"].default, 1)

    def test_fit_stores_impute_stds_for_factor_table(self):
        """因子表 μ/σ：拟合写 impute_stds；zscore_* 仍空（截面推理）。"""
        import inspect
        from pathlib import Path

        oo_src = Path(inspect.getfile(__import__("core.research.oo_lgb", fromlist=["*"]))).read_text(
            encoding="utf-8"
        )
        tc_src = Path(
            inspect.getfile(__import__("core.research.tc_lgb", fromlist=["*"]))
        ).read_text(encoding="utf-8")
        self.assertIn('blob["impute_stds"]', oo_src)
        self.assertIn('blob["impute_stds"]', tc_src)
        self.assertIn("_column_mean_var_f64", oo_src)
        self.assertIn("_column_mean_var_f64", tc_src)

    def test_raw_moments_float32_squares_stay_finite(self):
        """float32 平方和会溢出成 inf。μ/σ 必须在 float64 里算，常数列 σ 仍是 0。"""
        import numpy as np

        from core.research.oo_lgb import _raw_moments

        huge = np.array([[1e20], [-1e20], [1e20], [-1e20]], dtype=np.float32)
        mu, sd = _raw_moments(huge)
        self.assertTrue(np.isfinite(mu).all())
        self.assertTrue(np.isfinite(sd).all())
        self.assertAlmostEqual(float(mu[0]), 0.0, places=3)
        self.assertGreater(float(sd[0]), 1e19)

        flat = np.ones((6, 1), dtype=np.float32)
        mu_f, sd_f = _raw_moments(flat)
        self.assertAlmostEqual(float(mu_f[0]), 1.0)
        self.assertAlmostEqual(float(sd_f[0]), 0.0)

    def test_predict_keeps_days_that_have_cubes(self):
        """Holdout 末端缺几天立方时，只弃权这几行，其余日仍打分。"""
        import numpy as np
        from unittest import mock

        from core.research.oo_lgb import predict_oo_lgb_matrix

        blob = {
            "feature_names": ["f1"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_OO_LGB,
            "zscore_scope": "cross_section",
        }
        dates = ["2026-11-20", "2026-11-24", "2026-11-23", "2026-11-30"]
        seen = {}

        def _z(x, names, groups, **_kw):
            seen["groups"] = list(groups)
            seen["n"] = int(np.asarray(x).shape[0])
            return np.asarray(x, dtype=np.float32)

        with mock.patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            return_value=(
                np.array([True, False, True, False]),
                ["2026-11-24|open", "2026-11-30|open"],
            ),
        ), mock.patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=_z,
        ), mock.patch(
            "core.research.horizon_tree.load_lightgbm_booster",
            return_value=object(),
        ), mock.patch(
            "core.research.horizon_lgb._predict_lightgbm",
            return_value=np.array([0.2, -0.4]),
        ):
            out = predict_oo_lgb_matrix(
                blob,
                np.ones((4, 1), dtype=np.float32),
                ["f1"],
                [0, 1, 2, 3],
                row_dates=dates,
            )
        self.assertEqual(seen["groups"], ["2026-11-20", "2026-11-23"])
        self.assertEqual(seen["n"], 2)
        self.assertEqual(out, [0.2, None, -0.4, None])

    def test_predict_bad_index_returns_none(self):
        import numpy as np

        from core.research.oo_lgb import predict_oo_lgb_matrix

        blob = {
            "feature_names": ["f1"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_OO_LGB,
            "zscore_scope": "cross_section",
        }
        out = predict_oo_lgb_matrix(
            blob, np.ones((2, 1)), ["f1"], [0, 9], row_dates=["2024-01-02", "2024-01-02"]
        )
        self.assertEqual(out, [None, None])


class TestReturnLgbAlignRankSkeleton(unittest.TestCase):
    def test_return_lgb_skeleton_aligned(self):
        from core.research.horizon_lgb import (
            RETURN_EARLY_STOPPING_ROUNDS,
            RETURN_LGB,
        )
        from core.research.oo_rank_lambdarank import (
            LAMBDARANK_BAGGING_FREQ,
            LAMBDARANK_EARLY_STOPPING_ROUNDS,
            LAMBDARANK_LEARNING_RATE,
            LAMBDARANK_N_ESTIMATORS,
        )

        # trees / lr / bagging / 早停 对齐当前排序验证档
        self.assertEqual(int(RETURN_LGB["n_estimators"]), int(LAMBDARANK_N_ESTIMATORS))
        self.assertEqual(float(RETURN_LGB["learning_rate"]), float(LAMBDARANK_LEARNING_RATE))
        self.assertEqual(int(RETURN_LGB["bagging_freq"]), int(LAMBDARANK_BAGGING_FREQ))
        self.assertEqual(
            int(RETURN_LGB["early_stopping_rounds"]),
            int(LAMBDARANK_EARLY_STOPPING_ROUNDS),
        )
        self.assertEqual(int(RETURN_EARLY_STOPPING_ROUNDS), 0)
        self.assertEqual(int(RETURN_LGB["max_depth"]), 5)
        self.assertEqual(int(RETURN_LGB["num_leaves"]), 31)
        # 回归仍明显强于排序 L2
        self.assertGreaterEqual(float(RETURN_LGB["lambda_l2"]), 20.0)
        self.assertGreaterEqual(float(RETURN_LGB["lambda_l1"]), 10.0)

    def test_fit_lightgbm_enables_bagging_freq(self):
        try:
            import lightgbm as lgb
        except ImportError:
            self.skipTest("lightgbm not installed")

        from unittest import mock

        import numpy as np

        from core.research.horizon_lgb import _fit_lightgbm

        rng = np.random.default_rng(1)
        x = rng.normal(size=(48, 3))
        y = 0.2 * x[:, 0] - 0.1 * x[:, 1]
        w = np.ones(48)
        captured: dict = {}

        real_train = lgb.train

        def _capture_train(*, params, train_set, num_boost_round, **kw):
            captured["params"] = dict(params)
            return real_train(
                params=params,
                train_set=train_set,
                num_boost_round=num_boost_round,
                **kw,
            )

        with mock.patch("lightgbm.train", side_effect=_capture_train):
            _fit_lightgbm(
                x,
                y,
                w,
                n_estimators=6,
                max_depth=2,
                learning_rate=0.2,
                subsample=0.85,
                bagging_freq=1,
            )
        self.assertEqual(captured["params"].get("bagging_freq"), 1)
        self.assertLess(float(captured["params"].get("subsample")), 1.0)

    def test_early_stopping_zero_does_not_fallback(self):
        try:
            import lightgbm as lgb
        except ImportError:
            self.skipTest("lightgbm not installed")

        from unittest import mock

        import numpy as np

        from core.research.horizon_lgb import _fit_lightgbm

        rng = np.random.default_rng(2)
        x = rng.normal(size=(40, 2))
        y = x[:, 0]
        w = np.ones(40)
        captured: dict = {}

        real_train = lgb.train

        def _capture_train(*, params, train_set, num_boost_round, **kw):
            captured["callbacks"] = list(kw.get("callbacks") or [])
            return real_train(
                params=params,
                train_set=train_set,
                num_boost_round=num_boost_round,
                **kw,
            )

        with mock.patch("lightgbm.train", side_effect=_capture_train):
            _fit_lightgbm(
                x,
                y,
                w,
                n_estimators=4,
                max_depth=2,
                learning_rate=0.2,
                subsample=1.0,
                valid_x=x[:8],
                valid_y=y[:8],
                valid_w=np.ones(8),
                early_stopping_rounds=0,
            )
        # 0 必须关早停，不能因 falsy 回退到默认 50
        self.assertFalse(
            any("early_stopping" in type(c).__name__.lower() for c in captured.get("callbacks", []))
        )


if __name__ == "__main__":
    unittest.main()