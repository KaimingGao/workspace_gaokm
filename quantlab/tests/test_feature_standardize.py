"""特征 feature_zscore / 日截面 z-score。"""

from __future__ import annotations

import math
import unittest

import numpy as np


class TestLabelWinsorize(unittest.TestCase):
    def test_extreme_labels_clipped_before_cross_section_z(self):
        """极端收益先被分位裁剪，再参与 μ/σ 与 z。"""
        from core.research.feature_standardize import cross_section_zscore_y

        y = [-1.0, 0.0, 1.0] * 32 + [50.0, -50.0]
        z, _ = cross_section_zscore_y(y, ["2024-01-02"] * len(y))
        z_raw, _ = cross_section_zscore_y(
            y, ["2024-01-02"] * len(y), winsor_q=0.0
        )
        self.assertLess(float(np.max(np.abs(z))), float(np.max(np.abs(z_raw))))
        self.assertGreater(float(np.max(np.abs(z))), 1.5)

    def test_small_group_is_not_winsorized(self):
        """单日样本不足 min_names 时保留原值，避免小池裁掉有效极值。"""
        from core.research.feature_standardize import cross_section_zscore_y

        y = [0.0, 1.0, 100.0]
        z, _ = cross_section_zscore_y(y, ["2024-01-02"] * 3)
        z_raw, _ = cross_section_zscore_y(y, ["2024-01-02"] * 3, winsor_q=0.0)
        np.testing.assert_allclose(z, z_raw, rtol=1e-12)


class TestCrossSectionDemeanLabel(unittest.TestCase):
    def test_median_demean_by_date_clock_group(self):
        from core.research.feature_standardize import cross_section_demean_y

        y = [1.0, 2.0, 3.0, 4.0, 5.0, 10.0, 20.0]
        groups = ["2024-01-02|09:35"] * 5 + ["2024-01-02|10:30"] * 2
        out, stats = cross_section_demean_y(y, groups)
        np.testing.assert_allclose(out[:5], [-2.0, -1.0, 0.0, 1.0, 2.0])
        # 小池（< min_names）不做中心化
        np.testing.assert_allclose(out[5:], [10.0, 20.0])
        self.assertEqual(stats["n_groups"], 2)
        self.assertEqual(stats["n_centered_groups"], 1)
        self.assertEqual(stats["n_small_groups"], 1)

    def test_nan_passthrough_then_sign(self):
        from core.research.feature_standardize import cross_section_demean_y

        y = [0.0, 0.0, 0.0, 0.02, 0.03, float("nan")]
        out, _ = cross_section_demean_y(y, ["2024-01-02"] * len(y))
        self.assertTrue(math.isnan(float(out[-1])))
        labels = [1.0 if v > 0 else 0.0 for v in out[:-1]]
        self.assertEqual(labels, [0.0, 0.0, 0.0, 1.0, 1.0])

    def test_binary_label_demean_is_identity_after_threshold(self):
        """0/1 标签中心化后再按 0 取符号结果不变：组内常数平移不改变阈值两侧。"""
        from core.research.feature_standardize import cross_section_demean_y

        y = [1.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 0.0]
        out, _ = cross_section_demean_y(y, ["2024-01-02"] * len(y))
        np.testing.assert_allclose([1.0 if v > 0 else 0.0 for v in out], y)


