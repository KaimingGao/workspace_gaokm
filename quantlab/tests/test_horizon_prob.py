"""τ 后窗口概率头：logistic Ridge、p_agree、闸迁移。"""

from __future__ import annotations

import unittest


class HorizonProbHelpersTests(unittest.TestCase):
    def test_p_agree_folds_direction(self):
        from core.research.horizon_prob import horizon_band_agree, p_agree, p_up_vote

        self.assertAlmostEqual(p_agree("buy_then_sell", 0.7), 0.7)
        self.assertAlmostEqual(p_agree("sell_then_buy", 0.7), 0.3)
        self.assertTrue(horizon_band_agree("buy_then_sell", 0.7))
        self.assertFalse(horizon_band_agree("sell_then_buy", 0.7))
        self.assertTrue(horizon_band_agree("sell_then_buy", 0.3))
        self.assertIsNone(p_agree(None, 0.7))
        self.assertEqual(p_up_vote(0.7, midpoint=0.5), 1)
        self.assertEqual(p_up_vote(0.3, midpoint=0.5), -1)
        self.assertIsNone(p_up_vote(0.5, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.52, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.48, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.51, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.49, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.521, midpoint=0.5))
        self.assertIsNone(p_up_vote(0.479, midpoint=0.5))
        self.assertEqual(p_up_vote(0.521, margin_pp=2, midpoint=0.5), 1)
        self.assertEqual(p_up_vote(0.479, margin_pp=2, midpoint=0.5), -1)
        self.assertEqual(p_up_vote(0.51, margin_pp=0, midpoint=0.5), 1)
        self.assertEqual(p_up_vote(0.49, margin_pp=0, midpoint=0.5), -1)
        self.assertIsNone(p_up_vote(0.54, margin_pp=5, midpoint=0.5))
        self.assertEqual(p_up_vote(0.56, margin_pp=5, midpoint=0.5), 1)
        # 默认中位点 50%
        self.assertIsNone(p_up_vote(0.53))
        self.assertEqual(p_up_vote(0.56), 1)
        self.assertEqual(p_up_vote(0.40), -1)
        self.assertIsNone(p_up_vote(0.47))
        self.assertIsNone(p_up_vote(0.50))
        self.assertEqual(p_up_vote(0.53, midpoint=47), 1)

    def test_resolve_lgb_num_threads_clamps(self):
        from core.research.horizon_lgb import resolve_lgb_num_threads

        self.assertEqual(resolve_lgb_num_threads(4), 4)
        self.assertEqual(resolve_lgb_num_threads(0), 1)
        self.assertEqual(resolve_lgb_num_threads(-3), 1)
        self.assertEqual(resolve_lgb_num_threads(100), 32)
        self.assertGreaterEqual(resolve_lgb_num_threads(None), 1)

    def test_stamp_horizon_explain_adds_p_up(self):
        from core.research.horizon_prob import sigmoid, stamp_horizon_explain

        expl = stamp_horizon_explain(
            {"intercept": -0.12, "total": -0.248, "terms": []},
            head="t30",
            model_doc={"model_role": "live"},
        )
        self.assertEqual(expl.get("head"), "t30")
        self.assertEqual(expl.get("head_kind"), "prob")
        self.assertEqual(expl.get("model_role"), "live")
        self.assertAlmostEqual(float(expl.get("logit")), -0.248, places=6)
        self.assertAlmostEqual(float(expl.get("p_up")), sigmoid(-0.248), places=6)
        self.assertAlmostEqual(float(expl.get("p_up")), 0.4383, places=3)

    def test_vote_margin_clamps_and_ignores_greek_alias(self):
        from core.t0.config import load_t0_rules

        self.assertAlmostEqual(float(load_t0_rules({})["y_tw_vote_margin"]), 5.0)
        self.assertAlmostEqual(float(load_t0_rules({"y_tw_vote_margin": 25})["y_tw_vote_margin"]), 20.0)
        ignored = load_t0_rules({"y_τw_vote_margin": 3.5})
        self.assertAlmostEqual(float(ignored["y_tw_vote_margin"]), 5.0)
    def test_oos_prob_pack_by_day_and_tau_auc(self):
        """相对标签下：池化 AUC 之外要能看到按日 / 按钟 AUC 与日频截面 IC。"""
        from core.research.horizon_prob import oos_prob_pack

        preds, ys, metas = [], [], []
        for day in ("2026-12-01", "2026-12-02"):
            for tau in ("09:35", "09:40"):
                for i in range(40):
                    up = i % 2 == 0
                    ys.append(0.01 if up else -0.01)
                    preds.append(0.8 if up else 0.2)
                    metas.append({"date": day, "tau": tau, "stock_code": f"{i:06d}"})

        out = oos_prob_pack(preds, ys, metas)

        self.assertAlmostEqual(float(out["auc"]), 1.0)
        self.assertEqual(set(out["by_day"]), {"2026-12-01", "2026-12-02"})
        self.assertEqual(out["by_day"]["2026-12-01"]["n"], 80)
        self.assertAlmostEqual(float(out["n_auc_days"]), 2)
        self.assertAlmostEqual(float(out["auc_day_min"]), 1.0)
        self.assertAlmostEqual(float(out["auc_day_max"]), 1.0)
        self.assertAlmostEqual(float(out["auc_day_mean"]), 1.0)
        self.assertAlmostEqual(float(out["n_auc_taus"]), 2)
        self.assertAlmostEqual(float(out["auc_tau_min"]), 1.0)
        self.assertAlmostEqual(float(out["by_tau"]["09:35"]["auc"]), 1.0)
        self.assertAlmostEqual(float(out["cs_ic"]), 1.0)
        self.assertAlmostEqual(float(out["cs_rank_ic"]), 1.0)

    def test_oos_prob_pack_skips_buckets_without_date(self):
        from core.research.horizon_prob import oos_prob_pack

        preds = [0.8, 0.2, 0.7, 0.3] * 10
        ys = [0.01, -0.01, 0.01, -0.01] * 10
        metas = [{"tau": "09:35", "stock_code": f"{i:06d}"} for i in range(40)]

        out = oos_prob_pack(preds, ys, metas)

        self.assertEqual(out["by_day"], {})
        self.assertIsNone(out["auc_day_mean"])
        self.assertIsNone(out["cs_rank_ic"])
        self.assertAlmostEqual(float(out["n_auc_taus"]), 1)
        self.assertAlmostEqual(float(out["auc_tau_mean"]), 1.0)

    def test_slim_price_meta_keeps_date(self):
        from core.research.horizon_l1 import slim_price_meta

        out = slim_price_meta(
            {"date": "2026-12-01", "tau": "09:35", "price_tau": 10.0, "close": 10.1}
        )
        self.assertEqual(out.get("date"), "2026-12-01")
        self.assertEqual(out.get("tau"), "09:35")
        self.assertNotIn("date", slim_price_meta({"tau": "09:35"}))


