"""分钟 τ L1 尾窗增量：日线只追加一天时只补尾部决策日，结果须与全量重算一致。"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from tests.conftest import _panel_bars

_CLOCKS = ["10:00", "10:30"]


def _minute_bars_for(days, *, seed: int = 0):
    """每天 5m 48 根（09:35→15:00），供 τ 前缀特征使用。"""
    out = []
    for i, day in enumerate(days):
        px = 10.0 + (i + seed) * 0.01
        for k in range(48):
            mins = 9 * 60 + 35 + 5 * k
            hh, mm = divmod(mins, 60)
            o = px
            c = px * (1.0 + ((k % 5) - 2) * 0.001)
            out.append(
                {
                    "datetime": f"{day} {hh:02d}:{mm:02d}:00",
                    "date": day,
                    "open": round(o, 4),
                    "high": round(max(o, c) * 1.001, 4),
                    "low": round(min(o, c) * 0.999, 4),
                    "close": round(c, 4),
                    "volume": 10_000 + k,
                }
            )
            px = c
    return out


class TauGridIncrementalTest(unittest.TestCase):
    def _env(self, tmpdir: str):
        return patch.dict(
            os.environ,
            {"QUANTLAB_FEATURE_LAKE_DIR": tmpdir, "QUANTLAB_FEATURE_LAKE": "1"},
        )

    def _run(self, bars, minutes):
        from core.research.materialize.horizon_names import horizon_l1_feature_names
        from core.research.panel_matrix import _tau_grid_stock_job, _tc_matrix_seed_names

        item = {
            "code": "300750",
            "bars": list(bars),
            "minute_bars": list(minutes),
        }
        names = _tc_matrix_seed_names(
            horizon_l1_feature_names(),
            include_alpha_tc=True,
            include_alpha_th=True,
        )
        return _tau_grid_stock_job(
            item,
            names,
            _CLOCKS,
            min_history=12,
            include_alpha_tc=True,
            include_alpha_th=True,
        )

    def _read(self, clock):
        from core.research.incremental_panel import load_l1_any
        from core.research.lake_bridge import family_for_tc

        return load_l1_any(family_for_tc(tau_hm=clock), "300750")

    def test_tail_incremental_matches_full_recompute(self) -> None:
        from core.research.materialize.consumer import bind_materialize_writer

        bars = _panel_bars(80, seed=1)
        new_day = "2024-04-01"
        bars2 = list(bars) + [
            {
                "date": new_day,
                "open": 11.0,
                "high": 11.2,
                "low": 10.9,
                "close": 11.1,
                "volume": 2_000_000,
            }
        ]
        days = [str(b["date"])[:10] for b in bars]
        minutes = _minute_bars_for(days)
        minutes2 = list(minutes) + _minute_bars_for([new_day], seed=40)

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            bind_materialize_writer(True, False)
            try:
                with self._env(tmp1):
                    self._run(bars, minutes)
                    from core.research import tau_panel as _tp

                    real = _tp.collect_tau_intraday_panel
                    seen_keep = []

                    def _spy(*args, **kwargs):
                        seen_keep.append(kwargs.get("keep_dates"))
                        return real(*args, **kwargs)

                    with patch.object(_tp, "collect_tau_intraday_panel", side_effect=_spy):
                        inc = self._run(bars2, minutes2)
                with self._env(tmp2):
                    self._run(bars2, minutes2)
                    full = self._run(bars2, minutes2)
            finally:
                bind_materialize_writer(False, False)

            self.assertTrue(any(seen_keep), "尾窗增量未走 keep_dates 路径")
            self.assertEqual(set(inc), set(_CLOCKS))
            self.assertEqual(set(full), set(_CLOCKS))
            for clock in _CLOCKS:
                with self._env(tmp1):
                    got = self._read(clock)
                with self._env(tmp2):
                    want = self._read(clock)
                self.assertIsNotNone(got)
                self.assertIsNotNone(want)
                assert got is not None and want is not None
                self.assertEqual(
                    [str(d)[:10] for d in got["dates"]],
                    [str(d)[:10] for d in want["dates"]],
                )
                np.testing.assert_allclose(
                    np.asarray(got["X"], dtype=np.float64),
                    np.asarray(want["X"], dtype=np.float64),
                    rtol=0,
                    atol=0,
                    equal_nan=True,
                )
                np.testing.assert_allclose(
                    np.asarray(got["y"], dtype=np.float64),
                    np.asarray(want["y"], dtype=np.float64),
                    rtol=0,
                    atol=0,
                    equal_nan=True,
                )
                self.assertEqual(got["dates"][-1], new_day)

    def test_incremental_used_only_for_tail_append(self) -> None:
        """口径变化（特征开关变了）时不给增量计划，交给全量重算。"""
        from core.research.materialize.consumer import bind_materialize_writer
        from core.research.panel_matrix import _tau_clock_incremental_plan

        bars = _panel_bars(80, seed=2)
        days = [str(b["date"])[:10] for b in bars]
        minutes = _minute_bars_for(days)
        new_day = "2024-04-01"
        bars2 = list(bars) + [
            {
                "date": new_day,
                "open": 11.0,
                "high": 11.2,
                "low": 10.9,
                "close": 11.1,
                "volume": 2_000_000,
            }
        ]

        with tempfile.TemporaryDirectory() as tmp:
            bind_materialize_writer(True, False)
            try:
                with self._env(tmp):
                    from core.research.materialize.horizon_names import (
                        horizon_l1_feature_names,
                    )
                    from core.research.panel_matrix import _tc_matrix_seed_names

                    self._run(bars, minutes)
                    names = _tc_matrix_seed_names(
                        horizon_l1_feature_names(),
                        include_alpha_tc=True,
                        include_alpha_th=True,
                    )
                    ok = _tau_clock_incremental_plan(
                        "300750",
                        _CLOCKS[0],
                        bars2,
                        names,
                        min_history=12,
                        include_alpha_tc=True,
                        include_alpha_th=True,
                    )
                    self.assertIsNotNone(ok)
                    assert ok is not None
                    self.assertTrue(ok["keep"])
                    changed = _tau_clock_incremental_plan(
                        "300750",
                        _CLOCKS[0],
                        bars2,
                        names,
                        min_history=12,
                        include_alpha_tc=True,
                        include_alpha_th=False,
                    )
                    self.assertIsNone(changed)
            finally:
                bind_materialize_writer(False, False)


if __name__ == "__main__":
    unittest.main()
