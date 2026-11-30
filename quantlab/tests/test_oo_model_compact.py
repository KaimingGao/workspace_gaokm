"""ŷ_oo 紧凑矩阵 Ridge 与字典面板 OLS 的系数对齐。"""

from __future__ import annotations

import math
import os
import tempfile
import unittest

import numpy as np


class TestOoRidgeCompact(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prev = {
            "QUANTLAB_FEATURE_LAKE_DIR": os.environ.get("QUANTLAB_FEATURE_LAKE_DIR"),
            "QUANTLAB_DAY_CUBE_DIR": os.environ.get("QUANTLAB_DAY_CUBE_DIR"),
            "QUANTLAB_DAY_CUBE_GC": os.environ.get("QUANTLAB_DAY_CUBE_GC"),
        }
        os.environ["QUANTLAB_FEATURE_LAKE_DIR"] = os.path.join(self._tmp.name, "lake")
        os.environ["QUANTLAB_DAY_CUBE_DIR"] = os.path.join(self._tmp.name, "cubes")
        os.environ["QUANTLAB_DAY_CUBE_GC"] = "0"

    def tearDown(self) -> None:
        for key, val in self._prev.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    def test_matrix_matches_dict_panel(self) -> None:
        from core.research.factor_ols_fit import fit_factor_ols_from_panel
        from core.research.oo_model_compact import (
            OoPanelMatrix,
            fit_oo_ridge_matrix,
            predict_oo_matrix,
        )
        from core.signal.factors.alpha_oo import ALPHA_OO_FACTOR_KEY
        from core.signal.factors.meta.health import unsourced_factor_names
        from core.signal.factors.meta.registry import registered_factor_names

        registered = list(registered_factor_names())
        for key in ("momentum", "ma_slope", "value"):
            self.assertIn(key, registered)
        filler = next(
            n
            for n in registered
            if n
            not in ("momentum", "ma_slope", "value", ALPHA_OO_FACTOR_KEY)
        )
        banned = unsourced_factor_names()
        rng = np.random.default_rng(7)
        n = 120
        rows = []
        ys = []
        dates = []
        for i in range(n):
            momentum = float(40.0 + rng.normal(0.0, 12.0))
            row = {
                "momentum": None if i == 3 else momentum,
                "ma_slope": momentum + float(rng.normal(0.0, 0.05)),
                "value": None if i % 11 == 0 else float(50.0 + rng.normal(0.0, 9.0)),
                filler: float(50.0 + rng.normal(0.0, 0.2)),
                "alpha_oo": 50.0,
                "raw_aoo_YKMID": float(rng.normal(0.0, 0.15)),
                "raw_other_junk": 1.0,
            }
            if i < 5:
                row.pop("raw_aoo_YKMID")
            y = 0.03 * (momentum - 50.0) + float(rng.normal(0.0, 0.4))
            rows.append(row)
            ys.append(y)
            dates.append(f"2024-01-{(i % 27) + 1:02d}")

        panel = OoPanelMatrix()
        panel.add_stock_rows(rows[:40], ys[:40], dates[:40])
        panel.add_stock_rows(rows[40:], ys[40:], dates[40:])
        x_mat, y_mat, names, _dates = panel.finalize()
        self.assertNotIn("alpha_oo", names)
        self.assertNotIn("raw_other_junk", names)
        self.assertIn("raw_aoo_YKMID", names)
        self.assertIn("raw_aoo_OROC5", names)  # 现网全量 raw_aoo_*
        # 有 aoo_core 时丢掉重叠 z_oo（与 Tree 对齐）
        self.assertNotIn("z_oo_momentum", names)
        self.assertNotIn("z_oo_gap_risk", names)
        self.assertNotIn("z_oo_alpha_th", names)
        self.assertNotIn("z_oo_tail_anomaly", names)
        self.assertNotIn("z_oo_money_flow", names)
        self.assertEqual(len(names), 222)
        self.assertIn("raw_aoo_GAP", names)
        core = OoPanelMatrix(aoo_core_only=True)
        self.assertEqual(len(core.names), 65)

        _model, report = fit_oo_ridge_matrix(
            x_mat,
            y_mat,
            names,
            horizon_days=1,
            ridge_lambda=1.0,
            min_samples=24,
        )
        stripped = [
            {k: v for k, v in row.items() if str(k) not in banned} for row in rows
        ]
        dict_report = fit_factor_ols_from_panel(
            stripped,
            ys,
            horizon_days=1,
            fundamentals_used=False,
            pit_fundamentals=False,
            mode="watching_pooled",
            ridge_lambda=1.0,
        )
        self.assertTrue(dict_report.get("success"))
        self.assertTrue(report.get("success"))
        self.assertEqual(report.get("sample_count"), dict_report.get("sample_count"))
        dict_coef = dict_report["coefficients"]
        mat_coef = report["coefficients"]
        active = [k for k, v in dict_coef.items() if v is not None]
        self.assertTrue(active)
        self.assertNotIn(filler, active)
        for key in active:
            self.assertAlmostEqual(float(mat_coef[key]), float(dict_coef[key]), places=5)
        self.assertAlmostEqual(
            float(report["intercept"]), float(dict_report["intercept"]), places=5
        )
        for key in active:
            self.assertAlmostEqual(
                float(report["zscore_means"][key]),
                float(dict_report["zscore_means"][key]),
                places=4,
            )
            self.assertAlmostEqual(
                float(report["zscore_stds"][key]),
                float(dict_report["zscore_stds"][key]),
                places=4,
            )

        from core.signal.return_score import ReturnScoreModel

        dict_model = ReturnScoreModel.from_ols_report(dict_report)
        self.assertIsNotNone(dict_model)
        probe = [0, 3, 11, 40]
        preds = predict_oo_matrix(_model, x_mat, names, probe)
        for i, pred in zip(probe, preds):
            row = {}
            for j, name in enumerate(names):
                val = float(x_mat[i, j])
                if np.isfinite(val):
                    row[name] = val
            self.assertEqual(dict_model.predict(row), pred)

    def test_column_collinearity_matches_row_dicts(self) -> None:
        from core.research.beta_accuracy import (
            apply_collinearity_on_columns,
            apply_collinearity_policy,
        )
        from core.signal.factors.meta.collinearity import TREND_FAMILY

        a, b = TREND_FAMILY[0], TREND_FAMILY[1]
        xs = []
        ys = []
        for i in range(30):
            v = float(i)
            xs.append({a: v, b: v + 0.01 * i, "value": float(i % 3)})
            ys.append(v * 0.1)
        kept, dropped, _meta = apply_collinearity_policy(
            xs, [a, b, "value"], policy="drop_redundant", ys=ys
        )
        columns = {
            a: [row[a] for row in xs],
            b: [row[b] for row in xs],
        }
        kept2, dropped2, _meta2 = apply_collinearity_on_columns(
            columns, [a, b, "value"], ys, policy="drop_redundant"
        )
        self.assertEqual(kept2, kept)
        self.assertEqual(dropped2, dropped)
        self.assertEqual(len(dropped), 1)

    def test_parallel_blocks_match_serial(self) -> None:
        from core.research.oo_model_compact import assemble_oo_panels

        def bars_for(seed: int, n: int = 80):
            rng = np.random.default_rng(seed)
            px = 15.0 + seed
            out = []
            for i in range(n):
                o = px
                c = px * (1.0 + float(rng.normal(0.0, 0.01)))
                out.append(
                    {
                        "date": f"2023-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                        "open": o,
                        "high": max(o, c) * 1.01,
                        "low": min(o, c) * 0.99,
                        "close": c,
                        "volume": 1_000_000.0 + float(i),
                    }
                )
                px = c
            return out

        items = [(f"{i:06d}", bars_for(i)) for i in range(4)]
        x1, y1, names1, d1 = assemble_oo_panels(items, horizon_days=1, workers=1)
        x2, y2, names2, d2 = assemble_oo_panels(items, horizon_days=1, workers=2)
        self.assertEqual(names1, names2)
        self.assertEqual(d1, d2)
        self.assertEqual(y1.shape, y2.shape)
        self.assertTrue(np.allclose(y1, y2, equal_nan=True))
        self.assertTrue(np.allclose(x1, x2, equal_nan=True))

    def test_resolve_workers_caps_and_keeps_small_jobs_serial(self) -> None:
        from unittest.mock import patch

        from core.research.oo_model_compact import _resolve_workers

        with patch.dict(os.environ, {"OO_RIDGE_WORKERS": "4"}):
            self.assertEqual(_resolve_workers(300, None), 4)
            self.assertEqual(_resolve_workers(3, None), 1)
        self.assertEqual(_resolve_workers(300, 8), 8)
        self.assertEqual(_resolve_workers(300, 16), 8)
        self.assertEqual(_resolve_workers(1, 2), 1)

    def test_stack_aligns_extra_column_and_skips_empty(self) -> None:
        from core.research.oo_model_compact import OoPanelMatrix, _stack_blocks

        base = OoPanelMatrix().names
        extra = base + ["raw_aoo_EXTRA_TEST"]
        n = 2
        x_base = np.ones((n, len(base)), dtype=np.float64)
        x_extra = np.concatenate(
            [np.ones((n, len(base))), np.full((n, 1), 7.0)], axis=1
        )
        empty = np.zeros((0, len(base)), dtype=np.float64)
        x, y, names, dates, codes = _stack_blocks(
            [
                (empty, np.zeros((0,)), base, []),
                (x_base, np.array([1.0, 2.0]), base, ["2024-01-02", "2024-01-03"]),
                (x_extra, np.array([3.0, 4.0]), extra, ["2024-01-04", "2024-01-05"]),
            ],
            item_codes=["skip", "000001", "000002"],
        )
        self.assertEqual(names[-1], "raw_aoo_EXTRA_TEST")
        self.assertEqual(dates, ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"])
        self.assertEqual(y.tolist(), [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(codes, ["000001", "000001", "000002", "000002"])
        self.assertTrue(np.isnan(x[0, -1]))
        self.assertEqual(float(x[2, -1]), 7.0)

    def test_stack_blocks_rejects_none_part(self) -> None:
        from core.research.oo_model_compact import OoPanelMatrix, _stack_blocks

        base = OoPanelMatrix().names
        x = np.ones((1, len(base)), dtype=np.float64)
        with self.assertRaisesRegex(RuntimeError, "分块缺失"):
            _stack_blocks(
                [None, (x, np.array([1.0]), base, ["2024-01-02"])],
                item_codes=["000001", "000002"],
            )

    def test_row_idx_matches_sliced_matrix(self) -> None:
        from core.research.oo_model_compact import fit_oo_ridge_matrix

        rng = np.random.default_rng(0)
        n = 80
        names = ["momentum", "value"]
        x = np.column_stack(
            [rng.normal(50, 12, n), rng.normal(50, 10, n)]
        )
        y = 0.02 * (x[:, 0] - 50.0) + rng.normal(0, 0.3, n)
        idx = list(range(0, n, 2))
        _m1, via_idx = fit_oo_ridge_matrix(
            x, y, names, row_idx=idx, min_samples=24, ridge_lambda=1.0, horizon_days=1
        )
        _m2, via_slice = fit_oo_ridge_matrix(
            x[idx], y[idx], names, min_samples=24, ridge_lambda=1.0, horizon_days=1
        )
        self.assertTrue(via_idx.get("success"))
        self.assertEqual(via_idx["coefficients"], via_slice["coefficients"])
        self.assertEqual(via_idx["intercept"], via_slice["intercept"])
        self.assertEqual(via_idx["sample_count"], via_slice["sample_count"])

    def test_stock_job_error_names_the_code(self) -> None:
        from core.research.oo_model_compact import _oo_stock_job

        with self.assertRaises(RuntimeError) as ctx:
            _oo_stock_job(("600000", [], "bad-horizon", True))
        self.assertIn("600000", str(ctx.exception))

    def test_stock_job_accepts_legacy_3tuple(self) -> None:
        """父进程旧 3 元组 + 子进程新代码时不应 unpack 炸。"""
        from core.research.oo_model_compact import _oo_stock_job

        x, y, names, dates = _oo_stock_job(("600000", [], 1))
        self.assertEqual(int(x.shape[0]), 0)
        self.assertEqual(int(y.shape[0]), 0)
        self.assertEqual(dates, [])
        self.assertTrue(names)

class TestOoFiniteLabels(unittest.TestCase):
    def test_ic_and_sign_hit_drop_nan_labels(self) -> None:
        from core.research.oo_model import _oo_ic, _oo_sign_hit
        from core.research.oos_finite import as_float, finite_xy, n_label_nan

        preds = [0.2, -0.4, 0.8, -0.3, 0.6, 1.1]
        ys = [0.1, -0.2, 0.5, -0.4, 0.3, 0.9]
        ic = _oo_ic(preds, ys)
        self.assertIsNotNone(ic)
        self.assertEqual(ic, _oo_ic(preds + [0.7], ys + [float("nan")]))
        self.assertIsNone(_oo_ic([1.0, 2.0, 3.0, 4.0, 5.0], [float("nan")] * 5))

        hit_preds = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
        self.assertAlmostEqual(
            _oo_sign_hit(hit_preds, [1.0, 1.0, 1.0, 1.0, 1.0, float("nan")]),
            1.0,
            places=4,
        )
        self.assertEqual(n_label_nan([1.0, float("nan"), 2.0]), 1)
        self.assertEqual(n_label_nan([1.0, 2.0]), 0)
        self.assertTrue(math.isnan(as_float(None)))
        self.assertTrue(math.isnan(as_float("bad")))
        self.assertTrue(math.isnan(as_float(float("inf"))))
        self.assertFalse(finite_xy(1.0, float("inf")))

class TestPrepareMatrixSparseCoverage(unittest.TestCase):
    def test_mostly_empty_column_does_not_shrink_rows(self) -> None:
        """多数日子为空的列应剔除，不能把训练行收成那几天。"""
        from core.research.oo_model_compact import _prepare_matrix

        n = 200
        x = np.zeros((n, 3), dtype=np.float64)
        x[:, 0] = np.linspace(0.0, 1.0, n)
        x[:, 1] = np.linspace(1.0, 2.0, n)
        x[:, 2] = np.nan
        x[:45, 2] = np.linspace(0.0, 1.0, 45)
        y = np.linspace(-1.0, 1.0, n)
        x_c, y_c, active, _ex, meta = _prepare_matrix(x, y, ["dense_a", "dense_b", "sparse"])
        self.assertEqual(active, ["dense_a", "dense_b"])
        self.assertIn("sparse", meta["dropped_sparse"])
        self.assertEqual(meta["complete_sample_count"], n)
        self.assertEqual(y_c.shape[0], n)
        self.assertEqual(x_c.shape, (n, 2))

    def test_thin_intersection_drops_emptiest_column(self) -> None:
        """两列各自过了 1/4，交集仍不到 1/4 时丢掉更空的那列。"""
        from core.research.oo_model_compact import _prepare_matrix

        n = 200
        x = np.full((n, 2), np.nan, dtype=np.float64)
        x[:120, 0] = np.linspace(0.0, 1.0, 120)
        x[80:, 1] = np.linspace(0.0, 1.0, 120)
        y = np.linspace(-1.0, 1.0, n)
        _x_c, y_c, active, _ex, meta = _prepare_matrix(x, y, ["left", "right"])
        self.assertEqual(len(active), 1)
        self.assertIn(active[0], ("left", "right"))
        self.assertEqual(meta["complete_sample_count"], 120)
        self.assertEqual(y_c.shape[0], 120)
        self.assertTrue(meta["dropped_for_coverage"])

    def test_dict_panel_and_keepall_matrix_drop_the_same_sparse_column(self) -> None:
        """字典面板和 τc 矩阵与 ŷ_oo 矩阵用同一道 1/4 门槛。"""
        from core.research.factor_ols_fit import _prepare_complete_panel
        from core.research.panel_matrix import _prepare_complete_matrix

        n = 200
        rows = []
        for i in range(n):
            rows.append(
                {
                    "dense_a": float(i),
                    "dense_b": float(i) + 1.0,
                    "sparse": float(i) if i < 45 else None,
                }
            )
        ys = [float(i) for i in range(n)]
        _xs, _ys, active, _ex, meta = _prepare_complete_panel(
            rows, ys, ["dense_a", "dense_b", "sparse"]
        )
        self.assertEqual(active, ["dense_a", "dense_b"])
        self.assertIn("sparse", meta["dropped_sparse"])
        self.assertEqual(meta["complete_sample_count"], n)

        x = np.zeros((n, 3), dtype=np.float64)
        x[:, 0] = np.linspace(0.0, 1.0, n)
        x[:, 1] = np.linspace(1.0, 2.0, n)
        x[:, 2] = np.nan
        x[:45, 2] = np.linspace(0.0, 1.0, 45)
        y = np.linspace(-1.0, 1.0, n)
        _x_c, y_c, active_m, _ex_m, meta_m = _prepare_complete_matrix(
            x, y, ["dense_a", "dense_b", "sparse"]
        )
        self.assertEqual(active_m, ["dense_a", "dense_b"])
        self.assertIn("sparse", meta_m["dropped_sparse"])
        self.assertEqual(meta_m["complete_sample_count"], n)
        self.assertEqual(y_c.shape[0], n)


class TestPrepareMatrixRowSlice(unittest.TestCase):
    def test_row_pos_column_fill_matches_direct_slice(self) -> None:
        """按列写入的训练矩阵须与先切行再升 float64 一致，含缺测行剔除。"""
        from core.research.oo_model_compact import _prepare_matrix

        rng = np.random.RandomState(0)
        x = rng.randn(40, 3).astype(np.float32)
        x[10, 1] = np.nan
        y = rng.randn(40).astype(np.float32)
        names = ["a", "b", "c"]
        row_pos = np.arange(4, 36, dtype=np.int64)
        x_c, y_c, active, _ex, meta = _prepare_matrix(
            x, y, names, row_pos=row_pos
        )
        self.assertEqual(active, names)
        kept = [i for i in row_pos.tolist() if i != 10]
        expect = np.asarray(x[np.asarray(kept)], dtype=np.float64)
        np.testing.assert_allclose(x_c, expect)
        np.testing.assert_allclose(y_c, np.asarray(y[np.asarray(kept)], dtype=np.float64))
        self.assertEqual(meta["complete_sample_count"], len(kept))
        self.assertEqual(x_c.dtype, np.float64)

    def test_float32_dtype_stays_float32(self) -> None:
        """枢纽拟合把训练矩阵留在 float32，数值仍与 float64 切片一致。"""
        from core.research.oo_model_compact import _prepare_matrix

        rng = np.random.RandomState(1)
        x = rng.randn(40, 3).astype(np.float32)
        y = rng.randn(40).astype(np.float32)
        names = ["a", "b", "c"]
        row_pos = np.arange(4, 36, dtype=np.int64)
        x_c, y_c, active, _ex, meta = _prepare_matrix(
            x, y, names, row_pos=row_pos, dtype=np.float32
        )
        self.assertEqual(active, names)
        self.assertEqual(x_c.dtype, np.float32)
        self.assertEqual(y_c.dtype, np.float64)
        kept = np.arange(4, 36, dtype=np.int64)
        np.testing.assert_allclose(x_c, np.asarray(x[kept], dtype=np.float32))
        self.assertEqual(meta["complete_sample_count"], int(kept.size))


class TestOoMatrixPredictPartialCube(unittest.TestCase):
    def test_missing_cube_day_is_only_that_row(self) -> None:
        from unittest import mock

        from core.research.oo_model_compact import predict_oo_matrix

        class _Model:
            coefficients = {"f0": 2.0}
            intercept = 0.5
            feature_zscore = True
            zscore_scope = "cross_section"
            z_means: dict = {}
            z_stds: dict = {}

        def _kept(x, names, groups, **_kw):
            self.assertEqual(list(groups), ["2026-11-20", "2026-11-24", "2026-11-23"])
            return np.array([[1.0], [3.0]], dtype=np.float64), np.array([0, 2])

        with mock.patch(
            "core.research.materialize.cube_z.cs_z_kept_rows",
            side_effect=_kept,
        ):
            out = predict_oo_matrix(
                _Model(),
                np.ones((3, 1)),
                ["f0"],
                [0, 1, 2],
                row_dates=["2026-11-20", "2026-11-24", "2026-11-23"],
            )
        self.assertEqual(out, [2.5, None, 6.5])


class TestReleaseFitPanel(unittest.TestCase):
    def test_overflow_becomes_nan_and_source_stays(self) -> None:
        from core.research.oo_model_compact import _release_fit_panel

        src = np.array([[1.5, 1e40], [np.nan, np.inf]], dtype=np.float64)
        out = _release_fit_panel(src)
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(out.flags.c_contiguous and out.flags.writeable)
        self.assertAlmostEqual(float(out[0, 0]), 1.5)
        self.assertTrue(np.isnan(out[0, 1]))
        self.assertTrue(np.isnan(out[1, 0]))
        self.assertTrue(np.isnan(out[1, 1]))
        self.assertEqual(src.dtype, np.float64)
        self.assertTrue(np.isfinite(src[0, 1]))


if __name__ == "__main__":
    unittest.main()
