"""ŷ_τc LightGBM：包识别、权重对齐、CS-z 软弃权。"""

from __future__ import annotations

import unittest
from unittest import mock

import numpy as np

from core.research.tc_lgb import (
    SCHEMA_TC_LGB,
    is_tc_lightgbm_blob,
    predict_tc_lgb_matrix,
)


class TestTcLightgbmBlob(unittest.TestCase):
    def test_detect_booster(self):
        blob = {
            "feature_names": ["z_τc_gap_pct", "raw_atc_GAP"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_TC_LGB,
        }
        self.assertTrue(is_tc_lightgbm_blob(blob))

    def test_booster_wins_over_legacy_ridge_schema(self):
        """遗留 schema=tau_ridge_* 但已有 booster → 仍认 LightGBM。"""
        blob = {
            "feature_names": ["z_τc_gap_pct"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": "tau_ridge_v15",
        }
        self.assertTrue(is_tc_lightgbm_blob(blob))

    def test_reject_ridge_coefs_only(self):
        self.assertFalse(
            is_tc_lightgbm_blob(
                {
                    "coefficients": {"z_τc_gap_pct": 0.1},
                    "intercept": 0.0,
                    "schema": "tau_ridge_v15",
                }
            )
        )


class TestTcLgbFitWeights(unittest.TestCase):
    def test_l2_keep_mask_slices_theme_weights(self):
        """L2 丢行后 theme 权重须跟 keep_mask 切片，不能退回全 1。"""
        from core.research.tc_lgb import fit_tc_lgb_matrix

        n = 20
        x = np.random.randn(n, 2).astype(np.float64)
        y = np.random.randn(n).astype(np.float64)
        names = ["f0", "f1"]
        dates = [f"2024-01-{i+1:02d}" for i in range(n)]
        # 偶数行权重 2，奇数 1 → 丢奇数后应仍见 2（保留 10 ≥ need=8）
        weights = [2.0 if i % 2 == 0 else 1.0 for i in range(n)]
        keep = np.array([i % 2 == 0 for i in range(n)], dtype=bool)

        captured = {}

        def _fake_align(x_c, y_c, dates_c, clock="open", x_dtype=None):
            return (
                np.asarray(x_c)[keep],
                np.asarray(y_c)[keep],
                [dates_c[i] for i in range(len(dates_c)) if keep[i]],
                keep,
            )

        def _fake_cs(x_c, active, dates_c, clock="open", **_kw):
            captured["inplace"] = bool(_kw.get("inplace"))
            return np.asarray(x_c, dtype=np.float64)

        def _fake_fit(x_z, y_z, w, **kwargs):
            captured["w"] = np.asarray(w, dtype=np.float64).copy()
            # 最小假 booster 接口：下游 pack 需要可序列化对象
            class _B:
                def save_model(self, path):
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("tree\n")

                def feature_importance(self, importance_type="gain"):
                    return np.ones(x_z.shape[1], dtype=np.float64)

            return _B(), np.ones(x_z.shape[1], dtype=np.float64)

        with mock.patch(
            "core.research.materialize.cube_z.align_fit_rows_to_l2",
            side_effect=_fake_align,
        ), mock.patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=_fake_cs,
        ), mock.patch(
            "core.research.horizon_lgb._fit_lightgbm",
            side_effect=_fake_fit,
        ), mock.patch(
            "core.research.horizon_lgb._gain_from_booster",
            return_value=np.ones(2, dtype=np.float64),
        ):
            blob, rep = fit_tc_lgb_matrix(
                x,
                y,
                names,
                row_dates=dates,
                sample_weights=weights,
                cross_section_zscore=True,
                cross_section_zscore_y=True,
                min_samples=4,
            )
        self.assertTrue(rep.get("success"), rep)
        self.assertIsNotNone(blob)
        self.assertTrue(rep.get("y_cross_section_zscore"))
        self.assertTrue(blob.get("y_cross_section_zscore"))
        self.assertIn(
            "cross_section_z(", str((blob.get("y_spec") or {}).get("label") or "")
        )
        w = captured.get("w")
        self.assertIsNotNone(w)
        self.assertEqual(int(w.shape[0]), int(keep.sum()))
        self.assertTrue(np.allclose(w, 2.0), w)
        self.assertTrue(captured.get("inplace"))
        self.assertIn("best_iteration_collapsed", blob)
        self.assertIn("best_iteration_collapsed", rep)

    def test_early_stop_valid_weights_are_uniform(self):
        """theme 样本权只进 train；早停 valid 等权。"""
        from core.research.tc_lgb import fit_tc_lgb_matrix

        n = 220
        x = np.random.randn(n, 2).astype(np.float64)
        y = np.random.randn(n).astype(np.float64)
        names = ["f0", "f1"]
        dates = [f"2024-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)]
        weights = np.where(np.arange(n) < 20, 1.5, 1.0).astype(np.float64)
        captured = {}

        def _fake_fit(x_z, y_z, w, **kwargs):
            captured["train_w"] = np.asarray(w, dtype=np.float64).copy()
            captured["valid_w"] = kwargs.get("valid_w")
            class _B:
                _ql_best_iteration = 12

                def num_trees(self):
                    return 12

                def save_model(self, path):
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("tree\n")

                def feature_importance(self, importance_type="gain"):
                    return np.ones(x_z.shape[1], dtype=np.float64)

            return _B(), np.ones(x_z.shape[1], dtype=np.float64)

        with mock.patch(
            "core.research.materialize.cube_z.align_fit_rows_to_l2",
            side_effect=lambda x_c, y_c, dates_c, clock="open", x_dtype=None: (
                np.asarray(x_c),
                np.asarray(y_c),
                list(dates_c),
                np.ones(len(dates_c), dtype=bool),
            ),
        ), mock.patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=lambda x_c, active, dates_c, clock="open", **_kw: np.asarray(
                x_c, dtype=np.float64
            ),
        ), mock.patch(
            "core.research.horizon_lgb._fit_lightgbm",
            side_effect=_fake_fit,
        ), mock.patch(
            "core.research.horizon_lgb._gain_from_booster",
            return_value=np.ones(2, dtype=np.float64),
        ), mock.patch(
            "core.research.holdout.split_internal_validation",
            return_value=(
                [True] * 200 + [False] * 20,
                [False] * 200 + [True] * 20,
                {
                    "enabled": True,
                    "n_train_days": 200,
                    "n_valid_days": 20,
                },
            ),
        ):
            blob, rep = fit_tc_lgb_matrix(
                x,
                y,
                names,
                row_dates=dates,
                sample_weights=weights,
                cross_section_zscore=True,
                cross_section_zscore_y=True,
                min_samples=4,
            )
        self.assertTrue(rep.get("success"), rep)
        self.assertIsNotNone(captured.get("valid_w"))
        vw = np.asarray(captured["valid_w"], dtype=np.float64)
        self.assertTrue(np.allclose(vw, 1.0), vw)
        self.assertTrue(np.any(np.asarray(captured["train_w"]) > 1.0))
        self.assertEqual((blob.get("internal_valid") or {}).get("eval_weights"), "uniform")
        self.assertFalse(blob.get("best_iteration_collapsed"))


class TestTcLgbPredictSoftMiss(unittest.TestCase):
    def test_missing_days_do_not_drop_the_rest(self):
        blob = {
            "feature_names": ["f0"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_TC_LGB,
            "zscore_scope": "cross_section",
        }
        seen = {}

        def _z(x, names, groups, **kw):
            seen["groups"] = list(groups)
            seen["clock"] = kw.get("clock")
            return np.asarray(x, dtype=np.float32)

        dates = ["2026-11-20", "2026-11-24", "2026-11-23"]
        with mock.patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            return_value=(np.array([True, False, True]), ["2026-11-24|open"]),
        ), mock.patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=_z,
        ), mock.patch(
            "core.research.horizon_tree.load_lightgbm_booster",
            return_value=object(),
        ), mock.patch(
            "core.research.horizon_lgb._predict_lightgbm",
            return_value=np.array([0.1, 0.3]),
        ):
            out = predict_tc_lgb_matrix(
                blob, np.ones((3, 1)), ["f0"], [0, 1, 2], row_dates=dates, clock="open"
            )
        self.assertEqual(seen["groups"], ["2026-11-20", "2026-11-23"])
        self.assertEqual(seen["clock"], "open")
        self.assertEqual(out, [0.1, None, 0.3])

    def test_materialize_required_returns_none_preds(self):
        from core.research.materialize.consumer import MaterializeRequired

        blob = {
            "feature_names": ["f0"],
            "booster": {"format": "lightgbm_string", "payload_b64": "YQ=="},
            "schema": SCHEMA_TC_LGB,
            "zscore_scope": "cross_section",
        }
        x = np.ones((3, 1), dtype=np.float64)
        dates = ["2024-01-01", "2024-01-02", "2024-01-03"]
        with mock.patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=MaterializeRequired({"error": "no cube"}),
        ):
            out = predict_tc_lgb_matrix(
                blob, x, ["f0"], [0, 1, 2], row_dates=dates, clock="open"
            )
        self.assertEqual(out, [None, None, None])


class TestTcRefuseRidgeScore(unittest.TestCase):
    def test_predict_explain_refuse_ridge_coefs(self):
        from core.research.tc_model import explain_tau_prediction, predict_tau_from_features

        doc = {
            "return_model": {
                "coefficients": {"gap_pct": 0.2},
                "intercept": 0.1,
                "schema": "tau_ridge_v15",
            }
        }
        self.assertIsNone(
            predict_tau_from_features({"gap_pct": 1.0}, model_doc=doc)
        )
        self.assertIsNone(
            explain_tau_prediction({"gap_pct": 1.0}, model_doc=doc)
        )


if __name__ == "__main__":
    unittest.main()
