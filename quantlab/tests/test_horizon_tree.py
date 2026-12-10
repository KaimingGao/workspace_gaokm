"""horizon_tree：落盘 / 预测。"""

from __future__ import annotations

import unittest


class TestHorizonTree(unittest.TestCase):
    def test_pack_rejects_retired_backends(self):
        from core.research.horizon_tree import pack_tree_return_model

        for backend in ("xgboost", "numpy_gbm", "numpy"):
            with self.assertRaises(ValueError):
                pack_tree_return_model(
                    head="x",
                    backend=backend,
                    feature_names=["a"],
                    impute_means=[0.0],
                    model_obj=None,
                    schema="x",
                )

    def test_t0_rules_drop_horizon_prob_backend(self):
        from core.t0.config import load_t0_rules

        cfg = load_t0_rules({"horizon_prob_backend": "tree"})
        self.assertNotIn("horizon_prob_backend", cfg)
        cfg2 = load_t0_rules({})
        self.assertNotIn("horizon_prob_backend", cfg2)

    def test_predict_horizon_hat_reads_pack_backend(self):
        """启用槽 backend=tree 时走包内 backend，不另读 backends.tree。"""
        from core.t0.score_policy import _predict_horizon_hat

        def load_model():
            return {
                "backend": "tree",
                "return_model": {"feature_names": ["gap_pct"], "booster": {}},
            }

        def predict_model(feats, model_doc=None):
            # 真实路径里 predict_lgb_from_features 会按 backend 分发
            return 0.71

        y, doc, src = _predict_horizon_hat(
            "t30",
            {"gap_pct": 1.0},
            load_model=load_model,
            predict_model=predict_model,
        )
        self.assertAlmostEqual(float(y), 0.71)
        self.assertEqual(src, "tree")
        self.assertEqual((doc or {}).get("backend"), "tree")

    def test_stamp_horizon_formula_uses_tree_tip(self):
        from core.t0.score_policy import _stamp_horizon_formula_terms

        item: dict = {}
        _stamp_horizon_formula_terms(
            item,
            {"gap_pct": 1.0},
            src="tree",
            model={"return_model": {"feature_names": ["gap_pct"]}},
            y_hat=0.62,
            keys=("formula_terms_t30", "score_formula_terms_t30"),
            explain_model=lambda *a, **k: {"model_role": "ridge", "terms": [{"key": "ridge_only"}]},
        )
        self.assertEqual(item["formula_terms_t30"].get("model_role"), "tree")
        self.assertAlmostEqual(float(item["formula_terms_t30"]["total"]), 0.62, places=6)
        self.assertNotEqual(
            (item["formula_terms_t30"].get("terms") or [{}])[0].get("key"),
            "ridge_only",
        )

    def test_refresh_tau_oc_always_ridge(self):
        from unittest.mock import patch

        from core.t0.score_policy import _refresh_tau_oc_from_feats

        item = {
            "as_of_tau": "2026-09-18T09:40:00+08:00",
            "features_tau": {"ret_open_to_tau": 2.17, "gap_pct": 0.5},
            "formula_terms_tau": {
                "model_role": "ridge",
                "terms": [{"key": "ridge_gap", "contrib": 0.1}],
            },
        }
        ridge_expl = {
            "model_role": "ridge",
            "intercept": 0.0,
            "total": 0.55,
            "terms": [{"key": "gap_pct", "contrib": 0.4}],
        }
        with patch(
            "core.research.tc_model.predict_tau_from_features",
            return_value=0.55,
        ), patch(
            "core.research.tc_model.explain_tau_prediction",
            return_value=ridge_expl,
        ):
            _refresh_tau_oc_from_feats(item, hm="09:40", trade_date="2026-09-18")
        self.assertEqual(item.get("y_τc_source"), "lightgbm")
        self.assertNotIn("y_τc_tree", item)
        self.assertEqual(item["formula_terms_tau"].get("model_role"), "ridge")

    def test_collapsed_stump_is_not_a_return_forecast(self):
        from core.research.horizon_lgb import lgb_best_iteration_collapsed
        from core.research.horizon_tree import (
            predict_tree_return,
            tree_return_model_collapsed,
        )

        self.assertTrue(lgb_best_iteration_collapsed(1))
        self.assertFalse(lgb_best_iteration_collapsed(40))
        # 现网落盘：顶层 best_iteration（tc_lgb / oo_lgb）
        rm_top = {
            "feature_names": ["a"],
            "backend": "lightgbm",
            "best_iteration": 1,
        }
        self.assertTrue(tree_return_model_collapsed({"return_model": rm_top}))
        self.assertIsNone(predict_tree_return({"a": 1.0}, rm_top))
        # 旧包：hyperparams.best_iteration
        rm_hp = {
            "feature_names": ["a"],
            "backend": "lightgbm",
            "hyperparams": {"best_iteration": 1},
        }
        self.assertTrue(tree_return_model_collapsed({"return_model": rm_hp}))
        self.assertTrue(
            tree_return_model_collapsed(
                {
                    "feature_names": ["a"],
                    "best_iteration_collapsed": True,
                    "best_iteration": 40,
                }
            )
        )
        self.assertFalse(
            tree_return_model_collapsed(
                {
                    "feature_names": ["a"],
                    "best_iteration": 40,
                    "backend": "lightgbm",
                }
            )
        )

    def test_resolve_tree_engine_accepts_pack_backend_tree(self):
        from core.research.horizon_tree import resolve_tree_engine

        self.assertEqual(resolve_tree_engine({"backend": "lightgbm"}), "lightgbm")
        self.assertEqual(
            resolve_tree_engine({"backend": "tree", "booster": {"format": "x"}}),
            "lightgbm",
        )
        self.assertIsNone(resolve_tree_engine({"backend": "xgboost"}))
        self.assertEqual(
            resolve_tree_engine({"backend": "ridge", "booster": {"format": "x"}}),
            "lightgbm",
        )
        self.assertIsNone(
            resolve_tree_engine({"backend": "ridge", "coefficients": {"a": 1.0}})
        )

    def test_horizon_gain_pct_and_stamp_on_tip_terms(self):
        from core.research.horizon_tree import (
            _horizon_gain_pct_by_key,
            _stamp_gain_on_terms,
            tree_tip_formula,
        )

        pack = {
            "backend": "tree",
            "feature_importance": [
                {"key": "z_τh_gap_pct", "share": 0.25, "gain": 1.0},
                {"key": "raw_ath_RET_LAST_30", "gain": 12.5},  # 已是百分数
            ],
            "return_model": {
                "backend": "lightgbm",
                "feature_names": ["z_τh_gap_pct"],
                "booster": {},
            },
        }
        gains = _horizon_gain_pct_by_key(pack)
        self.assertAlmostEqual(gains["z_τh_gap_pct"], 25.0)
        self.assertAlmostEqual(gains["raw_ath_RET_LAST_30"], 12.5)

        terms = [{"key": "z_τh_gap_pct", "contrib": 0.1}, {"key": "other", "contrib": 0.01}]
        _stamp_gain_on_terms(terms, pack)
        self.assertAlmostEqual(terms[0]["gain"], 25.0)
        self.assertNotIn("gain", terms[1])

        # explain 失败时仍落盘空组成；有 terms 时补 gain
        tip = tree_tip_formula({"z_τh_gap_pct": 1.0}, pack, y_hat=0.55)
        self.assertEqual(tip.get("model_role"), "tree")
        self.assertAlmostEqual(float(tip.get("total")), 0.55)

    def test_predict_tree_raw_accepts_promoted_backend_tree(self):
        """晋级误写 return_model.backend=tree 时仍应走 LightGBM 推理。"""
        from unittest.mock import patch

        import numpy as np

        from core.research.horizon_tree import predict_tree_raw

        rm = {
            "feature_names": ["a"],
            "backend": "tree",
            "impute_means": {"a": 0.0},
            "booster": {"format": "lightgbm_string", "payload_b64": "e30="},
        }
        with patch("core.research.horizon_tree._cached_booster", return_value=object()), patch(
            "core.research.horizon_lgb._predict_lightgbm",
            return_value=np.array([0.55]),
        ):
            y = predict_tree_raw({"a": 1.0}, rm)
        self.assertAlmostEqual(float(y), 0.55)

    def test_stamp_tree_fitted_at_on_report_and_model(self):
        from core.research.horizon_tree import stamp_tree_fitted_at

        skipped = stamp_tree_fitted_at({"success": False})
        self.assertIsNone(skipped.get("fitted_at"))

        report = {
            "success": True,
            "tree_return_model": {"feature_names": ["a"], "backend": "lightgbm"},
        }
        stamp_tree_fitted_at(report)
        self.assertTrue(report.get("fitted_at"))
        self.assertEqual(
            report["tree_return_model"].get("fitted_at"), report["fitted_at"]
        )
        first = report["fitted_at"]
        stamp_tree_fitted_at(report)
        self.assertEqual(report["fitted_at"], first)

if __name__ == "__main__":
    unittest.main()
