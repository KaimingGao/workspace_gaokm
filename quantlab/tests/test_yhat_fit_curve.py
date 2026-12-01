"""Arm·T 拟合曲线：jsonl 读写、版本归档、状态回看。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from core.research.yhat_factory_versions import (
    archive_factory_run,
    delete_factory_version,
    preview_factory_version,
)
from core.research.yhat_tf_desk import factory_scope
from core.research.yhat_transformer.fit_curve import (
    append_fit_curve,
    load_fit_curve,
    reset_fit_curve,
)


def _line(row):
    return json.dumps(row, separators=(",", ":"))


class TestFitCurveFile(unittest.TestCase):
    def test_roundtrip_skips_torn_line_and_keeps_last_step(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "oo_fit.curve.jsonl")
            reset_fit_curve(path)
            self.assertEqual(os.path.getsize(path), 0)
            self.assertIsNone(load_fit_curve(path))
            append_fit_curve({"k": "s", "step": 1, "avg": 1.5, "loss": float("nan")}, path)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('{"k":"s","step":2,"avg":\n')
                for step in range(2, 1002):
                    handle.write(_line({"k": "s", "step": step, "ep": 1, "avg": 1 / step}) + "\n")
                handle.write(
                    _line({"k": "e", "ep": 1, "step": 1001, "train_loss": 0.2, "rank_ic": 0.03, "mse": 1.25, "slope": 0.8})
                    + "\n"
                )
            curve = load_fit_curve(path)
        self.assertLessEqual(len(curve["steps"]), 800)
        self.assertGreater(len(curve["steps"]), 100)
        self.assertEqual(curve["steps"][0]["step"], 1)
        self.assertNotIn("loss", curve["steps"][0])
        self.assertEqual(curve["steps"][-1]["step"], 1001)
        # rank_ic 已从 board 曲线字段下线，只留 ep + mse
        self.assertEqual(curve["epochs"], [{"ep": 1, "mse": 1.25}])
        self.assertNotIn("rank_ic", curve["epochs"][0])
        self.assertNotIn("best_ep", curve)
        self.assertIsNone(load_fit_curve(os.path.join(td, "missing.curve.jsonl")))

    def test_rank_ndcg_tie_keeps_later_epoch(self):
        from core.research.yhat_transformer.fit_curve import RANK_VAL_NDCG_TIE, val_score_mark

        self.assertEqual(RANK_VAL_NDCG_TIE, 0.01)
        self.assertEqual(val_score_mark(0.532, float("-inf"), tie=0.01), "best")
        self.assertEqual(val_score_mark(0.540, 0.532, tie=0.01), "best")
        self.assertEqual(val_score_mark(0.527, 0.532, tie=0.01), "tie")
        self.assertEqual(val_score_mark(0.522, 0.532, tie=0.01), "worse")
        self.assertEqual(val_score_mark(0.522, 0.532, tie=0.0), "worse")
        self.assertEqual(val_score_mark(float("nan"), 0.532, tie=0.01), "worse")

    def test_best_ep_follows_val_monitor(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "oo_fit.curve.jsonl")
            reset_fit_curve(path)
            append_fit_curve({"k": "s", "step": 10, "avg": 1.2}, path)
            append_fit_curve({"k": "v", "ep": 1, "rank_ic": 0.03, "mse": 1.0}, path)
            append_fit_curve({"k": "e", "ep": 1, "rank_ic": 0.01, "mse": 2.0}, path)
            append_fit_curve({"k": "v", "ep": 2, "rank_ic": 0.08, "mse": 0.999995}, path)
            append_fit_curve({"k": "e", "ep": 2, "rank_ic": 0.09, "mse": 0.4}, path)
            append_fit_curve({"k": "v", "ep": 3, "rank_ic": 0.02, "mse": 0.99998}, path)
            append_fit_curve({"k": "e", "ep": 3, "rank_ic": 0.02, "mse": 1.8}, path)
            reg = load_fit_curve(path)
            rank_path = os.path.join(td, "oo_rank_fit.curve.jsonl")
            reset_fit_curve(rank_path)
            append_fit_curve({"k": "v", "ep": 1, "rank_ic": 0.01, "ndcg30": 0.50}, rank_path)
            append_fit_curve({"k": "e", "ep": 1, "rank_ic": 0.04, "ndcg30": 0.20}, rank_path)
            append_fit_curve({"k": "v", "ep": 2, "rank_ic": 0.09, "ndcg30": 0.51}, rank_path)
            append_fit_curve({"k": "e", "ep": 2, "rank_ic": 0.01, "ndcg30": 0.70}, rank_path)
            append_fit_curve({"k": "v", "ep": 3, "rank_ic": 0.02, "ndcg30": 0.505}, rank_path)
            append_fit_curve({"k": "e", "ep": 3, "rank_ic": 0.08, "ndcg30": 0.10}, rank_path)
            append_fit_curve({"k": "v", "ep": 4, "rank_ic": 0.02, "ndcg30": 0.49}, rank_path)
            append_fit_curve({"k": "e", "ep": 4, "rank_ic": 0.08, "ndcg30": 0.10}, rank_path)
            rank = load_fit_curve(rank_path)
        self.assertEqual(reg["best_ep"], 3)
        self.assertEqual(len(reg["epochs"]), 3)
        self.assertNotIn("ndcg30", reg["epochs"][0])
        # 0.505 距历史最高 0.51 不到 0.01，留下第 3 轮；0.49 差过 0.01，停在第 3 轮。
        self.assertEqual(rank["best_ep"], 3)
        self.assertEqual([row["ep"] for row in rank["epochs"]], [1, 2, 3, 4])

    def test_chain_marks_each_stage(self):
        """epoch 从 1 重数时，预训练和微调各留一个 best，下标落在各自那一段。"""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "oo_rank_fit.curve.jsonl")
            reset_fit_curve(path)
            rows = [
                {"k": "v", "ep": 1, "ndcg30": 0.40},
                {"k": "e", "ep": 1, "ndcg30": 0.10},
                {"k": "v", "ep": 2, "ndcg30": 0.55},
                {"k": "e", "ep": 2, "ndcg30": 0.20},
                {"k": "v", "ep": 1, "ndcg30": 0.20},
                {"k": "e", "ep": 1, "ndcg30": 0.30},
                {"k": "v", "ep": 2, "ndcg30": 0.48},
                {"k": "e", "ep": 2, "ndcg30": 0.40},
                {"k": "v", "ep": 3, "ndcg30": 0.475},
                {"k": "e", "ep": 3, "ndcg30": 0.41},
            ]
            for row in rows:
                append_fit_curve(row, path)
            curve = load_fit_curve(path)
        self.assertEqual(
            curve["bests"],
            [
                {"ep": 2, "index": 1, "stage": "pre"},
                {"ep": 3, "index": 4, "stage": "ft"},
            ],
        )
        self.assertEqual(curve["best_ep"], 3)

    def test_append_without_path_is_quiet(self):
        with mock.patch.dict(os.environ, {"YHAT_FIT_CURVE": ""}, clear=False):
            append_fit_curve({"k": "s", "step": 1, "avg": 1})

    def test_horizon_t_auc_best_ep(self):
        """Horizon·T 用 Holdout AUC 标 best；epochs 保留 auc/brier。"""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "t30_fit.curve.jsonl")
            reset_fit_curve(path)
            append_fit_curve({"k": "s", "step": 5, "avg": 0.6}, path)
            append_fit_curve({"k": "e", "ep": 1, "auc": 0.51, "brier": 0.24}, path)
            append_fit_curve({"k": "v", "ep": 1, "auc": 0.51}, path)
            append_fit_curve({"k": "e", "ep": 2, "auc": 0.58, "brier": 0.21}, path)
            append_fit_curve({"k": "v", "ep": 2, "auc": 0.58}, path)
            append_fit_curve({"k": "e", "ep": 3, "auc": 0.55, "brier": 0.22}, path)
            append_fit_curve({"k": "v", "ep": 3, "auc": 0.55}, path)
            curve = load_fit_curve(path)
        self.assertEqual(curve["best_ep"], 2)
        self.assertEqual(curve["epochs"][1]["auc"], 0.58)
        self.assertIn("brier", curve["epochs"][0])


class TestFitCurveArchive(unittest.TestCase):
    def test_version_keeps_its_own_curve(self):
        with tempfile.TemporaryDirectory() as td:
            last_path = os.path.join(td, "last_status.json")
            with mock.patch("core.research.yhat_tf_desk.YHAT_TF_DIR", td), mock.patch(
                "core.research.yhat_tf_desk.YHAT_TF_LAST_PATH", last_path
            ):
                from core.research.yhat_tf_desk import head_status

                curve = os.path.join(td, "oo_fit.curve.jsonl")
                with factory_scope("T"):
                    with open(curve, "w", encoding="utf-8") as handle:
                        handle.write(_line({"k": "s", "step": 4, "avg": 0.4}) + "\n")
                        handle.write(_line({"k": "e", "ep": 1, "rank_ic": 0.11, "mse": 0.5, "slope": 0.8}) + "\n")
                    archive_factory_run(
                        "oo",
                        job={
                            "run_id": "oo-keep",
                            "pid": 1,
                            "params": {"holdout_trading_days": 60},
                            "started_at": "2026-11-22T01:00:00",
                        },
                        last={
                            "action": "holdout_result",
                            "metrics": {"cs_rank_ic": 0.11, "arm": "T"},
                            "updated_at": "2026-11-22T01:02:00",
                        },
                        status="done",
                    )
                    with open(curve, "w", encoding="utf-8") as handle:
                        handle.write(_line({"k": "s", "step": 9, "avg": 0.9}) + "\n")
                    archive_factory_run(
                        "oo",
                        job={
                            "run_id": "oo-gone",
                            "pid": 9,
                            "params": {"holdout_trading_days": 60},
                            "started_at": "2026-11-22T02:00:00",
                            "status": "done",
                            "running": False,
                        },
                        last={
                            "action": "holdout_result",
                            "metrics": {"cs_rank_ic": 0.99, "arm": "T"},
                            "updated_at": "2026-11-22T02:02:00",
                        },
                        status="done",
                    )
                    with open(os.path.join(td, "oo_job.json"), "w", encoding="utf-8") as handle:
                        json.dump(
                            {"run_id": "oo-gone", "pid": 9, "status": "done", "running": False},
                            handle,
                        )
                    with open(os.path.join(td, "oo_last.json"), "w", encoding="utf-8") as handle:
                        json.dump(
                            {
                                "action": "holdout_result",
                                "metrics": {"cs_rank_ic": 0.99, "arm": "T"},
                            },
                            handle,
                        )
                    kept = preview_factory_version("oo", "oo-keep-p1", factory="T")
                    delete_factory_version("oo", "oo-gone-p9", factory="T")
                    with open(curve, encoding="utf-8") as handle:
                        live = handle.read()
                shown = head_status("oo")
                self.assertFalse(
                    os.path.isfile(os.path.join(td, "versions", "oo", "oo-gone-p9.curve.jsonl"))
                )
        self.assertIn('"step":9', live)
        self.assertEqual(kept["fit_curve"]["steps"][0]["avg"], 0.4)
        self.assertEqual(kept["fit_curve"]["epochs"][0]["mse"], 0.5)
        self.assertNotIn("rank_ic", kept["fit_curve"]["epochs"][0])
        self.assertNotIn("slope", kept["fit_curve"]["epochs"][0])
        self.assertEqual(shown["fit_curve"]["steps"][0]["step"], 4)
        self.assertEqual(shown["last"]["metrics"]["cs_rank_ic"], 0.11)
