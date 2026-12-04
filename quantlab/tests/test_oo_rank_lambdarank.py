"""ŷ_oo_rank LambdaMART 截面名次测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import numpy as np

from tests.conftest import _has_lightgbm
from tests.conftest import _pack_cross_section_day as _pack_day


def _l2_as_batch_cs(x, names, groups, **_kw):
    """单测无真实 Cube 时：用批内截面 z 冒充 L2（合成日=全宇宙）。"""
    from core.research.feature_standardize import cross_section_zscore_matrix

    z = cross_section_zscore_matrix(x, groups)
    z = np.asarray(z)
    return np.where(np.isfinite(z), z, np.array(0, dtype=z.dtype)), {"ok": True}


def _patch_rank_l2_as_batch():
    """冒充全池 L2：批内截面 z + 全日有 Cube（与 ŷ_oo align 同测径）。"""
    from contextlib import contextmanager

    def _all_days_have_cube(groups, **_kw):
        n = len(groups or [])
        return np.ones(n, dtype=bool), []

    @contextmanager
    def _ctx():
        with patch(
            "core.research.materialize.cube_z.apply_day_cube_mu_sigma_matrix",
            side_effect=_l2_as_batch_cs,
        ), patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            side_effect=_all_days_have_cube,
        ):
            yield

    return _ctx()


def _synth_days(n_days: int = 40, n_names: int = 24, seed: int = 0):
    """特征与 y 正相关的合成截面日。"""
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

class TestOoRankUniverse(unittest.TestCase):
    def test_resolve_full_watching(self):
        from core.research.oo_rank_panel import resolve_oo_rank_universe

        with patch(
            "core.watching.store.read_watching",
            return_value={"watchlist": [f"{i:06d}" for i in range(12)]},
        ):
            out = resolve_oo_rank_universe()
        self.assertTrue(out.get("success"), out)
        self.assertEqual(out.get("universe_source"), "watching")
        self.assertEqual(len(out.get("codes") or []), 12)

    def test_resolve_rank_fit_plan_rejects_train_tiers(self):
        from core.research.oo_rank_panel import resolve_rank_fit_plan

        out = resolve_rank_fit_plan(watching_limit=100, train_tiers=["A"])
        self.assertFalse(out.get("success"), out)
        self.assertIn("训练档已下线", str(out.get("error") or ""))

    def test_resolve_rank_fit_plan_pool_only(self):
        from core.research.oo_rank_panel import resolve_rank_fit_plan

        with patch(
            "core.watching.store.read_watching",
            return_value={"watchlist": [f"{i:06d}" for i in range(12)]},
        ):
            out = resolve_rank_fit_plan(watching_limit=100, train_tiers=None)
        self.assertTrue(out.get("success"), out)
        self.assertIsNone(out.get("train_codes"))
        self.assertEqual(out.get("train_universe"), "pool")
        self.assertEqual(out.get("train_universe_tiers") or [], [])

class TestOoRankCompactPanel(unittest.TestCase):
    def test_group_day_matrices_keeps_views_no_xs(self):
        from core.research.oo_rank_panel import group_day_matrices

        X = np.arange(16, dtype=np.float64).reshape(8, 2)
        y = np.asarray([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
        dates = ["2024-01-02"] * 4 + ["2024-01-03"] * 4
        codes = ["a", "b", "c", "d", "a", "b", "c", "d"]
        days = group_day_matrices(X, y, ["f0", "f1"], dates, codes, min_names=4)
        self.assertEqual(len(days), 2)
        self.assertNotIn("xs", days[0])
        self.assertEqual(days[0]["X"].shape, (4, 2))
        self.assertEqual(list(days[0]["codes"]), ["a", "b", "c", "d"])
        self.assertEqual(days[1]["date"], "2024-01-03")

class TestOoRankNdcg(unittest.TestCase):
    def test_ndcg_perfect_ranking_equals_one(self):
        from core.research.oo_rank_lambdarank import _ndcg_at_k

        ys = [float(i) for i in range(20)]
        pred = list(ys)  # 预测与真实同序
        nd = _ndcg_at_k(pred, ys, k=10)
        self.assertIsNotNone(nd)
        self.assertAlmostEqual(nd, 1.0, places=4)

    def test_ndcg_reverse_ranking_low(self):
        from core.research.oo_rank_lambdarank import _ndcg_at_k

        ys = [float(i) for i in range(20)]
        pred = [-y for y in ys]  # 完全反序
        nd = _ndcg_at_k(pred, ys, k=10)
        self.assertIsNotNone(nd)
        self.assertLess(nd, 0.5)

    def test_ndcg_returns_none_for_too_few(self):
        from core.research.oo_rank_lambdarank import _ndcg_at_k

        self.assertIsNone(_ndcg_at_k([1.0], [1.0], k=10))

class TestNanLabelRank(unittest.TestCase):
    def test_slice_drops_nan_before_rank(self):
        from core.research.oo_rank_lambdarank import (
            _rank_labels,
            _slice_finite_label_rows,
        )

        ys = [1.0, float("nan"), -2.0, 0.5, 3.0]
        Z = np.arange(10, dtype=np.float64).reshape(5, 2)
        kept_y, kept_z, n_drop = _slice_finite_label_rows(ys, Z)
        self.assertEqual(n_drop, 1)
        self.assertEqual(kept_y, [1.0, -2.0, 0.5, 3.0])
        self.assertEqual(kept_z.shape, (4, 2))
        # 稠密名次 0..n-1（高 ys = 高 label）
        self.assertEqual(_rank_labels(kept_y), [2, 0, 1, 3])

        short_y, short_z, short_drop = _slice_finite_label_rows(
            [1.0, float("nan"), -2.0, 0.5],
            np.arange(8, dtype=np.float64).reshape(4, 2),
        )
        self.assertEqual(short_drop, 1)
        self.assertEqual(len(short_y), 3)
        self.assertEqual(max(_rank_labels(short_y)), 2)
        dirty_y, dirty_z, dirty_drop = _slice_finite_label_rows(
            [1.0, None, -2.0, 0.5, "bad"],
            np.arange(10, dtype=np.float64).reshape(5, 2),
        )
        self.assertEqual(dirty_drop, 2)
        self.assertEqual(dirty_y, [1.0, -2.0, 0.5])
        self.assertEqual(dirty_z.shape, (3, 2))
        mismatch_y, _, mismatch_drop = _slice_finite_label_rows(
            [1.0, 2.0], np.ones((1, 2))
        )
        self.assertEqual(mismatch_y, [])
        self.assertEqual(mismatch_drop, 2)

    def test_oos_skips_nan_day_and_matches_finite_ndcg(self):
        from core.research.oo_rank_lambdarank import _ndcg_at_k, _oos_day_metrics

        def _day(date_s, ys, preds):
            return {"date": date_s, "ys": ys, "preds": preds}

        clean = [
            _day(f"2024-01-0{i + 2}", [float(k) for k in range(6)], [float(k) for k in range(6)])
            for i in range(4)
        ]
        nan_day = _day("2024-01-08", [float("nan")] * 6, [float(k) for k in range(6)])
        mixed_ys = [1.0, float("nan"), -2.0, 0.5, 3.0, 4.0, float("nan")]
        mixed_preds = [0.0, 99.0, 1.0, 2.0, 3.0, 4.0, 100.0]

        def _scores(day, _fit):
            return list(day["preds"]), [float(v) for v in day["ys"]]

        with patch(
            "core.research.oo_rank_lambdarank._day_scores", side_effect=_scores
        ):
            out = _oos_day_metrics(clean + [nan_day], {}, topk_track=3, ndcg_k=3)
            mixed = _oos_day_metrics(
                [_day("2024-01-09", mixed_ys, mixed_preds)],
                {},
                topk_track=3,
                ndcg_k=3,
            )
        self.assertEqual(out["n_days"], 4)
        self.assertEqual(out["cs_ic"], 1.0)
        self.assertTrue(np.isfinite(out["topk_mean_y_oo"]))
        expect = _ndcg_at_k([0.0, 1.0, 2.0, 3.0, 4.0], [1.0, -2.0, 0.5, 3.0, 4.0], k=3)
        self.assertAlmostEqual(mixed["ndcg_at_k"], expect, places=4)
        self.assertTrue(np.isfinite(mixed["topk_mean_y_oo"]))

    def test_oos_gate_lift_prefers_top_ranks(self):
        from core.research.oo_rank_lambdarank import (
            _gate_day_stats,
            _oos_day_metrics,
            _robust_series_mean,
        )

        # 预测序与收益同序：gate 应显著正 lift
        ys = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
        preds = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
        g = _gate_day_stats(preds, ys, gate_n=3)
        self.assertIsNotNone(g)
        self.assertEqual(g["pass_n"], 2.0)  # rank < 3 → top 2
        self.assertGreater(g["lift"], 0.0)
        # 预测反序：gate lift 应为负
        g_bad = _gate_day_stats(list(reversed(preds)), ys, gate_n=3)
        self.assertIsNotNone(g_bad)
        self.assertLess(g_bad["lift"], 0.0)
        # 截面不足 N：跳过（避免全员通过）
        self.assertIsNone(_gate_day_stats(preds, ys, gate_n=7))
        # 极端日 winsor：10 点 × 0.1 → 两端各裁 1，均值回到中段
        self.assertEqual(
            _robust_series_mean(
                [100.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, -100.0],
                min_days=3,
                winsor=0.1,
            ),
            1.0,
        )

        def _scores(day, _fit):
            return list(day["preds"]), [float(v) for v in day["ys"]]

        days = [
            {
                "date": f"2024-02-0{i + 1}",
                "ys": ys,
                "preds": preds,
                "codes": [f"c{j}" for j in range(6)],
            }
            for i in range(3)
        ]
        with patch(
            "core.research.oo_rank_lambdarank._day_scores", side_effect=_scores
        ):
            out = _oos_day_metrics(
                days, {}, topk_track=3, ndcg_k=3, gate_n=3, gate_strong_n=5
            )
        self.assertEqual(out["gate_n"], 3)
        self.assertEqual(out["gate_strong_n"], 5)
        self.assertIsNotNone(out["gate_lift"])
        self.assertGreater(out["gate_lift"], 0.0)
        self.assertEqual(out["gate_day_count"], 3)
        self.assertAlmostEqual(out["gate_pass_n"], 2.0, places=4)
        self.assertIsNotNone(out["gate_strong_lift"])
        # 不足 min_days → Gate 不出
        with patch(
            "core.research.oo_rank_lambdarank._day_scores", side_effect=_scores
        ):
            thin = _oos_day_metrics(
                days[:2], {}, topk_track=3, ndcg_k=3, gate_n=3, gate_strong_n=5
            )
        self.assertIsNone(thin.get("gate_lift"))
        self.assertEqual(thin.get("gate_day_count"), 2)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_drops_nan_labels(self):
        from core.research.oo_rank_lambdarank import fit_lambdarank

        days = _synth_days(n_days=6, n_names=5, seed=1)
        for day in days:
            day["ys"][-1] = float("nan")
        short = _synth_days(n_days=1, n_names=4, seed=2)
        short[0]["ys"][1] = float("nan")
        short[0]["date"] = "2024-06-03"
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days + short,
                n_estimators=5,
                max_depth=2,
                min_child_samples=1,
                subsample=1.0,
            )
        self.assertTrue(fit.get("success"), fit)
        self.assertEqual(fit.get("n_groups"), 6)
        self.assertEqual(fit.get("sample_count"), 24)
        self.assertEqual(fit.get("n_rank_rows_dropped"), 7)

def _synth_varying_pool_days(seed: int = 0):
    """每日池大小不一（22~55），专门复现 LightGBM LambdaMART label 映射 bug。

    旧版默认 label_gain=[0,1,3,...,2^30-1] 仅 31 项，label>=31 即抛
    "Label X is not less than the number of label mappings (31)"。
    """
    pool_sizes = [31, 41, 55, 33, 28, 47, 39, 50, 22, 44,
                  36, 52, 30, 25, 49, 38, 42, 29, 35, 46]
    days = []
    day = date(2024, 1, 2)
    for n in pool_sizes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        xs, ys, codes = [], [], []
        for i in range(n):
            sig = (i - (n - 1) / 2.0) / float(n)
            noise = (((i + 1) * (seed + 3) * 17) % 11) / 100.0 - 0.05
            ys.append(sig * 8.0 + noise * 3.0)
            xs.append({
                "mom3": 50.0 + sig * 40.0,
                "volume_ratio": 50.0 + sig * 20.0,
            })
            codes.append(f"{i:04d}")
        days.append(_pack_day(day.isoformat(), codes, xs, ys))
        day += timedelta(days=1)
    return days

class TestRankLabels(unittest.TestCase):
    def test_rank_labels_dense(self):
        from core.research.oo_rank_lambdarank import _rank_labels

        # 600 只：稠密名次 0..599；最差=0、最好=599
        ys = [float(i) for i in range(600)]
        labels = _rank_labels(ys)
        self.assertEqual(len(labels), 600)
        self.assertEqual(min(labels), 0)
        self.assertEqual(max(labels), 599)
        self.assertEqual(len(set(labels)), 600)
        self.assertEqual(labels[0], 0)  # 最小 y
        self.assertEqual(labels[-1], 599)  # 最大 y
        self.assertEqual(_rank_labels(ys[:5]), [0, 1, 2, 3, 4])

    def test_scrub_rank_label_meta_drops_legacy_bucket_keys(self):
        from core.research.oo_rank_lambdarank import _scrub_rank_label_meta

        raw = {
            "n_dense_labels": 40,
            "n_relevance_buckets": 100,
            "label_gain_mode": "linear_buckets",
            "return_model": {
                "booster_b64": "x",
                "n_relevance_buckets": 100,
                "label_gain_mode": "linear_buckets",
                "n_dense_labels": 40,
            },
            "backends": {
                "lambdarank": {
                    "return_model": {
                        "n_relevance_buckets": 100,
                        "label_gain_mode": "linear_dense",
                    }
                }
            },
        }
        cleaned = _scrub_rank_label_meta(raw)
        self.assertEqual(cleaned.get("n_dense_labels"), 40)
        self.assertNotIn("n_relevance_buckets", cleaned)
        self.assertNotIn("label_gain_mode", cleaned)
        rm = cleaned["return_model"]
        self.assertEqual(rm.get("n_dense_labels"), 40)
        self.assertNotIn("n_relevance_buckets", rm)
        self.assertNotIn("label_gain_mode", rm)
        be_rm = cleaned["backends"]["lambdarank"]["return_model"]
        self.assertNotIn("n_relevance_buckets", be_rm)
        self.assertNotIn("label_gain_mode", be_rm)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_stamps_n_dense_labels(self):
        from core.research.oo_rank_lambdarank import fit_lambdarank

        days = _synth_days(8, 24)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=5,
                max_depth=2,
                min_child_samples=1,
                subsample=1.0,
            )
        self.assertTrue(fit.get("success"), fit)
        self.assertEqual(fit.get("n_dense_labels"), 24)
        self.assertNotIn("n_relevance_buckets", fit)
        self.assertNotIn("label_gain_mode", fit)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_lambdarank_twice_is_bit_identical(self):
        """多线程下两次拟合须 bit 一致，否则滚动回测同窗会对不齐。"""
        from core.research.oo_rank_lambdarank import (
            _predict_oo_rank_matrix,
            fit_lambdarank,
        )

        days = _synth_days(12, 20, seed=7)
        kw = dict(
            n_estimators=12,
            max_depth=3,
            min_child_samples=2,
            subsample=0.8,
            colsample_bytree=0.8,
        )
        with _patch_rank_l2_as_batch(), patch(
            "core.research.oo_rank_lambdarank.lambdarank_num_threads",
            return_value=4,
        ):
            a = fit_lambdarank(days, **kw)
            b = fit_lambdarank(days, **kw)
            self.assertTrue(a.get("success"), a)
            self.assertTrue(b.get("success"), b)
            self.assertEqual(a.get("booster_b64"), b.get("booster_b64"))
            for day in days[-3:]:
                pa = np.asarray(_predict_oo_rank_matrix(a, day), dtype=np.float64)
                pb = np.asarray(_predict_oo_rank_matrix(b, day), dtype=np.float64)
                self.assertEqual(pa.shape, pb.shape)
                self.assertTrue(np.isfinite(pa).all(), day.get("date"))
                self.assertTrue(np.array_equal(pa, pb), day.get("date"))

    def test_z_clip_and_robust_defaults(self):
        from core.research.oo_rank_lambdarank import (
            LAMBDARANK_L2,
            LAMBDARANK_MIN_CHILD_SAMPLES,
            LAMBDARANK_TRUNCATION_LEVEL,
            LAMBDARANK_Z_CLIP,
            _apply_z_clip,
            _resolve_z_clip,
        )

        self.assertEqual(LAMBDARANK_TRUNCATION_LEVEL, 30)
        self.assertEqual(LAMBDARANK_Z_CLIP, 3.0)
        self.assertGreaterEqual(LAMBDARANK_MIN_CHILD_SAMPLES, 40)
        self.assertGreaterEqual(LAMBDARANK_L2, 3.0)
        z = np.asarray([[10.0, -8.0], [1.0, 0.0]], dtype=np.float64)
        clipped = _apply_z_clip(z, 3.0)
        self.assertTrue(np.allclose(clipped, [[3.0, -3.0], [1.0, 0.0]]))
        self.assertEqual(_resolve_z_clip({"z_clip": 3.0}), 3.0)
        # 旧包无字段 → 推理不裁，避免与旧训分布错位
        self.assertEqual(_resolve_z_clip({}, default=0.0), 0.0)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_stamps_truncation_and_z_clip(self):
        from core.research.oo_rank_lambdarank import (
            LAMBDARANK_TRUNCATION_LEVEL,
            fit_lambdarank,
        )

        days = _synth_days(8, 24)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=5,
                max_depth=2,
                min_child_samples=1,
                subsample=1.0,
                z_clip=3.0,
            )
        self.assertTrue(fit.get("success"), fit)
        self.assertEqual(fit.get("lambdarank_truncation_level"), LAMBDARANK_TRUNCATION_LEVEL)
        self.assertEqual(fit.get("z_clip"), 3.0)


class TestOoRankVaryingPool(unittest.TestCase):
    """回归测试：日池大小不齐时 LambdaMART 不应崩在 label 映射。"""

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_lambdarank_varying_pool_sizes(self):
        from core.research.oo_rank_lambdarank import fit_lambdarank

        days = _synth_varying_pool_days()
        max_label = max(len(d["ys"]) for d in days) - 1
        self.assertGreater(max_label, 31, "测试前提：必须复现 label>=31")
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=40,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
        self.assertTrue(fit.get("success"), fit)
        self.assertEqual(fit.get("n_groups"), len(days))
        # 稠密：n_dense_labels = 最大日池 size（y_max+1）
        self.assertEqual(fit.get("n_dense_labels"), max(len(d["ys"]) for d in days))
        self.assertNotIn("n_relevance_buckets", fit)
        self.assertNotIn("label_gain_mode", fit)
        self.assertNotIn("n_pair_days", fit)

class TestOoRankRidgeBaseline(unittest.TestCase):
    def test_oos_scores_ridge_coefficients(self):
        from core.research.oo_rank_lambdarank import _fit_ridge_baseline, _oos_day_metrics

        days = _synth_days(12, 8)
        names = ["mom3", "volume_ratio", "vol_penalty_score"]
        with _patch_rank_l2_as_batch():
            ridge = _fit_ridge_baseline(days[:8], feature_names=names, ridge_lambda=1.0)
            self.assertTrue(ridge.get("success"), ridge)
            metrics = _oos_day_metrics(days[8:], ridge, topk_track=3, ndcg_k=3)
        self.assertGreater(int(metrics.get("n_days") or 0), 0, metrics)
        self.assertIsNotNone(metrics.get("spearman"))
        self.assertIsNotNone(metrics.get("cs_ic"))
        self.assertIsNotNone(metrics.get("cs_icir"))
        self.assertGreaterEqual(int(metrics.get("cs_ic_day_count") or 0), 3)
        self.assertIsNotNone(metrics.get("ndcg_at_k"))
        self.assertIsNotNone(metrics.get("topk_overlap"))
        self.assertIsNotNone(metrics.get("topk_mean_y_oo"))

    def test_select_oo_rank_backend_fixed_lambdarank(self):
        from core.research.oo_rank_lambdarank import select_oo_rank_backend

        self.assertEqual(select_oo_rank_backend(), "lambdarank")
        # 旧签名仍可调用（忽略 OOS 参数）
        self.assertEqual(
            select_oo_rank_backend(
                {"ndcg_at_k": 0.4}, {"ndcg_at_k": 0.7, "success": True}
            ),
            "lambdarank",
        )

class TestOoRankFit(unittest.TestCase):
    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_report_lambdarank_only(self):
        from core.research.oo_rank_lambdarank import (
            compare_oo_rank_shadow_track,
            fit_oo_rank_report,
        )

        days = _synth_days(45, 24)

        def _fake_panels(*_a, **_k):
            return days

        with patch(
            "core.research.oo_rank_panel.build_oo_rank_day_panels",
            side_effect=_fake_panels,
        ), _patch_rank_l2_as_batch():
            stock_bars = [{"code": "000001", "bars": [{"date": d["date"]} for d in days]}]
            report = fit_oo_rank_report(
                stock_bars,
                holdout_trading_days=8,
                topk_track=5,
                ndcg_k=5,
                persist=False,
            )
        self.assertTrue(report.get("success"), report)
        self.assertEqual(report.get("schema"), "oo_rank_v1")
        self.assertEqual(report.get("backend"), "lambdarank")
        self.assertEqual(report.get("recommended_backend"), "lambdarank")
        self.assertIn("lambdarank", (report.get("backends") or {}))
        self.assertNotIn("ridge", (report.get("backends") or {}))
        self.assertIn("oo_rank", (report.get("oos") or {}))
        self.assertNotIn("ridge_oo_baseline", (report.get("oos") or {}))
        oos_rank = (report.get("oos") or {}).get("oo_rank") or {}
        self.assertIn("ndcg_at_k", oos_rank)
        self.assertEqual(oos_rank.get("ndcg_k"), 5)
        self.assertIn("gate_lift", oos_rank)
        self.assertNotIn("shadow_track", report)
        model = report.get("return_model") or {}
        self.assertNotIn("shadow_only", model)
        self.assertEqual(model.get("model_role"), "research")
        self.assertEqual(model.get("backend"), "lambdarank")
        self.assertTrue(report.get("fitted_at"))
        self.assertEqual(model.get("fitted_at"), report.get("fitted_at"))
        self.assertEqual(float(model.get("intercept") or 0), 0.0)
        self.assertTrue(model.get("booster_b64"))

        with patch(
            "core.research.oo_rank_panel.build_oo_rank_day_panels",
            side_effect=_fake_panels,
        ), _patch_rank_l2_as_batch():
            track = compare_oo_rank_shadow_track(
                stock_bars,
                holdout_trading_days=8,
                topk_track=5,
                ndcg_k=5,
            )
        self.assertTrue(track.get("success"), track)
        oos_rank_gate = (track.get("oos") or {}).get("oo_rank") or {}
        self.assertIn("gate_lift", oos_rank_gate)
        self.assertIn("gate_mean_y", oos_rank_gate)
        self.assertNotIn("delta_gate_lift", track)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_apply_and_aux_passthrough(self):
        from core.paper.rebalance.rank_lots import AUX_YHAT_KEYS, aux_yhat_fields
        from core.research.oo_rank_lambdarank import (
            apply_oo_rank_scores,
            fit_lambdarank,
        )

        self.assertIn("y_oo_rank", AUX_YHAT_KEYS)
        days = _synth_days(20, 16)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=40,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
        self.assertTrue(fit.get("success"), fit)
        item = {
            "stock_code": "000001",
            "sub_scores": {
                "mom3": 70.0,
                "volume_ratio": 60.0,
                "vol_penalty_score": 40.0,
            },
        }
        with _patch_rank_l2_as_batch():
            apply_oo_rank_scores([item], fit=fit)
        self.assertEqual(item.get("y_oo_rank"), 1)
        self.assertEqual(item.get("y_oo_rank_n"), 1)
        self.assertIsNotNone(item.get("y_oo_rank_score"))
        expl = item.get("formula_terms_oo_rank") or {}
        self.assertEqual(expl.get("backend"), "lambdarank")
        self.assertEqual(expl.get("model_role"), "tree")
        self.assertIsInstance(expl.get("terms"), list)
        # tip 因子表 stamp gain%（与研究枢纽 coefficients 份额同口径）
        coefs = fit.get("coefficients") or {}
        if coefs:
            gained = [
                t
                for t in (expl.get("terms") or [])
                if isinstance(t, dict) and t.get("gain") is not None
            ]
            self.assertTrue(gained, expl.get("terms"))
            g0 = float(gained[0]["gain"])
            self.assertGreater(g0, 0.0)
            self.assertLessEqual(g0, 100.0)
        extra = aux_yhat_fields(item, include_tau_horizons=False)
        self.assertEqual(extra.get("y_oo_rank"), 1)
        self.assertEqual(extra.get("y_oo_rank_n"), 1)

    def test_assign_oo_rank_day_ranks(self):
        from core.research.oo_rank_lambdarank import assign_oo_rank_day_ranks

        items = [
            {"stock_code": "600002", "y_oo_rank": 0.1},
            {"stock_code": "600000", "y_oo_rank": 1.5},
            {"stock_code": "600001", "y_oo_rank": 1.5},
        ]
        assign_oo_rank_day_ranks(items)
        by = {it["stock_code"]: it for it in items}
        self.assertEqual(by["600000"]["y_oo_rank"], 1)  # 同分 code 更小优先
        self.assertEqual(by["600001"]["y_oo_rank"], 2)
        self.assertEqual(by["600002"]["y_oo_rank"], 3)
        self.assertEqual(by["600000"]["y_oo_rank_n"], 3)
        self.assertAlmostEqual(by["600000"]["y_oo_rank_score"], 1.5)

    def test_legacy_lambdarank_coefficients_only_rejected(self):
        """旧 LambdaMART 无 booster 的线性包不再打分（gain 误当 β 会错）。"""
        from core.research.oo_rank_lambdarank import (
            _resolve_oo_rank_fit,
            predict_oo_rank_from_features,
        )

        legacy = {
            "solver": "lambdarank",
            "coefficients": {"mom3": 0.5, "volume_ratio": 0.2},
            "intercept": 0.0,
        }
        self.assertIsNone(_resolve_oo_rank_fit(fit=legacy))
        self.assertIsNone(
            predict_oo_rank_from_features({"mom3": 70.0}, fit=legacy)
        )

    def test_marked_ridge_backend_scores(self):
        """已标注 backend=ridge 的 oo_rank 包可打分编名次。"""
        from core.research.oo_rank_lambdarank import (
            _resolve_oo_rank_fit,
            apply_oo_rank_scores,
            predict_oo_rank_from_features,
        )

        ridge = {
            "success": True,
            "backend": "ridge",
            "solver": "ridge",
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
            "intercept": 0.0,
            "coefficients": {"mom3": 0.5, "volume_ratio": 0.2},
            "feature_zscore": True,
            "zscore_means": {"mom3": 50.0, "volume_ratio": 50.0},
            "zscore_stds": {"mom3": 10.0, "volume_ratio": 10.0},
        }
        self.assertIsNotNone(_resolve_oo_rank_fit(fit=ridge))
        hat = predict_oo_rank_from_features(
            {"mom3": 70.0, "volume_ratio": 60.0}, fit=ridge
        )
        self.assertIsNotNone(hat)
        items = [
            {
                "stock_code": "000001",
                "sub_scores": {"mom3": 70.0, "volume_ratio": 60.0},
            },
            {
                "stock_code": "000002",
                "sub_scores": {"mom3": 40.0, "volume_ratio": 40.0},
            },
        ]
        apply_oo_rank_scores(items, fit=ridge)
        self.assertEqual(items[0]["y_oo_rank"], 1)
        self.assertEqual(items[1]["y_oo_rank"], 2)
        expl0 = items[0].get("formula_terms_oo_rank") or {}
        self.assertEqual(expl0.get("backend"), "ridge")
        self.assertEqual(expl0.get("head"), "oo_rank")
        terms0 = expl0.get("terms") or []
        self.assertTrue(terms0)
        self.assertIn("beta", terms0[0])
        self.assertIn("contrib", terms0[0])

    def test_score_codes_keep_full_pool_z_and_rank_only_allowed(self):
        """L2 全池 μ/σ；名次只编允许档。档外极值会把允许档的相对分拉到均值下方。"""
        from core.research.day_cube import build_day_cube
        from core.research.oo_rank_lambdarank import apply_oo_rank_scores

        ridge = {
            "success": True,
            "backend": "ridge",
            "solver": "ridge",
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
            "intercept": 0.0,
            "coefficients": {"mom3": 1.0},
            "feature_zscore": True,
            "zscore_scope": "cross_section",
            "zscore_universe": "pool",
            "zscore_means": {},
            "zscore_stds": {},
        }
        items = [
            {"stock_code": "A1", "sub_scores": {"mom3": 0.0}, "lake_score_day": "2024-05-01"},
            {"stock_code": "A2", "sub_scores": {"mom3": 10.0}, "lake_score_day": "2024-05-01"},
            {
                "stock_code": "B1",
                "sub_scores": {"mom3": 1000.0},
                "y_oo_rank": 9,
                "lake_score_day": "2024-05-01",
            },
        ]
        cube = build_day_cube(
            "2024-05-01",
            {it["stock_code"]: dict(it["sub_scores"]) for it in items},
            names=["mom3"],
            clock="open",
        )
        apply_oo_rank_scores(
            items, fit=ridge, score_codes=["A1", "A2"], day_cube=cube
        )
        by = {it["stock_code"]: it for it in items}
        self.assertNotIn("y_oo_rank", by["B1"])
        self.assertNotIn("y_oo_rank_score", by["B1"])
        self.assertEqual(by["B1"]["sub_scores"]["mom3"], 1000.0)
        self.assertEqual(by["A2"]["y_oo_rank"], 1)
        self.assertEqual(by["A1"]["y_oo_rank"], 2)
        self.assertEqual(by["A2"]["y_oo_rank_n"], 2)
        self.assertLess(float(by["A2"]["y_oo_rank_score"]), 0.0)

    def test_legacy_tier_a_stamp_still_uses_full_pool_z(self):
        """旧 zscore_universe=tier_a 不再缩 z：B 极值把 A2 相对分拉到均值下。"""
        from core.research.day_cube import build_day_cube
        from core.research.oo_rank_lambdarank import apply_oo_rank_scores

        ridge = {
            "success": True,
            "backend": "ridge",
            "solver": "ridge",
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
            "intercept": 0.0,
            "coefficients": {"mom3": 1.0},
            "feature_zscore": True,
            "zscore_scope": "cross_section",
            "zscore_universe": "tier_a",
            "train_universe": "tier_a",
            "tier_codes": ["A1", "A2"],
            "zscore_means": {},
            "zscore_stds": {},
        }
        items = [
            {"stock_code": "A1", "sub_scores": {"mom3": 0.0}, "lake_score_day": "2024-05-01"},
            {"stock_code": "A2", "sub_scores": {"mom3": 10.0}, "lake_score_day": "2024-05-01"},
            {"stock_code": "B1", "sub_scores": {"mom3": 1000.0}, "y_oo_rank": 9, "lake_score_day": "2024-05-01"},
        ]
        cube = build_day_cube(
            "2024-05-01",
            {it["stock_code"]: dict(it["sub_scores"]) for it in items},
            names=["mom3"],
            clock="open",
        )
        apply_oo_rank_scores(
            items, fit=ridge, score_codes=["A1", "A2"], day_cube=cube
        )
        by = {it["stock_code"]: it for it in items}
        self.assertNotIn("y_oo_rank", by["B1"])
        self.assertEqual(by["A2"]["y_oo_rank"], 1)
        self.assertEqual(by["A1"]["y_oo_rank"], 2)
        self.assertLess(float(by["A2"]["y_oo_rank_score"]), 0.0)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_persist_research_sidecar(self):
        from core.research.holdout import research_model_path
        from core.research.oo_rank_lambdarank import (
            fit_lambdarank,
            load_oo_rank_model,
            persist_oo_rank_model,
        )

        days = _synth_days(25, 18)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=40,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
        lambda_live = dict(fit, model_role="live", backend="lambdarank", target="oo_rank")
        lambda_research = dict(
            fit, model_role="research", backend="lambdarank", target="oo_rank"
        )
        report = {
            "success": True,
            "task": "oo_rank",
            "return_model": lambda_live,
            "return_model_research": lambda_research,
            "backends": {
                "lambdarank": {
                    "return_model": lambda_live,
                    "return_model_research": lambda_research,
                }
            },
            "oos": {
                "oo_rank": {"ndcg_at_k": 0.6, "success": True},
                "ridge_oo_baseline": {"ndcg_at_k": 0.4, "success": True},
            },
            "y_spec": {"formula": "rank"},
            "note": "test",
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=os.path.join(td, "last.json"),
            ):
                # 无研究槽时启用执行须失败
                bad_live = persist_oo_rank_model(report, role="live")
                self.assertFalse(bad_live.get("success"))
                research_out = persist_oo_rank_model(report, role="research")
                self.assertTrue(research_out.get("success"))
                self.assertTrue(os.path.isfile(research_model_path(live)))
                live_out = persist_oo_rank_model(report, role="live")
                self.assertTrue(live_out.get("success"))
                self.assertTrue(os.path.isfile(live))
                self.assertEqual(live_out.get("promoted_from"), "research")
                doc = load_oo_rank_model(prefer_research=True)
                self.assertIsNotNone(doc)
                self.assertIn("coefficients", (doc or {}).get("return_model") or {})
                self.assertTrue((doc or {}).get("fitted_at") or ((doc or {}).get("return_model") or {}).get("fitted_at"))
                self.assertEqual((doc or {}).get("schema"), "oo_rank_v1")
                self.assertEqual((doc or {}).get("task"), "oo_rank")
                self.assertEqual((doc or {}).get("model_role"), "research")
                self.assertEqual((doc or {}).get("backend"), "lambdarank")
                self.assertIn("lambdarank", ((doc or {}).get("backends") or {}))
                self.assertNotIn("shadow_only", doc or {})

    def test_persist_rejects_ridge_only_draft(self):
        """旧 Ridge 草稿不得被标成 LambdaMART 晋级。"""
        from core.research.oo_rank_lambdarank import persist_oo_rank_model

        ridge_m = {
            "success": True,
            "backend": "ridge",
            "solver": "ridge",
            "coefficients": {"mom3": 0.8},
            "intercept": 0.01,
            "feature_zscore": True,
            "zscore_means": {"mom3": 50.0},
            "zscore_stds": {"mom3": 10.0},
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
            "model_role": "research",
        }
        report = {
            "success": True,
            "task": "oo_rank",
            "return_model": ridge_m,
            "return_model_research": dict(ridge_m),
            "backends": {
                "ridge": {
                    "return_model": ridge_m,
                    "return_model_research": dict(ridge_m),
                },
            },
            "oos": {
                "oo_rank": {"ndcg_at_k": 0.4, "success": True},
                "ridge_oo_baseline": {"ndcg_at_k": 0.5, "success": True},
            },
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=os.path.join(td, "last.json"),
            ):
                out = persist_oo_rank_model(report, role="research")
            self.assertFalse(out.get("success"), out)
            self.assertIn("lambdarank pack missing", str(out.get("error") or ""))

    def test_persist_strips_legacy_ridge_backend_pack(self):
        import json

        from core.research.oo_rank_lambdarank import persist_oo_rank_model

        lambda_m = {
            "success": True,
            "backend": "lambdarank",
            "solver": "lambdarank",
            "booster_b64": "B" * 64,
            "coefficients": {"mom3": 1.0, "vol": 0.2, "bias": 0.1},
            "feature_names": ["mom3", "vol", "bias"],
            "target": "oo_rank",
            "model_role": "live",
        }
        ridge_m = {
            "success": True,
            "backend": "ridge",
            "solver": "ridge",
            "coefficients": {"mom3": 0.8, "volume_ratio": 0.2},
            "intercept": 0.01,
            "feature_zscore": True,
            "zscore_means": {"mom3": 50.0, "volume_ratio": 50.0},
            "zscore_stds": {"mom3": 10.0, "volume_ratio": 10.0},
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
            "model_role": "live",
        }
        report = {
            "success": True,
            "task": "oo_rank",
            "return_model": lambda_m,
            "return_model_research": dict(lambda_m, model_role="research"),
            "backends": {
                "lambdarank": {
                    "return_model": lambda_m,
                    "return_model_research": dict(lambda_m, model_role="research"),
                },
                "ridge": {
                    "return_model": ridge_m,
                    "return_model_research": dict(ridge_m, model_role="research"),
                },
            },
            "oos": {
                "oo_rank": {"ndcg_at_k": 0.41, "success": True},
                "ridge_oo_baseline": {"ndcg_at_k": 0.58, "success": True},
            },
            "y_spec": {"formula": "rank"},
            "sample_count": 2000,
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=os.path.join(td, "last.json"),
            ):
                research_out = persist_oo_rank_model(report, role="research")
                self.assertTrue(research_out.get("success"), research_out)
                self.assertEqual(research_out.get("backend"), "lambdarank")
                out = persist_oo_rank_model(report, role="live")
            self.assertTrue(out.get("success"), out)
            self.assertEqual(out.get("promoted_from"), "research")
            with open(live, encoding="utf-8") as f:
                doc = json.load(f)
            self.assertEqual(doc.get("backend"), "lambdarank")
            self.assertEqual((doc.get("return_model") or {}).get("backend"), "lambdarank")
            self.assertEqual((doc.get("return_model") or {}).get("solver"), "lambdarank")
            self.assertNotIn("ridge", (doc.get("backends") or {}))
            self.assertIn("lambdarank", (doc.get("backends") or {}))
            self.assertNotIn("ridge_return_model_research", doc)

    def test_load_research_does_not_fall_back_to_live(self):
        """研究套缺失时不得读执行套。"""
        import json

        from core.research.holdout import research_model_path
        from core.research.oo_rank_lambdarank import load_oo_rank_model

        live_doc = {
            "success": True,
            "schema": "oo_rank_v1",
            "return_model": {
                "backend": "ridge",
                "solver": "ridge",
                "target": "oo_rank",
                "coefficients": {"mom3": 1.0},
            },
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            with open(live, "w", encoding="utf-8") as f:
                json.dump(live_doc, f)
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ):
                self.assertIsNone(load_oo_rank_model(prefer_research=True))
                self.assertIsNotNone(load_oo_rank_model(prefer_research=False))
                research = research_model_path(live)
                os.makedirs(os.path.dirname(research), exist_ok=True)
                research_doc = dict(live_doc)
                research_doc["return_model"] = dict(
                    live_doc["return_model"], coefficients={"mom3": 2.0}
                )
                with open(research, "w", encoding="utf-8") as f:
                    json.dump(research_doc, f)
                loaded = load_oo_rank_model(prefer_research=True)
                self.assertAlmostEqual(
                    float(
                        ((loaded or {}).get("return_model") or {})
                        .get("coefficients", {})
                        .get("mom3")
                    ),
                    2.0,
                )

class TestOoRankReport(unittest.TestCase):
    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_apply_batch_writes_hats(self):
        """apply_oo_rank_scores 用原始 sub_scores 批打分（与 ŷ_oo 同口径）。"""
        from core.research.oo_rank_lambdarank import (
            apply_oo_rank_scores,
            fit_lambdarank,
        )

        days = _synth_days(20, 16)
        with _patch_rank_l2_as_batch():
            fit = fit_lambdarank(
                days,
                n_estimators=40,
                max_depth=3,
                learning_rate=0.08,
                subsample=1.0,
                min_child_samples=2,
            )
        self.assertTrue(fit.get("success"), fit)
        items = [
            {
                "stock_code": f"{i:06d}",
                "sub_scores": {
                    "mom3": 40.0 + i,
                    "volume_ratio": 50.0,
                    "vol_penalty_score": 50.0,
                },
            }
            for i in range(12)
        ]
        with _patch_rank_l2_as_batch():
            apply_oo_rank_scores(items, fit=fit)
        ranks = [int(it["y_oo_rank"]) for it in items]
        self.assertEqual(sorted(ranks), list(range(1, 13)))
        self.assertTrue(all(it.get("y_oo_rank_score") is not None for it in items))
        self.assertEqual(items[0].get("y_oo_rank_n"), 12)
        # 原始相对分 / 名次随 mom3 同向（1=最高）；不强求完美反序（小树偶有局部扰动）
        self.assertGreater(
            float(items[-1]["y_oo_rank_score"]), float(items[0]["y_oo_rank_score"])
        )
        self.assertLess(ranks[-1], ranks[0])
        spearman = float(np.corrcoef([40.0 + i for i in range(12)], [-r for r in ranks])[0, 1])
        self.assertGreater(spearman, 0.7)

    @unittest.skipUnless(_has_lightgbm(), "lightgbm 未安装")
    def test_fit_report_records_n_features(self):
        from core.research.oo_rank_lambdarank import fit_oo_rank_report

        days = _synth_days(45, 24)

        def _fake_panels(*_a, **_k):
            return days

        with patch(
            "core.research.oo_rank_panel.build_oo_rank_day_panels",
            side_effect=_fake_panels,
        ), _patch_rank_l2_as_batch():
            stock_bars = [{"code": "000001", "bars": [{"date": d["date"]} for d in days]}]
            report = fit_oo_rank_report(
                stock_bars,
                holdout_trading_days=8,
                topk_track=5,
                ndcg_k=5,
                persist=False,
            )
        self.assertTrue(report.get("success"), report)
        self.assertNotIn("feature_mode", report)
        self.assertNotIn("feature_meta", report)
        self.assertEqual(report.get("backend"), "lambdarank")
        self.assertEqual(report.get("recommended_backend"), "lambdarank")
        self.assertEqual(report.get("ndcg_k"), 5)
        self.assertGreater(int(report.get("n_features") or 0), 0)
        self.assertNotIn("feature_mode", report.get("oos") or {})
        self.assertTrue(report.get("fitted_at"))

class TestOoRankFittedAt(unittest.TestCase):
    def test_save_and_persist_stamp_fitted_at(self):
        import json

        from core.research.oo_rank_lambdarank import (
            persist_oo_rank_model,
            save_oo_rank_last_report,
            stamp_oo_rank_fitted_at,
        )

        skipped = stamp_oo_rank_fitted_at({"success": False})
        self.assertIsNone(skipped.get("fitted_at"))

        lambda_m = {
            "coefficients": {"mom3": 1.0, "vol": -0.2, "bias": 0.1},
            "feature_names": ["mom3", "vol", "bias"],
            "model_role": "live",
            "backend": "lambdarank",
            "solver": "lambdarank",
            "booster_b64": "N" * 64,
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
        }
        ridge_m = {
            "coefficients": {"mom3": 1.0, "vol": -0.2, "bias": 0.1},
            "feature_names": ["mom3", "vol", "bias"],
            "model_role": "live",
            "backend": "ridge",
            "solver": "ridge",
            "target": "oo_rank",
            "horizon_mode": "oo_rank",
        }
        report = {
            "success": True,
            "return_model": dict(lambda_m),
            "return_model_research": dict(lambda_m, model_role="research"),
            "backends": {
                "lambdarank": {
                    "return_model": dict(lambda_m),
                    "return_model_research": dict(lambda_m, model_role="research"),
                },
                "ridge": {
                    "return_model": dict(ridge_m),
                    "return_model_research": dict(ridge_m, model_role="research"),
                },
            },
            "oos": {
                "oo_rank": {"ndcg_at_k": 0.55, "success": True},
                "ridge_oo_baseline": {"ndcg_at_k": 0.5, "success": True},
            },
            "sample_count": 2000,
            "holdout_trading_days": 20,
        }
        stamp_oo_rank_fitted_at(report)
        self.assertTrue(report.get("fitted_at"))
        self.assertEqual(
            report["return_model"].get("fitted_at"), report["fitted_at"]
        )
        first = report["fitted_at"]
        stamp_oo_rank_fitted_at(report)
        self.assertEqual(report["fitted_at"], first)

        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            research = os.path.join(td, "oo_rank_model_research.json")
            last = os.path.join(td, "oo_rank_last_report.json")
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=last,
            ):
                save_oo_rank_last_report(report)
                research_out = persist_oo_rank_model(report, role="research")
                self.assertTrue(research_out.get("success"), research_out)
                # 执行套须全样本；全样本会现铸 fitted_at（勿要求等于研究戳）
                live_report = {
                    **report,
                    "holdout_trading_days": 0,
                    "oos": {
                        **(report.get("oos") or {}),
                        "holdout_trading_days": 0,
                    },
                }
                out = persist_oo_rank_model(live_report, role="live")
                self.assertTrue(out.get("success"), out)
            with open(research, encoding="utf-8") as f:
                research_doc = json.load(f)
            with open(live, encoding="utf-8") as f:
                doc = json.load(f)
            with open(last, encoding="utf-8") as f:
                last_doc = json.load(f)
            self.assertEqual(research_doc.get("fitted_at"), first)
            self.assertEqual(last_doc.get("fitted_at"), first)
            self.assertEqual(doc.get("model_role"), "live")
            self.assertTrue(doc.get("fitted_at"))

    def test_get_model_merges_lambdarank_from_last_report(self):
        """落盘包无 backends 时，同窗 last_report 补 LambdaMART；旧 ridge 包剔除。"""
        import json

        from quant.services.quant_service import QuantService

        last = {
            "success": True,
            "return_model": {
                "coefficients": {"mom3": 0.5},
                "backend": "lambdarank",
                "booster_b64": "x",
                "fitted_at": "2026-10-06T01:00:00Z",
            },
            "backends": {
                "lambdarank": {
                    "return_model": {
                        "coefficients": {"mom3": 0.5},
                        "backend": "lambdarank",
                        "booster_b64": "x",
                    }
                },
                "ridge": {
                    "return_model": {
                        "coefficients": {"mom3": 1.2, "vol": -0.3},
                        "backend": "ridge",
                        "solver": "ridge",
                    }
                },
            },
            "oos": {
                "oo_rank": {"spearman": 0.12, "ndcg_at_k": 0.55},
                "holdout_trading_days": 20,
                "n_test": 40,
            },
            "fitted_at": "2026-10-06T01:00:00Z",
            "sample_count": 80,
            "holdout_trading_days": 20,
            "n_train_days": 60,
            "n_test_days": 20,
        }
        live_doc = {
            "success": True,
            "backend": "lambdarank",
            "return_model": last["return_model"],
            "oos": last["oos"],
            "fitted_at": "2026-10-06T01:00:00Z",
            "sample_count": 80,
            "holdout_trading_days": 20,
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            last_path = os.path.join(td, "oo_rank_last_report.json")
            with open(live, "w", encoding="utf-8") as f:
                json.dump(live_doc, f)
            with open(last_path, "w", encoding="utf-8") as f:
                json.dump(last, f)
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=last_path,
            ), patch(
                "core.research.oo_rank_lambdarank.load_oo_rank_model",
                return_value=live_doc,
            ), patch(
                "core.research.oo_rank_lambdarank.load_oo_rank_last_report",
                return_value=last,
            ):
                out = QuantService().get_oo_rank_model()
            self.assertTrue(out.get("exists"), out)
            self.assertNotIn("ridge", (out.get("backends") or {}))
            lr_rm = (
                ((out.get("backends") or {}).get("lambdarank") or {}).get("return_model")
                or {}
            )
            self.assertEqual(lr_rm.get("backend"), "lambdarank")
            self.assertTrue(lr_rm.get("booster_b64"))
            self.assertEqual(out.get("n_train_days"), 60)

    def test_get_model_restores_last_report_without_persist(self):
        import json

        from quant.services.quant_service import QuantService

        last = {
            "success": True,
            "return_model": {
                "coefficients": {"mom3": 1.0},
                "fitted_at": "2026-10-06T01:00:00Z",
            },
            "oos": {"oo_rank": {"spearman": 0.12}, "ridge_oo_baseline": {}},
            "fitted_at": "2026-10-06T01:00:00Z",
            "sample_count": 80,
        }
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "oo_rank_model.json")
            last_path = os.path.join(td, "oo_rank_last_report.json")
            with open(last_path, "w", encoding="utf-8") as f:
                json.dump(last, f)
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=last_path,
            ), patch(
                "core.research.oo_rank_lambdarank.load_oo_rank_model",
                return_value=None,
            ):
                out = QuantService().get_oo_rank_model()
            self.assertTrue(out.get("exists"), out)
            self.assertTrue(out.get("shadow"))
            self.assertTrue(out.get("from_last_report"))
            self.assertTrue(out.get("last_report_exists"))
            self.assertEqual(
                ((out.get("oos") or {}).get("oo_rank") or {}).get("spearman"),
                0.12,
            )
            self.assertEqual(out.get("fitted_at"), "2026-10-06T01:00:00Z")

        empty_dir = tempfile.TemporaryDirectory()
        with empty_dir as td:
            live = os.path.join(td, "oo_rank_model.json")
            last_path = os.path.join(td, "oo_rank_last_report.json")
            with patch(
                "core.research.oo_rank_lambdarank.oo_rank_model_path",
                return_value=live,
            ), patch(
                "core.research.oo_rank_lambdarank.oo_rank_last_report_path",
                return_value=last_path,
            ), patch(
                "core.research.oo_rank_lambdarank.load_oo_rank_model",
                return_value=None,
            ):
                missing = QuantService().get_oo_rank_model()
            self.assertFalse(missing.get("exists"))
            self.assertFalse(missing.get("last_report_exists"))

class TestOoRankPersistSkipsRefit(unittest.TestCase):
    def test_persist_writes_last_report_without_refit(self):
        from quant.services.quant_service import QuantService

        last = {
            "success": True,
            "return_model": {
                "coefficients": {"mom3": 1.0},
                "solver": "lambdarank",
                "booster_b64": "x",
                "model_role": "live",
            },
            "oos": {"oo_rank": {"spearman": 0.2}},
            "fitted_at": "2026-10-06T17:00:00Z",
        }
        with patch(
            "core.research.oo_rank_lambdarank.load_oo_rank_last_report",
            return_value=last,
        ), patch(
            "core.research.oo_rank_lambdarank.persist_oo_rank_model",
            return_value={
                "success": True,
                "live": "/tmp/oo_rank_model.json",
                "path": "/tmp/oo_rank_model.json",
                "model_role": "live",
            },
        ) as persist, patch(
            "core.research.oo_rank_lambdarank.fit_oo_rank_report",
        ) as fit, patch(
            "core.research.oo_rank_panel.resolve_oo_rank_universe",
        ) as universe, patch(
            "core.research.task.finish_research_run",
            return_value=None,
        ):
            out = QuantService().run_oo_rank_experiment(
                persist=True,
                persist_role="live",
                note="ui oo_rank promote live",
            )
        persist.assert_called_once()
        kwargs = persist.call_args.kwargs
        self.assertEqual(kwargs.get("role"), "live")
        fit.assert_not_called()
        universe.assert_not_called()
        self.assertTrue(out.get("success"))
        self.assertTrue(out.get("from_last_report"))
        self.assertEqual(out.get("fitted_at"), "2026-10-06T17:00:00Z")
        self.assertTrue((out.get("persisted") or {}).get("success"))
        self.assertEqual(out.get("api_note"), "ui oo_rank promote live")

    def test_persist_without_last_report_fails_fast(self):
        from quant.services.quant_service import QuantService

        with patch(
            "core.research.oo_rank_lambdarank.load_oo_rank_last_report",
            return_value=None,
        ), patch(
            "core.research.oo_rank_lambdarank.fit_oo_rank_report",
        ) as fit, patch(
            "core.research.oo_rank_panel.resolve_oo_rank_universe",
        ) as universe, patch(
            "core.research.task.finish_research_run",
            return_value=None,
        ):
            out = QuantService().run_oo_rank_experiment(persist=True)
        fit.assert_not_called()
        universe.assert_not_called()
        self.assertFalse(out.get("success"))
        self.assertIn("请先点「拟合」", str(out.get("error") or ""))

class TestRankCrossSectionZ(unittest.TestCase):
    def test_z_day_cross_section_uses_l2_api_only(self):
        """拟合日截面只走 apply_day_cube_mu_sigma_matrix（不进批现算）。"""
        from unittest import mock

        from core.research.oo_rank_lambdarank import _z_day_cross_section

        day = {
            "date": "2024-06-03",
            "codes": ["A", "B"],
            "names": ["f0"],
            "X": np.asarray([[1.0], [3.0]], dtype=np.float64),
            "ys": [0.0, 1.0],
        }
        with mock.patch(
            "core.research.materialize.cube_z.apply_day_cube_mu_sigma_matrix",
            return_value=(
                np.asarray([[-1.0], [1.0]], dtype=np.float64),
                {"ok": True},
            ),
        ) as apply_l2:
            z = _z_day_cross_section(day, ["f0"], clock="open")
        self.assertIsNotNone(z)
        apply_l2.assert_called_once()
        _args, kwargs = apply_l2.call_args
        self.assertEqual(list(_args[2]), ["2024-06-03", "2024-06-03"])
        self.assertEqual(kwargs.get("clock"), "open")
        # 全池 Cube：勿把当日面板 codes 传入（会换 universe hash → miss）
        self.assertIsNone(kwargs.get("codes"))

    def test_filter_days_with_l2_drops_partial_like_oo(self):
        """部分日无 Cube：丢掉后继续；全日无才 MaterializeRequired。"""
        from unittest import mock

        from core.research.materialize.consumer import MaterializeRequired
        from core.research.oo_rank_lambdarank import _filter_days_with_l2

        days = [
            {"date": "2022-08-15", "ys": [0.1]},
            {"date": "2022-08-31", "ys": [0.2]},
            {"date": "2022-09-01", "ys": [0.3]},
        ]

        def _mask(groups, **_kw):
            out = []
            miss = []
            for g in groups:
                day = str(g or "")[:10]
                ok = day >= "2022-08-31"
                out.append(ok)
                if not ok:
                    miss.append(f"{day}|open")
            return np.asarray(out, dtype=bool), miss[:8]

        with mock.patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            side_effect=_mask,
        ):
            kept = _filter_days_with_l2(days, clock="open")
        self.assertEqual([d["date"] for d in kept], ["2022-08-31", "2022-09-01"])

        with mock.patch(
            "core.research.materialize.cube_z.groups_with_day_cube",
            return_value=(np.zeros(3, dtype=bool), ["2022-08-15|open"]),
        ), self.assertRaises(MaterializeRequired):
            _filter_days_with_l2(days, clock="open")

    def test_z_day_cross_section_miss_returns_none_not_raise(self):
        """单日 cube miss：返回 None（拟合跳过），不抬 MaterializeRequired。"""
        from unittest import mock

        from core.research.materialize.consumer import materialized_consumer
        from core.research.oo_rank_lambdarank import _z_day_cross_section

        day = {
            "date": "2022-08-15",
            "codes": ["A", "B"],
            "names": ["f0"],
            "X": np.asarray([[1.0], [3.0]], dtype=np.float64),
            "ys": [0.0, 1.0],
        }
        with materialized_consumer(), mock.patch(
            "core.research.materialize.cube_z.apply_day_cube_mu_sigma_matrix",
            return_value=(None, {"ok": False, "error": "cube miss 2022-08-15|open"}),
        ):
            z = _z_day_cross_section(day, ["f0"], clock="open")
        self.assertIsNone(z)

    def test_ridge_pool_z_washes_out_constant_day_signal(self):
        from core.research.oo_rank_lambdarank import _fit_ridge_baseline

        days = []
        for i in range(10):
            days.append(
                {
                    "date": f"2024-01-{i + 1:02d}",
                    "codes": ["A", "B", "C"],
                    "ys": [0.0, 0.0, 0.0],
                    "names": ["f0"],
                    "X": np.zeros((3, 1), dtype=np.float64),
                }
            )
        for i in range(10):
            days.append(
                {
                    "date": f"2024-02-{i + 1:02d}",
                    "codes": ["A", "B", "C"],
                    "ys": [1.0, 1.0, 1.0],
                    "names": ["f0"],
                    "X": np.asarray([[0.0], [10.0], [10.0]], dtype=np.float64),
                }
            )
        with _patch_rank_l2_as_batch():
            pooled = _fit_ridge_baseline(
                days, feature_names=["f0"], cross_section_zscore=True
            )
        self.assertTrue(pooled.get("success"), pooled)
        beta_all = float((pooled.get("coefficients") or {}).get("f0") or 0.0)
        self.assertLess(abs(beta_all), 0.2, pooled.get("coefficients"))
        self.assertNotIn("loss_rows", pooled)
        self.assertNotIn("zscore_rows", pooled)

    def test_train_codes_shrink_loss_keep_peer_z(self):
        """train_codes 只过滤损失行；日截面 z 仍含池外同伴。"""
        from core.research.feature_standardize import cross_section_zscore_matrix
        from core.research.oo_rank_lambdarank import (
            _keep_idx_for_codes,
            _raw_day_aligned,
            _take_rows,
        )

        day = {
            "date": "2024-03-01",
            "codes": ["A1", "A2", "B1"],
            "ys": [0.1, 0.2, 0.0],
            "names": ["f0"],
            "X": np.asarray([[0.0], [10.0], [1000.0]], dtype=np.float64),
        }
        raw = _raw_day_aligned(day, ["f0"])
        self.assertIsNotNone(raw)
        z_all = cross_section_zscore_matrix(raw, ["d", "d", "d"])
        # 全池 z：B1 极值 → A2 相对分为负
        self.assertLess(float(z_all[1, 0]), 0.0)
        keep = _keep_idx_for_codes(day, 3, {"A1", "A2"})
        self.assertEqual(list(keep), [0, 1])
        ys, z_kept = _take_rows(np.asarray(day["ys"]), z_all, keep)
        self.assertEqual(len(ys), 2)
        # 缩损失后仍保留「含 B 同伴」算出的 z，而非 A 内重算
        self.assertLess(float(z_kept[1, 0]), 0.0)
        z_a_only = cross_section_zscore_matrix(raw[[0, 1]], ["d", "d"])
        self.assertGreater(float(z_a_only[1, 0]), 0.0)

class TestOoRankLookback(unittest.TestCase):
    def test_fit_lookback_drops_feature_pad(self):
        """垫根可以进面板；标签隔离 1 日后，LambdaMART 只看见训练窗。"""
        from core.research.oo_rank_lambdarank import fit_oo_rank_report

        start = date(2024, 1, 1)
        dates = [(start + timedelta(days=i)).isoformat() for i in range(40)]
        bars = [{"code": "000001", "bars": [{"date": d, "close": 1.0} for d in dates]}]
        seen = {}

        def fake_panels(stock_bars, **kwargs):
            return [{"date": d, "names": ["f"]} for d in dates]

        def fake_fit(days, **kwargs):
            seen["train"] = [str(d.get("date")) for d in days]
            return {"success": False, "error": "stop_after_train_window"}

        with patch(
            "core.research.rank_day_panels.build_rank_day_panels",
            side_effect=fake_panels,
        ), patch(
            "core.research.oo_rank_lambdarank.fit_lambdarank",
            side_effect=fake_fit,
        ):
            out = fit_oo_rank_report(
                bars,
                holdout_trading_days=0,
                lookback=12,
            )
        self.assertEqual(seen.get("train"), dates[-12:-1])
        self.assertIn("stop_after_train_window", str(out.get("error") or ""))


if __name__ == "__main__":
    unittest.main()
