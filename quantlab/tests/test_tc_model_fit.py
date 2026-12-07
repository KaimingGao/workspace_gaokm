"""R0/R1/R2 ŷ_τ 面板与事件/舆情扩展测试（`tau_*` 为主）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch


@contextmanager
def _patch_cube_cs_z_for_synthetic():
    """无 L2 仓时：截面 z 走批内，勿因缺 Cube 把合成拟合打空。"""
    import numpy as np
    from core.research.feature_standardize import cross_section_zscore_matrix

    def _cs_prefer(raw, names, groups, **_kw):
        z = cross_section_zscore_matrix(raw, groups)
        return np.where(np.isfinite(z), z, 0.0)

    def _align(x, y, dates, **_kw):
        arr_x = np.asarray(x, dtype=np.float64)
        arr_y = np.asarray(y, dtype=np.float64)
        n = int(arr_x.shape[0])
        mask = np.ones(n, dtype=bool)
        dates_out = [str(d or "")[:10] for d in dates]
        return arr_x, arr_y, dates_out, mask

    with patch(
        "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
        side_effect=_cs_prefer,
    ), patch(
        "core.research.materialize.cube_z.align_fit_rows_to_l2",
        side_effect=_align,
    ), patch(
        "core.research.materialize.cube_z.groups_with_day_cube",
        side_effect=lambda groups, **_kw: (
            __import__("numpy").ones(len(groups or []), dtype=bool),
            [],
        ),
    ):
        yield


def _bars(n: int = 40, start: float = 10.0):
    from datetime import date, timedelta

    out = []
    px = start
    d0 = date(2025, 6, 1)
    for i in range(n):
        o = px
        c = px * (1.01 if i % 3 else 0.99)
        day = d0 + timedelta(days=i)
        out.append(
            {
                "date": day.isoformat(),
                "open": round(o, 4),
                "high": round(max(o, c) * 1.01, 4),
                "low": round(min(o, c) * 0.99, 4),
                "close": round(c, 4),
                "volume": 1e6 + i * 1000,
            }
        )
        px = c
    return out

class TestTcPanel(unittest.TestCase):
    def test_open_panel_shapes(self):
        from core.research.tau_panel import collect_tau_open_panel

        xs, ys, dates, metas = collect_tau_open_panel(_bars(35), stock_code="000001")
        self.assertGreater(len(ys), 5)
        self.assertEqual(len(xs), len(ys))
        self.assertIn("gap_pct", xs[0])
        self.assertIn("gap_atr", xs[0])
        self.assertNotIn("momentum", xs[0])
        self.assertIn("y_τc", metas[0])
        self.assertNotIn("y_rem", metas[0])

    def test_breadth_and_theme_weights(self):
        from core.research.tau_panel import (
            attach_cross_section_breadth,
            collect_tau_open_panel,
            theme_sample_weights,
        )

        panels = []
        for code, start in (("A", 10.0), ("B", 20.0), ("C", 15.0)):
            xs, ys, dates, metas = collect_tau_open_panel(
                _bars(30, start=start), stock_code=code
            )
            panels.append(
                {"code": code, "xs": xs, "ys": ys, "dates": dates, "metas": metas}
            )
        enriched = attach_cross_section_breadth(panels, gap_trigger_pct=0.5)
        self.assertIn("sector_gap_breadth", enriched[0]["xs"][0])
        self.assertIn("gap_vs_sector", enriched[0]["xs"][0])
        w = theme_sample_weights(enriched[0]["metas"], theme_boost=2.0)
        self.assertEqual(len(w), len(enriched[0]["metas"]))

    def test_matrix_theme_fills_canon_column(self):
        """入模列只有 z_τc_* 时，主题必须写进 z_τc_theme_day，不能只留在裸名。"""
        import numpy as np

        from core.research.tau_panel import attach_cross_section_breadth

        names = [
            "z_τc_gap_pct",
            "z_τc_theme_day",
            "z_τc_sector_gap_breadth",
            "z_τc_gap_vs_sector",
        ]
        # 池静（广度与 |gap| 中位都低于门槛），只有本票大缺口记主题。
        gaps = [0.2, 3.0, 0.1]
        x = np.full((3, len(names)), np.nan, dtype=np.float64)
        x[:, 0] = gaps
        day = "2026-09-28"
        panel = {
            "code": "",
            "xs": [],
            "X": x,
            "x_names": list(names),
            "ys": [0.0, 0.0, 0.0],
            "dates": [day, day, day],
            "metas": [
                {"date": day, "stock_code": code, "tau": "open"}
                for code in ("000001", "000002", "600519")
            ],
        }
        out = attach_cross_section_breadth([panel], gap_trigger_pct=2.0)
        got = np.asarray(out[0]["X"])
        self.assertEqual(list(out[0]["x_names"]), names)
        self.assertEqual(got.shape, x.shape)
        self.assertEqual([float(v) for v in got[:, 1]], [0.0, 1.0, 0.0])

    def test_breadth_land_check_flags_unwritten_canon(self):
        import numpy as np

        from core.research.tau_panel import _breadth_columns_not_landed

        cols = {"theme_day": np.array([0.0, 1.0])}
        blank = np.full((2, 1), np.nan)
        missed = _breadth_columns_not_landed(
            blank, 2, {"z_τc_theme_day": 0}, cols
        )
        self.assertEqual(missed, ["theme_day[0]x2"])
        landed = np.array([[0.0], [1.0]])
        self.assertEqual(
            _breadth_columns_not_landed(landed, 2, {"z_τc_theme_day": 0}, cols),
            [],
        )

    def test_sector_relative_gap_uses_peer_median(self):
        from core.research.tau_panel import (
            gap_vs_sector_value,
            sector_gap_reference_by_code,
        )

        gaps = {"600519": 3.0, "600036": 1.0, "601318": 2.0, "000001": 5.0}
        sm = {
            "600519": "银行",
            "600036": "银行",
            "601318": "银行",
            "000001": "地产",
        }
        ref = sector_gap_reference_by_code(gaps, sector_map=sm, min_sector_n=3)
        self.assertAlmostEqual(ref["600519"], 2.0)
        self.assertAlmostEqual(gap_vs_sector_value(3.0, ref["600519"]), 1.0)
        # 地产仅 1 只 → 回退全截面中位 2.5
        self.assertAlmostEqual(ref["000001"], 2.5)
        self.assertAlmostEqual(gap_vs_sector_value(5.0, ref["000001"]), 2.5)

    def test_gap_atr_scales_by_volatility(self):
        from core.research.tau_panel import gap_atr_from_hist

        quiet = [
            {"high": 10.1, "low": 9.9, "close": 10.0},
            {"high": 10.12, "low": 9.88, "close": 10.0},
        ] * 8
        noisy = [
            {"high": 12.0, "low": 8.0, "close": 10.0},
            {"high": 11.5, "low": 8.5, "close": 10.0},
        ] * 8
        q = gap_atr_from_hist(2.0, quiet)
        n = gap_atr_from_hist(2.0, noisy)
        self.assertIsNotNone(q)
        self.assertIsNotNone(n)
        self.assertGreater(q, n)

class TestTcModelFit(unittest.TestCase):
    def test_gap_pct_stays_when_not_constant(self):
        """百分点 gap 标准差可以很小，仍入模。真常数另剔。"""
        from core.research.factor_ols_fit import _prepare_complete_panel

        xs = []
        ys = []
        for i in range(40):
            gap = (i % 7) * 0.4 - 1.2
            xs.append(
                {
                    "momentum": 40.0 + (i % 11) * 4.0,
                    "quality": 35.0 + (i % 9) * 5.0,
                    "relative_strength": 30.0 + (i % 8) * 4.5,
                    "gap_pct": gap,
                    "open_gap": gap,
                    "sector_gap_breadth": 0.02 + (i % 5) * 0.01,
                    "theme_day": 1.0 if i % 4 == 0 else 0.0,
                }
            )
            ys.append(0.1 * gap + 0.01 * (i % 3))
        feats = [
            "momentum",
            "quality",
            "relative_strength",
            "gap_pct",
            "open_gap",
            "sector_gap_breadth",
            "theme_day",
        ]
        _, _, active, _, meta = _prepare_complete_panel(xs, ys, feats)
        self.assertIn("gap_pct", active)
        self.assertNotIn("gap_pct", meta.get("dropped_constant") or [])

    def test_oos_by_tau_buckets(self):
        from core.research.tc_model import _oos_by_tau

        preds = [1.0] * 5 + [-1.0] * 5 + [1.0] * 5 + [1.0] * 5
        ys = [1.0] * 5 + [-1.0] * 5 + [1.0] * 5 + [-1.0] * 5
        metas = [{"tau": "09:45"}] * 10 + [{"tau": "10:30"}] * 10
        by = _oos_by_tau(preds, ys, metas)
        self.assertEqual(by["09:45"]["n"], 10)
        self.assertEqual(by["10:30"]["n"], 10)
        self.assertAlmostEqual(by["09:45"]["sign_hit"], 1.0)
        self.assertAlmostEqual(by["10:30"]["sign_hit"], 0.5)

    def test_fit_synthetic_pool(self):
        from core.research.tc_model import fit_tau_model_report, persist_tau_model

        stock_bars = [
            {"code": "A", "bars": _bars(90, 10)},
            {"code": "B", "bars": _bars(90, 12)},
            {"code": "C", "bars": _bars(90, 8)},
        ]
        with _patch_cube_cs_z_for_synthetic():
            report = fit_tau_model_report(
                stock_bars, ridge_lambda=1.0, theme_boost=1.5
            )
        self.assertTrue(report.get("success"), report.get("error"))
        self.assertEqual(report.get("task"), "tc_lgb")
        self.assertEqual(report.get("backend"), "lightgbm")
        self.assertFalse(report.get("residualized"))
        self.assertEqual(report.get("target"), "tau_to_close_z")
        self.assertIn("return_model", report)
        self.assertIn("oos", report)
        self.assertEqual(report.get("tau"), "open")
        self.assertEqual(report.get("schema"), "tau_lgb_v1")
        rm = report["return_model"]
        self.assertEqual(rm.get("backend"), "lightgbm")
        self.assertTrue(rm.get("feature_names") or rm.get("booster"))
        self.assertEqual((rm.get("y_spec") or {}).get("tau"), "open")
        feat_names = [str(n) for n in (rm.get("feature_names") or [])]
        self.assertNotIn("momentum", feat_names)
        self.assertNotIn("quality", feat_names)
        extras = rm.get("extra_features") or []
        self.assertIn("z_τc_gap_atr", extras)
        self.assertIn("z_τc_gap_vs_sector", extras)
        self.assertIn("z_τc_theme_day", extras)
        self.assertIn("z_τc_yclose_loc", extras)
        self.assertTrue(any(str(k).startswith("raw_atc_") for k in extras))
        # 近3日动量已进 alpha_tc，不再作为 Z 列
        self.assertNotIn("mom3_pct", extras)
        self.assertIn("z_τc_tau_lag1", extras)
        self.assertIn("z_τc_tau_ma5", extras)
        self.assertTrue(report.get("include_alpha_tc"))
        self.assertGreater(int(report.get("n_alpha_tc_features") or 0), 0)
        self.assertEqual(report.get("feature_pack"), "alpha_τc")
        self.assertEqual(report.get("feature_pack_formula"), "z_τc_* ∪ raw_atc_*")
        self.assertTrue(
            any(str(k).startswith("raw_atc_") for k in extras)
        )
        self.assertNotIn("prefix_complexity", extras)
        self.assertNotIn("prefix_tpd", extras)
        self.assertNotIn("t_hi_frac", extras)
        oos = report.get("oos") or {}
        self.assertIn("by_theme", oos)
        self.assertEqual(oos.get("by_tau") or {}, {})
        self.assertIn("theme", oos.get("by_theme") or {})
        self.assertIn("normal", oos.get("by_theme") or {})
        self.assertIn("theme_counts", oos)
        self.assertIn("theme_trigger_sensitivity", oos)
        self.assertIn("buckets", oos)
        self.assertIn("abs_ge_0_4", oos.get("buckets") or {})
        self.assertIn("abs_ge_0_6", oos.get("buckets") or {})
        self.assertIn("residual_var", oos)
        self.assertTrue(oos.get("y_cross_section_zscore"))
        self.assertTrue(report.get("y_cross_section_zscore"))
        self.assertIn("promote_gate", report)
        reasons = rm.get("exclusion_reasons") or {}
        self.assertNotIn("z_τc_gap_pct", reasons)

        with tempfile.TemporaryDirectory() as tmp:
            live = os.path.join(tmp, "live")
            os.makedirs(live, exist_ok=True)
            # 合成池 sample_count≪归档门槛；本测只验落盘路径，跳过残缺拒写。
            with patch("core.paths.LIVE_DIR", live), patch(
                "core.research.model_versions.refuse_incomplete_suite_doc",
                return_value=None,
            ):
                blocked = persist_tau_model(report, note="test", role="research")
                gate = report.get("promote_gate") or {}
                if not gate.get("ok"):
                    self.assertFalse(blocked.get("success"))
                    self.assertIn("promote", str(blocked.get("error") or "").lower())
                    saved_r = persist_tau_model(
                        report, note="test", force=True, role="research"
                    )
                else:
                    saved_r = blocked
                self.assertTrue(saved_r.get("success"), saved_r)
                saved = persist_tau_model(report, note="test", role="live")
                self.assertTrue(saved.get("success"), saved)
                self.assertEqual(saved.get("promoted_from"), "research")
                self.assertEqual(saved.get("schema"), "tau_lgb_v1")
                self.assertTrue(os.path.isfile(os.path.join(live, "tau_lgb_model.json")))
                from core.research.tc_model import load_tau_model, predict_tau_from_features

                doc = load_tau_model()
                self.assertIsNotNone(doc)
                self.assertEqual(doc.get("schema"), "tau_lgb_v1")
                self.assertEqual(doc.get("tau"), "open")
                self.assertEqual(doc.get("dual_score_head"), "predicted_score_tau")
                yhat = predict_tau_from_features(
                    {
                        "gap_pct": 2.5,
                        "open_gap": 2.5,
                        "sector_gap_breadth": 0.6,
                        "theme_day": 1.0,
                        "yclose_loc": 0.55,
                    },
                    model_doc=doc,
                )
                # 缺特征按均值填 z=0，应能出数（不再因部分特征缺失整段 None）
                self.assertIsNotNone(yhat)
                self.assertTrue(doc.get("return_model"))
                from core.research.tc_model import explain_tau_prediction

                expl = explain_tau_prediction(
                    {
                        "gap_pct": 2.5,
                        "open_gap": 2.5,
                        "sector_gap_breadth": 0.6,
                        "theme_day": 1.0,
                        "yclose_loc": 0.55,
                    },
                    model_doc=doc,
                )
                self.assertIsNotNone(expl)
                self.assertIn("terms", expl)
                self.assertAlmostEqual(float(expl["total"]), float(yhat), places=4)

    def test_fit_tau_model_alpha_tc_pack(self):
        from core.research.tc_model import fit_tau_model_report

        stock_bars = [
            {"code": "A", "bars": _bars(90, 10)},
            {"code": "B", "bars": _bars(90, 12)},
            {"code": "C", "bars": _bars(90, 8)},
            {"code": "D", "bars": _bars(90, 15)},
        ]
        ticks: list = []
        with _patch_cube_cs_z_for_synthetic():
            on = fit_tau_model_report(
                stock_bars,
                holdout_trading_days=5,
                progress_cb=lambda c, t, m: ticks.append((c, t, str(m))),
            )
        self.assertTrue(on.get("success"), on.get("error"))
        self.assertTrue(on.get("include_alpha_tc"))
        self.assertGreater(int(on.get("n_alpha_tc_features") or 0), 0)
        self.assertEqual(on.get("feature_pack"), "alpha_τc")
        extras_on = (on.get("return_model") or {}).get("extra_features") or []
        self.assertTrue(any(str(k).startswith("raw_atc_") for k in extras_on))
        # 组面板阶段须刷进度，勿长期停在「准备…」
        self.assertTrue(ticks, "progress_cb should fire during fit")
        self.assertTrue(
            any(
                "面板" in m or "LightGBM" in m or "Ridge" in m or "截面" in m
                for _, _, m in ticks
            ),
            ticks[:8],
        )

    def test_tau_promote_gate(self):
        from core.research.tc_model import tau_promote_gate

        bad = tau_promote_gate({"oos": {"sign_hit": 0.5, "n_valid": 40}})
        self.assertFalse(bad.get("ok"))
        self.assertTrue(bad.get("blockers"))

        weak_strong = tau_promote_gate(
            {
                "oos": {
                    "sign_hit": 0.58,
                    "n_valid": 100,
                    "buckets": {"abs_ge_0_6": {"n": 40, "sign_hit": 0.50}},
                }
            }
        )
        self.assertFalse(weak_strong.get("ok"))

        ok = tau_promote_gate(
            {
                "oos": {
                    "sign_hit": 0.58,
                    "n_valid": 100,
                    "buckets": {"abs_ge_0_6": {"n": 40, "sign_hit": 0.62}},
                }
            }
        )
        self.assertTrue(ok.get("ok"))

    def test_persist_uses_last_report_without_refit(self):
        from core.research.tc_model import (
            load_tau_last_report,
            persist_tau_model,
            save_tau_last_report,
        )

        ridge_dummy = {
            "success": True,
            "schema": "tau_ridge_v11",
            "return_model": {
                "coefficients": {"gap_pct": 0.1},
                "intercept": 0.0,
                "y_spec": {"formula": "close[T]/open[T]-1", "tau": "open", "unit": "pct"},
            },
            "oos": {
                "ic": 0.09,
                "sign_hit": 0.60,
                "n_valid": 100,
                "buckets": {"abs_ge_0_6": {"n": 40, "sign_hit": 0.62}},
            },
            "sample_count": 10,
            "stock_count": 3,
        }
        lgb_dummy = {
            "success": True,
            "schema": "tau_lgb_v1",
            "backend": "lightgbm",
            "return_model": {
                "schema": "tau_lgb_v1",
                "backend": "lightgbm",
                "solver": "lightgbm",
                "feature_names": ["gap_pct", "gap_atr", "ret_open_to_tau"],
                "booster": {"payload_b64": "B" * 64, "format": "lgb"},
                "coefficients": {},
                "intercept": 0.0,
                "y_spec": {"formula": "close[T]/open[T]-1", "tau": "open", "unit": "pct"},
            },
            "oos": {
                "ic": 0.09,
                "sign_hit": 0.60,
                "n_valid": 100,
                "buckets": {"abs_ge_0_6": {"n": 40, "sign_hit": 0.62}},
            },
            "sample_count": 2000,
            "stock_count": 3,
        }
        with tempfile.TemporaryDirectory() as tmp:
            live = os.path.join(tmp, "live")
            os.makedirs(live, exist_ok=True)
            with patch("core.paths.LIVE_DIR", live):
                rejected = persist_tau_model(
                    ridge_dummy, note="old ridge", role="research", force=True
                )
                self.assertFalse(rejected.get("success"))
                self.assertIn("LightGBM", str(rejected.get("error") or ""))

                save_tau_last_report(lgb_dummy)
                last = load_tau_last_report()
                self.assertIsNotNone(last)
                self.assertTrue(
                    persist_tau_model(
                        last, note="from last", role="research", force=True
                    ).get("success")
                )
                saved = persist_tau_model(last, note="from last", role="live")
                self.assertTrue(saved.get("success"), saved)
                from core.research.tc_model import load_tau_model

                doc = load_tau_model()
                rm = doc.get("return_model") or {}
                self.assertEqual(doc.get("schema"), "tau_lgb_v1")
                self.assertEqual(
                    rm.get("feature_names"),
                    ["gap_pct", "gap_atr", "ret_open_to_tau"],
                )
                self.assertEqual(rm.get("backend"), "lightgbm")

class TestSentimentBullish(unittest.TestCase):
    def test_bullish_theme_badge_only(self):
        from core.sentiment_prior import build_sentiment_prior

        prior = build_sentiment_prior(
            {"label": "bullish", "score": 0.8},
            config={
                "sentiment": {
                    "prior": {
                        "mode": "gate",
                        "reduce_avoid_on_bullish": True,
                        "warn_only": True,
                    }
                }
            },
        )
        self.assertTrue(prior.get("bullish_theme"))
        self.assertEqual(prior.get("mode"), "off")
        self.assertEqual(prior.get("actions") or [], [])
        kinds = {h.get("kind") for h in (prior.get("risk_hints") or [])}
        self.assertIn("sentiment_bullish", kinds)

class TestEventBreadth(unittest.TestCase):
    def test_sector_breadth_helper(self):
        from core.event_prior import sector_gap_breadth

        b = sector_gap_breadth({"a": 3.0, "b": 1.0, "c": 2.5}, gap_trigger_pct=2.0)
        self.assertAlmostEqual(b, 2 / 3, places=3)

    def test_sector_peers_mode(self):
        from core.event_prior import compute_sector_gap_breadth_live

        quotes = {
            "000001": {
                "success": True,
                "open": "10.2元",
                "prev_close": 10.0,
                "price_raw": 10.5,
                "change_raw": 2.0,
            },
            "000002": {
                "success": True,
                "open": "20.4元",
                "prev_close": 20.61,
                "price_raw": 20.0,
                "change_raw": -1.0,
            },
            "600000": {
                "success": True,
                "open": "8.2元",
                "prev_close": 8.12,
                "price_raw": 8.0,
                "change_raw": 1.0,
            },
        }
        with patch(
            "core.portfolio_optimize.load_sector_map",
            return_value={"000001": "银行", "000002": "银行", "600000": "银行", "300750": "新能源"},
        ), patch(
            "core.ports.market.batch_query_quotes", return_value={}
        ):
            out = compute_sector_gap_breadth_live(
                ["000001", "000002", "600000", "300750"],
                quotes=quotes,
                focus_code="000001",
                use_sector_peers=True,
                gap_trigger_pct=1.0,
            )
        self.assertEqual(out.get("universe_mode"), "sector_peers")
        self.assertIn("000001", out.get("peer_codes") or [])
        self.assertNotIn("300750", out.get("peer_codes") or [])

    def test_pool_shared_breadth_no_peers(self):
        """刷簿：整池 quotes 一次算共享 breadth（与 rem 按日广度同构）。"""
        from core.event_prior import compute_sector_gap_breadth_live

        quotes = {
            "000001": {
                "success": True,
                "open": "10.3元",
                "prev_close": 10.098,
                "price_raw": 10.5,
                "change_raw": 2.0,
            },
            "000002": {
                "success": True,
                "open": "20.0元",
                "prev_close": 20.0,
                "price_raw": 20.0,
                "change_raw": 0.0,
            },
            "600000": {
                "success": True,
                "open": "8.24元",
                "prev_close": 8.0,
                "price_raw": 8.0,
                "change_raw": 1.0,
            },
        }
        with patch("core.ports.market.batch_query_quotes", return_value={}):
            out = compute_sector_gap_breadth_live(
                ["000001", "000002", "600000"],
                quotes=quotes,
                use_sector_peers=False,
                gap_trigger_pct=2.0,
            )
        self.assertEqual(out.get("universe_mode"), "codes_universe")
        # gaps ≈ 2%, 0%, 3% → 2/3 hit trigger
        self.assertIsNotNone(out.get("breadth"))
        self.assertGreaterEqual(float(out["breadth"]), 0.3)

class TauLagFeatureTests(unittest.TestCase):
    def test_lag1_and_ma5_are_pit(self):
        from core.research.tau_panel import (
            _open_to_close_pct,
            realized_tau_by_date,
            tau_lag_features,
        )
        from core.research.tc_model import TAU_Z_FEATURES

        self.assertIn("z_τc_tau_lag1", TAU_Z_FEATURES)
        self.assertIn("z_τc_tau_ma5", TAU_Z_FEATURES)
        self.assertIn("z_τc_gap_pct", TAU_Z_FEATURES)
        self.assertNotIn("tau_lag1", TAU_Z_FEATURES)
        self.assertNotIn("tau_std5", TAU_Z_FEATURES)
        self.assertNotIn("yest_gap", TAU_Z_FEATURES)
        self.assertNotIn("prefix_complexity", TAU_Z_FEATURES)
        self.assertNotIn("prefix_tpd", TAU_Z_FEATURES)
        self.assertNotIn("t_hi_frac", TAU_Z_FEATURES)
        days = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05", "2025-06-06", "2025-06-09"]
        daily = []
        labels = []
        px = 10.0
        for i, dkey in enumerate(days):
            o = px
            c = o * (1.02 if i % 2 else 0.99)
            daily.append({"date": dkey, "open": o, "close": c})
            labels.append(float(_open_to_close_pct(o, c)))
            px = c
        tau_map = realized_tau_by_date(daily)
        asof = days[-1]
        lags = tau_lag_features(
            hist_bars=daily,
            tau_by_date=tau_map,
            asof_date=asof,
        )
        self.assertAlmostEqual(lags["tau_lag1"], labels[-2], places=5)
        self.assertNotAlmostEqual(lags["tau_lag1"], labels[-1], places=2)
        expected_ma = sum(labels[-6:-1][-5:]) / 5.0
        self.assertAlmostEqual(lags["tau_ma5"], expected_ma, places=5)
        self.assertNotIn("tau_std5", lags)
        self.assertNotIn("yest_gap", lags)

    def test_lag_skips_days_without_oc(self):
        from core.research.tau_panel import tau_lag_features

        hist = [
            {"date": "2025-06-02"},
            {"date": "2025-06-03"},
            {"date": "2025-06-04"},
            {"date": "2025-06-05"},
        ]
        tau_map = {"2025-06-02": 0.10, "2025-06-04": 0.40}
        lags = tau_lag_features(
            hist_bars=hist,
            tau_by_date=tau_map,
            asof_date="2025-06-05",
        )
        self.assertAlmostEqual(lags["tau_lag1"], 0.40)
        self.assertAlmostEqual(lags["tau_ma5"], 0.25)

    def test_attach_tau_lag_from_hist(self):
        from core.research.tau_panel import _open_to_close_pct, attach_tau_lag_features

        d0, d1, d2 = "2025-06-02", "2025-06-03", "2025-06-04"
        hist = [
            {"date": d0, "open": 10.0, "close": 10.2},
            {"date": d1, "open": 10.2, "close": 10.0},
            {"date": d2, "open": 10.0, "close": 10.3},
        ]
        y1 = _open_to_close_pct(10.2, 10.0)
        y2 = _open_to_close_pct(10.0, 10.3)
        feats = attach_tau_lag_features({}, hist_bars=hist, asof_date=d2)
        self.assertAlmostEqual(feats["tau_lag1"], float(y1), places=5)
        self.assertIsNotNone(feats["tau_ma5"])
        self.assertNotAlmostEqual(feats["tau_lag1"], float(y2), places=2)

    def test_t_day_label_not_used_even_if_hist_includes_t(self):
        from core.research.tau_panel import _open_to_close_pct, attach_tau_lag_features, tau_lag_features

        d0, d_t = "2025-06-02", "2025-06-03"
        hist = [
            {"date": d0, "open": 10.0, "close": 10.1},
            {"date": d_t, "open": 10.1, "close": 11.0},
        ]
        y0 = _open_to_close_pct(10.0, 10.1)
        y_t = _open_to_close_pct(10.1, 11.0)
        feats = attach_tau_lag_features({}, hist_bars=hist, asof_date=d_t)
        self.assertAlmostEqual(feats["tau_lag1"], float(y0), places=5)
        self.assertNotAlmostEqual(feats["tau_lag1"], float(y_t), places=2)
        leaked = tau_lag_features(
            hist_bars=hist,
            tau_by_date={d0: y0, d_t: y_t},
            asof_date=d_t,
        )
        self.assertAlmostEqual(leaked["tau_lag1"], float(y0), places=5)
        self.assertIsNone(
            tau_lag_features(hist_bars=hist, tau_by_date={d0: y0, d_t: y_t}, asof_date="")[
                "tau_lag1"
            ]
        )

    def test_attach_does_not_write_withdrawn_hist_keys(self):
        from core.research.tau_panel import attach_tau_lag_features

        d0, d1, d2 = "2025-06-02", "2025-06-03", "2025-06-04"
        hist = [
            {"date": d0, "open": 10.0, "close": 10.5},
            {"date": d1, "open": 10.8, "close": 10.6},
            {"date": d2, "open": 11.0, "close": 11.2},
        ]
        feats = attach_tau_lag_features({}, hist_bars=hist, asof_date=d2)
        self.assertNotIn("yest_gap", feats)
        self.assertNotIn("tau_std5", feats)

if __name__ == "__main__":
    unittest.main()
