"""观察池日线状态汇总。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch


class TestBarsStatus(unittest.TestCase):
    def setUp(self) -> None:
        # 刷新测试不扫真实日线仓，也不把对比结果写进 live。
        self._diff_snap = patch(
            "quant.research.bars_diff.load_cn_qfq_series",
            return_value=None,
        )
        self._diff_snap.start()

    def tearDown(self) -> None:
        self._diff_snap.stop()

    def test_keep_covers_fetch_window(self):
        from core.data.policy import BARS_DAILY_LOOKBACK, DAILY_BARS_MAX_KEEP
        from quant.research.bars_status import bars_daily_fetch_limit

        self.assertEqual(BARS_DAILY_LOOKBACK, 1060)
        fetch = bars_daily_fetch_limit(BARS_DAILY_LOOKBACK)
        self.assertEqual(fetch, BARS_DAILY_LOOKBACK + 62)
        self.assertGreaterEqual(DAILY_BARS_MAX_KEEP, fetch)

    def test_expected_latest_before_close(self):
        from datetime import datetime

        from quant.research.bars_status import expected_latest_daily_bar_date

        with patch("core.market.calendar.resolve_session_date", return_value="2026-08-25"), patch(
            "core.market.calendar.is_trading_day", return_value=True
        ), patch("core.market.calendar.prev_trading_day", return_value="2026-08-22"):
            dt = datetime(2026, 8, 25, 10, 0, 0)
            self.assertEqual(expected_latest_daily_bar_date(now=dt), "2026-08-22")

    def test_expected_latest_weekend_uses_session(self):
        from datetime import datetime

        from quant.research.bars_status import expected_latest_daily_bar_date

        with patch(
            "core.market.calendar.resolve_session_date", return_value="2026-09-04"
        ), patch("core.market.calendar.is_trading_day", return_value=True):
            dt = datetime(2026, 9, 6, 1, 30, 0)
            self.assertEqual(expected_latest_daily_bar_date(now=dt), "2026-09-04")

    def test_build_status_counts(self):
        from quant.research.bars_status import build_bars_status

        watch = ["600519", "000001"]
        bars_map = {
            "600519": [{"date": "2026-08-22", "close": 1.0}],
            "000001": [],
        }

        def _cover(code: str):
            bars = bars_map.get(code) or []
            if not bars:
                return {"date_max": None, "fetched_at": None}
            return {
                "date_max": str(bars[-1].get("date") or "")[:10] or None,
                "fetched_at": "2026-08-25T16:10:00",
            }

        with patch("core.watching.store.read_watching", return_value={"watchlist": watch}), patch(
            "quant.research.bars_status._daily_cover_for_code",
            side_effect=_cover,
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_daily.bars_session_date",
            return_value="2026-08-25",
        ), patch(
            "quant.research.bars_daily.needs_force_latest_bars",
            return_value=True,
        ), patch(
            "quant.research.bars_daily.read_force_latest_bars_marker",
            return_value={},
        ):
            st = build_bars_status(watching_limit=100)
        self.assertTrue(st["success"])
        self.assertEqual(st["universe_count"], 2)
        self.assertEqual(st["at_expected"], 1)
        self.assertEqual(st["missing"], 1)
        self.assertFalse(st["coverage_ok"])
        self.assertIn("bars_backend", st)
        self.assertIn("coverage_pct", st)
        self.assertEqual(st["coverage_pct"], 50.0)
        self.assertEqual(st["last_bar_max"], "2026-08-22")
        self.assertEqual(st["last_fetched_at"], "2026-08-25T16:10:00")
        # 只有 600519 在 08-25 写过仓；缺 bar 的 000001 不计入写入票数
        self.assertEqual(st["last_fetched_count"], 1)

    def test_refresh_modes_delegate(self):
        from core.data.policy import BARS_DAILY_LOOKBACK, DAILY_BARS_MAX_KEEP
        from quant.research.bars_status import bars_daily_fetch_limit, refresh_bars_only

        need = bars_daily_fetch_limit(BARS_DAILY_LOOKBACK)

        def _last(code: str):
            return None if code == "000001" else "2026-08-22"

        def _count(code: str):
            return None if code == "000001" else DAILY_BARS_MAX_KEEP

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                return [
                    {"bars": [{"date": "2026-08-22", "close": 1}], "data_source": "akshare"}
                    for _ in codes
                ]

        with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519", "000001"]}), patch(
            "quant.research.watching_universe.merge_cluster_universe",
            return_value={"codes": ["600519", "000001"], "code_roles": {}},
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_status._last_bar_date_for_code",
            side_effect=_last,
        ), patch(
            "quant.research.bars_status._cached_daily_bar_count",
            side_effect=_count,
        ), patch(
            "quant.research.bars_daily.mark_force_latest_bars_done"
        ), patch(
            "quant.research.bars_status.build_bars_status",
            return_value={"success": True},
        ), patch(
            "quant.research.bars_status._prune_watching_still_missing_daily",
            return_value=None,
        ), patch(
            "core.data.service.get_research_service",
            return_value=_Svc(),
        ) as svc:
            top = refresh_bars_only(watching_limit=100, mode="topup")
            full = refresh_bars_only(watching_limit=100, mode="full")
        self.assertEqual(top["mode"], "topup")
        self.assertEqual(full["mode"], "full")
        self.assertEqual(top["bars_refresh"]["gap_count"], 1)
        self.assertEqual(full["bars_refresh"]["gap_count"], 2)
        self.assertEqual(top["bars_refresh"]["pool"], "process")
        self.assertEqual(top["lookback"], BARS_DAILY_LOOKBACK)
        self.assertEqual(top["bars_refresh"]["fetch_limit"], need)
        self.assertTrue(svc.called)

    def test_topup_full_window_when_cache_short(self):
        from core.data.policy import BARS_DAILY_LOOKBACK, DAILY_BARS_MAX_KEEP
        from quant.research.bars_status import bars_daily_fetch_limit, refresh_bars_only

        need = bars_daily_fetch_limit(BARS_DAILY_LOOKBACK)
        calls = []

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                calls.append((list(codes), kwargs.get("incremental"), kwargs.get("limit")))
                return [
                    {"bars": [{"date": "2026-08-22", "close": 1}], "data_source": "akshare"}
                    for _ in codes
                ]

        with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519", "000001"]}), patch(
            "quant.research.watching_universe.merge_cluster_universe",
            return_value={"codes": ["600519", "000001"], "code_roles": {}},
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_status._last_bar_date_for_code",
            side_effect=lambda code: "2026-08-22" if code == "600519" else "2026-08-20",
        ), patch(
            "quant.research.bars_status._cached_daily_bar_count",
            side_effect=lambda code: 90 if code == "600519" else DAILY_BARS_MAX_KEEP,
        ), patch(
            "quant.research.bars_daily.mark_force_latest_bars_done"
        ), patch(
            "quant.research.bars_status.build_bars_status",
            return_value={"success": True},
        ), patch(
            "quant.research.bars_status._prune_watching_still_missing_daily",
            return_value=None,
        ), patch(
            "core.data.service.get_research_service",
            return_value=_Svc(),
        ):
            top = refresh_bars_only(watching_limit=100, mode="topup")
        self.assertEqual(top["bars_refresh"]["full_count"], 1)
        self.assertEqual(top["bars_refresh"]["tail_count"], 1)
        self.assertEqual(calls[0], (["600519"], False, need))
        self.assertEqual(calls[1], (["000001"], True, need))

    def test_refresh_prunes_still_missing_daily(self):
        from quant.research.bars_status import refresh_bars_only

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                # 远端失败 / 空仓：本地仍无日 K
                return [{"bars": [], "data_source": "cache:stale"} for _ in codes]

        pruned = {
            "skipped": False,
            "removed_count": 1,
            "added": 1,
            "removed": [{"code": "920185", "name": "贝特瑞"}],
            "message": "已剔除无日 K：贝特瑞（920185）；补齐 1 只",
            "count": 2,
        }
        # 本测失败分支会清当日强制刷新标记，重定向到临时文件，勿动 live
        import shutil
        import tempfile

        marker_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, marker_dir, True)
        with patch(
            "core.watching.store.read_watching",
            return_value={"watchlist": ["600519", "920185"]},
        ), patch(
            "quant.research.watching_universe.merge_cluster_universe",
            return_value={"codes": ["600519", "920185"], "code_roles": {}},
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_status._last_bar_date_for_code",
            side_effect=lambda code: "2026-08-22" if code == "600519" else None,
        ), patch(
            "quant.research.bars_status._cached_daily_bar_count",
            side_effect=lambda code: 1200 if code == "600519" else None,
        ), patch(
            "quant.research.bars_daily.mark_force_latest_bars_done"
        ), patch(
            "quant.research.bars_status.build_bars_status",
            return_value={"success": True, "universe_count": 2, "missing": 0},
        ), patch(
            "quant.research.bars_status._prune_watching_still_missing_daily",
            return_value=pruned,
        ) as prune, patch(
            "core.data.service.get_research_service",
            return_value=_Svc(),
        ), patch(
            "core.paths.BARS_FORCED_SESSION_PATH",
            os.path.join(marker_dir, "bars_forced_session.json"),
        ):
            out = refresh_bars_only(watching_limit=100, mode="topup")
        self.assertTrue(prune.called)
        self.assertEqual(out.get("watching_pruned", {}).get("removed_count"), 1)
        self.assertEqual(
            (out.get("bars_refresh") or {}).get("watching_pruned", {}).get("added"), 1
        )

    def test_prune_helper_skips_when_too_many_missing(self):
        from quant.research.bars_status import _prune_watching_still_missing_daily

        codes = [f"{i:06d}" for i in range(100)]
        with patch(
            "quant.research.bars_status._last_bar_date_for_code",
            return_value=None,
        ), patch(
            "core.watching.store.remove_watchlist_items"
        ) as rem:
            meta = _prune_watching_still_missing_daily(
                codes, aligned_before=0, remote_n=0
            )
        self.assertTrue(meta.get("skipped"))
        self.assertFalse(rem.called)

    def test_lag_distribution_buckets(self):
        from quant.research.bars_status import build_bars_status

        def _cover(code: str):
            day = {"600519": "2026-09-29", "000001": "2026-09-28", "300750": "2026-09-24"}.get(code)
            return {"date_max": day, "fetched_at": "2026-09-29T15:40:00" if day else None}

        with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519", "000001", "300750"]}), patch(
            "quant.research.bars_status._daily_cover_for_code",
            side_effect=_cover,
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-09-29",
        ), patch(
            "core.market.calendar.prev_trading_day",
            side_effect=lambda d: {
                "2026-09-29": "2026-09-28",
                "2026-09-28": "2026-09-24",
                "2026-09-24": "2026-09-23",
            }.get(str(d)[:10]),
        ), patch(
            "quant.research.bars_daily.bars_session_date",
            return_value="2026-09-29",
        ), patch(
            "quant.research.bars_daily.needs_force_latest_bars",
            return_value=False,
        ), patch(
            "quant.research.bars_daily.read_force_latest_bars_marker",
            return_value={},
        ):
            st = build_bars_status(watching_limit=100)
        labels = {r["label"]: r["count"] for r in st.get("lag_distribution") or []}
        self.assertEqual(labels.get("齐"), 1)
        self.assertEqual(labels.get("缺1"), 1)
        self.assertEqual(labels.get("缺2"), 1)

    def test_bars_refresh_job_total_matches_watchlist(self):
        import tempfile
        import time

        from core.platform.job_progress import JobProgress
        from quant.services.quant_service import QuantService

        watch = [f"{i:06d}" for i in range(160)]
        fake = {
            "success": True,
            "universe_count": 160,
            "bars_refresh": {"total": 160, "remote_count": 0},
        }

        def _run(*, progress_cb=None, **_kwargs):
            if progress_cb:
                progress_cb("拉日线 160/160", 160, 160)
            return fake

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "bars_refresh.json")
            slot = JobProgress(name="bars-refresh", persist_path=path)
            svc = QuantService()
            with patch("core.platform.job_progress.bars_refresh_job", slot), patch(
                "core.watching.store.read_watching",
                return_value={"watchlist": watch},
            ), patch.object(svc, "run_bars_refresh", side_effect=_run):
                out = svc.start_bars_refresh_job(watching_limit=200)
                self.assertTrue(out.get("background"))
                self.assertEqual(out["job"]["total"], 160)
                for _ in range(50):
                    snap = slot.get()
                    if snap.get("status") in ("done", "failed"):
                        break
                    time.sleep(0.05)
                snap = slot.get()
                self.assertEqual(snap["status"], "done")
                self.assertEqual(snap["total"], 160)
                self.assertEqual(snap["current"], 160)
                self.assertIn("160/160", str(snap.get("message") or ""))

    def test_stale_fallback_counts_failed_and_skips_marker(self):
        import json
        import tempfile

        from quant.research.bars_status import refresh_bars_only

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                return [
                    {
                        "bars": [{"date": "2026-08-21", "close": 1}],
                        "data_source": "cache:stale",
                    }
                    for _ in codes
                ]

        with tempfile.TemporaryDirectory() as td:
            marker_path = os.path.join(td, "forced.json")
            with open(marker_path, "w", encoding="utf-8") as fh:
                json.dump({"session_date": "2026-08-22", "remote_count": 1}, fh)

            marker = patch("quant.research.bars_daily.mark_force_latest_bars_done")
            with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519"]}), patch(
                "quant.research.watching_universe.merge_cluster_universe",
                return_value={"codes": ["600519"], "code_roles": {}},
            ), patch(
                "quant.research.bars_status.expected_latest_daily_bar_date",
                return_value="2026-08-22",
            ), patch(
                "quant.research.bars_status._last_bar_date_for_code",
                return_value="2026-08-20",
            ), patch(
                "quant.research.bars_status._cached_daily_bar_count",
                return_value=5000,
            ), marker as marked, patch(
                "quant.research.bars_status.build_bars_status",
                return_value={"success": True},
            ), patch(
                "core.data.service.get_research_service",
                return_value=_Svc(),
            ), patch(
                "quant.research.bars_daily.bars_session_date",
                return_value="2026-08-22",
            ), patch(
                "core.paths.BARS_FORCED_SESSION_PATH",
                marker_path,
            ):
                out = refresh_bars_only(watching_limit=100, mode="topup")
            self.assertEqual(out["bars_refresh"]["failed_count"], 1)
            self.assertEqual(out["bars_refresh"]["remote_count"], 0)
            marked.assert_not_called()
            self.assertFalse(os.path.isfile(marker_path))

    def test_remote_success_still_marks_session(self):
        from quant.research.bars_status import refresh_bars_only

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                return [
                    {
                        "bars": [{"date": "2026-08-22", "close": 1}],
                        "data_source": "akshare_cn_daily:qfq",
                    }
                    for _ in codes
                ]

        marker = patch("quant.research.bars_daily.mark_force_latest_bars_done")
        with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519"]}), patch(
            "quant.research.watching_universe.merge_cluster_universe",
            return_value={"codes": ["600519"], "code_roles": {}},
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_status._last_bar_date_for_code",
            return_value="2026-08-20",
        ), patch(
            "quant.research.bars_status._cached_daily_bar_count",
            return_value=5000,
        ), marker as marked, patch(
            "quant.research.bars_status.build_bars_status",
            return_value={"success": True},
        ), patch(
            "core.data.service.get_research_service",
            return_value=_Svc(),
        ):
            out = refresh_bars_only(watching_limit=100, mode="topup")
        self.assertEqual(out["bars_refresh"]["failed_count"], 0)
        self.assertEqual(out["bars_refresh"]["remote_count"], 1)
        marked.assert_called_once()

    def _refresh_with_bars(self, before_series, after_bars, stored_bars):
        """跑一次 topup，返回 (out, invalidate mock)。"""
        from core.research.panel_fingerprint import bars_fingerprint
        from quant.research.bars_status import refresh_bars_only

        class _Svc:
            def get_bars_batch(self, codes, **kwargs):
                return [
                    {
                        "bars": list(after_bars),
                        "data_source": "akshare_cn_daily:qfq",
                    }
                    for _ in codes
                ]

        invalidate = patch("core.research.lake_bridge.invalidate_l1_many", return_value={})
        with patch("core.watching.store.read_watching", return_value={"watchlist": ["600519"]}), patch(
            "quant.research.watching_universe.merge_cluster_universe",
            return_value={"codes": ["600519"], "code_roles": {}},
        ), patch(
            "quant.research.bars_status.expected_latest_daily_bar_date",
            return_value="2026-08-22",
        ), patch(
            "quant.research.bars_status._last_bar_date_for_code",
            return_value="2026-08-20",
        ), patch(
            "quant.research.bars_status._cached_daily_bar_count",
            return_value=5000,
        ), patch(
            "quant.research.bars_status.build_bars_status",
            return_value={"success": True},
        ), patch(
            "core.data.service.get_research_service",
            return_value=_Svc(),
        ), patch(
            "quant.research.bars_daily.mark_force_latest_bars_done",
        ), patch(
            "quant.research.bars_diff.write_bars_refresh_diff",
        ), patch(
            "quant.research.bars_diff.load_cn_qfq_series",
            return_value=before_series,
        ), patch(
            "quant.research.bars_status._current_bars_and_fp",
            return_value=(list(after_bars), bars_fingerprint(list(after_bars))),
        ), patch(
            "core.research.feature_lake.read_stock_meta",
            return_value={"bars_fp": bars_fingerprint(stored_bars)},
        ), invalidate as mocked:
            out = refresh_bars_only(watching_limit=100, mode="topup")
        return out, mocked

    def test_tail_append_keeps_l1_and_l2(self):
        before = {"600519": {"2026-08-20": (10.0, 100.0)}}
        after = [
            {"date": "2026-08-20", "close": 10.0, "volume": 100.0},
            {"date": "2026-08-21", "close": 10.2, "volume": 120.0},
        ]
        out, invalidate = self._refresh_with_bars(before, after, [after[0]])
        self.assertEqual(out["bars_refresh"]["l1_tail_kept"], 1)
        self.assertEqual(out["bars_refresh"]["l1_invalidated"], 0)
        invalidate.assert_not_called()

    def test_price_revision_invalidates_since_changed_day(self):
        before = {"600519": {"2026-08-20": (10.0, 100.0)}}
        after = [
            {"date": "2026-08-20", "close": 9.5, "volume": 100.0},
            {"date": "2026-08-21", "close": 9.6, "volume": 120.0},
        ]
        stored = [{"date": "2026-08-20", "close": 10.0, "volume": 100.0}]
        out, invalidate = self._refresh_with_bars(before, after, stored)
        self.assertEqual(out["bars_refresh"]["l1_invalidated"], 1)
        self.assertEqual(out["bars_refresh"]["l1_tail_kept"], 0)
        invalidate.assert_called_once()
        args, kwargs = invalidate.call_args
        self.assertEqual(list(args[0]), ["600519"])
        self.assertEqual(kwargs.get("since_by_code"), {"600519": "2026-08-20"})


if __name__ == "__main__":
    unittest.main()
