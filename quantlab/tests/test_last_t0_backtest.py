"""Last T0 backtest snapshot: save/load for /follow restore-on-refresh."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from unittest.mock import patch

import web.deps as deps


class TestLastT0BacktestStore(unittest.TestCase):
    def test_save_load_roundtrip_drops_per_stock_results(self):
        from core.backtest_result_store import (
            load_last_t0_backtest,
            save_last_t0_backtest,
        )

        raw = {
            "success": True,
            "task": "t0_backtest",
            "from_holdings": True,
            "ok_count": 2,
            "t0_pnl_total": 12.5,
            "t0_trade_days": 4,
            "scope_label": "模拟持仓 2 只",
            "days": [{"date": "2026-08-01", "skipped": True}] * 40,
            "viz": {"cumulative_pnl": [{"date": "2026-09-01", "pnl": 1.0}]},
            "results": [{"stock_code": "600519", "days": [{"x": i} for i in range(80)]}],
            "request": {"lookback": 30, "from_paper": True},
            "trade_days_sample": [
                {
                    "date": "2026-09-01",
                    "pnl": 1.0,
                    "sold_qty": 100,
                    "close_band_scan": [
                        {
                            "hm": "09:35",
                            "c": 10.1,
                            "y_τ30": 0.2,
                            "y_t30_realized": 0.4,
                            "formula_terms_t30": {"terms": [{"key": "gap_pct"}]},
                            "features_tau": {"gap_pct": 1.0},
                        },
                        {
                            "hm": "09:40",
                            "c": 10.2,
                            "leg1": True,
                            "y_τ30": 0.3,
                            "formula_terms_t30": {
                                "terms": [{"key": "ret_last_30m", "contrib": 0.2}]
                            },
                            "features_tau": {"ret_last_30m": 1.1},
                        },
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "last_t0.json")
            save_last_t0_backtest(raw, path=path)
            pack = load_last_t0_backtest(path)
        self.assertTrue(pack["ok"])
        self.assertFalse(pack["empty"])
        self.assertTrue(pack.get("saved_at"))
        result = pack["result"]
        self.assertEqual(result["t0_pnl_total"], 12.5)
        self.assertEqual(result["ok_count"], 2)
        self.assertEqual(len(result["days"]), 1)
        self.assertNotIn("trade_days_sample", result)
        self.assertNotIn("results", result)
        scan = (result["days"][0].get("close_band_scan") or [None])[0]
        self.assertEqual(scan["hm"], "09:35")
        self.assertEqual(scan["y_τ30"], 0.2)
        self.assertEqual(scan["formula_terms_t30"]["terms"][0]["key"], "gap_pct")
        self.assertNotIn("features_tau", scan)
        trigger = (result["days"][0].get("close_band_scan") or [None, None])[1]
        self.assertEqual(trigger["hm"], "09:40")
        self.assertTrue(trigger["leg1"])
        self.assertEqual(
            trigger["formula_terms_t30"]["terms"][0]["key"], "ret_last_30m"
        )
        self.assertAlmostEqual(trigger["features_tau"]["ret_last_30m"], 1.1, places=6)
        self.assertEqual(result["request"]["lookback"], 30)
        self.assertEqual(len(result["viz"]["cumulative_pnl"]), 1)

    def test_zero_trade_keeps_skip_days(self):
        from core.persistence.result_snapshot import _slim_t0_result

        raw = {
            "success": True,
            "days": [{"date": f"2026-08-{i:02d}", "skipped": True} for i in range(1, 41)],
            "trade_days_sample": [],
            "viz": {"summary": {"n_signal_skip": 40}},
        }
        slim = _slim_t0_result(raw)
        self.assertEqual(len(slim["days"]), 40)
        self.assertEqual(slim["viz"]["summary"]["n_signal_skip"], 40)

    def test_missing_file_is_empty(self):
        from core.backtest_result_store import load_last_t0_backtest

        pack = load_last_t0_backtest(
            path=os.path.join(tempfile.gettempdir(), "no-such-last-t0-bt.json")
        )
        self.assertTrue(pack["empty"])
        self.assertFalse(pack["ok"])
        self.assertIsNone(pack["result"])

class TestLastT0BacktestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi.testclient import TestClient

            from web.app import app
        except ImportError:
            cls.client = None
            return
        cls.client = TestClient(app)

    def test_get_empty(self):
        if self.client is None:
            self.skipTest("fastapi not installed")
        with patch.object(
            deps.quant,
            "load_last_t0_backtest",
            return_value={"ok": False, "empty": True, "result": None},
        ):
            res = self.client.get("/api/quant/last-t0-backtest")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["empty"])
        self.assertIsNone(data["result"])

    def test_get_saved(self):
        if self.client is None:
            self.skipTest("fastapi not installed")
        pack = {
            "ok": True,
            "empty": False,
            "saved_at": "2026-09-09T12:00:00",
            "result": {
                "success": True,
                "t0_pnl_total": 8.0,
                "t0_trade_days": 3,
            },
        }
        with patch.object(deps.quant, "load_last_t0_backtest", return_value=pack):
            res = self.client.get("/api/quant/last-t0-backtest")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["empty"])
        self.assertTrue(data["result"]["success"])
        self.assertEqual(data["result"]["t0_pnl_total"], 8.0)

class TestPersistLastT0Backtest(unittest.TestCase):
    def test_success_saves_snapshot(self):
        from quant.services.quant_service import QuantService

        svc = QuantService()
        fake = {
            "success": True,
            "t0_pnl_total": 1.0,
            "from_holdings": True,
            "ok_count": 1,
            "results": [{"days": [1] * 10}],
        }
        with patch.object(
            svc,
            "_t0_holdings_for_backtest",
            return_value=([{"stock_code": "600519"}], {}),
        ), patch(
            "quant.research.t0_backtest.run_t0_backtest_for_holdings",
            return_value=dict(fake),
        ), patch(
            "core.backtest_result_store.save_last_t0_backtest",
        ) as save_ui:
            out = svc.run_t0_backtest(from_paper=True, lookback=20)
            self.assertTrue(out.get("success"))
            save_ui.assert_called()
            saved = save_ui.call_args[0][0]
            self.assertEqual(saved["request"]["lookback"], 20)
            self.assertTrue(saved["request"]["from_paper"])

    def test_failure_skips_snapshot(self):
        from quant.services.quant_service import QuantService

        svc = QuantService()
        fake = {"success": False, "error": "无持仓可回测"}
        with patch.object(
            svc,
            "_t0_holdings_for_backtest",
            return_value=([], {}),
        ), patch(
            "quant.research.t0_backtest.run_t0_backtest_for_holdings",
            return_value=dict(fake),
        ), patch(
            "core.backtest_result_store.save_last_t0_backtest",
        ) as save_ui:
            out = svc.run_t0_backtest(from_paper=True)
            self.assertFalse(out.get("success"))
            save_ui.assert_not_called()

    def test_single_code_backtest_passes_paper_for_cs_pool(self):
        from quant.services.quant_service import QuantService

        svc = QuantService()
        paper = {"holdings": [{"stock_code": "600183"}, {"stock_code": "600875"}]}
        with patch.object(
            svc,
            "_t0_holdings_for_backtest",
            return_value=(paper["holdings"], paper),
        ) as hold_fn, patch(
            "quant.research.t0_backtest.run_t0_backtest_for_code",
            return_value={"success": True, "stock_code": "600183"},
        ) as run, patch(
            "core.backtest_result_store.save_last_t0_backtest",
        ):
            out = svc.run_t0_backtest(code="600183", lookback=10)
        hold_fn.assert_called_with()
        self.assertIs(run.call_args.kwargs.get("paper"), paper)
        self.assertTrue(out.get("success"))

class TestStartT0BacktestJob(unittest.TestCase):
    def test_start_job_returns_background_and_finishes(self):
        import time

        from core.platform.job_progress import t0_backtest_job
        from quant.services.quant_service import QuantService

        svc = QuantService()
        fake = {
            "success": True,
            "t0_pnl_total": 1.0,
            "from_holdings": True,
            "ok_count": 1,
        }
        # 勿 force_fail 真实运行中的槽（会冲掉 UI 进度）
        if t0_backtest_job.is_running():
            self.skipTest("t0_backtest_job already running")
        with patch.object(svc, "run_t0_backtest", return_value=dict(fake)):
            out = svc.start_t0_backtest_job(from_paper=True, lookback=10)
            self.assertTrue(out.get("background"))
            self.assertTrue(out.get("job", {}).get("id"))
            snap = None
            for _ in range(80):
                snap = t0_backtest_job.get()
                if snap.get("status") in ("done", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual((snap or {}).get("status"), "done")
            self.assertTrue((snap.get("result") or {}).get("success"))

    def test_second_start_reuses_slot_and_does_not_run_again(self):
        import time

        from core.platform.job_progress import t0_backtest_job
        from quant.services.quant_service import QuantService

        svc = QuantService()
        if t0_backtest_job.is_running():
            self.skipTest("t0_backtest_job already running")
        started = threading.Event()
        release = threading.Event()
        owned = ""

        def _block(*_args, **_kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return {"success": True, "t0_pnl_total": 0.0}

        try:
            with patch.object(svc, "run_t0_backtest", side_effect=_block) as run:
                first = svc.start_t0_backtest_job(code="600183", lookback=10)
                owned = str((first.get("job") or {}).get("id") or "")
                self.assertTrue(started.wait(2))
                second = svc.start_t0_backtest_job(code="600183", lookback=10)
                self.assertTrue(second.get("reused"))
                self.assertEqual(str((second.get("job") or {}).get("id") or ""), owned)
                self.assertEqual(run.call_count, 1)
        finally:
            release.set()
            for _ in range(40):
                snap = t0_backtest_job.get()
                if snap.get("id") != owned or snap.get("status") != "running":
                    break
                time.sleep(0.05)
            snap = t0_backtest_job.get()
            if owned and snap.get("id") == owned and snap.get("status") == "running":
                t0_backtest_job.force_fail("test cleanup")

class TestFillT0VizStockNames(unittest.TestCase):
    def test_fills_empty_point_names(self):
        from quant.research.t0_backtest import _fill_t0_viz_stock_names

        viz = {
            "cumulative_pnl": [{"date": "2026-09-01", "pnl": 1.0, "stock_code": "", "stock_name": ""}],
            "y_tau_scatter": [{"date": "2026-09-01", "y_tau": -0.5, "stock_code": "600584"}],
            "stock_contrib": [{"stock_code": "600584", "stock_name": ""}],
        }
        _fill_t0_viz_stock_names(viz, stock_code="600584", stock_name="长电科技")
        self.assertEqual(viz["cumulative_pnl"][0]["stock_code"], "600584")
        self.assertEqual(viz["cumulative_pnl"][0]["stock_name"], "长电科技")
        self.assertEqual(viz["y_tau_scatter"][0]["stock_name"], "长电科技")
        self.assertEqual(viz["stock_contrib"][0]["stock_name"], "长电科技")

class TestPortfolioFailReasonKept(unittest.TestCase):
    def test_slim_keeps_materialize_error(self):
        from core.persistence.result_snapshot import slim_portfolio_backtest_result

        raw = {
            "success": False,
            "error_code": "materialize_required",
            "error": "请先日线物化特征（L1/L2）：立方 open 缺 10 日",
            "hint": "日线物化",
            "problems": [{"layer": "l2", "clock": "open"}],
            "loaded_stocks": ["600519"],
        }
        slim = slim_portfolio_backtest_result(raw)
        self.assertFalse(slim["success"])
        self.assertEqual(slim["error"], raw["error"])
        self.assertEqual(slim["error_code"], "materialize_required")
        self.assertEqual(slim["hint"], "日线物化")
        self.assertNotIn("problems", slim)

class TestT0ManualPoolHoldings(unittest.TestCase):
    def _svc(self):
        from quant.services.quant_service import QuantService

        return QuantService()

    def test_codes_outside_paper_stay_in_pool(self):
        paper = {
            "holdings": [
                {"stock_code": "600519", "stock_name": "贵州茅台", "shares": 100}
            ]
        }
        svc = self._svc()
        with patch("os.path.isfile", return_value=True), patch(
            "core.paper.load_paper", return_value=paper
        ):
            holdings, got = svc._t0_holdings_for_backtest(
                codes=[
                    {"stock_code": "000001", "stock_name": "平安银行"},
                    {"stock_code": "600519.SH", "stock_name": "忽略"},
                    "000001",
                ]
            )
        self.assertIs(got, paper)
        self.assertEqual([h["stock_code"] for h in holdings], ["000001", "600519"])
        self.assertEqual(holdings[0]["stock_name"], "平安银行")
        self.assertEqual(holdings[1]["stock_name"], "贵州茅台")
        self.assertEqual(holdings[1]["shares"], 100)

    def test_empty_codes_is_empty_pool_not_all_holdings(self):
        paper = {"holdings": [{"stock_code": "600519", "stock_name": "贵州茅台"}]}
        svc = self._svc()
        with patch("os.path.isfile", return_value=True), patch(
            "core.paper.load_paper", return_value=paper
        ):
            holdings, _paper = svc._t0_holdings_for_backtest(codes=[])
        self.assertEqual(holdings, [])

    def test_codes_work_without_paper_file(self):
        svc = self._svc()
        with patch("os.path.isfile", return_value=False):
            holdings, paper = svc._t0_holdings_for_backtest(
                codes=[{"stock_code": "000001", "stock_name": "平安银行"}]
            )
        self.assertIsNone(paper)
        self.assertEqual(
            holdings, [{"stock_code": "000001", "stock_name": "平安银行"}]
        )

    def test_omit_codes_still_returns_paper_holdings(self):
        paper = {"holdings": [{"stock_code": "600519", "stock_name": "贵州茅台"}]}
        svc = self._svc()
        with patch("os.path.isfile", return_value=True), patch(
            "core.paper.load_paper", return_value=paper
        ):
            holdings, got = svc._t0_holdings_for_backtest()
        self.assertIs(got, paper)
        self.assertEqual(holdings, paper["holdings"])

    def test_pool_capped_at_eight(self):
        svc = self._svc()
        codes = [f"{i:06d}" for i in range(1, 12)]
        with patch("os.path.isfile", return_value=False):
            holdings, _paper = svc._t0_holdings_for_backtest(codes=codes)
        self.assertEqual(len(holdings), 8)
        self.assertEqual(holdings[0]["stock_code"], "000001")
        self.assertEqual(holdings[-1]["stock_code"], "000008")

    def test_run_marks_manual_pool(self):
        svc = self._svc()
        with patch.object(
            svc,
            "_t0_holdings_for_backtest",
            return_value=([{"stock_code": "000001", "stock_name": "平安银行"}], None),
        ), patch(
            "quant.research.t0_backtest.run_t0_backtest_for_holdings",
            return_value={"success": True, "manual_pool": True, "ok_count": 1},
        ) as run, patch(
            "core.backtest_result_store.save_last_t0_backtest",
        ):
            out = svc.run_t0_backtest(
                from_paper=True,
                codes=[{"stock_code": "000001", "stock_name": "平安银行"}],
                lookback=10,
            )
        self.assertTrue(out.get("success"))
        self.assertTrue(run.call_args.kwargs.get("manual_pool"))
        self.assertTrue(out["request"]["manual_pool"])


if __name__ == "__main__":
    unittest.main()
