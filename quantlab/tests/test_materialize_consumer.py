"""物化是 L1/L2 的生产方；消费开关打开时缺覆盖要提示物化。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime


class MaterializeRequiredPickleTest(unittest.TestCase):
    def test_roundtrip_keeps_payload(self) -> None:
        import pickle

        from core.research.materialize.consumer import MaterializeRequired

        exc = MaterializeRequired(
            {"error": "请先日线物化", "families": ["oo_rank"], "stock_code": "000001"}
        )
        back = pickle.loads(pickle.dumps(exc))
        self.assertIsInstance(back, MaterializeRequired)
        self.assertEqual(back.payload.get("stock_code"), "000001")
        self.assertEqual(back.payload.get("families"), ["oo_rank"])
        self.assertIn("日线物化", str(back))

class FactorPanelMemoryRebuildTest(unittest.TestCase):
    def test_replay_and_factory_share_in_memory_rebuild(self) -> None:
        """历史回测包在只读里；因子面板与回测中心一样，L1 未命中只在内存重算。"""
        from core.research.materialize.consumer import (
            MaterializeRequired,
            bind_materialize_writer,
            context_initargs,
            factor_panel_memory_rebuild,
            materialized_consumer,
            memory_rebuild_active,
            raise_if_consumer_rebuild,
        )

        with materialized_consumer():
            with self.assertRaises(MaterializeRequired):
                raise_if_consumer_rebuild("oo", "000333")
            with factor_panel_memory_rebuild():
                self.assertTrue(memory_rebuild_active())
                raise_if_consumer_rebuild("oo", "000333")
                writing, consumer, memory = context_initargs()
                self.assertFalse(writing)
                self.assertTrue(consumer)
                self.assertTrue(memory)
            self.assertFalse(memory_rebuild_active())
            with self.assertRaises(MaterializeRequired):
                raise_if_consumer_rebuild("oo", "000333")
        try:
            bind_materialize_writer(False, True, True)
            self.assertTrue(memory_rebuild_active())
            bind_materialize_writer(True, False, True)
            self.assertFalse(memory_rebuild_active())
        finally:
            bind_materialize_writer(False, False, False)

    def test_memory_rebuild_ignores_l1_date_hole(self) -> None:
        """L1 日期洞在因子面板里不算缺口；同一缺口在拟合路径仍中断。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import (
            MaterializeRequired,
            factor_panel_memory_rebuild,
            materialized_consumer,
        )
        from core.research.materialize.coverage import enforce_consumer_coverage

        items = [
            ("000001", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
            ("000002", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
        ]

        def _dates(_fam, _code):
            return set()

        def _status(_day, _codes, clock="open"):
            return "ok"

        with materialized_consumer(), patch(
            "core.research.feature_lake.load_stock_dates", side_effect=_dates
        ), patch(
            "core.research.day_cube.day_cube_status", side_effect=_status
        ), patch(
            "core.research.materialize.coverage._other_hash_days", return_value=set()
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=[]
        ):
            with self.assertRaises(MaterializeRequired):
                enforce_consumer_coverage(items, families=["oo"], clocks=["open"])
            with factor_panel_memory_rebuild():
                enforce_consumer_coverage(items, families=["oo"], clocks=["open"])

    def test_memory_rebuild_still_requires_cube(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import (
            MaterializeRequired,
            factor_panel_memory_rebuild,
            materialized_consumer,
        )
        from core.research.materialize.coverage import enforce_consumer_coverage

        items = [
            ("000001", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
            ("000002", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
        ]

        with materialized_consumer(), factor_panel_memory_rebuild(), patch(
            "core.research.feature_lake.load_stock_dates", return_value=set()
        ), patch(
            "core.research.day_cube.day_cube_status", return_value="miss"
        ), patch(
            "core.research.materialize.coverage._other_hash_days", return_value=set()
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=[]
        ):
            with self.assertRaises(MaterializeRequired) as ctx:
                enforce_consumer_coverage(items, families=["oo"], clocks=["open"])
        self.assertEqual(ctx.exception.to_dict().get("layer"), "l2")


class InvalidateDecisionTest(unittest.TestCase):
    def test_only_when_fingerprint_changes(self) -> None:
        from core.research.materialize.coverage import l1_invalidate_decision

        self.assertFalse(l1_invalidate_decision(None, "abc"))
        self.assertTrue(l1_invalidate_decision("", "abc"))
        self.assertFalse(l1_invalidate_decision("abc", "abc"))
        self.assertTrue(l1_invalidate_decision("abc", "zzz"))


def _replay_price_window():
    """80 根物化窗和它的后 70 根。后一段短于湖指纹，重叠价量相同。"""
    from datetime import date, timedelta

    from core.research.panel_fingerprint import bars_fingerprint

    start = date(2024, 1, 1)
    canon = []
    for i in range(80):
        day = start + timedelta(days=i)
        canon.append(
            {
                "date": day.isoformat(),
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.0 + i,
                "volume": 100 + i,
            }
        )
    meta = {
        "bars_fp": bars_fingerprint(canon),
        "end_date": canon[-1]["date"],
        "n_bars": len(canon),
        "schema": 1,
    }
    return canon, canon[-70:], meta


class ConsumerCoverageTest(unittest.TestCase):
    def setUp(self) -> None:
        # 消费只读走 contextvar（materialized_consumer），无进程级 env
        self._old_lake = os.environ.get("QUANTLAB_FEATURE_LAKE_DIR")
        self._old_cube = os.environ.get("QUANTLAB_DAY_CUBE_DIR")
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["QUANTLAB_FEATURE_LAKE_DIR"] = os.path.join(self.tmp.name, "lake")
        os.environ["QUANTLAB_DAY_CUBE_DIR"] = os.path.join(self.tmp.name, "cubes")

    def tearDown(self) -> None:
        if self._old_lake is None:
            os.environ.pop("QUANTLAB_FEATURE_LAKE_DIR", None)
        else:
            os.environ["QUANTLAB_FEATURE_LAKE_DIR"] = self._old_lake
        if self._old_cube is None:
            os.environ.pop("QUANTLAB_DAY_CUBE_DIR", None)
        else:
            os.environ["QUANTLAB_DAY_CUBE_DIR"] = self._old_cube
        self.tmp.cleanup()

    def test_writer_ignores_concurrent_consumer_flag(self) -> None:
        """物化线程不因别的请求打开的消费开关而拒绝重算。"""
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from core.research.materialize.consumer import (
            bind_materialize_writer,
            consumer_read_only,
            context_initargs,
            materialize_writer,
            materialized_consumer,
            raise_if_consumer_rebuild,
        )

        started = threading.Event()
        release = threading.Event()
        seen = {}

        def _hold_consumer() -> None:
            with materialized_consumer():
                seen["holder"] = consumer_read_only()
                started.set()
                release.wait(3)

        holder = threading.Thread(target=_hold_consumer)
        holder.start()
        self.assertTrue(started.wait(2))
        try:
            self.assertTrue(seen["holder"])
            self.assertFalse(consumer_read_only())
            with materialized_consumer():
                pool_seen = {}

                def _read() -> None:
                    pool_seen["ro"] = consumer_read_only()

                with ThreadPoolExecutor(
                    max_workers=1,
                    initializer=bind_materialize_writer,
                    initargs=context_initargs(),
                ) as pool:
                    pool.submit(_read).result()
                self.assertTrue(pool_seen["ro"])
                with materialize_writer():
                    self.assertFalse(consumer_read_only())
                    raise_if_consumer_rebuild("tc", "001391")

                    def _job() -> None:
                        seen["writer"] = consumer_read_only()
                        raise_if_consumer_rebuild("tc", "001391")

                    with ThreadPoolExecutor(
                        max_workers=1,
                        initializer=bind_materialize_writer,
                        initargs=context_initargs(),
                    ) as pool:
                        pool.submit(_job).result()
                    self.assertFalse(seen["writer"])
        finally:
            release.set()
            holder.join(3)

    def test_rebind_clears_stale_writer(self) -> None:
        from core.research.materialize.consumer import (
            bind_materialize_writer,
            consumer_read_only,
            writer_active,
        )

        try:
            bind_materialize_writer(True, False)
            self.assertTrue(writer_active())
            self.assertFalse(consumer_read_only())
            bind_materialize_writer(False, True)
            self.assertFalse(writer_active())
            self.assertTrue(consumer_read_only())
        finally:
            bind_materialize_writer(False, False)
        self.assertFalse(writer_active())
        self.assertFalse(consumer_read_only())

    def test_off_does_not_block_collect(self) -> None:
        from core.research.materialize.coverage import enforce_consumer_coverage

        enforce_consumer_coverage(
            [("000001", [{"date": "2024-01-02"}]), ("000002", [{"date": "2024-01-02"}])],
            families=["oo"],
            clocks=["open"],
        )

    def test_l2_cube_key_ignores_shorter_trade_list(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.coverage import assess_coverage

        days = ["2099-01-04", "2099-01-05"]

        def _status(day, codes, clock="open"):
            return "ok" if len(list(codes)) == 3 else "miss"

        def _dates(fam, code):
            return set(days)

        with patch(
            "core.research.day_cube.day_cube_status", side_effect=_status
        ), patch(
            "core.research.feature_lake.load_stock_dates", side_effect=_dates
        ), patch(
            "core.research.materialize.coverage._other_hash_days", return_value=set()
        ):
            report = assess_coverage(
                ["a", "b"],
                days,
                families=["oo"],
                clocks=["open"],
                cube_codes=["a", "b", "c"],
            )
        self.assertTrue(report.get("ok"), report)

    def test_replay_gap_uses_fit_universe(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import bind_materialize_writer
        from core.research.materialize.coverage import replay_coverage_gap

        days = ["2099-01-04", "2099-01-05"]
        bars = {code: [{"date": day} for day in days] for code in ("a", "b")}

        def _status(_day, codes, clock="open"):
            return "ok" if len(list(codes)) == 3 else "miss"

        def _dates(_fam, _code):
            return set(days)

        bind_materialize_writer(False, True)
        try:
            with patch(
                "core.research.day_cube.day_cube_status", side_effect=_status
            ), patch(
                "core.research.feature_lake.load_stock_dates", side_effect=_dates
            ), patch(
                "core.research.materialize.coverage._other_hash_days", return_value=set()
            ), patch(
                "core.research.materialize.cube_z.universe_codes",
                return_value=["a", "b", "c"],
            ):
                gap = replay_coverage_gap(
                    bars,
                    days,
                    score_from=0,
                    fill_clock="09:30",
                    as_of="2099-01-05",
                )
        finally:
            bind_materialize_writer(False, False)
        self.assertIsNone(gap)

    def test_clip_replay_score_dates_drops_after_as_of(self) -> None:
        from core.research.materialize.coverage import clip_replay_score_dates

        out = clip_replay_score_dates(
            ["2026-10-20", "2026-10-21", "2026-10-22"],
            as_of="2026-10-21",
        )
        self.assertEqual(out, ["2026-10-20", "2026-10-21"])

    def test_replay_gap_ignores_incomplete_session_day(self) -> None:
        """盘中会话日未齐时，覆盖闸不把该日算进硬缺。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import bind_materialize_writer
        from core.research.materialize.coverage import replay_coverage_gap

        complete = ["2026-10-20", "2026-10-21"]
        days = complete + ["2026-10-22"]
        bars = {code: [{"date": day} for day in days] for code in ("a", "b")}

        def _status(day, codes, clock="open"):
            if str(day)[:10] == "2026-10-22":
                return "miss"
            return "ok" if len(list(codes)) == 3 else "miss"

        def _dates(_fam, _code):
            # 湖只盖到完整 as-of；会话日故意缺。L1 日期洞不再单独中断。
            return set(complete)

        bind_materialize_writer(False, True)
        try:
            with patch(
                "core.research.day_cube.day_cube_status", side_effect=_status
            ), patch(
                "core.research.feature_lake.load_stock_dates", side_effect=_dates
            ), patch(
                "core.research.materialize.coverage._other_hash_days", return_value=set()
            ), patch(
                "core.research.materialize.cube_z.universe_codes",
                return_value=["a", "b", "c"],
            ):
                gap = replay_coverage_gap(
                    bars,
                    days,
                    score_from=0,
                    fill_clock="09:30",
                    as_of="2026-10-21",
                )
                # 截到完整日则过；把会话日算进窗且该日没有立方，仍报缺口。
                gap_hard = replay_coverage_gap(
                    bars,
                    days,
                    score_from=0,
                    fill_clock="09:30",
                    as_of="2026-10-22",
                )
        finally:
            bind_materialize_writer(False, False)
        self.assertIsNone(gap)
        self.assertIsNotNone(gap_hard)
        self.assertEqual(gap_hard.get("error_code"), "materialize_required")
        self.assertEqual(gap_hard.get("layer"), "l2")
        self.assertIn("2026-10-22", str(gap_hard.get("error") or ""))

    def test_replay_gap_skips_session_day_until_daily_bar_lands(self) -> None:
        """15:05 后时钟 as-of 已是当天，本地日线还没有这根时不算硬缺。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import bind_materialize_writer
        from core.research.materialize.coverage import replay_coverage_gap

        complete = ["2026-10-21", "2026-10-22"]
        days = complete + ["2026-10-23"]
        bars = {code: [{"date": day} for day in days] for code in ("a", "b")}
        now = datetime(2026, 10, 23, 15, 48)

        def _status(day, codes, clock="open"):
            return "ok" if str(day)[:10] in complete else "miss"

        def _dates(_fam, _code):
            return set(complete)

        bind_materialize_writer(False, True)
        try:
            with patch(
                "core.research.day_cube.day_cube_status", side_effect=_status
            ), patch(
                "core.research.feature_lake.load_stock_dates", side_effect=_dates
            ), patch(
                "core.research.materialize.coverage._other_hash_days", return_value=set()
            ), patch(
                "core.research.materialize.cube_z.universe_codes",
                return_value=["a", "b", "c"],
            ), patch(
                "core.store.list_daily_covered_dates", return_value=list(complete)
            ):
                gap = replay_coverage_gap(
                    bars,
                    days,
                    score_from=0,
                    fill_clock="09:30",
                    now=now,
                )
        finally:
            bind_materialize_writer(False, False)
        self.assertIsNone(gap)

    def test_scorable_dates_drop_warmup_and_thin_names(self) -> None:
        from core.research.materialize.coverage import scorable_bar_dates

        items = [
            (
                "a",
                [
                    {"date": "2024-01-02"},
                    {"date": "2024-01-03"},
                    {"date": "2024-01-04"},
                    {"date": "2024-01-05"},
                ],
            ),
            (
                "b",
                [
                    {"date": "2024-01-02"},
                    {"date": "2024-01-03"},
                    {"date": "2024-01-04"},
                    {"date": "2024-01-05"},
                ],
            ),
            ("c", [{"date": "2019-11-26"}]),
        ]
        _codes, dates = scorable_bar_dates(items, min_history=3, min_names=2)
        self.assertEqual(dates, ["2024-01-04", "2024-01-05"])

    def test_warmup_days_are_not_coverage_gaps(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import enforce_consumer_coverage

        items = [
            (
                "a",
                [
                    {"date": "2024-01-02"},
                    {"date": "2024-01-03"},
                    {"date": "2024-01-04"},
                ],
            ),
            (
                "b",
                [
                    {"date": "2024-01-02"},
                    {"date": "2024-01-03"},
                    {"date": "2024-01-04"},
                ],
            ),
        ]
        seen = {}

        def _dates(_fam, _code):
            return {"2024-01-04"}

        def _status(day, _codes, clock="open"):
            seen["day"] = day
            return "ok" if day == "2024-01-04" else "miss"

        with materialized_consumer(), patch(
            "core.research.feature_lake.load_stock_dates", side_effect=_dates
        ), patch(
            "core.research.day_cube.day_cube_status", side_effect=_status
        ), patch(
            "core.research.materialize.coverage._other_hash_days", return_value=set()
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=[]
        ):
            enforce_consumer_coverage(
                items, families=["oo"], clocks=["open"], min_history=3
            )
        self.assertEqual(seen.get("day"), "2024-01-04")

    def test_coverage_drops_pad_boundary_day(self) -> None:
        """加载 = lookback + 垫窗时，可算日多出的最早一天不要求立方。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import enforce_consumer_coverage

        days = [
            "2024-01-02",
            "2024-01-03",
            "2024-01-04",
            "2024-01-05",
            "2024-01-08",
        ]
        items = [(code, [{"date": day} for day in days]) for code in ("a", "b")]
        seen = []

        def _dates(_fam, _code):
            return set(days)

        def _status(day, _codes, clock="open"):
            seen.append(day)
            return "ok"

        with materialized_consumer(), patch(
            "core.research.feature_lake.load_stock_dates", side_effect=_dates
        ), patch(
            "core.research.day_cube.day_cube_status", side_effect=_status
        ), patch(
            "core.research.materialize.coverage._other_hash_days", return_value=set()
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=[]
        ):
            enforce_consumer_coverage(
                items, families=["oo"], clocks=["open"], min_history=3
            )
        # 5 根、垫窗 3 → 训练日 2；可算日是后 3 天，再丢掉最早的边界日
        self.assertEqual(seen, ["2024-01-05", "2024-01-08"])

    def test_coverage_error_keeps_each_span(self) -> None:
        from core.research.materialize.coverage import _coverage_error_bits

        text = _coverage_error_bits(
            [
                {
                    "family": "oo",
                    "n_days": 1,
                    "date_from": "2026-10-19",
                    "date_to": "2026-10-19",
                },
                {
                    "layer": "l2",
                    "clock": "open",
                    "n_days": 10,
                    "date_from": "2026-09-29",
                    "date_to": "2026-10-19",
                },
            ]
        )
        self.assertEqual(
            text,
            "oo 缺 1 日（2026-10-19），立方 open 缺 10 日（2026-09-29 … 2026-10-19）",
        )

    def test_on_missing_prompts_materialize(self) -> None:
        from core.research.materialize.consumer import MaterializeRequired, materialized_consumer
        from core.research.materialize.coverage import enforce_consumer_coverage

        items = [
            ("000001", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
            ("000002", [{"date": "2099-01-04"}, {"date": "2099-01-05"}]),
        ]
        with materialized_consumer(), self.assertRaises(MaterializeRequired) as ctx:
            enforce_consumer_coverage(items, families=["oo"], clocks=["open"])
        payload = ctx.exception.to_dict()
        self.assertEqual(payload.get("error_code"), "materialize_required")
        self.assertIn("物化", str(payload.get("error") or ""))
        self.assertFalse(payload.get("success"))

    def test_lake_bars_mismatch_blocks_cube_z(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import MaterializeRequired, materialized_consumer
        from core.research.materialize.coverage import enforce_consumer_coverage

        bars = [{"date": f"2024-01-{day:02d}", "close": 1} for day in range(1, 29)]
        bars += [{"date": f"2024-02-{day:02d}", "close": 1} for day in range(1, 29)]
        bars += [{"date": f"2024-03-{day:02d}", "close": 1} for day in range(1, 20)]
        items = [("000001", list(bars)), ("000002", list(bars))]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value={"bars_fp": "stale", "schema": 1},
        ), self.assertRaises(MaterializeRequired) as ctx:
            enforce_consumer_coverage(items, families=["oo"], clocks=["open"], min_history=3)
        self.assertIn("000001", str(ctx.exception.to_dict().get("error") or ""))

    def test_shorter_window_ok_when_overlap_prices_match(self) -> None:
        """回测 lookback 短于物化窗时，重叠日价量一致不算日线变了。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import lake_bars_mismatch

        canon, short, meta = _replay_price_window()
        items = [("000001", short), ("000002", short)]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value=meta,
        ), patch(
            "core.research.materialize.coverage._stored_window_bars",
            return_value=canon,
        ):
            self.assertIsNone(lake_bars_mismatch(items, ("oo", "tc")))

    def test_shorter_window_blocks_when_overlap_price_changes(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import lake_bars_mismatch

        canon, short, meta = _replay_price_window()
        changed = [dict(bar) for bar in short]
        changed[-1]["close"] = 999.0
        items = [("000001", changed), ("000002", short)]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value=meta,
        ), patch(
            "core.research.materialize.coverage._stored_window_bars",
            return_value=canon,
        ):
            got = lake_bars_mismatch(items, ("oo", "tc"))
        self.assertIsNotNone(got)
        self.assertIn("000001", str((got or {}).get("error") or ""))

    def test_session_overlay_after_lake_end_is_ignored(self) -> None:
        """回测叠上未入库会话日，不得要求重跑日线物化。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import lake_bars_mismatch

        canon, short, meta = _replay_price_window()
        overlay = [dict(bar) for bar in short]
        last = dict(overlay[-1])
        last["date"] = "2099-01-02"
        last["close"] = float(last.get("close") or 1) + 1.0
        overlay.append(last)
        items = [("000001", overlay), ("000002", overlay)]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value=meta,
        ), patch(
            "core.research.materialize.coverage._stored_window_bars",
            return_value=canon,
        ):
            self.assertIsNone(lake_bars_mismatch(items, ("oo", "tc")))

    def test_session_overlay_without_end_date_is_ignored(self) -> None:
        """meta 缺 end_date 时，会话叠日仍不得误报 L1 过期。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import lake_bars_mismatch

        canon, short, meta = _replay_price_window()
        meta = dict(meta)
        meta.pop("end_date", None)
        overlay = [dict(bar) for bar in short]
        last = dict(overlay[-1])
        last["date"] = "2099-01-02"
        last["close"] = float(last.get("close") or 1) + 1.0
        overlay.append(last)
        items = [("000001", overlay), ("000002", overlay)]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value=meta,
        ), patch(
            "core.research.materialize.coverage._stored_window_bars",
            return_value=canon,
        ):
            self.assertIsNone(lake_bars_mismatch(items, ("oo",)))

    def test_pure_session_bars_after_lake_end_do_not_mismatch(self) -> None:
        """加载序列全在湖末日之后时，只要湖窗指纹仍对就放行。"""
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.research.materialize.coverage import lake_bars_mismatch

        canon, _short, meta = _replay_price_window()
        session = [
            {
                "date": "2099-01-02",
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.5,
                "volume": 10,
            }
        ]
        items = [("000001", session), ("000002", session)]
        with materialized_consumer(), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value=meta,
        ), patch(
            "core.research.materialize.coverage._stored_window_bars",
            return_value=canon,
        ):
            self.assertIsNone(lake_bars_mismatch(items, ("oo",)))

    def test_empty_scorable_window_does_not_skip_ok(self) -> None:
        """消费闸：无可评分日不得 skipped=ok 放行。"""
        from core.research.materialize.consumer import MaterializeRequired, materialized_consumer
        from core.research.materialize.coverage import enforce_consumer_coverage

        items = [
            ("000001", [{"date": "2024-01-02"}]),
            ("000002", [{"date": "2024-01-02"}]),
        ]
        with materialized_consumer(), self.assertRaises(MaterializeRequired) as ctx:
            enforce_consumer_coverage(
                items, families=["oo"], clocks=["open"], min_history=50
            )
        err = str(ctx.exception.to_dict().get("error") or "")
        self.assertTrue("无可评分日" in err or "物化" in err)

    def test_attach_slim_keeps_matrix(self) -> None:
        import numpy as np

        from core.research.day_cube import attach_slim, build_day_cube, load_day_cube

        day = "2024-01-03"
        feats = {
            "000001": {"a": 1.0, "b": 2.0},
            "000002": {"a": 3.0, "b": 4.0},
        }
        cube = build_day_cube(day, feats, clock="open")
        self.assertIsNotNone(cube)
        from core.research.day_cube import save_day_cube

        self.assertTrue(save_day_cube(cube))
        self.assertTrue(
            attach_slim(
                day,
                ["000001", "000002"],
                clock="open",
                slim={"gaps_by_code": {"000001": 1.5}},
            )
        )
        loaded = load_day_cube(day, ["000001", "000002"], clock="open")
        self.assertIsNotNone(loaded)
        self.assertEqual(list(loaded.names), ["a", "b"])
        self.assertEqual(loaded.slim.get("gaps_by_code", {}).get("000001"), 1.5)
        self.assertEqual(loaded.X_raw.shape, (2, 2))
        self.assertTrue(np.isfinite(loaded.X_raw).all())

    def test_watching_insights_prompt_materialize(self) -> None:
        from unittest.mock import patch

        from core.research.materialize.consumer import materialized_consumer
        from core.watching.insights import build_watching_insights

        with patch(
            "core.research.day_cube.day_cube_status", return_value="miss"
        ), patch(
            "core.research.day_cube.load_day_cube", return_value=None
        ), patch(
            "core.paper.rebalance.live_plan.live_execution_codes",
            return_value=(["000001", "000002"], {}),
        ), materialized_consumer():
            out = build_watching_insights(["000001", "000002"])
        self.assertEqual(out.get("error_code"), "materialize_required")
        err = str(out.get("error") or "")
        self.assertTrue("开盘 L2" in err or "物化" in err, err)
        self.assertEqual(out.get("items"), [])

    def test_live_score_pool_prompts_materialize(self) -> None:
        from unittest.mock import patch

        from core.paper.rebalance.watching_matrix import _score_pool
        from core.research.materialize.consumer import MaterializeRequired, materialized_consumer

        with patch(
            "core.signal.session_pit.oo_cycle_date", return_value="2026-10-28"
        ), patch(
            "core.research.day_cube.load_day_cube", return_value=None
        ), materialized_consumer():
            with self.assertRaises(MaterializeRequired) as ctx:
                _score_pool(
                    ["000001", "000002"],
                    offline_only=True,
                    use_minute_tau=False,
                )
        payload = ctx.exception.to_dict()
        self.assertEqual(payload.get("error_code"), "materialize_required")
        self.assertIn("开盘 L2", str(payload.get("error") or ""))
        self.assertTrue((payload.get("request") or {}).get("do_session_open_l2"))

    def test_minute_clock_maps_to_grid(self) -> None:
        from core.paper.rebalance.watching_matrix import _consumer_score_clock

        self.assertEqual(_consumer_score_clock(False, "10:00"), "open")
        self.assertEqual(_consumer_score_clock(True, "10:00"), "1000")
        self.assertEqual(_consumer_score_clock(True, "09:30"), "open")

    def test_score_pool_from_lake_uses_session_day_only(self) -> None:
        """只认会话日立方；缺覆盖即 materialize_required，不扫候选日。"""
        from unittest.mock import patch

        from core.paper.rebalance.watching_matrix import _score_pool_from_lake
        from core.research.materialize.consumer import MaterializeRequired

        with patch(
            "core.signal.session_pit.oo_cycle_date", return_value="2026-10-20"
        ), patch(
            "core.research.day_cube.load_day_cube", return_value=None
        ), patch(
            "core.research.materialize.coverage.assess_coverage",
            side_effect=AssertionError("assess_coverage should not run"),
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=["a", "b"]
        ):
            with self.assertRaises(MaterializeRequired) as ctx:
                _score_pool_from_lake(
                    ["300750", "002594"],
                    use_minute_tau=False,
                    tau_clock="03:00",
                )
        payload = ctx.exception.to_dict() or {}
        self.assertEqual(payload.get("error_code"), "materialize_required")
        self.assertEqual(payload.get("cycle_day"), "2026-10-20")
        self.assertTrue(payload.get("request", {}).get("do_session_open_l2"))

    def test_score_pool_from_lake_missing_session_cube_raises(self) -> None:
        """会话日 L2 缺 → materialize_required。"""
        from unittest.mock import patch

        from core.paper.rebalance.watching_matrix import _score_pool_from_lake
        from core.research.materialize.consumer import MaterializeRequired

        with patch(
            "core.signal.session_pit.oo_cycle_date", return_value="2026-10-21"
        ), patch(
            "core.research.day_cube.load_day_cube", return_value=None
        ), patch(
            "core.research.materialize.coverage.read_cube_codes", return_value=["a", "b"]
        ):
            with self.assertRaises(MaterializeRequired) as ctx:
                _score_pool_from_lake(
                    ["300750", "002594"],
                    use_minute_tau=False,
                    tau_clock="09:30",
                )
        self.assertEqual(ctx.exception.to_dict().get("error_code"), "materialize_required")

    def test_score_pool_from_cube_skips_l1_panels(self) -> None:
        """会话日立方命中时直接出分，不打开 L1；钟可 snap 到已落盘网格。"""
        from unittest.mock import patch

        import numpy as np

        from core.paper.rebalance.watching_matrix import _score_pool_from_lake

        class _Cube:
            codes = ["300750", "002594"]
            names = ["raw_aoo_GAP", "z_oo_volume_price", "raw_atc_x"]
            X_raw = np.array([[0.1, 0.2, 0.3], [0.5, 0.6, 0.7]])

        seen: dict = {}

        def _load(day, codes, clock="open", **kwargs):  # noqa: ANN001
            seen["day"] = day
            seen["clock"] = clock
            return _Cube() if day == "2026-10-26" else None

        def _stamp(cube, items, score_codes=None, **kwargs):  # noqa: ANN001
            seen["n"] = len(items)
            seen["oo"] = set((items[0].get("sub_scores") or {}))
            seen["tau"] = set((items[0].get("features_tau") or {}))
            items[0]["y_oo"] = 1.2
            items[1]["y_τc"] = 0.3

        with patch(
            "core.signal.session_pit.oo_cycle_date", return_value="2026-10-26"
        ), patch(
            "core.research.materialize.coverage.read_cube_codes",
            return_value=["300750", "002594"],
        ), patch(
            "core.research.day_cube.snap_clock_to_disk", return_value="1100"
        ), patch(
            "core.research.day_cube.load_day_cube", side_effect=_load
        ), patch(
            "core.research.feature_lake.load_day_rows",
            side_effect=AssertionError("L1"),
        ), patch(
            "core.paper.rebalance.watching_matrix._stamp_cube_head_scores",
            side_effect=_stamp,
        ), patch(
            "core.paper.rebalance.live_plan.stamp_live_execution_heads",
            return_value=False,
        ):
            scored, rejected, _cube = _score_pool_from_lake(
                ["300750", "002594"],
                use_minute_tau=True,
                tau_clock="12:25",
            )
        self.assertEqual(rejected, [])
        self.assertEqual(len(scored), 2)
        self.assertEqual(seen.get("clock"), "1100")
        self.assertEqual(seen.get("day"), "2026-10-26")
        self.assertEqual(scored[0].get("y_oo"), 1.2)
        self.assertTrue(all(not it.get("lake_score_fallback_from") for it in scored))
        self.assertIn("raw_aoo_GAP", seen["oo"])
        self.assertNotIn("raw_atc_x", seen["oo"])
        self.assertIn("raw_atc_x", seen["tau"])
        self.assertNotIn("raw_aoo_GAP", seen["tau"])

    def test_snap_clock_to_latest_cube(self) -> None:
        from unittest.mock import patch

        from core.research.day_cube import snap_clock_to_disk
        from core.research.feature_registry import FEATURE_SCHEMA, universe_hash

        codes = ["000001", "000002"]
        with tempfile.TemporaryDirectory() as td:
            base = os.path.join(td, f"v{FEATURE_SCHEMA}", universe_hash(codes), "1100")
            os.makedirs(base)
            with patch.dict(os.environ, {"QUANTLAB_DAY_CUBE_DIR": td}):
                self.assertEqual(snap_clock_to_disk(codes, "1225"), "1100")
                self.assertEqual(snap_clock_to_disk(codes, "open"), "open")

    def test_refuse_silent_snap_minute_to_open(self) -> None:
        """显式分钟钟不得静默降到 open；应 materialize_required。"""
        from unittest.mock import patch

        from core.paper.rebalance.watching_matrix import _score_pool_from_lake
        from core.research.materialize.consumer import MaterializeRequired

        with patch(
            "core.signal.session_pit.oo_cycle_date", return_value="2026-10-26"
        ), patch(
            "core.research.materialize.coverage.read_cube_codes",
            return_value=["300750", "002594"],
        ), patch(
            "core.research.day_cube.snap_clock_to_disk", return_value="open"
        ), patch(
            "core.research.day_cube.load_day_cube",
            side_effect=AssertionError("should not load after refuse"),
        ):
            with self.assertRaises(MaterializeRequired) as ctx:
                _score_pool_from_lake(
                    ["300750", "002594"],
                    use_minute_tau=True,
                    tau_clock="09:45",
                )
        payload = ctx.exception.to_dict()
        self.assertEqual(payload.get("error_code"), "materialize_required")
        err = str(payload.get("error") or "")
        self.assertTrue("0945" in err or "09:45" in err, err)
        clocks = payload.get("clocks") or []
        self.assertTrue(
            any(str(c) in ("0945", "09:45", "open") for c in clocks) or "0945" in err
        )

    def test_recent_trading_days_are_weekdays(self) -> None:
        from core.research.materialize.coverage import recent_trading_days

        days = recent_trading_days(5, end="2024-01-08")
        self.assertEqual(len(days), 5)
        for day in days:
            wd = datetime.strptime(day, "%Y-%m-%d").weekday()
            self.assertLess(wd, 5)

if __name__ == "__main__":
    unittest.main()
