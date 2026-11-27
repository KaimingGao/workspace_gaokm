"""ŷ_τ30…90 backend 择优与面板折矩阵。"""

from __future__ import annotations

import os
import unittest

from tests.conftest import _minute_bar as _bar
from tests.conftest import _session_times_5m as _times_am_pm


class SelectHorizonBackendTests(unittest.TestCase):
    def test_select_by_auc(self):
        from core.research.horizon_prob import select_horizon_backend

        self.assertEqual(
            select_horizon_backend(
                {"auc": 0.62, "brier": 0.25, "success": True},
                {"auc": 0.55, "brier": 0.22, "success": True},
            ),
            "tree",
        )
        self.assertEqual(
            select_horizon_backend(
                {"auc": 0.55, "brier": 0.20, "success": True},
                {"auc": 0.62, "brier": 0.25, "success": True},
            ),
            "ridge",
        )

    def test_tie_auc_uses_brier_then_ridge(self):
        from core.research.horizon_prob import select_horizon_backend

        self.assertEqual(
            select_horizon_backend(
                {"auc": 0.55, "brier": 0.20, "success": True},
                {"auc": 0.55, "brier": 0.24, "success": True},
            ),
            "tree",
        )
        self.assertEqual(
            select_horizon_backend(
                {"auc": 0.55, "brier": 0.24, "success": True},
                {"auc": 0.55, "brier": 0.20, "success": True},
            ),
            "ridge",
        )
        # 打平 → ridge
        self.assertEqual(
            select_horizon_backend(
                {"auc": 0.55, "brier": 0.22, "success": True},
                {"auc": 0.55, "brier": 0.22, "success": True},
            ),
            "ridge",
        )

    def test_missing_sides(self):
        from core.research.horizon_prob import select_horizon_backend

        self.assertEqual(
            select_horizon_backend(None, {"auc": 0.7, "success": True}),
            "ridge",
        )
        self.assertEqual(
            select_horizon_backend({"auc": 0.7, "success": True}, None),
            "tree",
        )
        self.assertEqual(
            select_horizon_backend({"success": False}, {"auc": 0.6, "success": True}),
            "ridge",
        )
        self.assertEqual(select_horizon_backend(None, None), "ridge")

    def test_promote_gate_uses_winner_oos(self):
        from core.research.horizon_prob import horizon_promote_gate

        report = {
            "recommended_backend": "tree",
            "oos": {
                "auc": 0.60,
                "acc_at_50": 0.58,
                "n_test": 100,
                "ridge": {"auc": 0.51, "acc_at_50": 0.50, "n_test": 100},
                "tree": {"auc": 0.60, "acc_at_50": 0.58, "n_test": 100},
            },
        }
        gate = horizon_promote_gate(report)
        self.assertTrue(gate.get("ok"), gate)
        self.assertEqual(gate.get("backend"), "tree")
        self.assertAlmostEqual(float(gate["auc"]), 0.60)

        # 胜出侧未过闸
        report_bad = {
            "recommended_backend": "tree",
            "oos": {
                "ridge": {"auc": 0.60, "acc_at_50": 0.58, "n_test": 100},
                "tree": {"auc": 0.50, "acc_at_50": 0.50, "n_test": 100},
            },
        }
        gate_bad = horizon_promote_gate(report_bad)
        self.assertFalse(gate_bad.get("ok"), gate_bad)

    def test_resolve_oos_skips_empty_nested_side(self):
        """胜出侧嵌套为空 dict 时回退扁平 / 另一侧，避免晋级闸误报缺 OOS。"""
        from core.research.horizon_prob import (
            horizon_promote_gate,
            resolve_horizon_oos_for_gate,
        )

        report = {
            "recommended_backend": "tree",
            "oos": {
                "auc": 0.61,
                "acc_at_50": 0.57,
                "n_test": 120,
                "tree": {},
                "ridge": {"auc": 0.55, "acc_at_50": 0.54, "n_test": 120},
            },
        }
        side = resolve_horizon_oos_for_gate(report)
        self.assertAlmostEqual(float(side["auc"]), 0.61)
        gate = horizon_promote_gate(report)
        self.assertTrue(gate.get("ok"), gate)
        self.assertAlmostEqual(float(gate["auc"]), 0.61)

