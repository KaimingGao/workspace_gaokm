"""做 T 在 Horizon·T 臂上用分钟前缀补 ht_seq，再打启用权重。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np


def _bars(clocks):
    return [
        {"datetime": f"2026-11-16 {hm}:00", "open": 10, "high": 10, "low": 10, "close": 10}
        for hm in clocks
    ]


class AssembleHtSeqTests(unittest.TestCase):
    def test_pads_left_and_keeps_decision_step(self):
        from core.research.horizon_ht_score import assemble_ht_seq

        steps = [np.array([float(i)], dtype=np.float32) for i in range(1, 5)]
        seq = assemble_ht_seq(steps, seq_len=5, min_bars=4)
        self.assertEqual(seq.shape, (5, 1))
        self.assertEqual(float(seq[0, 0]), 0.0)
        self.assertEqual([float(v) for v in seq[1:, 0]], [1.0, 2.0, 3.0, 4.0])

    def test_short_path_is_not_a_sample(self):
        from core.research.horizon_ht_score import assemble_ht_seq

        steps = [np.array([1.0], dtype=np.float32) for _ in range(3)]
        self.assertIsNone(assemble_ht_seq(steps, seq_len=5, min_bars=4))

    def test_min_bars_is_capped_by_seq_len(self):
        from core.research.horizon_ht_score import assemble_ht_seq

        steps = [np.array([float(i)], dtype=np.float32) for i in (1, 2)]
        seq = assemble_ht_seq(steps, seq_len=2, min_bars=4)
        self.assertIsNotNone(seq)
        self.assertEqual(seq.shape, (2, 1))
        self.assertEqual([float(v) for v in seq[:, 0]], [1.0, 2.0])
        self.assertIsNone(assemble_ht_seq(steps[:1], seq_len=2, min_bars=4))

    def test_single_step_is_a_sample_with_valid_len(self):
        from core.research.horizon_ht_score import assemble_ht_seq

        steps = [np.array([7.0], dtype=np.float32)]
        seq, valid = assemble_ht_seq(
            steps, seq_len=10, min_bars=1, with_valid_len=True
        )
        self.assertEqual(seq.shape, (10, 1))
        self.assertEqual(valid, 1)
        self.assertTrue(np.allclose(seq[:9], 0.0))
        self.assertEqual(float(seq[-1, 0]), 7.0)
        self.assertEqual(
            assemble_ht_seq([], seq_len=10, min_bars=1, with_valid_len=True),
            (None, 0),
        )


class LiveHtSeqTests(unittest.TestCase):
    def setUp(self):
        from core.t0 import score_policy

        current = score_policy._HT_ROW_PASS.get()
        if isinstance(current, dict):
            current.clear()

    def _item(self, clocks, hm="10:00"):
        return {
            "stock_code": "688183",
            "date": "2026-11-16",
            "_score_prefix_hm": hm,
            "_minute_prefix": _bars(clocks),
            "features_tau": {"ret_open_to_tau": 0.1},
        }

    def test_prefix_builds_tail_and_ignores_later_bars(self):
        from core.t0.score_policy import _attach_live_ht_seq

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00", "10:05"]
        seen = []

        def _feats(_item, _head, hm, **_kwargs):
            seen.append(hm)
            return {"z_a": float(int(hm[3:5]))}

        loaded = {
            "success": True,
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        with patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_feats), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ):
            item = self._item(clocks)
            _attach_live_ht_seq(item, "t30")
        self.assertNotIn("10:05", seen)
        self.assertEqual(seen[-1], "10:00")
        seq = item.get("ht_seq")
        self.assertIsNotNone(seq)
        self.assertEqual(seq.shape, (5, 1))
        # 09:40…10:00 的分钟个位：40,45,50,55,00
        self.assertEqual([float(v) for v in seq[:, 0]], [40.0, 45.0, 50.0, 55.0, 0.0])

    def test_missing_earlier_clock_is_omitted(self):
        from core.t0.score_policy import _attach_live_ht_seq

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]

        def _feats(_item, _head, hm, **_kwargs):
            if hm == "09:40":
                return None
            if hm == "10:00":
                return {"z_a": 7.0}
            return {"z_a": float(int(hm[3:5]))}

        loaded = {
            "success": True,
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        with patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_feats), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ):
            item = self._item(clocks)
            _attach_live_ht_seq(item, "t30")
        seq = item.get("ht_seq")
        self.assertIsNotNone(seq)
        # 09:40 缺行被丢掉。剩下 5 个真实钟刚好排满，末步仍是 10:00。
        self.assertEqual([float(v) for v in seq[:, 0]], [35.0, 45.0, 50.0, 55.0, 7.0])
        self.assertNotIn(0.0, [float(v) for v in seq[:, 0]])

    def test_row_cache_misses_on_version_or_partial_coverage(self):
        from core.t0 import score_policy
        from core.t0.score_policy import _attach_live_ht_seq

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]
        calls = []

        def _covered(_item, _head, hm, **_kwargs):
            calls.append(hm)
            return {"z_a": 1.0}, True

        loaded = {
            "success": True,
            "run_id": "v1",
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        with patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_covered), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), score_policy.ht_row_cache_pass() as cache:
            _attach_live_ht_seq(self._item(clocks), "t30")
            first = len(calls)
            self.assertGreater(first, 0)
            self.assertGreater(len(cache), 0)
            _attach_live_ht_seq(self._item(clocks), "t30")
            self.assertEqual(len(calls), first)
            loaded["run_id"] = "v2"
            _attach_live_ht_seq(self._item(clocks), "t30")
            self.assertEqual(len(calls), first * 2)

        calls.clear()

        def _partial(_item, _head, hm, **_kwargs):
            calls.append(hm)
            return {"z_a": 1.0}, False

        loaded["run_id"] = "v3"
        with patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_partial), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), score_policy.ht_row_cache_pass() as cache:
            _attach_live_ht_seq(self._item(clocks), "t30")
            once = len(calls)
            _attach_live_ht_seq(self._item(clocks), "t30")
            self.assertEqual(len(calls), once * 2)
            self.assertEqual(cache, {})

    def test_short_prefix_does_not_score(self):
        from core.t0.score_policy import _horizon_ht_arm_blocks_slot

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {"feature_names": ["z_a"], "seq_len": 5, "d_model": 16, "nlayers": 1, "nhead": 4},
            "state_dict": {"w": 1},
        }
        item = self._item(["09:35", "09:40", "09:45"])
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch(
            "core.t0.score_policy._horizon_alpha_feats",
            return_value={"z_a": 1.0},
        ):
            blocked = _horizon_ht_arm_blocks_slot(item, "t30")
        self.assertTrue(blocked)
        self.assertIsNone(item.get("ht_seq"))
        self.assertIsNone(item.get("y_τ30"))
        self.assertEqual(item.get("y_t30_source"), "horizon_t_pending_seq")

    def test_long_prefix_writes_horizon_probability(self):
        from core.t0.score_policy import _horizon_ht_arm_blocks_slot

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {
                "feature_names": ["z_a"],
                "seq_len": 5,
                "d_seq_in": 1,
                "d_model": 16,
                "nlayers": 1,
                "nhead": 4,
            },
            "state_dict": {"w": 1},
        }
        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]
        item = self._item(clocks)
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch(
            "core.t0.score_policy._horizon_alpha_feats",
            return_value={"z_a": 1.0},
        ), patch(
            "core.research.horizon_ht_score.predict_ht_logits",
            return_value=np.array([0.0]),
        ):
            blocked = _horizon_ht_arm_blocks_slot(item, "t30")
        self.assertTrue(blocked)
        self.assertNotIn("ht_seq", item)
        self.assertAlmostEqual(float(item["y_τ30"]), 0.5, places=6)
        self.assertEqual(item.get("y_t30_source"), "horizon_t")

    def test_pool_rescore_uses_seq_and_drops_it(self):
        from core.signal.cross_section_rescore import _rescore_one_horizon

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {
                "feature_names": ["z_a"],
                "seq_len": 5,
                "d_seq_in": 1,
                "d_model": 16,
                "nlayers": 1,
                "nhead": 4,
            },
            "state_dict": {"w": 1},
        }
        item = {"stock_code": "688183", "date": "2026-11-16", "features_tau": {"gap_pct": 1.0}}

        def _stamp(it, _head, **_kwargs):
            it["ht_seq"] = np.ones((5, 1), dtype=np.float32)

        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch(
            "core.t0.score_policy._attach_live_ht_seq", side_effect=_stamp
        ), patch(
            "core.research.horizon_ht_score.predict_ht_logits",
            return_value=np.array([0.0]),
        ):
            _rescore_one_horizon([item], "t30")
        self.assertNotIn("ht_seq", item)
        self.assertAlmostEqual(float(item["y_τ30"]), 0.5, places=6)
        self.assertEqual(item.get("y_t30_source"), "horizon_t")

    def test_one_bad_row_does_not_drop_the_batch(self):
        from core.signal.cross_section_rescore import _rescore_one_horizon

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {
                "feature_names": ["z_a"],
                "seq_len": 5,
                "d_seq_in": 1,
                "d_model": 16,
                "nlayers": 1,
                "nhead": 4,
            },
            "state_dict": {"w": 1},
        }
        good = {"stock_code": "688183", "y_τ30": 0.2, "y_t30": 0.2}
        bad = {
            "stock_code": "688256",
            "y_τ30": 0.9,
            "y_t30": 0.9,
            "predicted_score_t30": 0.9,
        }

        def _stamp(it, _head, **_kwargs):
            if it.get("stock_code") == "688256":
                raise RuntimeError("seq failed")
            it["ht_seq"] = np.ones((5, 1), dtype=np.float32)

        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch(
            "core.t0.score_policy._attach_live_ht_seq", side_effect=_stamp
        ), patch(
            "core.research.horizon_ht_score.predict_ht_logits",
            return_value=np.array([0.0]),
        ):
            _rescore_one_horizon([good, bad], "t30")
        self.assertNotIn("ht_seq", good)
        self.assertAlmostEqual(float(good["y_τ30"]), 0.5, places=6)
        self.assertIsNone(bad.get("y_τ30"))
        self.assertIsNone(bad.get("predicted_score_t30"))
        self.assertEqual(bad.get("y_t30_source"), "horizon_t_pending_seq")

    def test_columns_covered_uses_alias_not_zero_fill(self):
        from core.t0.score_policy import _ht_columns_covered

        self.assertTrue(_ht_columns_covered(["z_τh_gap_pct"], {"gap_pct"}))
        self.assertTrue(_ht_columns_covered(["gap_pct"], {"z_τh_gap_pct"}))
        self.assertFalse(_ht_columns_covered(["raw_ath_GAP"], set()))
        self.assertFalse(_ht_columns_covered(["z_τh_theme_day"], set()))
        self.assertFalse(_ht_columns_covered([], {"gap_pct"}))

    def test_decision_clock_abstain_notes_cs_z(self):
        from core.t0.score_policy import _horizon_ht_arm_blocks_slot

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]

        def _feats(_item, _head, hm, **_kwargs):
            if hm == "10:00":
                return None, False, "cs_z_abstain"
            return {"z_a": 1.0}, False

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        item = self._item(clocks)
        item["y_τ30"] = 0.4
        item["y_t30"] = 0.4
        item["predicted_score_t30"] = 0.4
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_feats):
            blocked = _horizon_ht_arm_blocks_slot(item, "t30")
        self.assertTrue(blocked)
        self.assertIsNone(item.get("y_τ30"))
        self.assertIsNone(item.get("y_t30"))
        self.assertIsNone(item.get("predicted_score_t30"))
        self.assertEqual(item.get("horizon_t_note_t30"), "截面 z 弃权")
        self.assertEqual(item.get("y_t30_source"), "horizon_t_cs_z_abstain")
        self.assertNotIn("_ht_decision_abstain_t30", item)

    def test_row_cache_rounds_do_not_share(self):
        from core.t0.score_policy import _attach_live_ht_seq, ht_row_cache_pass

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]
        calls = []

        def _feats(_item, _head, hm, **_kwargs):
            calls.append(hm)
            return {"z_a": 1.0}, True

        loaded = {
            "success": True,
            "run_id": "v1",
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        with patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_feats), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ):
            with ht_row_cache_pass():
                _attach_live_ht_seq(self._item(clocks), "t30")
                once = len(calls)
                _attach_live_ht_seq(self._item(clocks), "t30")
                self.assertEqual(len(calls), once)
            with ht_row_cache_pass():
                _attach_live_ht_seq(self._item(clocks), "t30")
                self.assertEqual(len(calls), once * 2)

    def test_stale_abstain_flag_does_not_relabel_a_later_miss(self):
        from core.t0.score_policy import _horizon_ht_arm_blocks_slot

        clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]

        def _feats(_item, _head, _hm, **_kwargs):
            return None, False

        loaded = {
            "success": True,
            "run_id": "t30-test",
            "meta": {"feature_names": ["z_a"], "seq_len": 5},
            "state_dict": {"w": 1},
        }
        item = self._item(clocks)
        item["_ht_decision_abstain_t30"] = True
        item["y_τ30"] = 0.4
        item["y_t30"] = 0.4
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ), patch("core.t0.score_policy._horizon_alpha_feats", side_effect=_feats):
            blocked = _horizon_ht_arm_blocks_slot(item, "t30")
        self.assertTrue(blocked)
        self.assertEqual(item.get("horizon_t_note_t30"), "已启用 Horizon·T，待序列输入（ht_seq）")
        self.assertEqual(item.get("y_t30_source"), "horizon_t_pending_seq")
        self.assertNotIn("_ht_decision_abstain_t30", item)

    def test_day_pack_keeps_abstain_note(self):
        from core.t0.score_policy import pack_day_scores

        packed = pack_day_scores(
            {
                "y_tau": 1.2,
                "y_t30_source": "horizon_t_cs_z_abstain",
                "horizon_t_note_t30": "截面 z 弃权",
            }
        )
        self.assertIsNotNone(packed)
        self.assertEqual(packed.get("horizon_t_note_t30"), "截面 z 弃权")
        self.assertEqual(packed.get("y_t30_source"), "horizon_t_cs_z_abstain")


class HorizonHtBatchTests(unittest.TestCase):
    def _loaded(self):
        return {
            "success": True,
            "run_id": "t30-test",
            "meta": {
                "feature_names": ["z_a"],
                "seq_len": 5,
                "d_seq_in": 1,
                "d_model": 16,
                "nlayers": 1,
                "nhead": 4,
            },
            "state_dict": {"w": 1},
        }

    def test_unscored_row_in_batch_loses_old_y(self):
        from core.research.horizon_ht_score import try_score_horizon_ht_items

        scored = {
            "stock_code": "688183",
            "ht_seq": np.ones((5, 1), dtype=np.float32),
            "y_τ30": 0.1,
            "y_t30": 0.1,
        }
        stale = {
            "stock_code": "688256",
            "y_τ30": 0.9,
            "y_t30": 0.9,
            "predicted_score_t30": 0.9,
        }
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=self._loaded()
        ), patch(
            "core.research.horizon_ht_score.predict_ht_logits",
            return_value=np.array([0.0]),
        ):
            out = try_score_horizon_ht_items([scored, stale], "t30")
        self.assertEqual(out.get("scored"), 1)
        self.assertAlmostEqual(float(scored["y_τ30"]), 0.5, places=6)
        self.assertIsNone(stale.get("y_τ30"))
        self.assertIsNone(stale.get("y_t30"))
        self.assertIsNone(stale.get("predicted_score_t30"))
        self.assertEqual(stale.get("y_t30_source"), "horizon_t_pending_seq")

    def test_predict_failure_clears_old_score(self):
        from core.research.horizon_ht_score import try_score_horizon_ht_items

        item = {
            "stock_code": "688183",
            "ht_seq": np.ones((5, 1), dtype=np.float32),
            "y_τ30": 0.8,
            "y_t30": 0.8,
            "predicted_score_t30": 0.8,
        }

        def _boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=self._loaded()
        ), patch("core.research.horizon_ht_score.predict_ht_logits", side_effect=_boom):
            out = try_score_horizon_ht_items([item], "t30")
        self.assertEqual(out.get("error"), "推理失败")
        self.assertEqual(out.get("scored"), 0)
        self.assertIsNone(item.get("y_τ30"))
        self.assertIsNone(item.get("y_t30"))
        self.assertIsNone(item.get("predicted_score_t30"))
        self.assertEqual(item.get("y_t30_source"), "horizon_t_predict_fail")
        self.assertEqual(item.get("horizon_t_note_t30"), "推理失败")

    def test_batch_right_aligns_shorter_sequence(self):
        from core.research.horizon_ht_score import try_score_horizon_ht_items

        captured = {}

        def _pred(X, _state, _meta, **_kwargs):
            captured["X"] = np.array(X)
            captured["valid_len"] = _kwargs.get("valid_len")
            return np.zeros(X.shape[0])

        items = [
            {"stock_code": "A", "ht_seq": np.array([[1.0], [2.0]], dtype=np.float32)},
            {
                "stock_code": "B",
                "ht_seq": np.array([[3.0], [4.0], [5.0], [6.0]], dtype=np.float32),
            },
        ]
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=self._loaded()
        ), patch("core.research.horizon_ht_score.predict_ht_logits", side_effect=_pred):
            try_score_horizon_ht_items(items, "t30")
        X = captured["X"]
        self.assertEqual(X.shape, (2, 4, 1))
        self.assertEqual(float(X[0, 0, 0]), 0.0)
        self.assertEqual(float(X[0, -1, 0]), 2.0)
        self.assertEqual([float(v) for v in X[1, :, 0]], [3.0, 4.0, 5.0, 6.0])
        # 真实步数原样传给推理，供 key padding mask 使用
        self.assertEqual(list(captured["valid_len"]), [2, 4])

    def test_width_mismatch_clears_old_score(self):
        from core.research.horizon_ht_score import try_score_horizon_ht_items

        item = {
            "stock_code": "688183",
            "ht_seq": np.ones((5, 1), dtype=np.float32),
            "y_τ30": 0.8,
            "y_t30": 0.8,
            "predicted_score_t30": 0.8,
        }
        loaded = self._loaded()
        loaded["meta"] = dict(loaded["meta"])
        loaded["meta"]["d_seq_in"] = 4
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ):
            out = try_score_horizon_ht_items([item], "t30")
        self.assertEqual(out.get("error"), "推理失败")
        self.assertIsNone(item.get("y_τ30"))
        self.assertIsNone(item.get("predicted_score_t30"))
        self.assertEqual(item.get("y_t30_source"), "horizon_t_predict_fail")

    def test_missing_weight_key_clears_old_score(self):
        import torch

        from core.research.horizon_ht_score import try_score_horizon_ht_items

        item = {
            "stock_code": "688183",
            "ht_seq": np.ones((2, 1), dtype=np.float32),
            "y_τ30": 0.8,
            "y_t30": 0.8,
            "predicted_score_t30": 0.8,
        }
        loaded = self._loaded()
        loaded["meta"] = dict(loaded["meta"])
        loaded["meta"]["d_seq_in"] = 1
        loaded["state_dict"] = {"w": torch.zeros(1)}
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht", return_value=loaded
        ):
            out = try_score_horizon_ht_items([item], "t30")
        self.assertEqual(out.get("error"), "推理失败")
        self.assertIsNone(item.get("y_τ30"))
        self.assertIsNone(item.get("predicted_score_t30"))
        self.assertEqual(item.get("y_t30_source"), "horizon_t_predict_fail")
        self.assertEqual(item.get("horizon_t_note_t30"), "推理失败")

    def test_pool_arm_read_failure_does_not_score_slot(self):
        from core.signal.cross_section_rescore import _rescore_one_horizon

        item = {
            "stock_code": "688183",
            "features_tau": {"gap_pct": 1.0},
            "y_τ30": 0.7,
            "y_t30": 0.7,
            "predicted_score_t30": 0.7,
        }

        def _boom(*_args, **_kwargs):
            raise RuntimeError("arm")

        with patch("core.research.yhat_hub_arms.horizon_arm", side_effect=_boom):
            _rescore_one_horizon([item], "t30")
        self.assertIsNone(item.get("y_τ30"))
        self.assertIsNone(item.get("y_t30"))
        self.assertIsNone(item.get("predicted_score_t30"))
        self.assertEqual(item.get("y_t30_source"), "horizon_t_skip")
        self.assertEqual(item.get("horizon_t_note_t30"), "Horizon·T 打分失败")

    def test_weight_unavailable_drops_abstain_flag(self):
        from core.research.horizon_ht_score import try_score_horizon_ht_items

        item = {
            "stock_code": "688183",
            "_ht_decision_abstain_t30": True,
            "y_τ30": 0.4,
            "y_t30": 0.4,
            "predicted_score_t30": 0.4,
        }
        with patch("core.research.yhat_hub_arms.horizon_arm", return_value="T"), patch(
            "core.research.horizon_ht_score.load_enabled_ht",
            return_value={"success": False, "error": "权重不存在", "run_id": "t30-x"},
        ):
            out = try_score_horizon_ht_items([item], "t30")
        self.assertEqual(out.get("error"), "权重不存在")
        self.assertIsNone(item.get("y_τ30"))
        self.assertEqual(item.get("horizon_t_note_t30"), "权重不存在")
        self.assertEqual(item.get("y_t30_source"), "horizon_t_skip")
        self.assertNotIn("_ht_decision_abstain_t30", item)


class HtWeightCacheTests(unittest.TestCase):
    def setUp(self):
        from core.research import horizon_ht_score as mod

        self.mod = mod
        mod._HT_WEIGHT_CACHE.clear()
        mod._HT_MODEL_CACHE.clear()

    def _loaded(self):
        return {
            "success": True,
            "run_id": "v1",
            "meta": {"d_model": 16, "d_seq_in": 1, "nlayers": 1, "nhead": 4, "feature_names": ["z"]},
            "state_dict": {"w": 1},
        }

    def test_same_file_is_cached_and_the_view_is_a_copy(self):
        loaded = self._loaded()
        with patch(
            "core.research.yhat_factory_versions.list_factory_versions",
            return_value={"enabled_id": "v1"},
        ), patch(
            "core.research.yhat_factory_weights.load_factory_weights",
            return_value=loaded,
        ) as load, patch.object(self.mod, "_weight_stamp", return_value=10):
            first = self.mod.load_enabled_ht("t30", suite="research")
            first["meta"]["feature_names"].append("leak")
            first["state_dict"]["w"] = 9
            second = self.mod.load_enabled_ht("t30", suite="research")
        self.assertEqual(load.call_count, 1)
        self.assertEqual(second["meta"]["feature_names"], ["z"])
        self.assertEqual(second["state_dict"]["w"], 1)
        self.assertIsNot(first, second)

    def test_rewritten_weight_file_reloads(self):
        with patch(
            "core.research.yhat_factory_versions.list_factory_versions",
            return_value={"enabled_id": "v1"},
        ), patch(
            "core.research.yhat_factory_weights.load_factory_weights",
            side_effect=lambda *a, **k: self._loaded(),
        ) as load, patch.object(self.mod, "_weight_stamp", side_effect=[10, 11]):
            self.mod.load_enabled_ht("t30", suite="research")
            self.mod.load_enabled_ht("t30", suite="research")
        self.assertEqual(load.call_count, 2)

    def test_eval_model_is_reused_for_the_same_version(self):
        built = []

        class _Out:
            def __init__(self, n):
                self._n = n

            def detach(self):
                return self

            def cpu(self):
                return self

            def numpy(self):
                return np.zeros((self._n,), dtype=np.float64)

        class _Net:
            def load_state_dict(self, *_a, **_k):
                return None

            def eval(self):
                return self

            def __call__(self, x, _extra):
                return _Out(int(x.shape[0]))

        def _build(**_kwargs):
            built.append(1)
            return _Net()

        meta = {
            "_ht_model_key": ("t30", "research", "v1", 10),
            "d_model": 16,
            "d_seq_in": 1,
            "nlayers": 1,
            "nhead": 4,
        }
        x = np.zeros((1, 2, 1), dtype=np.float32)
        with patch("core.research.yhat_transformer.model.ArmTModel", side_effect=_build):
            self.mod.predict_ht_logits(x, {"w": 1}, meta)
            self.mod.predict_ht_logits(x, {"w": 2}, dict(meta))
        self.assertEqual(len(built), 1)
