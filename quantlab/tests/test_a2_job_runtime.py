"""A2：Job stale / cancel 契约与落盘槽。"""

import json
import os
import tempfile
import time
import unittest

from core.platform.job_progress import JobProgress, JobRegistry


class TestA2JobRuntime(unittest.TestCase):
    def test_cancel_and_force(self):
        slot = JobProgress(name="test-cancel")
        jid = slot.start(kind="demo", total=10, message="跑")
        self.assertTrue(slot.request_cancel())
        self.assertTrue(slot.is_cancel_requested())
        self.assertTrue(slot.is_running())
        self.assertTrue(slot.force_fail("stop"))
        self.assertFalse(slot.is_running())
        snap = slot.get()
        self.assertEqual(snap["status"], "failed")
        self.assertIn("stale_policy", snap)
        self.assertEqual(snap["id"], jid)

    def test_bars_refresh_dead_owner_reloads_to_idle(self):
        """日线状态条会回放 failed；重启中断应直接 idle，勿永久挂「请重试」。"""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "bars_refresh.json")
            first = JobProgress(name="bars-refresh", persist_path=path)
            jid, _ = first.try_start(kind="bars_refresh", total=10, message="拉日线 1/10")
            self.assertTrue(jid)
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            raw["owner_pid"] = 2**31 - 1
            raw["status"] = "running"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            reloaded = JobProgress(name="bars-refresh", persist_path=path)
            self.assertEqual(reloaded.get()["status"], "idle")
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["status"], "idle")

            # 已落盘的「服务重启中断」failed 也清掉
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        **raw,
                        "status": "failed",
                        "error": "任务因服务重启中断，请重试",
                        "message": "已中断",
                    },
                    f,
                )
            cleared = JobProgress(name="bars-refresh", persist_path=path)
            self.assertEqual(cleared.get()["status"], "idle")

    def test_registry_exports_oo_and_roll_gate_slots(self):
        from core.platform import job_progress

        for name in (
            "oo_lgb_job",
            "oo_rank_job",
            "tc_rank_job",
            "roll_gate_job",
            "bars_refresh_job",
        ):
            self.assertTrue(hasattr(job_progress, name), name)
            slot = getattr(job_progress, name)
            self.assertIsInstance(slot, JobProgress)

    def test_reload_persists_interrupt_and_dead_owner_reclaims(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "job.json")
            first = JobProgress(name="materialize-l1l2", persist_path=path)
            jid, _snap = first.try_start(kind="materialize_open", total=2, message="L1 oo：assemble 800 只…")
            self.assertTrue(jid)
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            raw["owner_pid"] = 2**31 - 1
            raw["status"] = "running"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            # 新进程加载：内存标失败，并写回磁盘
            reloaded = JobProgress(name="materialize-l1l2", persist_path=path)
            self.assertEqual(reloaded.get()["status"], "failed")
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["status"], "failed")
            self.assertIn("重启", saved.get("error") or "")
            # 若槽里仍是死进程的 running，轮询应立刻释放
            stale = JobProgress(name="test-dead-owner")
            stale.start(kind="demo", message="L1 oo：assemble 800 只…")
            with stale._lock:
                stale._job["status"] = "running"
                stale._job["owner_pid"] = 2**31 - 1
                stale._job["updated_at"] = time.time()
            self.assertTrue(stale.reclaim_if_stale())
            self.assertEqual(stale.get()["status"], "failed")
            # 本进程仍持有的任务，再挂一块槽不能写成中断
            live = JobProgress(name="materialize-l1l2", persist_path=path)
            live_id, _snap = live.try_start(
                kind="materialize_open", total=2, message="L1 oo：assemble 800 只…"
            )
            self.assertTrue(live_id)
            again = JobProgress(name="materialize-l1l2", persist_path=path)
            self.assertEqual(again.get()["status"], "running")
            self.assertEqual(again.get()["id"], live_id)
            self.assertTrue(live.is_running())

    def test_reclaim_if_stale(self):
        slot = JobProgress(name="test-stale")
        slot.start(kind="demo", message="启动中")
        with slot._lock:
            slot._job["updated_at"] = time.time() - 9999
        self.assertTrue(slot.reclaim_if_stale(stale_sec=1.0, stuck_start_sec=1.0))
        self.assertEqual(slot.get()["status"], "failed")

    def test_try_start_atomic(self):
        slot = JobProgress(name="test-try-start")
        jid, snap = slot.try_start(kind="a", total=2, message="排队中…")
        self.assertIsNotNone(jid)
        self.assertEqual(snap["status"], "running")
        jid2, running = slot.try_start(kind="b", total=2, message="再开")
        self.assertIsNone(jid2)
        self.assertEqual(running["id"], jid)
        self.assertEqual(running["kind"], "a")

    def test_lost_or_cancelled_stops_previous_owner(self):
        slot = JobProgress(name="test-owner")
        jid, _snap = slot.try_start(kind="a", message="跑")
        self.assertFalse(slot.lost_or_cancelled(jid))
        self.assertTrue(slot.request_cancel())
        self.assertTrue(slot.lost_or_cancelled(jid))
        slot.force_fail("stop")
        self.assertTrue(slot.lost_or_cancelled(jid))
        jid2, _snap2 = slot.try_start(kind="b", message="再开")
        self.assertIsNotNone(jid2)
        self.assertFalse(slot.lost_or_cancelled(jid2))
        self.assertTrue(slot.lost_or_cancelled(jid))

    def test_materialize_allow_zero_progress(self):
        """物化宏步 current=0 但心跳新鲜时勿按零进展回收。"""
        slot = JobProgress(name="materialize-l1l2")
        slot.start(kind="materialize_open", total=2, message="L1 assemble…")
        now = time.time()
        with slot._lock:
            slot._job["started_at"] = now - 6000
            slot._job["updated_at"] = now  # 心跳新鲜
            slot._job["current"] = 0
        self.assertFalse(slot.reclaim_if_stale())
        self.assertEqual(slot.get()["status"], "running")
        # 心跳也停了才按 stale 回收
        with slot._lock:
            slot._job["updated_at"] = now - 6000
        self.assertTrue(slot.reclaim_if_stale())
        self.assertEqual(slot.get()["status"], "failed")

    def test_yhat_ht_chain_zero_progress_allowed(self):
        """Horizon·T 链式：预训练 ~13min 后进「建面板 0/N」，current 归零不得误杀。"""
        slot = JobProgress(name="yhat-ht-t30")
        slot.start(kind="yhat_ht", total=300, message="ŷ_τ30 建面板 0/300 · τ×6")
        now = time.time()
        with slot._lock:
            slot._job["started_at"] = now - 845
            slot._job["updated_at"] = now
            slot._job["current"] = 0
        self.assertFalse(slot.reclaim_if_stale())
        self.assertEqual(slot.get()["status"], "running")
        with slot._lock:
            slot._job["updated_at"] = now - 7300
        self.assertTrue(slot.reclaim_if_stale())
        self.assertEqual(slot.get()["status"], "failed")

    def test_registry_reclaim_and_policies(self):
        reg = JobRegistry()
        path = os.path.join(tempfile.mkdtemp(), "job.json")
        s = reg.slot("paper", persist_path=path)
        s.start(kind="x", message="排队…")
        with s._lock:
            s._job["updated_at"] = time.time() - 9999
        reclaimed = reg.reclaim_all_stale()
        self.assertIn("paper", reclaimed)
        policies = reg.list_policies()
        names = {p["slot"] for p in policies}
        self.assertIn("paper", names)
        self.assertNotIn("quant-ols-clusters", names)
        self.assertIn("t30-lgb", names)
        self.assertIn("t60-lgb", names)
        self.assertIn("t90-lgb", names)
        self.assertNotIn("t30-ridge", names)
        from core.platform.job_progress import job_registry

        self.assertTrue(job_registry.has("t30-lgb"))
        self.assertFalse(job_registry.has("t30-ridge"))
        self.assertIn("tau-lgb", names)
        self.assertNotIn("tc-ridge", names)
        self.assertNotIn("tc-lgb", names)
        self.assertIn("t0-backtest", names)
        self.assertIn("materialize-l1l2", names)
        # 满池 Ridge / 回测 / 物化：墙钟长，stuck_start 须够长（90min）以免误杀
        for slot_name in (
            "t30-lgb",
            "t60-lgb",
            "t90-lgb",
            "tau-lgb",
            "t0-backtest",
            "materialize-l1l2",
        ):
            pol = next(p for p in policies if p["slot"] == slot_name)
            self.assertGreaterEqual(float(pol.get("stale_sec") or 0), 5400.0, slot_name)
            self.assertGreaterEqual(
                float(pol.get("stuck_start_sec") or 0), 5400.0, slot_name
            )
        mat_p = next(p for p in policies if p["slot"] == "materialize-l1l2")
        self.assertTrue(mat_p.get("allow_zero_progress"))
        tau_p = next(p for p in policies if p["slot"] == "tau-lgb")
        self.assertTrue(tau_p.get("allow_zero_progress"))
        ht_p = next(p for p in policies if p["slot"] == "yhat-ht-t30")
        self.assertTrue(ht_p.get("allow_zero_progress"))
        self.assertGreaterEqual(float(ht_p.get("stuck_start_sec") or 0), 5400.0)
        paper_p = next(p for p in policies if p["slot"] == "paper")
        self.assertTrue(paper_p.get("persisted"))

    def test_horizon_lgb_large_result_persists_yhat_stub_not_rebalance(self):
        """大 ŷ_* 报告落盘摘要须保留 success/oos，勿裁成调仓 stub。"""
        path = os.path.join(tempfile.mkdtemp(), "t30_lgb.json")
        slot = JobProgress(name="t30-lgb", persist_path=path)
        jid = slot.start(kind="t30_lgb", total=10, message="拟合")
        fat = {
            "success": True,
            "schema": "t30_ridge_v4",
            "recommended_backend": "ridge",
            "oos": {"auc": 0.55, "brier": 0.24, "n_test": 100},
            "return_model": {"w": list(range(20_000))},
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        with open(path, encoding="utf-8") as f:
            on_disk = __import__("json").load(f)
        res = on_disk.get("result") or {}
        self.assertTrue(res.get("persisted_truncated"))
        self.assertTrue(res.get("success"))
        self.assertEqual(res.get("schema"), "t30_ridge_v4")
        self.assertNotIn("rebalance_report", res)
        self.assertEqual((res.get("oos") or {}).get("auc"), 0.55)

    def test_oo_rank_large_result_persists_yhat_stub(self):
        """oo-rank / oo-lgb / tc-rank 大报告落盘摘要须走 ŷ_* stub，勿掉进 else。"""
        path = os.path.join(tempfile.mkdtemp(), "oo_rank.json")
        slot = JobProgress(name="oo-rank", persist_path=path)
        jid = slot.start(kind="oo_rank", total=10, message="拟合")
        fat = {
            "success": True,
            "task": "oo_rank",
            "schema": "oo_rank_v1",
            "recommended_backend": "lambdarank",
            "fitted_at": "2026-11-12T12:00:00",
            "oos": {
                "gate_lift": 1.2,
                "ndcg": 0.4,
                "n_test_days": 20,
                "holdout_trading_days": 20,
            },
            "return_model": {"booster_b64": "x" * 90_000},
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        with open(path, encoding="utf-8") as f:
            on_disk = __import__("json").load(f)
        res = on_disk.get("result") or {}
        self.assertTrue(res.get("persisted_truncated"))
        self.assertTrue(res.get("success"))
        self.assertEqual(res.get("task"), "oo_rank")
        self.assertEqual(res.get("fitted_at"), "2026-11-12T12:00:00")
        self.assertEqual((res.get("oos") or {}).get("gate_lift"), 1.2)
        self.assertNotIn("booster_b64", res)
        self.assertNotIn("return_model", res)

    def test_minute_refresh_large_result_keeps_warmup_not_rebalance(self):
        path = os.path.join(tempfile.mkdtemp(), "minute_refresh.json")
        slot = JobProgress(name="minute-refresh", persist_path=path)
        jid = slot.start(kind="minute_refresh", total=10, message="强更")
        fat = {
            "success": True,
            "task": "minute_refresh",
            "mode": "full",
            "watching_limit": 160,
            "universe_count": 160,
            "lookback_days": 20,
            "period": "5",
            "minute_warmup": {
                "ok": True,
                "mode": "full",
                "warmed": 160,
                "total": 160,
                "timed_out": 0,
            },
            "status": {"codes": ["x"] * 20_000},
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        with open(path, encoding="utf-8") as f:
            on_disk = __import__("json").load(f)
        res = on_disk.get("result") or {}
        self.assertTrue(res.get("persisted_truncated"))
        self.assertTrue(res.get("success"))
        self.assertEqual((res.get("minute_warmup") or {}).get("warmed"), 160)
        self.assertNotIn("status", res)
        self.assertNotIn("rebalance_report", res)

    def test_bars_refresh_large_result_keeps_bars_refresh(self):
        path = os.path.join(tempfile.mkdtemp(), "bars_refresh.json")
        slot = JobProgress(name="bars-refresh", persist_path=path)
        jid = slot.start(kind="bars_refresh", total=10, message="日线")
        fat = {
            "success": True,
            "task": "bars_refresh",
            "mode": "topup",
            "watching_limit": 160,
            "universe_count": 160,
            "lookback": 600,
            "bars_refresh": {
                "mode": "topup",
                "total": 160,
                "cache_count": 150,
                "gap_count": 10,
            },
            "status": {"rows": list(range(20_000))},
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        with open(path, encoding="utf-8") as f:
            on_disk = __import__("json").load(f)
        res = on_disk.get("result") or {}
        self.assertTrue(res.get("persisted_truncated"))
        self.assertEqual((res.get("bars_refresh") or {}).get("gap_count"), 10)
        self.assertNotIn("status", res)
        self.assertNotIn("rebalance_report", res)

    def test_materialize_large_result_keeps_track_for_ui_resume(self):
        path = os.path.join(tempfile.mkdtemp(), "materialize_l1l2.json")
        slot = JobProgress(name="materialize-l1l2", persist_path=path)
        jid = slot.start(kind="materialize_tau", total=10, message="τ 物化")
        fat = {
            "success": True,
            "ok": True,
            "task": "materialize_l1l2",
            "do_l1": False,
            "do_l1_tau_grid": True,
            "do_l2": True,
            "schema": 1,
            "elapsed_s": 12.5,
            "track": {
                "id": "materialize_tau",
                "headline": "分钟 τ 物化完成",
                "steps_ok": "2/2",
                "schema": 1,
                "codes_n": 800,
                "stages": [{"id": "l1_tau", "status": "ok"}],
            },
            "l1_tau_grid": {
                "ok": True,
                "elapsed_s": 8.0,
                "clocks": ["09:35", "11:00"],
                "clocks_ok": 2,
                "by_family": {"tc_0935": {"rows": list(range(30_000))}},
            },
            "l2": {
                "ok": True,
                "elapsed_s": 4.0,
                "minute_span": "2026-01-01→2026-03-01",
                "minute_days": 40,
                "by_clock": {
                    "09:35": {
                        "ok": True,
                        "cubes_hit": 40,
                        "cubes_built": 0,
                        "days": 40,
                        "fat": list(range(30_000)),
                    }
                },
            },
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        with open(path, encoding="utf-8") as f:
            on_disk = __import__("json").load(f)
        res = on_disk.get("result") or {}
        self.assertTrue(res.get("persisted_truncated"))
        self.assertTrue(res.get("do_l1_tau_grid"))
        self.assertEqual((res.get("track") or {}).get("headline"), "分钟 τ 物化完成")
        self.assertEqual((res.get("l1_tau_grid") or {}).get("clocks_ok"), 2)
        self.assertNotIn("by_family", res.get("l1_tau_grid") or {})
        self.assertEqual(
            ((res.get("l2") or {}).get("by_clock") or {})
            .get("09:35", {})
            .get("cubes_hit"),
            40,
        )
        self.assertNotIn(
            "fat",
            ((res.get("l2") or {}).get("by_clock") or {}).get("09:35") or {},
        )

    def test_open_terminal_survives_tau_start_and_reload(self):
        """日线终态被分钟任务挤出槽位后，刷新仍能按 kind 取回。"""
        path = os.path.join(tempfile.mkdtemp(), "materialize_l1l2.json")
        slot = JobProgress(name="materialize-l1l2", persist_path=path)
        jid = slot.start(kind="materialize_open", total=2, message="日线物化完成")
        fat = {
            "success": True,
            "ok": True,
            "task": "materialize_l1l2",
            "do_l1": True,
            "do_l1_tau_grid": False,
            "do_l2": True,
            "elapsed_s": 9.0,
            "track": {
                "id": "materialize_open",
                "headline": "日线物化 · L1 3s · L2 6s hit 58/built 2",
                "steps_ok": "2/2",
                "schema": 1,
                "codes_n": 160,
                "stages": [{"id": "l1_open", "status": "ok", "elapsed_s": 3}],
            },
            "l1": {"ok": True, "elapsed_s": 3, "by_family": {"oo": list(range(20_000))}},
            "l2": {
                "ok": True,
                "by_clock": {
                    "open": {
                        "ok": True,
                        "cubes_hit": 58,
                        "cubes_built": 2,
                        "fat": list(range(20_000)),
                    }
                },
            },
        }
        self.assertTrue(slot.finish(result=fat, job_id=jid))
        tau_id, _snap = slot.try_start(
            kind="materialize_tau", total=2, message="分钟 τ 物化"
        )
        self.assertIsNotNone(tau_id)
        last = slot.last_terminal_public()
        open_snap = last.get("materialize_open") or {}
        self.assertEqual(open_snap.get("kind"), "materialize_open")
        self.assertEqual(open_snap.get("status"), "done")
        self.assertEqual(open_snap.get("id"), jid)
        res = open_snap.get("result") or {}
        self.assertEqual(
            (res.get("track") or {}).get("headline"),
            "日线物化 · L1 3s · L2 6s hit 58/built 2",
        )
        self.assertFalse(res.get("do_l1_tau_grid"))
        self.assertEqual(
            ((res.get("l2") or {}).get("by_clock") or {})
            .get("open", {})
            .get("cubes_hit"),
            58,
        )
        self.assertNotIn("by_family", res.get("l1") or {})
        self.assertEqual(slot.get().get("kind"), "materialize_tau")
        self.assertEqual(slot.get().get("status"), "running")

        again = JobProgress(name="materialize-l1l2", persist_path=path)
        restored = again.last_terminal_public().get("materialize_open") or {}
        self.assertEqual(
            ((restored.get("result") or {}).get("track") or {}).get("headline"),
            "日线物化 · L1 3s · L2 6s hit 58/built 2",
        )
        self.assertEqual(again.get().get("id"), tau_id)

    def test_materialize_progress_keeps_terminal_track(self):
        from core.platform.job_progress import materialize_progress_job

        viewed = materialize_progress_job(
            {
                "status": "done",
                "kind": "materialize_open",
                "result": {
                    "success": True,
                    "do_l1": True,
                    "do_l1_tau_grid": False,
                    "track": {"headline": "日线物化完成"},
                    "l1": {"ok": True, "by_family": {"oo": list(range(100))}},
                },
            }
        )
        self.assertEqual(
            (viewed.get("result") or {}).get("track", {}).get("headline"),
            "日线物化完成",
        )
        self.assertNotIn("by_family", (viewed.get("result") or {}).get("l1") or {})
        self.assertNotIn("result_omitted", viewed)
        running = materialize_progress_job(
            {"status": "running", "result": {"track": {"headline": "x"}}}
        )
        self.assertIsNone(running.get("result"))
        self.assertTrue(running.get("result_omitted"))

    def test_refresh_progress_keeps_topup_summary(self):
        from core.platform.job_progress import refresh_progress_job

        viewed = refresh_progress_job(
            {
                "status": "done",
                "message": "拉5m 2/2（对齐跳过 2）",
                "result": {
                    "success": True,
                    "mode": "topup",
                    "minute_warmup": {
                        "ok": True,
                        "mode": "topup",
                        "kind": "minute_topup",
                        "warmed": 2,
                        "total": 2,
                        "skipped_aligned": 2,
                        "topped": 0,
                    },
                    "status": {"codes": ["x"] * 500},
                },
            },
            "minute-refresh",
        )
        mw = (viewed.get("result") or {}).get("minute_warmup") or {}
        self.assertEqual(mw.get("mode"), "topup")
        self.assertEqual(mw.get("skipped_aligned"), 2)
        self.assertNotIn("status", viewed.get("result") or {})
        self.assertNotIn("result_omitted", viewed)
        running = refresh_progress_job(
            {"status": "running", "result": {"mode": "topup"}},
            "minute-refresh",
        )
        self.assertIsNone(running.get("result"))
        self.assertTrue(running.get("result_omitted"))

        bars = refresh_progress_job(
            {
                "status": "done",
                "result": {
                    "success": True,
                    "mode": "topup",
                    "bars_refresh": {
                        "mode": "topup",
                        "total": 4,
                        "cache_count": 4,
                        "gap_count": 0,
                        "diff": {
                            "price_count": 1,
                            "volume_count": 0,
                            "tail_count": 0,
                            "rows": list(range(100)),
                        },
                    },
                    "status": {"rows": list(range(100))},
                },
            },
            "bars-refresh",
        )
        br = (bars.get("result") or {}).get("bars_refresh") or {}
        self.assertEqual(br.get("mode"), "topup")
        self.assertEqual(br.get("cache_count"), 4)
        self.assertEqual((br.get("diff") or {}).get("price_count"), 1)
        self.assertNotIn("rows", br.get("diff") or {})
        self.assertNotIn("status", bars.get("result") or {})


if __name__ == "__main__":
    unittest.main()
