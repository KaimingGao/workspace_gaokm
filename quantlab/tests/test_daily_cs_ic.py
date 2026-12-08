"""日频截面 IC（对齐 Qlib）单测。"""

from __future__ import annotations

import unittest


class TestDailyCsIc(unittest.TestCase):
    def test_mean_daily_pearson_and_rank(self):
        from core.research.daily_cs_ic import summarize_daily_cs_ic

        # Day1: perfect rank; Day2: reverse rank → mean ~ 0
        preds = [3.0, 2.0, 1.0, 1.0, 2.0, 3.0]
        ys = [3.0, 2.0, 1.0, 3.0, 2.0, 1.0]
        metas = [
            {"date": "2026-09-01", "code": "a"},
            {"date": "2026-09-01", "code": "b"},
            {"date": "2026-09-01", "code": "c"},
            {"date": "2026-09-02", "code": "a"},
            {"date": "2026-09-02", "code": "b"},
            {"date": "2026-09-02", "code": "c"},
        ]
        # Need ≥3 days for agg; pad day3 with mid correlation
        preds += [1.0, 2.0, 3.0]
        ys += [1.0, 2.5, 2.0]
        metas += [
            {"date": "2026-09-03", "code": "a"},
            {"date": "2026-09-03", "code": "b"},
            {"date": "2026-09-03", "code": "c"},
        ]
        out = summarize_daily_cs_ic(preds, ys, metas, min_names=3)
        self.assertTrue(out["ok"])
        self.assertEqual(out["cs_align"], "qlib_sigana")
        self.assertEqual(out["cs_day_count"], 3)
        self.assertIsNotNone(out["cs_ic"])
        self.assertIsNotNone(out["cs_rank_ic"])
        # day1=+1, day2=-1 → pull mean toward 0; day3 weak positive
        self.assertLess(abs(float(out["cs_ic"])), 0.6)

    def test_tau_sections_dedupe_stock(self):
        from core.research.daily_cs_ic import summarize_daily_cs_ic

        preds = []
        ys = []
        metas = []
        for day in ("2026-09-01", "2026-09-02", "2026-09-03"):
            for tau in ("09:30", "10:00"):
                for i, code in enumerate(("a", "b", "c", "d", "e")):
                    preds.append(float(i))
                    ys.append(float(i))
                    metas.append({"date": day, "tau": tau, "code": code})
        out = summarize_daily_cs_ic(preds, ys, metas, min_names=5)
        self.assertTrue(out["ok"])
        # 3 days × 2 tau = 6 sections
        self.assertEqual(out["cs_day_count"], 6)
        self.assertAlmostEqual(float(out["cs_ic"]), 1.0, places=3)
        self.assertAlmostEqual(float(out["cs_rank_ic"]), 1.0, places=3)

    def test_attach_marks_chrono(self):
        from core.research.daily_cs_ic import attach_daily_cs_ic

        oos = {"ic": 0.12}
        preds = [1.0, 2.0, 3.0, 1.0, 2.0, 3.0, 1.0, 2.0, 3.0]
        ys = [1.0, 2.0, 3.0, 1.0, 2.0, 3.0, 1.0, 2.0, 3.0]
        metas = []
        for d in ("2026-09-01", "2026-09-02", "2026-09-03"):
            for code in ("a", "b", "c"):
                metas.append({"date": d, "code": code})
        attach_daily_cs_ic(oos, preds, ys, metas, min_names=3)
        self.assertEqual(oos.get("ic_kind"), "chrono_pearson")
        self.assertFalse(oos.get("is_primary_ic"))
        self.assertEqual(oos.get("cs_ic_kind"), "cs_pearson")
        self.assertAlmostEqual(float(oos["cs_ic"]), 1.0, places=3)
        self.assertTrue(oos.get("cs_proxy_ok"))
        self.assertAlmostEqual(float(oos["cs_top_mean_y"]), 3.0, places=3)
        self.assertAlmostEqual(float(oos["cs_bot_mean_y"]), 1.0, places=3)
        self.assertAlmostEqual(float(oos["cs_ls_mean_y"]), 2.0, places=3)
        self.assertAlmostEqual(float(oos["cs_top_gt0_ratio"]), 1.0, places=3)

    def test_quantile_proxy_flags_bad_topk(self):
        """弱正 Rank IC 也可能头部实现为负——proxy 应抓住。"""
        from core.research.daily_cs_ic import summarize_cs_quantile_proxy

        preds = []
        ys = []
        metas = []
        # 每日：高 ŷ → 低 y（反选）
        for day in ("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"):
            for i, code in enumerate(("a", "b", "c", "d", "e", "f", "g", "h", "i", "j")):
                preds.append(float(i))
                ys.append(float(-i))
                metas.append({"date": day, "code": code})
        out = summarize_cs_quantile_proxy(preds, ys, metas, top_frac=0.1, min_names=5)
        self.assertTrue(out["ok"])
        self.assertLess(float(out["cs_top_mean_y"]), 0.0)
        self.assertGreater(float(out["cs_bot_mean_y"]), float(out["cs_top_mean_y"]))
        self.assertLess(float(out["cs_ls_mean_y"]), 0.0)
        self.assertEqual(float(out["cs_top_gt0_ratio"]), 0.0)
        self.assertEqual(float(out.get("cs_ls_win_ratio")), 0.0)
        self.assertLess(float(out.get("cs_decile_monotonicity")), -0.9)

    def test_decile_ls_t_stat_with_variation(self):
        from core.research.daily_cs_ic import summarize_cs_quantile_proxy

        preds = []
        ys = []
        metas = []
        # 每日头尾价差都为正但有波动 → t 值可计算
        for j, day in enumerate(("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04")):
            for i, code in enumerate("abcdefghij"):
                preds.append(float(i))
                ys.append(float(i) * (1.0 + 0.1 * j))
                metas.append({"date": day, "code": code})
        out = summarize_cs_quantile_proxy(preds, ys, metas, top_frac=0.2, min_names=5)
        self.assertIsNotNone(out.get("cs_ls_t_stat"))
        self.assertGreater(float(out["cs_ls_t_stat"]), 0.0)
        self.assertGreater(float(out.get("cs_decile_monotonicity")), 0.5)

    def test_scale_aware_deadband_for_shrunk_regression_preds(self):
        """强正则后 |ŷ| 整体 <0.5，固定死区会返回 None；自适应死区应可算。"""
        from core.research.yhat_transformer.metrics import (
            scale_aware_deadband,
            sign_hit,
        )

        preds = [0.01, -0.02, 0.03, -0.015, 0.005, -0.025]
        ys = [0.5, -0.4, 0.3, -0.2, 0.1, -0.1]
        self.assertIsNone(sign_hit(preds, ys, deadband=0.5))
        band = scale_aware_deadband(preds, 0.5)
        self.assertGreater(band, 0.0)
        self.assertLess(band, 0.5)
        self.assertIsNotNone(sign_hit(preds, ys, deadband=band))

    def test_regression_oos_metrics(self):
        from core.research.daily_cs_ic import summarize_regression_oos

        preds = [1.0, 2.0, 3.0, 4.0, 5.0]
        ys = [1.0, 2.0, 3.0, 4.0, 5.0]
        out = summarize_regression_oos(preds, ys)
        self.assertEqual(out["oos_metric_n"], 5)
        self.assertAlmostEqual(float(out["oos_mse"]), 0.0)
        self.assertAlmostEqual(float(out["oos_mae"]), 0.0)
        self.assertAlmostEqual(float(out["oos_r2"]), 1.0)

        flat = summarize_regression_oos(preds, [2.0] * 5)
        self.assertIsNone(flat["oos_r2"])

    def test_attach_regression_metrics(self):
        from core.research.daily_cs_ic import attach_daily_cs_ic

        oos = {}
        preds = [1.0, 2.0, 3.0] * 3
        ys = [1.0, 2.0, 3.0] * 3
        metas = [
            {"date": d, "code": c}
            for d in ("2026-09-01", "2026-09-02", "2026-09-03")
            for c in ("a", "b", "c")
        ]
        attach_daily_cs_ic(
            oos, preds, ys, metas, min_names=3, regression=True,
            y_unit="cross_section_z",
        )
        self.assertEqual(oos.get("oos_metric_unit"), "cross_section_z")
        self.assertAlmostEqual(float(oos["oos_mse"]), 0.0)
        self.assertAlmostEqual(float(oos["oos_r2"]), 1.0)

if __name__ == "__main__":
    unittest.main()
