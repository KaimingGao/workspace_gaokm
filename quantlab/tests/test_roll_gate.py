"""滚动验证：落盘 / 进度 job_id 与参数夹紧。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock


class TestRollGateHardening(unittest.TestCase):
    def test_persist_last_stamps_and_json_safe(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "last.json")
            with mock.patch.object(rg, "last_path", return_value=path):
                out = rg.persist_last(
                    {
                        "success": True,
                        "job_id": "abc123",
                        "hit_pct": float("nan"),
                        "nested": {"x": float("inf")},
                    }
                )
                self.assertEqual(out, path)
                with open(path, encoding="utf-8") as f:
                    doc = json.load(f)
                self.assertEqual(doc.get("job_id"), "abc123")
                # NaN/Inf 不得让 json.load 失败；json_safe 后应为可序列化值
                self.assertTrue(doc.get("success"))

    def test_enrich_stock_names_fills_missing(self):
        from core.research import roll_gate as rg

        doc = {
            "folds": [
                {
                    "fold": 1,
                    "oo": {
                        "days": [
                            {
                                "date": "2026-11-24",
                                "all_stocks": [
                                    {"rank": 1, "code": "300394", "y_true": -1.0},
                                    {
                                        "rank": 2,
                                        "code": "000001",
                                        "name": "平安银行",
                                        "y_true": 0.5,
                                    },
                                ],
                            }
                        ]
                    },
                }
            ]
        }
        with mock.patch.object(
            rg,
            "enrich_stock_names",
            wraps=rg.enrich_stock_names,
        ):
            with mock.patch(
                "core.t0.intraday._load_a_code_name_map",
                return_value={"300394": "天孚通信", "000001": "平安银行"},
            ):
                with mock.patch(
                    "core.t0.intraday.resolve_stock_name",
                    side_effect=lambda code, name_by_code=None, **_k: (
                        name_by_code or {}
                    ).get(str(code), ""),
                ):
                    out = rg.enrich_stock_names(doc)
        stocks = out["folds"][0]["oo"]["days"][0]["all_stocks"]
        self.assertEqual(stocks[0].get("name"), "天孚通信")
        self.assertEqual(stocks[1].get("name"), "平安银行")

    def test_attach_saved_at_keeps_finished_and_fills_mtime(self):
        from core.research.roll_gate import attach_saved_at

        stamped = attach_saved_at(
            {"finished_at": "2026-11-03T04:14:00+00:00"}, "/no/such.json"
        )
        self.assertEqual(stamped.get("finished_at"), "2026-11-03T04:14:00+00:00")
        self.assertNotIn("saved_at", stamped)

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "last.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"success": True}, f)
            out = attach_saved_at({"success": True}, path)
            self.assertTrue(str(out.get("saved_at") or "").strip())
            kept = attach_saved_at(
                {"success": True, "updated_at": "2026-11-03T01:00:00+00:00"},
                path,
            )
            self.assertNotIn("saved_at", kept)
            self.assertEqual(kept.get("updated_at"), "2026-11-03T01:00:00+00:00")

    def test_load_last_ignores_retired_top1_filename(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            canon = os.path.join(td, "roll_gate_last.json")
            legacy = os.path.join(td, "roll_gate_top1_last.json")
            with open(legacy, "w", encoding="utf-8") as f:
                json.dump({"success": True, "from": "legacy"}, f)
            with mock.patch.object(rg, "last_path", return_value=canon):
                self.assertIsNone(rg.load_last())

    def test_archive_run_saves_meta_and_rejects_partial(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rg, "history_dir", return_value=td):
                doc = {
                    "success": True,
                    "partial": False,
                    "finished_at": "2026-12-03T09:49:12+00:00",
                    "params": {
                        "lookback": 900,
                        "holdout": 3,
                        "folds": 30,
                        "ensembles": 1,
                    },
                    "summary": {
                        "oo": {
                            "hit_pct": 57.5,
                            "pick_hit_pct": 55.2,
                            "n": 80,
                            "pick_n": 200,
                        }
                    },
                    "folds": [{"fold": 1}],
                }
                rid = rg.archive_run(doc)
                self.assertEqual(rid, "20261203T094912")
                runs = rg.list_history()
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["run_id"], rid)
                self.assertEqual(runs[0]["lookback"], 900)
                self.assertEqual(runs[0]["oo_pick_hit_pct"], 55.2)
                self.assertIsNotNone(rg.load_history(rid))
                # 路径穿越与非法 id 拒绝
                self.assertIsNone(rg.load_history("../etc/passwd"))
                self.assertEqual(rg.history_path("../../x"), "")
                # 部分结果/失败结果不归档
                self.assertIsNone(
                    rg.archive_run({**doc, "partial": True, "finished_at": "2026-12-03T10:00:00+00:00"})
                )
                self.assertIsNone(
                    rg.archive_run({**doc, "success": False, "finished_at": "2026-12-03T10:00:01+00:00"})
                )
                self.assertEqual(len(rg.list_history()), 1)

    def test_archive_run_prunes_to_history_limit(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rg, "history_dir", return_value=td):
                for i in range(rg.HISTORY_LIMIT + 2):
                    rid = rg.archive_run(
                        {
                            "success": True,
                            "partial": False,
                            "finished_at": f"2026-12-03T09:{i:02d}:00+00:00",
                            "params": {"lookback": 900, "holdout": 3, "folds": 30},
                            "summary": {},
                            "folds": [{"fold": 1}],
                        }
                    )
                    self.assertTrue(rid)
                runs = rg.list_history()
                self.assertEqual(len(runs), rg.HISTORY_LIMIT)
                self.assertEqual(runs[0]["run_id"], "20261203T093100")
                files = [
                    n
                    for n in os.listdir(td)
                    if n.endswith(".json") and n != "index.json"
                ]
                self.assertEqual(len(files), rg.HISTORY_LIMIT)
                self.assertIsNone(
                    rg.load_history("20261203T090000")
                )

    def test_persist_last_archives_only_final_success(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            last = os.path.join(td, "last.json")
            hist = os.path.join(td, "history")
            with mock.patch.object(rg, "last_path", return_value=last), mock.patch.object(
                rg, "history_dir", return_value=hist
            ):
                rg.persist_last(
                    {
                        "success": True,
                        "partial": True,
                        "folds": [{"fold": 1}],
                    }
                )
                self.assertFalse(os.path.isdir(hist))
                rg.persist_last(
                    {
                        "success": True,
                        "partial": False,
                        "finished_at": "2026-12-03T11:00:00+00:00",
                        "folds": [{"fold": 1}],
                    }
                )
                self.assertEqual(len(rg.list_history()), 1)

    def test_start_job_clears_partial(self):
        from core.research import roll_gate as rg

        class _Slot:
            def reclaim_if_stale(self):
                return False

            def try_start(self, **kwargs):
                return "jid99", {"id": "jid99", "status": "running"}

            def get(self):
                return {"id": "jid99", "status": "running"}

        arms = {"oo": "R", "tc": "L", "oo_rank": "R", "tc_rank": "L"}
        with mock.patch("core.platform.job_progress.roll_gate_job", _Slot()), mock.patch.object(
            rg, "_set_progress"
        ) as set_prog, mock.patch(
            "core.research.fit_runner.fit_subprocess_enabled", return_value=True
        ), mock.patch(
            "core.research.fit_runner.prepare_fit_job", return_value=object()
        ) as prepare, mock.patch("threading.Thread") as th:
            # 不跑 worker，只断言开槽瞬间清掉旧 partial并携带四头快照
            th.return_value.start = lambda: None
            out = rg.start_roll_gate_job(arms=arms)
            self.assertTrue(out.get("success"))
            self.assertFalse(out.get("reused"))
            cleared = [
                c
                for c in set_prog.call_args_list
                if c.kwargs.get("partial") is None and c.kwargs.get("job_id") == "jid99"
            ]
            self.assertTrue(cleared, set_prog.call_args_list)
            self.assertEqual(prepare.call_args.kwargs["params"]["arms"], arms)
            self.assertIsNot(prepare.call_args.kwargs["params"]["arms"], arms)

    def test_baseline_stats_compounds_and_counts_up_stocks(self):
        from core.research.roll_gate import _baseline_from_day, _baseline_stats

        day = {"ys": [1.0, -0.5, 0.0, float("nan"), float("inf")]}
        self.assertEqual(
            _baseline_from_day(day),
            {"ew": (1.0 - 0.5 + 0.0) / 3, "up": 1, "n": 3},
        )
        self.assertIsNone(_baseline_from_day({"ys": []}))
        out = _baseline_stats(
            [
                {"ew": 1.0, "up": 7, "n": 10},
                {"ew": -0.5, "up": 4, "n": 10},
            ]
        )
        # 胜率 = 等权组合上涨的交易日占比；上涨比例 = 正收益股票日占比
        self.assertEqual(out["n_days"], 2)
        self.assertEqual(out["up_days"], 1)
        self.assertEqual(out["up_day_pct"], 50.0)
        self.assertEqual(out["up_stocks"], 11)
        self.assertEqual(out["n_stocks"], 20)
        self.assertEqual(out["up_stock_pct"], 55.0)
        self.assertEqual(
            _baseline_stats([]),
            {
                "n_days": 0,
                "up_days": 0,
                "up_day_pct": None,
                "up_stocks": 0,
                "n_stocks": 0,
                "up_stock_pct": None,
            },
        )

    def test_sum_baseline_adds_up_days_and_stocks(self):
        from core.research.roll_gate import _sum_baseline

        out = _sum_baseline(
            [
                {"baseline": {"n_days": 2, "up_days": 1, "up_stocks": 3, "n_stocks": 10}},
                {"fold": 2},  # 失败折无 baseline，跳过
                {"baseline": {"n_days": 2, "up_days": 2, "up_stocks": 4, "n_stocks": 10}},
            ]
        )
        self.assertEqual(out["n_days"], 4)
        self.assertEqual(out["up_days"], 3)
        self.assertEqual(out["up_day_pct"], 75.0)
        self.assertEqual(out["up_stocks"], 7)
        self.assertEqual(out["n_stocks"], 20)
        self.assertEqual(out["up_stock_pct"], 35.0)

    def test_arm_stats_skips_nonfinite_labels(self):
        from core.research.roll_gate import _arm_stats

        out = _arm_stats(
            [
                {"empty": False, "hit": 1, "label": 1.0, "pick_hits": 2, "pick_n": 3},
                {"empty": False, "hit": 0, "label": float("nan"), "pick_hits": 1, "pick_n": 2},
                {"empty": False, "hit": 1, "label": float("inf"), "pick_hits": 0, "pick_n": 1},
            ]
        )
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["hits"], 2)
        self.assertEqual(out["mean_ret"], 1.0)
        self.assertEqual(out["pick_hits"], 3)
        self.assertEqual(out["pick_n"], 6)
        self.assertEqual(out["pick_hit_pct"], 50.0)

    def test_sum_arm_skips_nan_mean(self):
        from core.research.roll_gate import _sum_arm

        out = _sum_arm(
            [
                {"oo": {"hits": 1, "n": 2, "empty": 0, "mean_ret": 1.0, "pick_hits": 2, "pick_n": 4}},
                {"oo": {"hits": 0, "n": 1, "empty": 0, "mean_ret": float("nan"), "pick_hits": 1, "pick_n": 3}},
            ],
            "oo",
        )
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["mean_ret"], 1.0)
        self.assertEqual(out["pick_hits"], 3)
        self.assertEqual(out["pick_n"], 7)
        self.assertEqual(out["pick_hit_pct"], round(100.0 * 3 / 7, 2))

    def test_pool_codes_are_current_hs300_fixed_pool(self):
        from core.research import roll_gate as rg

        with mock.patch(
            "core.universe.feature_sets.codes_for_feature_set",
            return_value=["600000", "600001"],
        ) as load, mock.patch(
            "core.watching.store.read_watching",
            return_value={"watchlist": ["000001", "000002", "000003"]},
        ):
            self.assertEqual(rg._pool_codes(), ["600000", "600001"])
        load.assert_called_once_with("hs300", fetch=False)

    def test_roll_gate_scope_still_pins_hs300(self):
        from core.research import roll_gate as rg
        from core.universe.feature_sets import active_feature_set

        seen = {}

        def _capture(**_kwargs):
            seen["set"] = active_feature_set()
            return {"success": True, "pinned": seen["set"]}

        with mock.patch("core.research.roll_gate._run_roll_gate", _capture):
            out = rg.run_roll_gate(persist=False)
        self.assertEqual(out["pinned"], "hs300")
        self.assertEqual(seen["set"], "hs300")

    def test_roll_gate_api_forwards_params_and_validates_bounds(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from web.routers.quant_research import router

        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        arms = {"oo": "R", "tc": "L", "oo_rank": "R", "tc_rank": "L"}
        with mock.patch(
            "core.research.roll_gate.start_roll_gate_job",
            return_value={"success": True},
        ) as start:
            res = client.post(
                "/api/quant/roll-gate", json={"holdout": 4, "folds": 7}
            )
            self.assertEqual(res.status_code, 200, res.text)
            start.assert_called_once_with(
                lookback=300, holdout=4, folds=7, ensembles=1, arms=None
            )

            start.reset_mock()
            res = client.post("/api/quant/roll-gate")
            self.assertEqual(res.status_code, 200, res.text)
            start.assert_called_once_with(
                lookback=300, holdout=1, folds=10, ensembles=1, arms=None
            )

            start.reset_mock()
            res = client.post(
                "/api/quant/roll-gate", json={"holdout": 1, "folds": 10}
            )
            self.assertEqual(res.status_code, 200, res.text)
            start.assert_called_once_with(
                lookback=300, holdout=1, folds=10, ensembles=1, arms=None
            )

            start.reset_mock()
            res = client.post("/api/quant/roll-gate", json={"arms": arms})
            self.assertEqual(res.status_code, 200, res.text)
            start.assert_called_once_with(
                lookback=300, holdout=1, folds=10, ensembles=1, arms=arms
            )

            start.reset_mock()
            for payload in (
                {"holdout": 0},
                {"holdout": 11},
                {"folds": 0},
                {"folds": 31},
                {"holdout": 1.5},
                {"folds": 2.5},
                {"arms": {**arms, "oo": "T"}},
                {"arms": {**arms, "oo": "r"}},
                {"arms": {k: v for k, v in arms.items() if k != "tc"}},
                {"arms": {**arms, "extra": "R"}},
                {"arms": {}},
                {"arms": []},
            ):
                with self.subTest(payload=payload):
                    res = client.post("/api/quant/roll-gate", json=payload)
                    self.assertEqual(res.status_code, 422, res.text)
            start.assert_not_called()

    def test_run_clamps_holdout_and_folds_to_supported_range(self):
        from core.research import roll_gate as rg

        arms = {"oo": "T", "tc": "R", "oo_rank": "L", "tc_rank": "L"}
        with mock.patch.object(rg, "_rebalance_arms", return_value=arms):
            upper = rg._run_roll_gate(holdout=11, folds=31, persist=False)
            lower = rg._run_roll_gate(holdout=0, folds=0, persist=False)
        self.assertEqual(upper["params"]["holdout"], 10)
        self.assertEqual(upper["params"]["folds"], 30)
        self.assertEqual(lower["params"]["holdout"], 1)
        self.assertEqual(lower["params"]["folds"], 1)

    def test_run_uses_fixed_hs300_pool_without_changing_holdout_window(self):
        from datetime import date, timedelta

        import numpy as np

        from core.research import roll_gate as rg

        codes = [f"{i:06d}" for i in range(1, 21)]
        dates = [
            (date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(320)
        ]
        eval_date = dates[-1]

        def _days():
            return [
                {
                    "date": day,
                    "codes": codes,
                    "ys": [0.01] * len(codes),
                    "X": np.ones((len(codes), 1), dtype=np.float64),
                    "names": ["raw_atc_x"],
                }
                for day in dates
            ]

        arms = {"oo": "R", "tc": "R", "oo_rank": "L", "tc_rank": "L"}
        stock_bars = [{"code": code, "bars": [{}] * 40} for code in codes]
        seen_codes = []

        def _pick(day, **_kwargs):
            seen_codes.append((day["date"], tuple(day["codes"])))
            return {"empty": True, "reason": "synthetic"}

        with mock.patch.object(rg, "_rebalance_arms", return_value=arms), mock.patch(
            "core.universe.feature_sets.codes_for_feature_set", return_value=codes
        ) as pool, mock.patch.object(rg, "_load_pool", return_value=stock_bars), mock.patch(
            "core.research.rank_day_panels.build_rank_day_panels",
            side_effect=[_days(), _days()],
        ) as build, mock.patch.object(
            rg, "_fit_return_model", return_value=("fit", object())
        ), mock.patch.object(
            rg, "_fit_rank_model", return_value=("fit", object())
        ), mock.patch.object(
            rg, "_predict_return", return_value=[]
        ), mock.patch(
            "core.research.oo_rank_lambdarank._predict_oo_rank_matrix",
            side_effect=lambda _model, day: [0.0] * len(day["codes"]),
        ), mock.patch.object(rg, "_pick_head_top_n", side_effect=_pick):
            out = rg._run_roll_gate(
                lookback=300, holdout=1, folds=1, persist=False
            )

        self.assertTrue(out["success"], out)
        self.assertEqual(out["params"]["universe"], "hs300")
        pool.assert_called_once_with("hs300", fetch=False)
        self.assertEqual(out["window"]["start"], eval_date)
        self.assertEqual(out["window"]["end"], eval_date)
        self.assertEqual(out["window"]["n_test_days"], 1)
        self.assertEqual(build.call_count, 2)
        # 四头各自选股：oo / oo_rank（open 日）+ τc / τc_rank（τc 日）= 4 次
        self.assertEqual(len(seen_codes), 4)
        expected = (eval_date, tuple(codes))
        self.assertEqual(seen_codes, [expected, expected, expected, expected])
        self.assertEqual(out["folds"][0]["tc_n_features"], 1)
        self.assertEqual(out["folds"][0]["tc_n_raw_atc"], 1)
        # 折结果与 summary 均含四头
        for head in ("oo", "tc", "oo_rank", "tc_rank"):
            self.assertIn(head, out["folds"][0])
            self.assertIn(head, out["summary"])
        # 沪深300 全池等权 open→open 基线随折落盘并汇总
        baseline = out["folds"][0]["baseline"]
        self.assertEqual(baseline["n_days"], 1)
        self.assertEqual(baseline["up_days"], 1)
        self.assertEqual(baseline["up_day_pct"], 100.0)
        self.assertEqual(baseline["up_stock_pct"], 100.0)
        self.assertEqual(baseline["n_stocks"], len(codes))
        self.assertIn("baseline", out["summary"])
        self.assertEqual(out["summary"]["baseline"]["n_stocks"], len(codes))

    def test_head_top_n_hardcoded(self):
        from core.research.roll_gate import (
            DEFAULT_LOOKBACK,
            HEAD_TOP_N,
        )

        self.assertEqual(DEFAULT_LOOKBACK, 300)
        # 选股协议写死：每头取前 6
        self.assertEqual(HEAD_TOP_N, 6)

    def test_pick_return_head_takes_top6_without_y_gate(self):
        from core.research.roll_gate import _pick_head_top_n

        day = {"codes": ["A", "B"], "ys": [1.0, -0.5]}
        # 回归头按 ŷ 降序取前 6，不再过 ŷ_* > 0 闸：B(0.8) 第一，A(-0.05) 负 ŷ 也入选
        hit = _pick_head_top_n(
            day,
            y_preds=[-0.05, 0.8],
            rank_preds=[0.9, 0.1],
            mode="return",
        )
        self.assertFalse(hit["empty"])
        self.assertEqual(hit["code"], "B")
        self.assertEqual(hit["rank"], 1)  # 按 ŷ 排序，B 排第 1
        self.assertEqual(hit["codes"], ["B", "A"])
        self.assertEqual(hit["n_picks"], 2)
        self.assertEqual(hit["pick_n"], 2)
        self.assertEqual(hit["pick_hits"], 1)  # A 的 lab=1.0>0，B 的 lab=-0.5 不计
        self.assertEqual(hit["pick_hit_pct"], 50.0)
        self.assertEqual(hit["hit"], 1)  # 等权均值 (-0.5+1.0)/2=0.25>0

        # 全负 ŷ 也不再触发 y_gate 空结果，按 ŷ 降序取前 6
        out = _pick_head_top_n(
            day,
            y_preds=[-0.05, -0.08],
            rank_preds=[0.9, 0.1],
            mode="return",
        )
        self.assertFalse(out["empty"])
        self.assertEqual(out["code"], "A")  # ŷ 最高 A(-0.05)
        self.assertEqual(out["n_picks"], 2)

    def test_pick_rank_head_takes_top6_without_y_gate(self):
        from core.research.roll_gate import _pick_head_top_n

        codes = ["A", "B", "C", "D", "E", "F", "G"]
        day = {"codes": codes, "ys": [1.0, 2.0, 0.4, -1.0, 0.2, 9.0, 8.0]}
        # 排序头按排序分降序取前 6，不过 y 闸：A>B>C>D>E>F
        out = _pick_head_top_n(
            day,
            y_preds=[1.0, 0.8, 0.6, 0.05, 0.08, 5.0, 4.0],
            rank_preds=[0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3],
            mode="rank",
        )
        self.assertFalse(out["empty"])
        self.assertEqual(out["codes"], ["A", "B", "C", "D", "E", "F"])
        self.assertEqual(out["n_picks"], 6)
        self.assertEqual(out["rank"], 1)
        self.assertAlmostEqual(out["label"], (1.0 + 2.0 + 0.4 - 1.0 + 0.2 + 9.0) / 6)
        # 排序头无 y 闸：ŷ 为负的 D 仍入选，但 label 为负 → 不算 pick 命中
        self.assertEqual(out["pick_hits"], 5)
        self.assertEqual(out["pick_n"], 6)
        self.assertEqual(out["pick_hit_pct"], round(100.0 * 5 / 6, 2))

    def test_pick_return_head_takes_at_most_top6(self):
        from core.research.roll_gate import _pick_head_top_n

        codes = [f"S{i}" for i in range(10)]
        # 全部 ŷ > 0，按 ŷ 降序取前 6
        day = {"codes": codes, "ys": [float(i) for i in range(10)]}
        out = _pick_head_top_n(
            day,
            y_preds=[float(i) for i in range(10)],
            rank_preds=[0.0] * 10,
            mode="return",
        )
        self.assertEqual(out["n_picks"], 6)
        self.assertEqual(out["codes"], ["S9", "S8", "S7", "S6", "S5", "S4"])

    def test_arms_follow_rebalance_and_hardcoded_protocol(self):
        from core.research.roll_gate import (
            DEFAULT_FOLDS,
            DEFAULT_HOLDOUT,
            HEAD_TOP_N,
            _result_params,
            unsupported_roll_arms,
        )

        self.assertEqual(DEFAULT_HOLDOUT, 1)
        self.assertEqual(DEFAULT_FOLDS, 10)
        self.assertEqual(HEAD_TOP_N, 6)
        arms = {"oo": "R", "tc": "R", "oo_rank": "L", "tc_rank": "L"}
        self.assertEqual(unsupported_roll_arms(arms), [])
        params = _result_params(
            lookback=900,
            holdout=10,
            folds=3,
            arms=arms,
        )
        # y_min / rank_max / top_n 不再是可配参数；协议写死后仅留说明字段
        self.assertNotIn("y_min", params)
        self.assertNotIn("rank_max", params)
        self.assertNotIn("top_n", params)
        self.assertEqual(params["head_top_n"], 6)
        self.assertNotIn("reg_y_min", params)
        self.assertEqual(params["oo_backend"], "ridge")
        self.assertEqual(params["tc_backend"], "ridge")
        self.assertEqual(params["oo_rank_backend"], "lambdarank")
        self.assertEqual(params["tc_rank_backend"], "lambdarank")
        self.assertEqual(unsupported_roll_arms({**arms, "oo": "T"}), ["oo=T"])

    def test_run_meta_indexes_all_four_heads(self):
        from core.research.roll_gate import run_meta

        doc = {
            "summary": {
                "oo": {"hit_pct": 55.0, "pick_hit_pct": 52.0, "n": 10, "pick_n": 60},
                "tc": {"hit_pct": 51.0, "pick_hit_pct": 50.0, "n": 10, "pick_n": 60},
                "oo_rank": {"hit_pct": 58.0, "pick_hit_pct": 56.0, "n": 10, "pick_n": 60},
                "tc_rank": {"hit_pct": 57.0, "pick_hit_pct": 55.0, "n": 10, "pick_n": 60},
            }
        }
        meta = run_meta(doc, "rid")
        for head in ("oo", "tc", "oo_rank", "tc_rank"):
            self.assertIn(f"{head}_hit_pct", meta)
            self.assertIn(f"{head}_pick_hit_pct", meta)
            self.assertIn(f"{head}_n", meta)
            self.assertIn(f"{head}_pick_n", meta)

    def test_roll_arm_overrides_do_not_read_or_write_global(self):
        from core.research import roll_gate as rg

        global_arms = {"oo": "T", "tc": "R", "oo_rank": "L", "tc_rank": "R"}
        overrides = {"oo": "R", "tc": "L", "oo_rank": "R", "tc_rank": "L"}
        with mock.patch(
            "core.research.yhat_hub_arms.read_hub_arms", return_value=global_arms
        ) as read, mock.patch(
            "core.research.yhat_hub_arms.write_hub_arms"
        ) as write:
            self.assertEqual(rg._rebalance_arms(overrides), overrides)
            read.assert_not_called()

            invalid = {**overrides, "oo": "T"}
            failed = rg._run_roll_gate(arms=invalid, persist=False)
            self.assertFalse(failed["success"])
            self.assertEqual(failed["params"]["arms"], invalid)
            read.assert_not_called()

            self.assertEqual(rg._rebalance_arms(), global_arms)
            read.assert_called_once_with()
        write.assert_not_called()

    def test_return_head_uses_ridge_when_rebalance_arm_is_r(self):
        from core.research import roll_gate as rg

        sentinel = object()
        with mock.patch(
            "core.research.oo_ridge.fit_oo_ridge_matrix",
            return_value=(sentinel, {"success": True}),
        ) as fit_ridge, mock.patch.object(rg, "_fit_oo_lgb") as fit_lgb:
            days = []
            for i in range(20):
                days.append(
                    {
                        "date": f"2026-01-{i+1:02d}",
                        "names": ["f0", "f1"],
                        "X": __import__("numpy").ones((5, 2), dtype="float32"),
                        "ys": [0.1, 0.2, -0.1, 0.0, 0.3],
                    }
                )
            backend, model = rg._fit_return_model(
                days,
                {d["date"] for d in days},
                head="oo",
                arm="R",
                fit_end="2026-01-20",
            )
        self.assertEqual(backend, "ridge")
        self.assertIs(model, sentinel)
        self.assertTrue(fit_ridge.called)
        self.assertFalse(fit_lgb.called)

    def test_rank_head_stays_lambdarank_when_rebalance_arm_is_l(self):
        from core.research import roll_gate as rg

        sentinel = {"success": True, "backend": "lambdarank"}
        with mock.patch.object(rg, "_fit_rank_lambda", return_value=sentinel) as fit:
            backend, model = rg._fit_rank_model(
                [{"date": "2026-01-01"}],
                {"2026-01-01"},
                arm="L",
            )
        self.assertEqual(backend, "lambdarank")
        self.assertIs(model, sentinel)
        self.assertTrue(fit.called)


if __name__ == "__main__":
    unittest.main()