class TestFeatureZscore(unittest.TestCase):
    def test_reject_global_zscore(self):
        from core.research.feature_standardize import (
            GLOBAL_ZSCORE_RETIRED_MSG,
            reject_global_zscore,
        )

        self.assertIsNone(reject_global_zscore(None))
        self.assertIsNone(reject_global_zscore(True))
        self.assertEqual(reject_global_zscore(False), GLOBAL_ZSCORE_RETIRED_MSG)

    def test_resolve_and_annotate(self):
        from core.research.feature_standardize import (
            annotate_feature_zscore,
            resolve_feature_zscore,
        )

        self.assertTrue(resolve_feature_zscore(feature_zscore=True))
        self.assertFalse(resolve_feature_zscore(feature_zscore=False))
        self.assertTrue(
            resolve_feature_zscore({"hyperparams": {"feature_zscore": True}}, default=False)
        )
        self.assertFalse(
            resolve_feature_zscore({"hyperparams": {"feature_zscore": False}}, default=True)
        )
        d: dict = {}
        annotate_feature_zscore(d, True)
        self.assertEqual(d, {"feature_zscore": True})

    def test_days_do_not_share_mean(self):
        from core.research.feature_standardize import cross_section_zscore_matrix

        # 第一天两只股票 0 和 2（均值 1）；第二天两只都是 100。
        x = np.array([[0.0], [2.0], [100.0], [100.0]], dtype=np.float64)
        z = cross_section_zscore_matrix(x, ["d1", "d1", "d2", "d2"])
        self.assertAlmostEqual(float(z[0, 0]), -1.0, places=6)
        self.assertAlmostEqual(float(z[1, 0]), 1.0, places=6)
        self.assertAlmostEqual(float(z[2, 0]), 0.0, places=6)
        self.assertAlmostEqual(float(z[3, 0]), 0.0, places=6)

    def test_dicts_leave_missing(self):
        from core.research.feature_standardize import cross_section_zscore_dicts

        rows = cross_section_zscore_dicts(
            [{"a": 0.0}, {"a": 2.0, "b": 1.0}],
            ["a", "b"],
        )
        self.assertNotIn("b", rows[0])
        self.assertAlmostEqual(rows[0]["a"], -1.0, places=6)
        self.assertAlmostEqual(rows[1]["a"], 1.0, places=6)

    def test_dates_for_complete_rows(self):
        from core.research.feature_standardize import dates_for_complete_rows

        self.assertEqual(
            dates_for_complete_rows(["2024-01-01", "2024-01-02", "2024-01-03"], [0, 2]),
            ["2024-01-01", "2024-01-03"],
        )
        self.assertIsNone(dates_for_complete_rows(["a"], [0, 1]))

    def test_prepare_lgb_features_cross_section(self):
        """截面 z 走 L2 Cube μ/σ（不再进批现算）。"""
        from unittest import mock

        from core.research.feature_standardize import (
            is_cross_section_zscore,
            stamp_cross_section_zscore,
        )
        from core.research.horizon_lgb import prepare_lgb_features

        xs = [
            {"a": 0.0, "b": 10.0},
            {"a": 2.0, "b": 14.0},
            {"a": 100.0, "b": 12.0},
            {"a": 100.0, "b": 16.0},
        ]
        dates = ["2026-01-02", "2026-01-02", "2026-01-03", "2026-01-03"]

        class _Cube:
            def __init__(self, mean, std):
                self.names = ["a", "b"]
                self.z_mean = np.asarray(mean, dtype=np.float64)
                self.z_std = np.asarray(std, dtype=np.float64)

        def _load(day, _codes, clock="open", **_kw):
            d = str(day)[:10]
            if d == "2026-01-02":
                return _Cube([1.0, 12.0], [1.0, 2.0])
            if d == "2026-01-03":
                return _Cube([100.0, 14.0], [1e-15, 2.0])
            return None

        with mock.patch(
            "core.research.day_cube.enabled", return_value=True
        ), mock.patch(
            "core.research.day_cube.load_day_cube", side_effect=_load
        ), mock.patch(
            "core.research.materialize.cube_z.universe_codes",
            return_value=["000001", "000002"],
        ):
            x_tr, x_te, means, patch = prepare_lgb_features(
                xs,
                xs[:2],
                ["a", "b"],
                feature_zscore=True,
                train_dates=dates,
                test_dates=dates[:2],
            )
        self.assertTrue(patch.get("feature_zscore"))
        self.assertEqual(patch.get("zscore_scope"), "cross_section")
        self.assertTrue(is_cross_section_zscore(patch))
        # d1：(0-1)/1=-1；(2-1)/1=1；(10-12)/2=-1；(14-12)/2=1
        # d2：a 近零 σ → 0；b：(12-14)/2=-1；(16-14)/2=1
        expect = np.asarray(
            [[-1.0, -1.0], [1.0, 1.0], [0.0, -1.0], [0.0, 1.0]],
            dtype=np.float64,
        )
        np.testing.assert_allclose(x_tr, expect, rtol=1e-6)
        np.testing.assert_allclose(means, [0.0, 0.0])
        self.assertEqual(x_te.shape, (2, 2))
        np.testing.assert_allclose(x_te, expect[:2], rtol=1e-6)
        stamped = stamp_cross_section_zscore({})
        self.assertEqual(stamped.get("zscore_means"), {})

