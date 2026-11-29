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

    def test_load_last_falls_back_to_legacy_filename(self):
        from core.research import roll_gate as rg

        with tempfile.TemporaryDirectory() as td:
            canon = os.path.join(td, "roll_gate_last.json")
            legacy = os.path.join(td, "roll_gate_top1_last.json")
            with open(legacy, "w", encoding="utf-8") as f:
                json.dump({"success": True, "from": "legacy"}, f)
            with mock.patch.object(rg, "last_path", return_value=canon), mock.patch(
                "core.paths.ROLL_GATE_LAST_LEGACY_PATH", legacy
            ):
                doc = rg.load_last()
                self.assertEqual(doc.get("from"), "legacy")
                self.assertEqual(rg.resolved_last_path(), legacy)

    def test_start_job_clears_partial(self):
        from core.research import roll_gate as rg

        class _Slot:
            def reclaim_if_stale(self):
                return False

            def try_start(self, **kwargs):
                return "jid99", {"id": "jid99", "status": "running"}

            def get(self):
                return {"id": "jid99", "status": "running"}

        with mock.patch("core.job_progress.roll_gate_job", _Slot()), mock.patch.object(
            rg, "_set_progress"
        ) as set_prog, mock.patch("threading.Thread") as th:
            # 不跑 worker，只断言开槽瞬间清掉旧 partial
            th.return_value.start = lambda: None
            out = rg.start_roll_gate_job()
            self.assertTrue(out.get("success"))
            self.assertFalse(out.get("reused"))
            cleared = [
                c
                for c in set_prog.call_args_list
                if c.kwargs.get("partial") is None and c.kwargs.get("job_id") == "jid99"
            ]
            self.assertTrue(cleared, set_prog.call_args_list)

    def test_arm_stats_skips_nonfinite_labels(self):
        from core.research.roll_gate import _arm_stats

        out = _arm_stats(
            [
                {"empty": False, "hit": 1, "label": 1.0},
                {"empty": False, "hit": 0, "label": float("nan")},
                {"empty": False, "hit": 1, "label": float("inf")},
            ]
        )
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["hits"], 2)
        self.assertEqual(out["mean_ret"], 1.0)

    def test_sum_arm_skips_nan_mean(self):
        from core.research.roll_gate import _sum_arm

        out = _sum_arm(
            [
                {"oo": {"hits": 1, "n": 2, "empty": 0, "mean_ret": 1.0}},
                {"oo": {"hits": 0, "n": 1, "empty": 0, "mean_ret": float("nan")}},
            ],
            "oo",
        )
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["mean_ret"], 1.0)

    def test_pool_codes_are_hs300_not_watching_pool(self):
        from core.research import roll_gate as rg
        from core.universe.feature_sets import active_feature_set

        with mock.patch(
            "core.universe.feature_sets.codes_for_feature_set",
            return_value=["600000", "600001"],
        ) as load, mock.patch(
            "core.watching.store.read_watching",
            return_value={"watchlist": ["000001", "000002", "000003"]},
        ):
            self.assertEqual(rg._pool_codes(), ["600000", "600001"])
        load.assert_called_once_with("hs300", fetch=False)

        seen = {}

        def _capture(**_kwargs):
            seen["set"] = active_feature_set()
            return {"success": True, "pinned": seen["set"]}

        with mock.patch("core.research.roll_gate._run_roll_gate", _capture):
            out = rg.run_roll_gate(persist=False)
        self.assertEqual(out["pinned"], "hs300")
        self.assertEqual(seen["set"], "hs300")

    def test_pool_codes_empty_without_hs300(self):
        from core.research import roll_gate as rg

        with mock.patch(
            "core.universe.feature_sets.codes_for_feature_set",
            return_value=[],
        ):
            self.assertEqual(rg._pool_codes(), [])

    def test_defaults_y_and_rank_max(self):
        from core.research.roll_gate import (
            DEFAULT_LOOKBACK,
            DEFAULT_RANK_MAX,
            DEFAULT_Y_MIN,
        )

        self.assertEqual(DEFAULT_LOOKBACK, 900)
        self.assertEqual(DEFAULT_Y_MIN, 0.3)
        self.assertEqual(DEFAULT_RANK_MAX, 6)

    def test_pick_gated_requires_y_above_min_inside_rank(self):
        from core.research.roll_gate import DEFAULT_RANK_MAX, DEFAULT_Y_MIN, _pick_gated_top_n

        day = {
            "codes": ["A", "B"],
            "ys": [1.0, -0.5],
        }
        # 名次 1 的 ŷ=0.2 未过 0.3；名次 2 的 ŷ 过线也不入选（只在名次<6 里看 ŷ，两只都看）
        # B ŷ=0.8 > 0.3 且名次 2 < 6 → 有仓，label=-0.5
        hit = _pick_gated_top_n(
            day,
            y_preds=[0.2, 0.8],
            rank_preds=[0.9, 0.1],
            y_min=DEFAULT_Y_MIN,
            rank_max=DEFAULT_RANK_MAX,
        )
        self.assertFalse(hit["empty"])
        self.assertEqual(hit["code"], "B")
        self.assertEqual(hit["rank"], 2)
        self.assertEqual(hit["hit"], 0)
        self.assertEqual(hit["n_picks"], 1)

        blocked = _pick_gated_top_n(
            day,
            y_preds=[0.2, 0.1],
            rank_preds=[0.9, 0.1],
            y_min=DEFAULT_Y_MIN,
            rank_max=DEFAULT_RANK_MAX,
        )
        self.assertTrue(blocked["empty"])
        self.assertEqual(blocked["reason"], "y_gate")
        self.assertEqual(blocked["code"], "A")

    def test_pick_gated_drops_rank_at_or_after_max(self):
        from core.research.roll_gate import _pick_gated_top_n

        codes = ["A", "B", "C", "D", "E", "F", "G"]
        day = {"codes": codes, "ys": [1.0, 2.0, 0.4, -1.0, 0.2, 9.0, 8.0]}
        # 排序分 A>B>C>D>E>F>G。名次 6、7 的 F/G 即使 ŷ 很高也不入选。
        # 名次 1–5 里 ŷ>0.3 的是 A、B、C。
        out = _pick_gated_top_n(
            day,
            y_preds=[1.0, 0.8, 0.6, 0.1, 0.2, 5.0, 4.0],
            rank_preds=[0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3],
            y_min=0.3,
            rank_max=6,
        )
        self.assertFalse(out["empty"])
        self.assertEqual(out["codes"], ["A", "B", "C"])
        self.assertEqual(out["n_picks"], 3)
        self.assertEqual(out["rank"], 1)
        self.assertAlmostEqual(out["label"], (1.0 + 2.0 + 0.4) / 3)
        self.assertEqual(out["hit"], 1)

    def test_arms_follow_rebalance_and_keep_gates(self):
        from core.research.roll_gate import (
            DEFAULT_RANK_MAX,
            DEFAULT_Y_MIN,
            _result_params,
            unsupported_roll_arms,
        )

        self.assertEqual(DEFAULT_Y_MIN, 0.3)
        self.assertEqual(DEFAULT_RANK_MAX, 6)
        arms = {"oo": "R", "tc": "R", "oo_rank": "L", "tc_rank": "L"}
        self.assertEqual(unsupported_roll_arms(arms), [])
        params = _result_params(
            lookback=900,
            holdout=10,
            folds=3,
            y_min=DEFAULT_Y_MIN,
            rank_max=DEFAULT_RANK_MAX,
            top_n=10,
            arms=arms,
        )
        self.assertEqual(params["y_min"], 0.3)
        self.assertEqual(params["rank_max"], 6)
        self.assertEqual(params["oo_backend"], "ridge")
        self.assertEqual(params["tc_backend"], "ridge")
        self.assertEqual(params["oo_rank_backend"], "lambdarank")
        self.assertEqual(params["tc_rank_backend"], "lambdarank")
        self.assertEqual(unsupported_roll_arms({**arms, "oo": "T"}), ["oo=T"])

    def test_return_head_uses_ridge_when_rebalance_arm_is_r(self):
        from core.research import roll_gate as rg

        sentinel = object()
        with mock.patch(
            "core.research.oo_model_compact.fit_oo_ridge_matrix",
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
