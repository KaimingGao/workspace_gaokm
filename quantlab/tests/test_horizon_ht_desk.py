"""Horizon·T desk：盘中 α_τh 钟点序列与落盘契约。"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from unittest.mock import patch

import numpy as np


def _clocks_to(end_hm: str = "11:00", start_hm: str = "09:35"):
    from core.signal.minute_tau_grid import minute_tau_grid_5m_range

    return minute_tau_grid_5m_range(start_hm, end_hm, include_open=False, step_min=5)


class HorizonHtDeskTests(unittest.TestCase):
    def test_build_intraday_sequences_alpha_tau_h_last_n(self):
        from core.research.horizon_ht_desk import build_intraday_sequences

        day = "2024-03-01"
        clocks = _clocks_to("10:00")  # 09:35…10:00
        self.assertGreaterEqual(len(clocks), 4)
        n = len(clocks)
        F = 6
        X = np.arange(n * F, dtype=np.float32).reshape(n, F)
        names = [f"z{i}" for i in range(F)]
        compact = {
            "X": X,
            "names": names,
            "ys": [0.02] * n,
            "dates": [day] * n,
            "metas": [{"stock_code": "000001", "tau": hm} for hm in clocks],
        }
        # 决策在 10:00 → 近端 10 步 α_τh（不足则 pad）
        out = build_intraday_sequences(compact, seq_len=10, min_bars=4)
        self.assertEqual(out["seq_kind"], "intraday_alpha_τh")
        self.assertEqual(out["seq_len"], 10)
        self.assertEqual(out["feat_dim"], F)
        self.assertEqual(out["feat_names"], names)
        # 每个钟点一行都可成样本（路径够长的那些）
        self.assertGreaterEqual(int(out["X_seq"].shape[0]), 1)
        self.assertEqual(int(out["X_seq"].shape[1]), 10)
        self.assertEqual(int(out["X_seq"].shape[2]), F)
        # 末步应等于决策行特征
        last = out["X_seq"][-1, -1]
        np.testing.assert_allclose(last, X[-1], atol=1e-5)

    def test_default_min_bars_keeps_early_clocks(self):
        from core.research.horizon_ht_desk import (
            HT_MIN_INTRADAY_BARS,
            build_intraday_sequences,
        )

        self.assertEqual(int(HT_MIN_INTRADAY_BARS), 1)
        day = "2024-03-01"
        clocks = ["09:35", "09:40", "09:45", "09:50"]
        F = 2
        X = np.arange(len(clocks) * F, dtype=np.float32).reshape(len(clocks), F) + 1.0
        compact = {
            "X": X,
            "names": ["a", "b"],
            "ys": [0.02] * len(clocks),
            "dates": [day] * len(clocks),
            "metas": [{"stock_code": "000001", "tau": hm} for hm in clocks],
        }
        out = build_intraday_sequences(compact, seq_len=5)
        # 09:35 起每一档都能成样本，不再因路径短被丢
        self.assertEqual(int(out["n_skipped_short_path"]), 0)
        self.assertEqual(int(out["X_seq"].shape[0]), len(clocks))
        self.assertEqual(out["X_seq"].shape[1:], (5, F))
        self.assertEqual([int(v) for v in out["valid_len"]], [1, 2, 3, 4])
        # 左侧补零、末步仍是决策钟
        self.assertTrue(np.allclose(out["X_seq"][0][:4], 0.0))
        np.testing.assert_allclose(out["X_seq"][0][-1], X[0], atol=1e-6)
        np.testing.assert_allclose(out["X_seq"][3][-1], X[3], atol=1e-6)

    def test_intraday_rejects_future_clocks(self):
        from core.research.horizon_ht_desk import build_intraday_sequences

        day = "2024-03-01"
        clocks = ["09:35", "09:40", "09:45", "09:50", "10:00", "10:30"]
        F = 3
        X = np.ones((len(clocks), F), dtype=np.float32)
        for i in range(len(clocks)):
            X[i] *= float(i + 1)
        compact = {
            "X": X,
            "names": ["a", "b", "c"],
            "ys": [0.1] * len(clocks),
            "dates": [day] * len(clocks),
            "metas": [{"stock_code": "000001", "tau": hm} for hm in clocks],
        }
        out = build_intraday_sequences(compact, seq_len=10, min_bars=4)
        # 找到决策钟=09:50 的样本
        idxs = [
            k
            for k, m in enumerate(out["metas"])
            if (m or {}).get("tau") == "09:50"
        ]
        self.assertEqual(len(idxs), 1)
        block = out["X_seq"][idxs[0]]
        # 近端 4 步：09:35…09:50 → 1..4；不得出现 5/6（10:00/10:30）
        self.assertTrue(np.allclose(block[:6], 0.0))
        np.testing.assert_allclose(block[6:, 0], [1, 2, 3, 4], atol=1e-5)
        self.assertLessEqual(float(block.max()), 4.0 + 1e-5)

    def test_intraday_empty_when_path_short(self):
        from core.research.horizon_ht_desk import build_intraday_sequences

        out = build_intraday_sequences(
            {
                "X": np.ones((2, 4), dtype=np.float32),
                "names": ["a", "b", "c", "d"],
                "ys": [0.1, 0.2],
                "dates": ["2024-03-01", "2024-03-01"],
                "metas": [
                    {"stock_code": "000001", "tau": "09:35"},
                    {"stock_code": "000001", "tau": "09:40"},
                ],
            },
            seq_len=10,
            min_bars=4,
        )
        self.assertEqual(int(out["X_seq"].shape[0]), 0)
        self.assertGreaterEqual(int(out["n_skipped_short_path"]), 1)

    def test_save_load_ht_last(self):
        from core.research import horizon_ht_desk as desk

        with tempfile.TemporaryDirectory() as td:
            with patch.object(desk, "YHAT_HT_DIR", td):
                path = desk.save_ht_last(
                    "t30",
                    {
                        "success": True,
                        "oos": {"auc": 0.61, "recommended_backend": "transformer"},
                        "backend": "transformer",
                    },
                )
                self.assertTrue(os.path.isfile(path))
                loaded = desk.load_ht_last("t30")
                self.assertIsNotNone(loaded)
                self.assertTrue(loaded.get("success"))
                self.assertEqual(loaded.get("structure"), "T")
                self.assertEqual(loaded.get("factory"), "HT")
                self.assertEqual(loaded.get("role"), "yhat_ht_last")

    def test_fit_report_sample_insufficient_message(self):
        from core.research.horizon_ht_desk import fit_horizon_ht_report

        seen = []
        out = fit_horizon_ht_report(
            "t30",
            [],
            compact_panel={
                "X": np.zeros((5, 2), dtype=np.float64),
                "ys": [0.1] * 5,
                "dates": ["2024-01-01"] * 5,
                "metas": [{"stock_code": "x", "tau": "10:30"}] * 5,
                "names": ["a", "b"],
                "stock_count": 1,
            },
            seq_len=10,
            holdout_trading_days=2,
            log_cb=seen.append,
        )
        self.assertFalse(out.get("success"))
        self.assertIn("样本不足", str(out.get("error") or ""))
        log = str(out.get("log_tail") or "")
        self.assertIn("transformer seq", log)
        self.assertIn("intraday_alpha_τh", log)
        self.assertTrue(any(str(line).startswith("transformer seq") for line in seen))

    def test_holdout_zero_trains_full_sample(self):
        from datetime import date, timedelta

        from core.research.horizon_ht_desk import fit_horizon_ht_report

        n_days = 40
        clocks = ["09:35", "09:40"]
        start = date(2024, 3, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(n_days)]
        dates = [day for day in days for _ in clocks]
        metas = [
            {"stock_code": "000001", "tau": hm}
            for day in days
            for hm in clocks
        ]
        n = len(dates)
        X = np.ones((n, 2), dtype=np.float32)
        compact = {
            "X": X,
            "names": ["a", "b"],
            "ys": [1.0 if i % 2 == 0 else 0.0 for i in range(n)],
            "dates": dates,
            "metas": metas,
            "stock_count": 1,
        }

        def _fake_train(X_tr, y_tr, X_te, y_te, **_kwargs):
            self.assertGreaterEqual(int(np.asarray(X_tr).shape[0]), 20)
            self.assertEqual(int(np.asarray(X_te).shape[0]), 0)
            return {
                "logits_te": np.zeros((0,), dtype=np.float64),
                "n_params": 1,
                "device": "cpu",
                "epochs_ran": 1,
                "history": [],
                "fit_curve": {"steps": [], "epochs": []},
                "global_step": 1,
                "state_dict": {},
                "d_seq_in": 2,
                "d_model": 16,
                "nlayers": 1,
                "nhead": 2,
            }

        with patch(
            "core.research.horizon_ht_desk._train_bce_transformer",
            side_effect=_fake_train,
        ):
            out = fit_horizon_ht_report(
                "t30",
                [],
                compact_panel=compact,
                calendar_dates=days,
                seq_len=2,
                holdout_trading_days=0,
                epochs=1,
                batch_size=16,
                d_model=16,
                nlayers=1,
            )
        self.assertTrue(out.get("success"), out.get("error"))
        self.assertEqual(out.get("holdout_trading_days"), 0)
        self.assertEqual(out.get("n_test"), 0)
        self.assertGreaterEqual(int(out.get("n_train") or 0), 20)
        self.assertEqual(out.get("split_mode"), "full_sample")
        tail = str(out.get("log_tail") or "")
        self.assertNotIn("AUC=", tail)
        self.assertNotIn("Brier=", tail)
        self.assertNotIn("holdout final", tail)
        self.assertIn("full-sample done", tail)

    def test_cs_z_zeroes_session_remain_within_clock(self):
        """同一钟的 SESSION_REMAIN 是常数，截面 z 记 0；不同钟不混在一组。"""
        from core.research.horizon_ht_desk import apply_ht_cross_section_z
        from core.research.materialize.consumer import MaterializeRequired

        rows = [
            ("2024-06-03", "09:35", "A", 235.0, 0.0),
            ("2024-06-03", "09:35", "B", 235.0, 2.0),
            ("2024-06-03", "10:00", "A", 210.0, 0.0),
            ("2024-06-03", "10:00", "B", 210.0, 2.0),
        ]
        compact = {
            "X": np.array([[r[3], r[4]] for r in rows], dtype=np.float64),
            "names": ["raw_ath_SESSION_REMAIN", "raw_ath_GAP"],
            "dates": [r[0] for r in rows],
            "metas": [{"stock_code": r[2], "tau": r[1]} for r in rows],
        }
        with patch(
            "core.research.materialize.cube_z.cs_z_matrix_prefer_cube",
            side_effect=MaterializeRequired({}),
        ):
            out, src = apply_ht_cross_section_z(compact)
        self.assertEqual(src, "panel")
        z = out["X"]
        np.testing.assert_allclose(z[:, 0], 0.0, atol=1e-8)
        np.testing.assert_allclose(z[:, 1], [-1.0, 1.0, -1.0, 1.0], atol=1e-6)

    def test_train_logs_step_and_holdout_epoch(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch required")
        from core.research.horizon_ht_desk import _train_bce_transformer
        from core.research.yhat_transformer.fit_curve import load_fit_curve

        rng = np.random.RandomState(0)
        n_tr, n_te, L, F = 64, 20, 10, 8
        X_tr = rng.randn(n_tr, L, F).astype(np.float32)
        y_tr = (rng.rand(n_tr) > 0.5).astype(np.float32)
        X_te = rng.randn(n_te, L, F).astype(np.float32)
        y_te = (rng.rand(n_te) > 0.5).astype(np.float32)
        lines = []
        with tempfile.TemporaryDirectory() as td:
            curve_path = os.path.join(td, "t30_fit.curve.jsonl")
            out = _train_bce_transformer(
                X_tr,
                y_tr,
                X_te,
                y_te,
                d_model=16,
                nlayers=1,
                epochs=2,
                batch_size=16,
                log_cb=lines.append,
                curve_path=curve_path,
            )
            live = load_fit_curve(curve_path)
        self.assertIn("logits_te", out)
        curve = out.get("fit_curve") or {}
        self.assertTrue(curve.get("steps"))
        self.assertEqual(len(curve.get("epochs") or []), 2)
        self.assertIsNotNone(live)
        self.assertTrue(live.get("steps"))
        self.assertEqual(len(live.get("epochs") or []), 2)
        joined = "\n".join(lines)
        self.assertIn("transformer step=", joined)
        self.assertIn("transformer ep=", joined)
        self.assertIn("holdout AUC=", joined)
        self.assertIn("lr=", joined)
        self.assertIn("grad=", joined)
        self.assertIn("it/s", joined)
        self.assertIn("sched=cosine", joined)
        self.assertIn("warmup=", joined)
        # cosine 衰减：后期 step 的 lr 应低于开局峰值附近
        import re

        lrs = [
            float(m.group(1))
            for m in re.finditer(r"transformer step=.*?lr=([0-9.eE+-]+)", joined)
        ]
        self.assertGreaterEqual(len(lrs), 2)
        self.assertLess(lrs[-1], lrs[0])

    def test_train_holdout_zero_skips_empty_eval(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch required")
        from core.research.horizon_ht_desk import _train_bce_transformer

        rng = np.random.RandomState(1)
        n_tr, L, F = 32, 4, 4
        X_tr = rng.randn(n_tr, L, F).astype(np.float32)
        y_tr = (rng.rand(n_tr) > 0.5).astype(np.float32)
        X_te = np.zeros((0, L, F), dtype=np.float32)
        y_te = np.zeros((0,), dtype=np.float32)
        out = _train_bce_transformer(
            X_tr,
            y_tr,
            X_te,
            y_te,
            d_model=16,
            nlayers=1,
            epochs=1,
            batch_size=16,
        )
        self.assertEqual(int(np.asarray(out["logits_te"]).shape[0]), 0)
        self.assertTrue(out.get("state_dict"))

    def test_normalize_ht_train_stage_and_lr(self):
        from core.research.horizon_ht_desk import (
            normalize_ht_train_stage,
            resolve_ht_lr,
        )
        from core.research.yhat_tf_desk import ARM_T_HS300_LR, ARM_T_POOL_LR

        self.assertEqual(
            normalize_ht_train_stage("pool", "chain"), ("pool", "chain")
        )
        self.assertEqual(
            normalize_ht_train_stage("pool", "pretrain"), ("pool", "pretrain")
        )
        self.assertEqual(normalize_ht_train_stage("hs300", "chain"), ("hs300", ""))
        self.assertEqual(
            normalize_ht_train_stage("pool", "finetune"), ("hs300", "")
        )
        self.assertEqual(normalize_ht_train_stage("hs300", ""), ("hs300", ""))
        self.assertAlmostEqual(
            resolve_ht_lr(feature_set="pool", train_stage="pretrain"),
            ARM_T_POOL_LR,
        )
        self.assertAlmostEqual(
            resolve_ht_lr(feature_set="hs300", train_stage=""),
            ARM_T_HS300_LR,
        )
        self.assertAlmostEqual(
            resolve_ht_lr(feature_set="hs300", train_stage="finetune"),
            ARM_T_HS300_LR,
        )

    def test_train_init_state_logs_pretrain(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch required")
        from core.research.horizon_ht_desk import _train_bce_transformer
        from core.research.yhat_transformer.model import ArmTModel

        rng = np.random.RandomState(1)
        n_tr, n_te, L, F = 48, 16, 8, 6
        X_tr = rng.randn(n_tr, L, F).astype(np.float32)
        y_tr = (rng.rand(n_tr) > 0.5).astype(np.float32)
        X_te = rng.randn(n_te, L, F).astype(np.float32)
        y_te = (rng.rand(n_te) > 0.5).astype(np.float32)
        donor = ArmTModel(d_seq_in=F, d_model=16, nhead=2, nlayers=1, dropout=0.0)
        init = {k: v.detach().cpu().clone() for k, v in donor.state_dict().items()}
        lines = []
        out = _train_bce_transformer(
            X_tr,
            y_tr,
            X_te,
            y_te,
            d_model=16,
            nlayers=1,
            epochs=1,
            batch_size=16,
            log_cb=lines.append,
            init_state=init,
        )
        self.assertIn("logits_te", out)
        self.assertTrue(any("init=pretrain" in str(x) for x in lines))


class HorizonHtUniverseTests(unittest.TestCase):
    def test_ht_pool_full_not_hs300_prefix(self):
        """滑条 300 时观察池前缀=沪深300；HT 大池须 full_pool 才是真预训练宇宙。"""
        from quant.services.quant_service_factors import _resolve_fit_universe
        from core.universe.feature_sets import codes_for_feature_set

        hs = set(codes_for_feature_set("hs300", fetch=False))
        slim = _resolve_fit_universe(watching_limit=300, feature_set="pool")
        self.assertTrue(slim.get("ok", True))
        slim_codes = set(slim.get("codes") or [])
        self.assertEqual(len(slim_codes), 300)
        self.assertEqual(slim_codes, hs)

        full = _resolve_fit_universe(
            watching_limit=300, feature_set="pool", full_pool=True
        )
        self.assertTrue(full.get("ok", True))
        full_codes = set(full.get("codes") or [])
        self.assertGreater(len(full_codes), 300)
        self.assertTrue(hs.issubset(full_codes))


class HorizonHtJobLogTrimTests(unittest.TestCase):
    def test_trim_keeps_chain_banners(self):
        from core.platform.job_progress import _trim_job_log_rows

        rows = (
            ["==== 大池预训练 ===="]
            + [f"transformer step={i}" for i in range(450)]
            + ["大池预训练完成", "==== 沪深300微调 ====", "transformer init=pretrain"]
            + [f"fin step={i}" for i in range(50)]
        )
        out = _trim_job_log_rows(rows, keep=80, hard_cap=120)
        self.assertIn("==== 大池预训练 ====", out)
        self.assertIn("大池预训练完成", out)
        self.assertIn("==== 沪深300微调 ====", out)
        self.assertIn("transformer init=pretrain", out)
        self.assertLessEqual(len(out), 120)


class HorizonHtChainWorkerTests(unittest.TestCase):
    def test_chain_runs_pretrain_then_finetune(self):
        from quant.services.quant_service_factors import QuantFactorMixin

        svc = QuantFactorMixin.__new__(QuantFactorMixin)
        calls = []

        def _fake_run(head, **kwargs):
            calls.append(dict(kwargs, head=head))
            stage = str(kwargs.get("train_stage") or "")
            return {
                "success": True,
                "version_id": f"{head}-{stage or 'scratch'}",
                "feature_set": kwargs.get("feature_set"),
                "train_stage": stage or None,
            }

        svc._run_horizon_lgb_experiment = _fake_run  # type: ignore[method-assign]
        msgs = []

        def _progress(cur, tot, msg):
            msgs.append(str(msg))

        fn = getattr(
            QuantFactorMixin.run_yhat_ht_experiment, "__wrapped__", None
        )
        self.assertIsNotNone(fn, "consume_materialized must expose __wrapped__")
        with patch(
            "core.research.yhat_factory_versions.latest_transformer_pretrain",
            return_value={
                "success": True,
                "state_dict": {"w": 1},
                "pretrain_run_id": "t30-pre",
            },
        ), patch(
            "core.research.horizon_ht_desk.save_ht_last",
            return_value="/tmp/last.json",
        ) as seal:
            out = fn(
                svc,
                "t30",
                feature_set="pool",
                train_stage="chain",
                progress_cb=_progress,
                lookback=120,
            )

        self.assertTrue(out.get("success"))
        self.assertEqual(out.get("feature_set"), "hs300")
        self.assertEqual(out.get("train_stage"), "finetune")
        self.assertEqual(out.get("pretrain_run_id"), "t30-pre")
        self.assertTrue(out.get("chain"))
        self.assertIn("==== 大池预训练 ====", str(out.get("log_tail") or ""))
        self.assertIn("大池预训练完成", str(out.get("log_tail") or ""))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["feature_set"], "pool")
        self.assertEqual(calls[0]["train_stage"], "pretrain")
        pre_rid = str(calls[0].get("run_id_override") or "")
        fin_rid = str(calls[1].get("run_id_override") or "")
        self.assertTrue(pre_rid.endswith("-pre"))
        # 版本名时间：本地墙钟 14 位，无 UTC 中间的 T（对齐 Arm·T）
        self.assertRegex(pre_rid, rf"^{re.escape('t30')}-\d{{14}}-pre$")
        self.assertRegex(fin_rid, rf"^{re.escape('t30')}-\d{{14}}$")
        self.assertEqual(pre_rid[: -len("-pre")], fin_rid)
        # 预训练必须抬 watching_limit，避免滑条 300→沪深300 前缀
        self.assertGreaterEqual(int(calls[0].get("watching_limit") or 0), 1600)
        self.assertEqual(calls[1]["feature_set"], "hs300")
        self.assertEqual(calls[1]["train_stage"], "finetune")
        self.assertEqual(calls[1].get("init_state"), {"w": 1})
        joined = "\n".join(msgs)
        self.assertIn("大池预训练", joined)
        self.assertIn("大池预训练完成", joined)
        self.assertIn("沪深300微调", joined)
        seal.assert_called()


if __name__ == "__main__":
    unittest.main()
