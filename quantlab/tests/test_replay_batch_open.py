"""开盘准备：套槽批量打分已下线，只保留预热与已有 tip 回填。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from core.backtest.replay_batch_open import (
    clear_open_slice,
    merge_formula_tips_onto_legs,
    prepare_replay_features,
    score_open_day_from_slice,
    stamp_trade_formula_tips,
)
from core.backtest.replay_scoring import _score_open_day
from core.research.materialize.consumer import MaterializeRequired


class ReplayBatchOpenTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_open_slice()

    def test_score_without_slice_is_unset(self) -> None:
        clear_open_slice()
        self.assertIsNone(
            score_open_day_from_slice(
                "2024-01-03",
                dates=["2024-01-02", "2024-01-03"],
                day_i=1,
            )
        )

    def test_cancel_does_not_prefetch(self) -> None:
        with patch("core.research.lake_replay.prefetch_l1_coverage") as prefetch:
            prepare_replay_features(
                ["600000"],
                ["2026-10-29"],
                clock="09:30",
                cancel_cb=lambda: True,
            )
        prefetch.assert_not_called()
        self.assertIsNone(score_open_day_from_slice("2026-10-29", dates=["2026-10-29"]))

    def test_materialize_required_is_not_swallowed(self) -> None:
        def _boom(*_a: object, **_k: object) -> None:
            raise MaterializeRequired({"error": "need l2"})

        with patch("core.backtest.replay_batch_open.score_open_day_from_slice", _boom):
            with self.assertRaises(MaterializeRequired):
                _score_open_day(
                    stock_bars={},
                    dates=["2024-01-02", "2024-01-03"],
                    date_maps={},
                    day_i=1,
                    max_window=30,
                    horizon_days=1,
                    cfg=None,
                )

    def test_merge_formula_tips_onto_legs(self) -> None:
        scored = [
            {
                "stock_code": "A",
                "formula_terms": {
                    "terms": [{"key": "momentum", "contrib": 0.3}],
                    "total": 0.3,
                },
                "score_formula_terms": {
                    "terms": [{"key": "momentum", "contrib": 0.3}],
                    "total": 0.3,
                },
            }
        ]
        legs = [{"stock_code": "A", "action": "open"}]
        n = merge_formula_tips_onto_legs(legs, scored)
        self.assertEqual(n, 1)
        self.assertEqual(legs[0]["formula_terms"]["total"], 0.3)

    def test_stamp_trade_formula_tips_is_retired(self) -> None:
        items = [{"stock_code": "A", "y_oo": 0.1}]
        self.assertEqual(stamp_trade_formula_tips("2026-10-29", {"A"}, items), 0)
        self.assertNotIn("formula_terms", items[0])


if __name__ == "__main__":
    unittest.main()
