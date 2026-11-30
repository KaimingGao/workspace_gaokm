"""政策驱动：词表、合并、失败保留、盘前时间闸、不进打分。"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock


COUNCIL = {
    "title": "国务院常务会议：完善资本市场稳市机制，优化中央汇金类平准基金功能，推动中长期资金入市",
    "summary": "会议要求加力发挥国家队作用。",
    "time": "2026-11-27 12:05:00",
    "source": "cls",
    "url": None,
}

NVIDIA = {
    "title": "隔夜英伟达大涨，纳指收涨",
    "summary": "费城半导体走高",
    "time": "2026-11-27 06:10:00",
    "source": "em",
    "url": None,
}


class PolicyDriverTests(unittest.TestCase):
    def test_council_hit_and_nvidia_dropped(self):
        from adapters.macro.policy_driver import build_headline, classify_flash

        hit = classify_flash(COUNCIL)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["category"], "stabilize")
        self.assertEqual(hit["stance"], "risk_on")
        self.assertEqual(hit["source"], "cls")
        for word in ("国务院常务会议", "稳市", "中央汇金", "平准", "中长期资金"):
            self.assertIn(word, hit["hits"])
        self.assertIsNone(classify_flash(NVIDIA))
        self.assertTrue(build_headline([hit]).startswith("2026-11-27 12:05 "))
        self.assertIn("国", build_headline([hit]))
        self.assertIsNone(
            classify_flash(
                {
                    "title": "专家解读国常会",
                    "summary": "盘后点评",
                    "time": "2026-11-27 15:42:00",
                    "source": "em",
                }
            )
        )
        later = classify_flash(
            {
                "title": "李强主持召开国务院常务会议 研究资本市场改革",
                "summary": "",
                "time": "2026-11-27 15:42:00",
                "source": "em",
            }
        )
        assert later is not None
        self.assertTrue(build_headline([later, hit]).startswith("2026-11-27 12:05 "))

    def test_same_clock_keeps_its_own_day(self):
        from adapters.macro.policy_driver import build_headline, classify_flash

        day1 = classify_flash(
            {
                "title": "证监会推动中长期资金入市",
                "summary": "",
                "time": "2026-11-28 08:10:00",
                "source": "cls",
            }
        )
        day2 = classify_flash(
            {
                "title": "宣布降准并下调印花税",
                "summary": "",
                "time": "2026-11-29 08:10:00",
                "source": "em",
            }
        )
        assert day1 is not None and day2 is not None
        text = build_headline([day1, day2])
        self.assertTrue(text.startswith("2026-11-29 08:10 "))
        self.assertIn("降准", text)
        self.assertNotIn("11-28", text)

    def test_noise_dropped(self):
        from adapters.macro.policy_driver import classify_flash

        self.assertIsNone(
            classify_flash(
                {
                    "title": "互联金融板块异动拉升 艾融软件、银之杰双双涨停",
                    "summary": "汇金科技涨超10%",
                    "time": "2026-11-27 13:06:35",
                    "source": "em",
                }
            )
        )
        self.assertIsNone(
            classify_flash(
                {
                    "title": "11月27日午间涨停分析",
                    "summary": "封板率为86%（不含ST股、退市股）",
                    "time": "2026-11-27 11:42:18",
                    "source": "em",
                }
            )
        )
        self.assertIsNone(
            classify_flash(
                {
                    "title": "摩根大通将彪马评级从中性下调至减持",
                    "summary": "目标价从26欧元下调至21欧元",
                    "time": "2026-11-27 12:59:11",
                    "source": "em",
                }
            )
        )
        self.assertIsNone(
            classify_flash(
                {
                    "title": "如何理解国常会对资本市场的最新定调？专家解读来了",
                    "summary": "",
                    "time": "2026-11-27 14:20:03",
                    "source": "em",
                }
            )
        )
        self.assertIsNone(
            classify_flash(
                {
                    "title": "国常会定调！科创50ETF东财涨超10%",
                    "summary": "科创50指数拉升",
                    "time": "2026-11-27 13:55:01",
                    "source": "em",
                }
            )
        )
        kept = classify_flash(
            {
                "title": "监管部门：进一步严格规范控股股东、实控人减持等行为",
                "summary": "严格执行退市制度",
                "time": "2026-11-27 13:31:56",
                "source": "em",
            }
        )
        self.assertIsNotNone(kept)
        assert kept is not None
        self.assertEqual(kept["category"], "regulator")
        self.assertIn("减持", kept["hits"])

    def test_stamp_tax_direction(self):
        from adapters.macro.policy_driver import classify_flash

        up = classify_flash({"title": "印花税上调", "summary": "", "time": "2026-11-27 10:00:00", "source": "cls"})
        down = classify_flash(
            {"title": "宣布降准并下调印花税", "summary": "", "time": "2026-11-27 10:00:00", "source": "em"}
        )
        assert up is not None and down is not None
        self.assertEqual(up["category"], "liquidity")
        self.assertEqual(up["stance"], "risk_off")
        self.assertEqual(down["stance"], "risk_on")

    def test_merge_keeps_earlier_across_sources(self):
        from adapters.macro.policy_driver import classify_flash, merge_events

        cls_item = classify_flash(COUNCIL)
        em_item = classify_flash({**COUNCIL, "source": "em", "time": "2026-11-27 12:08:00"})
        assert cls_item is not None and em_item is not None
        merged = merge_events([em_item], [cls_item])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["source"], "cls")
        self.assertEqual(merged[0]["time"], "2026-11-27 12:05:00")

    def test_timeout_keeps_existing_log(self):
        from adapters.macro.policy_driver import (
            build_policy_driver_snapshot,
            classify_flash,
            load_events,
            write_events,
        )

        seeded = classify_flash(COUNCIL)
        assert seeded is not None
        with tempfile.TemporaryDirectory() as tmp:
            write_events("2026-11-27", [seeded], log_dir=tmp)
            with open(os.path.join(tmp, "events-2026-11-27.jsonl"), encoding="utf-8") as handle:
                before = handle.read()

            def boom():
                raise TimeoutError("flash down")

            snap = build_policy_driver_snapshot(
                day="2026-11-27",
                log_dir=tmp,
                fetch=boom,
            )
            with open(os.path.join(tmp, "events-2026-11-27.jsonl"), encoding="utf-8") as handle:
                after = handle.read()
            self.assertEqual(before, after)
            self.assertTrue(snap["degraded"])
            self.assertFalse(snap["success"])
            self.assertEqual(len(load_events("2026-11-27", log_dir=tmp)), 1)
            self.assertEqual(snap["items"][0]["id"], seeded["id"])

    def test_second_poll_does_not_duplicate(self):
        from adapters.macro.policy_driver import build_policy_driver_snapshot, load_events

        def fetch():
            return [dict(COUNCIL)], [], ["stock_info_global_cls"]

        with tempfile.TemporaryDirectory() as tmp:
            first = build_policy_driver_snapshot(day="2026-11-27", log_dir=tmp, fetch=fetch)
            second = build_policy_driver_snapshot(day="2026-11-27", log_dir=tmp, fetch=fetch)
            self.assertEqual(len(first["items"]), 1)
            self.assertEqual(len(second["items"]), 1)
            self.assertEqual(len(load_events("2026-11-27", log_dir=tmp)), 1)
            self.assertFalse(second["degraded"])

    def test_preopen_gate_on_headline(self):
        from core.market.overnight_headline import build_overnight_headline

        noon = build_overnight_headline(
            policy_driver={
                "items": [
                    {
                        "time": "2026-11-27 12:05:00",
                        "title": "国务院常务会议完善稳市机制",
                        "stance": "risk_on",
                        "category": "stabilize",
                    }
                ]
            }
        )
        self.assertNotIn("政策·", noon["text"])
        morning = build_overnight_headline(
            policy_driver={
                "items": [
                    {
                        "time": "2026-11-27 08:10:00",
                        "title": "证监会推动中长期资金入市",
                        "stance": "risk_on",
                        "category": "stabilize",
                    }
                ]
            }
        )
        self.assertIn("政策·", morning["text"])
        self.assertIn("中长期资金", morning["text"])

    def test_poll_skips_when_closed(self):
        from core.market.policy_driver_poll import maybe_poll_policy_driver

        with mock.patch(
            "core.market.session_clock.build_session_clock",
            return_value={"a_share": {"code": "closed"}},
        ):
            out = maybe_poll_policy_driver()
        self.assertTrue(out["skipped"])
        self.assertEqual(out["reason"], "closed")

    def test_schedule_kind_forces_poll(self):
        from core.platform.schedule_jobs import run_schedule

        with mock.patch(
            "core.market.policy_driver_poll.maybe_poll_policy_driver",
            return_value={"ok": True, "skipped": False},
        ) as polled:
            out = run_schedule("policy_driver_poll")
        self.assertTrue(out["ok"])
        polled.assert_called_once_with(force=True)

    def test_log_read_keeps_stored_rows_without_refilter(self):
        from adapters.macro.policy_driver import read_policy_driver_log, write_events

        stored = [
            {
                "id": "old",
                "time": "2026-11-27 09:00:00",
                "source": "em",
                "category": "stabilize",
                "stance": "risk_on",
                "title": "这条标题已不再命中现行词表",
            },
            {
                "id": "new",
                "time": "2026-11-27 15:00:00",
                "source": "cls",
                "category": "liquidity",
                "stance": "risk_on",
                "title": "降准",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_events("2026-11-27", stored, log_dir=tmp)
            path = os.path.join(tmp, "events-2026-11-27.jsonl")
            with open(path, encoding="utf-8") as handle:
                before = handle.read()
            out = read_policy_driver_log(day="2026-11-27", log_dir=tmp)
            with open(path, encoding="utf-8") as handle:
                after = handle.read()
            self.assertEqual(before, after)
            self.assertTrue(out["ok"])
            self.assertTrue(out["archived"])
            self.assertFalse(out["missing"])
            self.assertEqual(out["count"], 2)
            self.assertEqual([row["title"] for row in out["items"]], ["降准", "这条标题已不再命中现行词表"])
            self.assertIn("2026-11-27", out["days"])
            bad = read_policy_driver_log(day="nope", log_dir=tmp)
            self.assertTrue(bad["ok"])
            self.assertTrue(bad["missing"])
            self.assertEqual(bad["items"], [])
            self.assertIn("2026-11-27", bad["days"])
            absent = read_policy_driver_log(day="2020-01-02", log_dir=tmp)
            self.assertTrue(absent["missing"])
            self.assertEqual(absent["items"], [])

    def test_desk_shape(self):
        from web.dashboard.market import _policy_driver_desk

        desk = _policy_driver_desk(
            {
                "headline": "12:05 国常会",
                "degraded": False,
                "items": [
                    {"title": "", "time": "2026-11-27 12:00:00"},
                    {
                        "title": "国务院常务会议",
                        "time": "2026-11-27 12:05:00",
                        "source": "cls",
                        "category": "stabilize",
                        "stance": "risk_on",
                        "hits": ["稳市"],
                    },
                ],
            }
        )
        self.assertEqual(desk["headline"], "2026-11-27 12:05 国务院常务会议")
        self.assertEqual(len(desk["items"]), 1)
        self.assertIn("不改", desk["note"])
        noisy = [
            {
                "title": f"减持 {i}",
                "time": f"2026-11-27 14:{i:02d}:00",
                "source": "em",
                "category": "regulator",
                "stance": "neutral",
            }
            for i in range(12)
        ]
        noisy.append(
            {
                "title": "国常会稳市",
                "time": "2026-11-27 12:05:00",
                "source": "cls",
                "category": "stabilize",
                "stance": "risk_on",
            }
        )
        pinned = _policy_driver_desk({"items": noisy})
        titles = [row["title"] for row in pinned["items"]]
        times = [row["time"] for row in pinned["items"]]
        self.assertIn("国常会稳市", titles)
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(len(pinned["items"]), 12)

        mixed = _policy_driver_desk(
            {
                "items": [
                    {
                        "title": "证监会出手查处误导信息",
                        "time": "2026-11-28 13:43:32",
                        "source": "em",
                        "category": "regulator",
                        "stance": "neutral",
                    },
                    {
                        "title": "国常会定调后资本市场回暖",
                        "time": "2026-11-28 22:23:32",
                        "source": "cls",
                        "category": "stabilize",
                        "stance": "risk_on",
                    },
                    {
                        "title": "连续收盘价低于1元被强制退市",
                        "time": "2026-11-29 12:49:05",
                        "source": "em",
                        "category": "regulator",
                        "stance": "neutral",
                    },
                ]
            }
        )
        self.assertEqual(
            [row["time"][:16] for row in mixed["items"]],
            ["2026-11-29 12:49", "2026-11-28 22:23", "2026-11-28 13:43"],
        )

    def test_not_wired_into_score(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        paths = [
            os.path.join(root, "core", "signal", "score_stock.py"),
            os.path.join(root, "core", "paper", "rebalance", "rank_lots.py"),
        ]
        yhat_dir = os.path.join(root, "core", "research", "yhat_transformer")
        for dirpath, _, files in os.walk(yhat_dir):
            for name in files:
                if name.endswith(".py"):
                    paths.append(os.path.join(dirpath, name))
        for path in paths:
            self.assertTrue(os.path.isfile(path), path)
            with open(path, encoding="utf-8") as handle:
                self.assertNotIn("policy_driver", handle.read(), path)


if __name__ == "__main__":
    unittest.main()