class HorizonDualMergeTests(unittest.TestCase):
    def test_backend_pack_and_doc_backend(self):
        from core.research.horizon_ridge import _backend_pack_from_report, _doc_backend

        report = {
            "backends": {
                "ridge": {"return_model": {"coefficients": {"a": 1.0}}},
                "tree": {"return_model": {"feature_names": ["a"], "booster": {}}},
            },
            "return_model": {"coefficients": {"a": 1.0}},
        }
        self.assertIsNotNone(_backend_pack_from_report(report, "tree"))
        self.assertEqual(
            _doc_backend({"backend": "tree", "return_model": report["backends"]["tree"]["return_model"]}),
            "tree",
        )
        self.assertEqual(_doc_backend({"return_model": {"coefficients": {"a": 1}}}), "ridge")

    def test_persist_research_accepts_tree_winner(self):
        """dual-fit Tree 胜出时 research persist 不再误报 return_model missing。"""
        import tempfile
        from unittest.mock import patch

        from core.research.horizon_ridge import persist_ridge_model

        tree_rm = {
            "feature_names": ["gap_pct"],
            "booster": {"model": "stub"},
            "backend": "lightgbm",
        }
        report = {
            "success": True,
            "recommended_backend": "tree",
            "backends": {
                "ridge": {
                    "return_model": {"coefficients": {"gap_pct": 0.1}, "backend": "ridge"}
                },
                "tree": {"return_model": tree_rm, "return_model_research": tree_rm},
            },
            "return_model": tree_rm,
            "oos": {
                "ridge": {"auc": 0.55, "acc_at_50": 0.54, "n_test": 80, "success": True},
                "tree": {"auc": 0.62, "acc_at_50": 0.60, "n_test": 80, "success": True},
            },
            "schema": "t30_ridge_v4",
        }
        with tempfile.TemporaryDirectory() as tmp:
            live = os.path.join(tmp, "live")
            os.makedirs(live, exist_ok=True)
            with patch("core.paths.LIVE_DIR", live), patch(
                "core.research.horizon_ridge.ridge_model_path",
                return_value=os.path.join(live, "t30_ridge_model.json"),
            ):
                out = persist_ridge_model(
                    "t30", report, note="tree winner", force=True, role="research"
                )
        self.assertTrue(out.get("success"), out)
        self.assertEqual(out.get("backend"), "tree")
        self.assertEqual(
            (out.get("return_model") or {}).get("feature_names"), ["gap_pct"]
        )
        # 包级择优=tree；引擎名必须仍是 lightgbm（勿写成 tree）
        self.assertEqual((out.get("return_model") or {}).get("backend"), "lightgbm")

def _stock(code: str, start: float, n_days: int = 40):
    from datetime import date, timedelta

    # 落在本地常见 L2 Cube 窗内（约 2026-03-31…），避免 dual 测例整单 MaterializeRequired
    d0 = date(2026, 4, 1)
    daily = []
    minutes = []
    px = start
    times = _times_am_pm()
    i = 0
    day = d0
    while len(daily) < n_days:
        if day.weekday() < 5:
            dkey = day.isoformat()
            bars_m = []
            for j, hm in enumerate(times):
                c = px + (0.04 if j % 2 else 0.0) + j * 0.002 + (i % 3) * 0.01
                bars_m.append(_bar(dkey, hm, c, open_px=px))
            minutes.extend(bars_m)
            close = bars_m[-1]["close"]
            daily.append(
                {
                    "date": dkey,
                    "open": px,
                    "high": max(px, close) * 1.01,
                    "low": min(px, close) * 0.99,
                    "close": close,
                    "volume": 1e6,
                    "prev_close": px * 0.995,
                }
            )
            px = close
            i += 1
        day = day + timedelta(days=1)
    return {"code": code, "bars": daily, "minute_bars": minutes}