class TestZscoreUniverse(unittest.TestCase):
    def test_normalize_aliases(self):
        from core.research.feature_standardize import (
            TRAIN_UNIVERSE_POOL,
            ZSCORE_UNIVERSE_POOL,
            normalize_train_universe,
            normalize_zscore_universe,
        )

        # 截面 z 与训练宇宙都恒 pool（含旧 tier_a 读入）
        self.assertEqual(normalize_zscore_universe(None), ZSCORE_UNIVERSE_POOL)
        self.assertEqual(normalize_zscore_universe("day_panel"), ZSCORE_UNIVERSE_POOL)
        self.assertEqual(normalize_zscore_universe("watching"), ZSCORE_UNIVERSE_POOL)
        self.assertEqual(normalize_zscore_universe("tier_a"), ZSCORE_UNIVERSE_POOL)
        self.assertEqual(normalize_zscore_universe("A"), ZSCORE_UNIVERSE_POOL)
        self.assertEqual(normalize_train_universe("tier_a"), TRAIN_UNIVERSE_POOL)
        self.assertEqual(normalize_train_universe("A"), TRAIN_UNIVERSE_POOL)
        self.assertEqual(normalize_train_universe("pool"), TRAIN_UNIVERSE_POOL)
        self.assertEqual(normalize_train_universe("tier"), TRAIN_UNIVERSE_POOL)

    def test_normalize_train_tiers(self):
        from core.research.feature_standardize import (
            normalize_train_tiers,
            train_universe_token_for_tiers,
        )

        self.assertEqual(normalize_train_tiers(None), [])
        self.assertEqual(normalize_train_tiers(["b", "A", "A"]), ["A", "B"])
        self.assertEqual(normalize_train_tiers("A+C"), ["A", "C"])
        self.assertEqual(train_universe_token_for_tiers(["A"]), "pool")
        self.assertEqual(train_universe_token_for_tiers(["A", "B"]), "pool")
        self.assertEqual(train_universe_token_for_tiers([]), "pool")

    def test_stamp_train_universe_pool_z(self):
        from core.research.feature_standardize import (
            stamp_train_universe,
            stamp_zscore_universe,
        )

        doc: dict = {}
        stamp_train_universe(doc, "tier_a", tier_codes=["600519", "000001"])
        self.assertEqual(doc["zscore_universe"], "pool")
        self.assertEqual(doc["train_universe"], "pool")
        self.assertNotIn("train_universe_tiers", doc)
        self.assertNotIn("tier_codes", doc)
        stamp_train_universe(
            doc, "tier", tiers=["A", "C"], tier_codes=["000001", "600519"]
        )
        self.assertEqual(doc["train_universe"], "pool")
        self.assertNotIn("train_universe_tiers", doc)
        self.assertNotIn("tier_codes", doc)
        stamp_zscore_universe(doc, "pool")
        self.assertEqual(doc["zscore_universe"], "pool")
        self.assertNotIn("zscore_universe_tiers", doc)
        stamp_train_universe(doc, "pool")
        self.assertEqual(doc["train_universe"], "pool")
        self.assertNotIn("train_universe_tiers", doc)

    def test_cross_section_zscore_y_keeps_clock_groups(self):
        from core.research.feature_standardize import (
            cross_section_zscore_matrix,
            cross_section_zscore_y,
        )

        y = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64)
        groups = [
            "2024-01-15|14:30",
            "2024-01-15|14:30",
            "2024-01-15|15:00",
            "2024-01-15|15:00",
        ]
        z, stats = cross_section_zscore_y(y, groups)
        self.assertEqual(sorted(stats.keys()), ["2024-01-15|14:30", "2024-01-15|15:00"])
        xz = cross_section_zscore_matrix(y.reshape(-1, 1), groups)
        np.testing.assert_allclose(z, xz.ravel(), atol=1e-12)

    def test_cross_section_zscore_y_length_mismatch_is_noop(self):
        from unittest import mock

        from core.research.feature_standardize import cross_section_zscore_y

        y = np.array([1.0, 2.0, 3.0], dtype=np.float64)
        with mock.patch(
            "core.research.feature_standardize.logger.warning"
        ) as warn:
            z, stats = cross_section_zscore_y(y, ["2024-01-01", "2024-01-01"])
        np.testing.assert_array_equal(z, y)
        self.assertEqual(stats, {})
        self.assertTrue(warn.called)

    def test_cross_section_zscore_y_panel_keep_mask(self):
        from core.research.feature_standardize import (
            cross_section_zscore_y,
            cross_section_zscore_y_panel,
        )

        ys = [0.0, 2.0, 4.0, 100.0]
        dates = ["2024-01-02"] * 4
        z, applied = cross_section_zscore_y_panel(
            ys, dates, keep_mask=[True, True, True, False], l2_clock=None
        )
        expect, _ = cross_section_zscore_y([0.0, 2.0, 4.0], dates[:3])
        self.assertTrue(applied)
        np.testing.assert_allclose(z[:3], expect, atol=1e-12)
        self.assertFalse(np.isfinite(z[3]))

    def test_cross_section_zscore_y_panel_length_mismatch(self):
        from unittest import mock

        from core.research.feature_standardize import cross_section_zscore_y_panel

        y = [1.0, 2.0, 3.0]
        with mock.patch(
            "core.research.feature_standardize.logger.warning"
        ) as warn:
            z, applied = cross_section_zscore_y_panel(
                y, ["2024-01-01"], l2_clock=None
            )
        np.testing.assert_allclose(z, y)
        self.assertFalse(applied)
        self.assertTrue(warn.called)

    def test_cross_section_zscore_y_list_matches_panel(self):
        from core.research.feature_standardize import (
            cross_section_zscore_y_list,
            cross_section_zscore_y_panel,
        )

        ys = [0.0, 2.0, 4.0, 100.0]
        dates = ["2024-01-02"] * 4
        keep = [True, True, True, False]
        z_arr, a1 = cross_section_zscore_y_panel(
            ys, dates, keep_mask=keep, l2_clock=None
        )
        z_list, a2 = cross_section_zscore_y_list(
            ys, dates, keep_mask=keep, l2_clock=None
        )
        self.assertEqual(a1, a2)
        self.assertEqual(len(z_list), 4)
        np.testing.assert_allclose(z_list[:3], z_arr[:3], atol=1e-12)
        self.assertFalse(math.isfinite(z_list[3]))


if __name__ == "__main__":
    unittest.main()