class HorizonPanelBuildTests(unittest.TestCase):
    def test_materialize_tree_fail_needs_explicit_contract(self):
        """裸 cube miss 文案不得抬成整单失败。"""
        from core.research.horizon_ridge import _is_materialize_tree_fail

        self.assertFalse(
            _is_materialize_tree_fail(
                {"success": False, "error": "internal cube miss while packing"}
            )
        )
        self.assertTrue(
            _is_materialize_tree_fail(
                {
                    "success": False,
                    "error": "请先物化 L2：cube miss 2026-03-26|09:35",
                }
            )
        )

    def test_stream_panel_attach_breadth_false(self):
        """逐票 attach_breadth=False 再 finalize，与整池建板样本数一致。"""
        from core.research.horizon_ridge import enrich_horizon_raw_panels
        from core.research.tc_model_compact import build_tau_panels_from_bars

        stock_bars = [
            _stock("A", 10.0),
            _stock("B", 12.0),
            _stock("C", 8.0),
            _stock("D", 15.0),
        ]
        grid = ["09:35", "09:50", "10:30", "11:00"]
        raw_acc = []
        for it in stock_bars:
            chunk = build_tau_panels_from_bars(
                [it],
                min_history=12,
                gap_trigger_pct=2.0,
                tau_hm="10:30",
                tau_grid=grid,
                include_alpha_th=True,
                attach_breadth=False,
                label_heads=("t30",),
            )
            raw_acc.extend(chunk)
            self.assertIsNone(it.get("minute_bars"))
        bulk = build_tau_panels_from_bars(
            [
                _stock("A", 10.0),
                _stock("B", 12.0),
                _stock("C", 8.0),
                _stock("D", 15.0),
            ],
            min_history=12,
            gap_trigger_pct=2.0,
            tau_hm="10:30",
            tau_grid=grid,
            include_alpha_th=True,
            attach_breadth=True,
            label_heads=("t30",),
        )
        streamed = enrich_horizon_raw_panels(
            "t30", raw_acc, gap_trigger_pct=2.0, already_breadth=False
        )
        bulk_en = enrich_horizon_raw_panels(
            "t30", bulk, gap_trigger_pct=2.0, already_breadth=True
        )
        self.assertGreater(len(streamed), 0)
        n_stream = sum(len(p.get("ys") or []) for p in streamed)
        n_bulk = sum(len(p.get("ys") or []) for p in bulk_en)
        # relabel 后样本行数应一致（同一批票）
        self.assertEqual(n_stream, n_bulk)

    def test_label_heads_t30_skips_other_price_keys(self):
        from core.research.tau_panel import (
            collect_tau_intraday_panel,
            normalize_label_heads,
        )

        self.assertEqual(normalize_label_heads(("t30",)), ("t30",))
        self.assertEqual(len(normalize_label_heads(None)), 5)
        it = _stock("A", 10.0, n_days=30)
        _xs, ys, _dates, metas = collect_tau_intraday_panel(
            it["bars"],
            it["minute_bars"],
            tau_hm="10:30",
            tau_grid=["09:35", "10:00", "10:30"],
            min_history=12,
            stock_code="A",
            include_alpha_th=True,
            label_heads=("t30",),
        )
        self.assertGreater(len(ys), 0)
        self.assertTrue(any(m.get("price_tau30") is not None for m in metas))
        self.assertFalse(any("price_tau90" in m for m in metas))
        self.assertFalse(any("price_tau45" in m for m in metas))

    def test_parallel_workers_match_serial_for_label_heads(self):
        from core.research.tc_model_compact import build_tau_panels_from_bars

        def _fresh():
            return [
                _stock("A", 10.0),
                _stock("B", 12.0),
                _stock("C", 8.0),
                _stock("D", 15.0),
                _stock("E", 11.0),
                _stock("F", 9.0),
            ]

        grid = ["09:35", "09:50", "10:30", "11:00"]
        kw = dict(
            min_history=12,
            gap_trigger_pct=2.0,
            tau_hm="10:30",
            tau_grid=grid,
            include_alpha_th=True,
            attach_breadth=False,
            label_heads=("t30",),
        )
        serial = build_tau_panels_from_bars(_fresh(), workers=1, **kw)
        parallel = build_tau_panels_from_bars(_fresh(), workers=4, **kw)
        n_s = sum(len(p.get("ys") or []) for p in serial)
        n_p = sum(len(p.get("ys") or []) for p in parallel)
        self.assertEqual(n_s, n_p)
        self.assertGreater(n_s, 0)
        # 顺序按输入票序稳定
        self.assertEqual(
            [p.get("code") for p in serial],
            [p.get("code") for p in parallel],
        )

if __name__ == "__main__":
    unittest.main()
