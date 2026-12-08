"""rank_lots 调仓完整测试：收益率换手 / 现金约束 / 配置门槛。"""

from __future__ import annotations

import unittest


# --- from test_rank_lots.py ---
class TestRankingScore(unittest.TestCase):
    def test_formula_percent_points(self):
        from core.paper.rebalance.rank_lots import fuse_score_net

        self.assertAlmostEqual(fuse_score_net(0.9, 0.2), 0.55 / 100.0)
        self.assertAlmostEqual(
            fuse_score_net(0.9, 0.2, w_oo=1.0, w_τc=0.0),
            0.9 / 100.0,
        )
        self.assertAlmostEqual(fuse_score_net(1.0, None), 0.01)
        self.assertAlmostEqual(fuse_score_net(None, 1.0), 0.01)
        self.assertIsNone(fuse_score_net(None, None))
        self.assertLess(fuse_score_net(-0.2, 0.0), 0.0)
        self.assertGreater(fuse_score_net(-0.2, 1.0), 0.0)
        self.assertAlmostEqual(
            fuse_score_net(2.0, 1.0, w_oo=0.0, w_τc=1.0),
            1.0 / 100.0,
        )
        self.assertAlmostEqual(
            fuse_score_net(2.0, 1.0),
            (0.5 * 2.0 + 0.5 * 1.0) / 100.0,
        )

    def test_legacy_threshold_coerced_to_net(self):
        from core.paper.rebalance.rank_lots import coerce_fuse_threshold

        self.assertAlmostEqual(coerce_fuse_threshold(0.01, 0.01), 0.01)
        self.assertAlmostEqual(coerce_fuse_threshold(0.20, 0.02), 0.02)
        self.assertAlmostEqual(coerce_fuse_threshold(1.01, 0.01), 0.01)
        self.assertAlmostEqual(coerce_fuse_threshold(1.0, 0.01), 0.01)
        self.assertAlmostEqual(coerce_fuse_threshold(1.002, 0.02), 0.02)
        self.assertAlmostEqual(coerce_fuse_threshold(1.02, 0.02), 0.02)

    def test_lot_shares_threshold(self):
        from core.paper.rebalance.rank_lots import lot_shares_for_rank

        self.assertEqual(lot_shares_for_rank(0.20, 0.20, price=50.0), 200)
        self.assertEqual(lot_shares_for_rank(0.21, 0.20, price=50.0), 400)
        self.assertEqual(lot_shares_for_rank(0.01, 0.20, price=50.0), 200)
        self.assertEqual(lot_shares_for_rank(None, 0.20, price=50.0), 0)
        self.assertEqual(
            lot_shares_for_rank(
                0.21, 0.20, amount_base=10000, amount_strong=20000, price=10.0
            ),
            2000,
        )
        self.assertEqual(
            lot_shares_for_rank(
                0.01, 0.20, amount_base=10000, amount_strong=20000, price=10.0
            ),
            1000,
        )
        self.assertEqual(
            lot_shares_for_rank(
                0.01, 0.20, amount_base=10000, amount_strong=20000, price=200.0
            ),
            0,
        )

    def test_clip_lot_to_cash(self):
        from core.paper.rebalance.rank_lots import clip_lot_to_cash

        self.assertEqual(clip_lot_to_cash(2000, 10.0, 25_000), 2000)
        self.assertEqual(clip_lot_to_cash(2000, 10.0, 15_000), 1500)
        self.assertEqual(clip_lot_to_cash(2000, 150.0, 199_591.35), 1300)
        self.assertEqual(clip_lot_to_cash(200, 10.0, 50), 0)
        self.assertEqual(clip_lot_to_cash(2000, 250.0, 500_000, 100_000), 1600)

def _cfg(**extra):
    base = {
        "fuse_enter": 0.01,
        "fuse_strong": 0.02,
    "cash_floor": 500_000.0,
    "holdings_mv_cap": 0.0,
    "t0_sell_blocks": {},
    "top_k": 5,
        "fusion_w_oo": 0.5,
        "fusion_w_oc": 0.5,
    }
    base.update(extra)
    return base

class TestPlanRankLotDay(unittest.TestCase):
    def test_open_10000_vs_20000_amount(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "弱",
                "y_oo_fuse": 1.2,
                "y_on": 0.0,
            },
            {
                "stock_code": "600001",
                "stock_name": "强",
                "y_oo_fuse": 3.0,
                "y_on": 0.0,
            },
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 10.0},
            cfg=_cfg(),
        )
        by = {t["stock_code"]: t for t in out["buys"]}
        self.assertEqual(float(by["600000"]["shares"]), 1000)
        self.assertEqual(by["600000"]["action"], "open")
        self.assertEqual(float(by["600001"]["shares"]), 2000)
        self.assertEqual(by["600001"]["action"], "open")
        self.assertEqual(int(by["600001"]["rank_i"]), 1)
        self.assertEqual(int(by["600000"]["rank_i"]), 2)
        self.assertEqual(int(by["600001"]["rank_n"]), 2)

    def test_equal_notional_across_prices(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {"stock_code": "600000", "stock_name": "便宜", "y_oo_fuse": 1.2, "y_on": 0.0},
            {"stock_code": "600001", "stock_name": "贵", "y_oo_fuse": 1.2, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 50.0},
            cfg=_cfg(),
        )
        by = {t["stock_code"]: t for t in out["buys"]}
        self.assertEqual(float(by["600000"]["shares"]), 1000)
        self.assertEqual(float(by["600001"]["shares"]), 200)
        self.assertAlmostEqual(float(by["600000"]["shares"]) * 10.0, 10_000.0)
        self.assertAlmostEqual(float(by["600001"]["shares"]) * 50.0, 10_000.0)

    def test_tree_uses_same_percent_fuse_enter(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = []
        prices = {}
        for i in range(10):
            code = f"60000{i}"
            scored.append(
                {
                    "stock_code": code,
                    "stock_name": code,
                    "predicted_score": 0.04 if i < 3 else 0.0,
                    "y_τc": 0.0,
                }
            )
            prices[code] = 10.0
        ridge = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices=prices,
            cfg=_cfg(fuse_enter=0.005, cash_floor=0.0, score_backend="ridge"),
        )
        tree = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices=prices,
            cfg=_cfg(fuse_enter=0.005, cash_floor=0.0, score_backend="tree"),
        )
        self.assertEqual(ridge["buys"], [])
        self.assertEqual(tree["buys"], [])

    def test_y_oo_rank_orders_buys_after_enter(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "fuse高分低",
                "y_oo_fuse": 5.0,
                "y_on": 0.0,
                "y_oo_rank": 2,
                "y_oo_rank_score": 0.2,
                "y_tc_rank_score": 0.5,
            },
            {
                "stock_code": "600001",
                "stock_name": "rank分高",
                "y_oo_fuse": 1.2,
                "y_on": 0.0,
                "y_oo_rank": 1,
                "y_oo_rank_score": 0.9,
                "y_tc_rank_score": 0.5,
            },
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 10.0},
            # 关相对分闸，只验买序
            cfg=_cfg(
                fuse_enter=0.01,
                cash_floor=0.0,
                oo_rank_max=None,
                oo_rank_strong_max=None,
            ),
        )
        codes = [t["stock_code"] for t in out["buys"]]
        # 过门槛后按 rank_score=w·oo+w·τc 降序（不是绝对名次）
        self.assertEqual(codes[0], "600001")
        by = {t["stock_code"]: t for t in out["buys"]}
        self.assertEqual(int(by["600001"]["y_oo_rank"]), 1)
        self.assertEqual(int(by["600001"]["rank_i"]), 1)
        self.assertEqual(int(by["600000"]["rank_i"]), 2)

    def test_amount_short_of_one_lot_skips(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {"stock_code": "600000", "stock_name": "贵", "y_oo_fuse": 1.2, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 200.0},
            cfg=_cfg(lot_base_amount=10000, lot_strong_amount=10000),
        )
        self.assertEqual(out["buys"], [])
        skips = [s for s in out.get("skips") or [] if s.get("stock_code") == "600000"]
        self.assertEqual(len(skips), 1)
        self.assertIn("不足一手", str(skips[0].get("reason") or ""))

    def test_stamps_oo_oc_not_trade_nowcast(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "分项",
                "predicted_score": 2.0,
                "y_τc": 1.0,
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
        )
        buy = out["buys"][0]
        self.assertAlmostEqual(float(buy["y_oo"]), 2.0)
        self.assertAlmostEqual(float(buy["y_τc"]), 1.0)
        self.assertNotIn("y_oc", buy)
        self.assertNotIn("y_on", buy)
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.5)
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.5)  # 旧键双写
        self.assertEqual(int(buy["rank_i"]), 1)
        self.assertAlmostEqual(float(buy["fusion_w_oo"]), 0.5)
        self.assertAlmostEqual(float(buy["fusion_w_oc"]), 0.5)

    def test_stamps_rank_lots_fusion_weights_not_dual_score(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "predicted_score": 2.0,
                "y_tau": 1.0,
                "fusion_w_oo": 0.9,
                "fusion_w_oc": 0.1,
                "dual_score_weights": {"w_oo": 0.9, "w_tau": 0.1},
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(fusion_w_oo=0.2, fusion_w_oc=0.8),
        )
        buy = out["buys"][0]
        self.assertAlmostEqual(float(buy["fusion_w_oo"]), 0.2)
        self.assertAlmostEqual(float(buy["fusion_w_oc"]), 0.8)

    def test_stamps_aux_yhat_after_fuse(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "分项",
                "predicted_score": 2.0,
                "y_tau": 1.0,
                "y_τ30": 0.2,
                "y_τ60": -0.1,
                "y_τ90": 0.3,
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
        )
        buy = out["buys"][0]
        self.assertAlmostEqual(float(buy["y_τ30"]), 0.2)
        self.assertAlmostEqual(float(buy["y_τ60"]), -0.1)
        self.assertAlmostEqual(float(buy["y_τ90"]), 0.3)
        self.assertNotIn("y_hl", buy)
        from core.t0.close_band import blend_y_tw

        self.assertAlmostEqual(float(buy["y_τw"]), blend_y_tw(0.2, -0.1, 0.3))
        self.assertNotIn("y_w", buy)

    def test_stamps_tip_explain_fields(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "分项",
                "predicted_score": 2.0,
                "y_tau": 1.0,
                "formula_terms_tau": {"total": 1.0, "terms": [{"key": "gap_pct", "contrib": 0.2}]},
                "formula_terms_path": {"total": 1.5, "terms": [{"key": "range_pct", "contrib": 0.1}]},
                "score_formula_terms": {"total": 2.0, "terms": [{"key": "momentum", "contrib": 0.3}]},
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
        )
        buy = out["buys"][0]
        self.assertEqual(buy["formula_terms_tau"]["total"], 1.0)
        self.assertEqual(buy["formula_terms_path"]["total"], 1.5)
        self.assertEqual(buy["score_formula_terms"]["total"], 2.0)

    def test_plan_skips_omit_formula_tips(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "predicted_score": 2.0,
                "y_tau": 1.0,
                "formula_terms_tau": {
                    "total": 1.0,
                    "terms": [{"key": "gap_pct", "contrib": 0.2}],
                },
            },
            {
                "stock_code": "600001",
                "predicted_score": 0.0,
                "y_tau": 0.0,
                "hard_reject": True,
                "reject_reason": "可预测性非A档",
                "formula_terms_tau": {
                    "total": 0.5,
                    "terms": [{"key": "gap_pct", "contrib": 0.1}],
                },
            },
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 10.0},
            cfg=_cfg(),
        )
        self.assertTrue(out["buys"])
        self.assertIn("formula_terms_tau", out["buys"][0])
        self.assertTrue(out["skips"])
        for sk in out["skips"]:
            self.assertNotIn("formula_terms_tau", sk)
            self.assertNotIn("formula_terms", sk)
            self.assertNotIn("score_formula_terms", sk)

    def test_tip_explain_fields_slims_terms(self):
        from core.paper.rebalance.rank_lots import tip_explain_fields

        terms = [{"key": f"f{i}", "contrib": float(i)} for i in range(30)]
        out = tip_explain_fields(
            {
                "score_formula_terms": {"total": 1.0, "terms": terms},
                "formula_terms_oo_rank": {
                    "total": 0.9,
                    "backend": "ridge",
                    "terms": list(terms),
                },
            }
        )
        slim = (out.get("score_formula_terms") or {}).get("terms") or []
        oo_rank = (out.get("formula_terms_oo_rank") or {}).get("terms") or []
        self.assertEqual(len(slim), 24)
        self.assertEqual(len(oo_rank), 24)
        self.assertEqual(slim[0]["key"], "f29")
        self.assertEqual(out["formula_terms_oo_rank"]["backend"], "ridge")

    def test_debug_scores_keeps_arm_source_when_tips_off(self):
        from core.paper.rebalance.rank_lots import _debug_scores

        out = _debug_scores(
            {
                "stock_code": "600000",
                "y_oo": -0.038,
                "y_oo_source": "transformer",
                "y_τc_source": "transformer",
                "arm_t": {"suite": "research", "oo": {"label": "11-17 02:23"}},
                "formula_terms": {
                    "total": 9.0,
                    "terms": [{"key": "momentum", "contrib": 9.0}],
                },
            },
            None,
            None,
            include_tips=False,
        )
        self.assertEqual(out.get("y_oo"), -0.038)
        self.assertEqual(out.get("y_oo_source"), "transformer")
        self.assertEqual(out.get("y_τc_source"), "transformer")
        self.assertEqual(out.get("arm_t", {}).get("suite"), "research")
        self.assertNotIn("formula_terms", out)

    def test_tip_explain_fields_keeps_tree_source(self):
        from core.paper.rebalance.rank_lots import tip_explain_fields

        out = tip_explain_fields(
            {
                "y_oo_source": "tree",
                "y_τc_source": "tree",
                "score_formula_terms": {"total": 1.2, "terms": [{"key": "momentum", "contrib": 1.2}]},
            }
        )
        self.assertEqual(out.get("y_oo_source"), "tree")
        self.assertEqual(out.get("y_τc_source"), "tree")
        self.assertEqual(out["score_formula_terms"]["total"], 1.2)

    def test_tip_explain_fields_keeps_arm_card(self):
        from core.paper.rebalance.rank_lots import tip_explain_fields

        card = {"suite": "research", "oo_rank": {"label": "11-17"}}
        out = tip_explain_fields(
            {
                "y_oo_rank_source": "transformer",
                "y_tc_rank_source": "transformer",
                "arm_t": card,
            }
        )
        self.assertEqual(out.get("y_oo_rank_source"), "transformer")
        self.assertEqual(out.get("arm_t"), card)

    def test_tip_explain_fields_keeps_tau_open_z(self):
        from core.paper.rebalance.rank_lots import tip_explain_fields

        terms = [{"key": f"f{i}", "contrib": 0.01 * i} for i in range(20)]
        terms.append({"key": "ret_open_to_tau", "contrib": 0.001})
        terms.append({"key": "tau_elapsed_min", "contrib": 0.002})
        terms.append({"key": "gap_pct", "contrib": 0.003})
        terms.append({"key": "loc_hl", "contrib": 0.0004})
        terms.append({"key": "sector_ret_to_tau", "contrib": 0.0003})
        out = tip_explain_fields(
            {
                "formula_terms_tau": {
                    "total": 1.0,
                    "missing_n": 8,
                    "missing_keys": ["前缀振幅 %"],
                    "terms": terms,
                }
            }
        )
        slim = (out.get("formula_terms_tau") or {}).get("terms") or []
        keys = {t["key"] for t in slim}
        self.assertIn("ret_open_to_tau", keys)
        self.assertIn("tau_elapsed_min", keys)
        self.assertIn("gap_pct", keys)
        self.assertIn("loc_hl", keys)
        self.assertIn("sector_ret_to_tau", keys)
        self.assertLessEqual(len(slim), 24)
        self.assertEqual((out.get("formula_terms_tau") or {}).get("missing_n"), 8)
        self.assertEqual(
            (out.get("formula_terms_tau") or {}).get("missing_keys"), ["前缀振幅 %"]
        )

    def test_fuse_weights_oo_oc(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "加权",
                "predicted_score": 2.0,
                "y_τc": 1.0,
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(fusion_w_oo=0.6, fusion_w_oc=0.4),
        )
        buy = out["buys"][0]
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.6)
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.6)

    def test_fuse_ignores_gap_and_trade(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day, y_oo_fuse_pct_of

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "OC",
                "predicted_score": 2.0,
                "y_τc": 1.0,
                "gap_pct": 1.0,
            }
        ]
        self.assertAlmostEqual(y_oo_fuse_pct_of(scored[0], _cfg()), 1.5)
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(fuse_enter=0.0, fuse_strong=0.02),
        )
        buy = out["buys"][0]
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.5)
        self.assertAlmostEqual(float(buy["y_oo_fuse"]), 1.5)

    def test_y_oo_fuse_ignores_y_on_alpha(self):
        from core.paper.rebalance.rank_lots import y_oo_fuse_pct_of

        item = {"predicted_score": 2.0, "y_τc": 1.0}
        self.assertAlmostEqual(y_oo_fuse_pct_of(item, _cfg()), 1.5)
        self.assertAlmostEqual(
            y_oo_fuse_pct_of(item, _cfg(y_on_alpha=1.0)),
            1.5,
        )

    def test_heads_override_stale_fuse_stamp(self):
        from core.paper.rebalance.rank_lots import y_oo_fuse_pct_of

        item = {"predicted_score": 2.30, "y_τc": 0.08}
        self.assertAlmostEqual(y_oo_fuse_pct_of(item, _cfg()), 0.5 * 2.30 + 0.5 * 0.08)
        # 无 ŷ_oo/ŷ_τc 才信落盘 y_oo_fuse
        self.assertAlmostEqual(y_oo_fuse_pct_of({"y_oo_fuse": 1.2}, _cfg()), 1.2)

    def test_y_oo_fuse_fallback_when_heads_missing(self):
        from core.paper.rebalance.rank_lots import y_oo_fuse_pct_of

        self.assertAlmostEqual(
            y_oo_fuse_pct_of({"y_oo_fuse": 1.2}, _cfg()), 1.2
        )
        # 有 ŷ_oo 时现算，不信落盘 y_oo_fuse
        self.assertAlmostEqual(
            y_oo_fuse_pct_of({"predicted_score": 2.0, "y_oo_fuse": 9.9}, _cfg()),
            2.0,
        )

    def test_y_oo_fuse_primary_only(self):
        from core.paper.rebalance.rank_lots import y_oo_fuse_pct_of

        self.assertAlmostEqual(y_oo_fuse_pct_of({"y_oo_fuse": 1.7}, _cfg()), 1.7)
        self.assertIsNone(y_oo_fuse_pct_of({"ranking": 1.3}, _cfg()))

    def test_fuse_enter_cfg_prefers_new_key(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [{"stock_code": "600000", "predicted_score": 2.0, "y_τc": 1.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(fuse_enter=0.01, fuse_strong=0.02),
        )
        self.assertEqual(len(out["buys"]), 1)
        self.assertAlmostEqual(float(out["fuse_enter"]), 0.01)

    def test_tc_fuse_uses_fill_rot_not_stale_open_features(self):
        """τc 行：成交价 rot 必须进 fuse；开盘 Z 的 ŷ_τc 要映到 τ→close。"""
        from core.paper.rebalance.rank_lots import y_oo_fuse_pct_of
        from core.signal.yhat_geom import remaining_at_tau
        from core.signal.yhat_windows import ret_open_to_tau_pct

        item = {
            "y_oo": 2.0,
            "y_τc": 1.0,
            "y_spec_tau": {
                "formula": "close[T]/price[τ]-1",
                "horizon_mode": "tau_to_close",
                "tau": "open",
            },
            "features_tau": {"ret_open_to_tau": 0.0},
        }
        cfg = _cfg(fusion_w_oo=0.5, fusion_w_oc=0.5)
        open_px, price_tau = 100.0, 101.0
        rot = ret_open_to_tau_pct(open_px, price_tau)
        y_oo_rem = remaining_at_tau(2.0, rot)
        y_tc_rem = remaining_at_tau(1.0, rot)
        expect = 0.5 * float(y_oo_rem) + 0.5 * float(y_tc_rem)
        got = y_oo_fuse_pct_of(item, cfg, open_px=open_px, price_tau=price_tau)
        self.assertAlmostEqual(got, expect, places=5)
        self.assertNotAlmostEqual(got, 1.5, places=3)
        # 二次调用不得再 remaining（持仓明细也会再走 y_oo_fuse_pct_of）
        got2 = y_oo_fuse_pct_of(item, cfg, open_px=open_px, price_tau=price_tau)
        self.assertAlmostEqual(got2, expect, places=5)
        self.assertAlmostEqual(float(item["y_τc"]), float(y_tc_rem), places=5)
        # 前缀已重算：ŷ_τc 不再二次 remaining
        item_pref = {
            "y_oo": 2.0,
            "y_τc": 0.4,
            "y_spec_tau": item["y_spec_tau"],
            "_score_source": "prefix_causal",
            "features_tau": {"ret_open_to_tau": rot},
        }
        expect_pref = 0.5 * float(y_oo_rem) + 0.5 * 0.4
        got_pref = y_oo_fuse_pct_of(
            item_pref, cfg, open_px=open_px, price_tau=price_tau
        )
        self.assertAlmostEqual(got_pref, expect_pref, places=5)

    def test_prefix_miss_has_no_fuse_and_exits(self):
        from core.backtest.replay_scoring import stamp_tau_prefix_misses
        from core.paper.rebalance.rank_lots import plan_rank_lot_day, y_oo_fuse_pct_of

        rows = [
            {
                "stock_code": "600000",
                "y_oo": 2.0,
                "y_τc": 1.0,
                "_score_source": "open",
            },
            {
                "stock_code": "600519",
                "y_oo": 1.0,
                "y_τc": 0.4,
                "_score_source": "prefix_causal",
                "features_tau": {"ret_open_to_tau": 0.2},
            },
        ]
        self.assertEqual(stamp_tau_prefix_misses(rows), 1)
        self.assertTrue(rows[0].get("_tau_prefix_miss"))
        self.assertNotIn("y_τc", rows[0])
        self.assertIsNone(y_oo_fuse_pct_of(rows[0], _cfg(), open_px=10.0, price_tau=10.2))
        self.assertFalse(rows[1].get("_tau_prefix_miss"))
        self.assertAlmostEqual(float(rows[1]["y_τc"]), 0.4, places=6)

        exited = plan_rank_lot_day(
            scored=rows,
            holdings=[{"stock_code": "600000", "shares": 100, "stock_name": "浦发"}],
            cash=100_000,
            prices={"600000": 10.0, "600519": 20.0},
            opens={"600000": 10.0, "600519": 20.0},
            cfg=_cfg(fuse_enter=0.0),
        )
        self.assertTrue(any("缺盘中" in str(s.get("reason") or "") for s in exited["sells"]))
        self.assertFalse(any(b.get("stock_code") == "600000" for b in exited["buys"]))

        fresh = plan_rank_lot_day(
            scored=[dict(rows[0])],
            holdings=[],
            cash=100_000,
            prices={"600000": 10.0},
            opens={"600000": 10.0},
            cfg=_cfg(fuse_enter=0.0),
        )
        self.assertEqual(fresh["buys"], [])
        self.assertTrue(any(s.get("reason") == "缺盘中 ŷ_τc" for s in fresh["skips"]))

    def test_apply_prefix_accepts_open_fallback_with_feats(self):
        from core.backtest.paper_replay import _apply_prefix_oc

        item = {
            "stock_code": "600519",
            "y_oo": 0.8,
            "predicted_score": 0.8,
            "predicted_score_eod": 0.8,
            "y_τc": 0.2,
        }
        live = {
            "_score_source": "prefix_open_fallback",
            "y_τc": -0.5,
            "features_tau": {"ret_open_to_tau": 1.2},
        }
        cfg = {"fusion_w_oo": 0.5, "fusion_w_oc": 0.5}
        self.assertTrue(_apply_prefix_oc(item, live, cfg))
        self.assertAlmostEqual(float(item["y_τc"]), -0.5, places=6)
        self.assertAlmostEqual(float(item["y_oo"]), 0.8, places=6)

    def test_fuse_remaining_maps_open_to_price_tau(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day, y_oo_fuse_pct_of

        item = {"predicted_score": 2.0, "y_tau": 2.0}
        fused = y_oo_fuse_pct_of(item, _cfg())
        self.assertAlmostEqual(fused, 2.0)
        self.assertAlmostEqual(
            y_oo_fuse_pct_of(item, _cfg(), open_px=100.0, price_tau=100.0),
            fused,
        )
        rem = y_oo_fuse_pct_of(item, _cfg(), open_px=100.0, price_tau=100.5)
        rot = (100.5 / 100.0 - 1.0) * 100.0
        self.assertAlmostEqual(rem, fused - rot)
        self.assertLess(rem, fused)

        cfg = _cfg(fusion_w_oo=1.0, fusion_w_oc=0.0, lot_base_amount=30000, lot_strong_amount=30000)
        scored_plain = [{"stock_code": "600000", "predicted_score": 2.0, "y_tau": 2.0}]
        no_open = plan_rank_lot_day(
            scored=list(scored_plain),
            holdings=[],
            cash=1_000_000,
            prices={"600000": 100.5},
            cfg=cfg,
        )
        with_open = plan_rank_lot_day(
            scored=[{"stock_code": "600000", "predicted_score": 2.0, "y_tau": 2.0}],
            holdings=[],
            cash=1_000_000,
            prices={"600000": 100.5},
            opens={"600000": 100.0},
            cfg=cfg,
        )
        self.assertAlmostEqual(float(no_open["buys"][0]["y_oo_fuse"]), 2.0)
        self.assertAlmostEqual(float(with_open["buys"][0]["y_oo_fuse"]), 2.0 - rot)

    def test_open_cfg_lot_1000_vs_2000(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "stock_name": "弱",
                "y_oo_fuse": 1.2,
                "y_on": 0.0,
            },
            {
                "stock_code": "600001",
                "stock_name": "强",
                "y_oo_fuse": 3.0,
                "y_on": 0.0,
            },
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 10.0},
            cfg=_cfg(lot_base_amount=10000, lot_strong_amount=20000),
        )
        by = {t["stock_code"]: t for t in out["buys"]}
        self.assertEqual(float(by["600000"]["shares"]), 1000)
        self.assertEqual(float(by["600001"]["shares"]), 2000)

    def test_strong_lot_falls_back_to_base_when_floor_blocks(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [{"stock_code": "600001", "stock_name": "强", "y_oo_fuse": 3.0, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=500_000,
            prices={"600001": 250.0},
            cfg=_cfg(lot_base_amount=250000, lot_strong_amount=500000, cash_floor=100_000, fuse_enter=0.012, fuse_strong=0.012),
        )
        self.assertEqual(len(out["buys"]), 1)
        self.assertEqual(float(out["buys"][0]["shares"]), 1000)
        self.assertEqual(out["buys"][0]["lot_kind"], "base")

    def test_fusion_negative_exits(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [{"stock_code": "600000", "y_oo_fuse": -0.2, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(float(out["sells"][0]["shares"]), 200)
        self.assertEqual(out["buys"], [])

    def test_missing_fuse_exits_held(self):
        """当日打不上分：不能假装 fuse≥0 续持。"""
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        out = plan_rank_lot_day(
            scored=[{"stock_code": "600000"}],
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertIn("缺失", out["sells"][0]["reason"])
        self.assertEqual(out["holds"], [])

    def test_held_exit_without_price_keeps_skip_scores(self):
        """缺成交价：不能静默丢掉卖单，应跳过并带当日 ŷ。"""
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        out = plan_rank_lot_day(
            scored=[
                {
                    "stock_code": "600000",
                    "y_oo": -0.5,
                    "y_oc": -0.2,
                    "predicted_score": -0.5,
                    "predicted_score_tau": -0.2,
                }
            ],
            holdings=[held],
            cash=800_000,
            prices={},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(out["sells"], [])
        self.assertEqual(out["holds"], [])
        skip = next(s for s in out["skips"] if s.get("stock_code") == "600000")
        self.assertEqual(skip.get("action"), "skip")
        self.assertIn("无有效报价未卖出", skip.get("reason") or "")
        self.assertIsNotNone(skip.get("y_oo"))
        self.assertAlmostEqual(float(skip["y_oo"]), -0.5)
        self.assertLess(float(skip.get("y_oo_fuse") or 0), 0)

    def test_sell_prices_can_exit_when_buy_px_missing(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [
            {
                "stock_code": "600000",
                "predicted_score": -0.5,
                "y_tau": -0.2,
                "y_on": 0.0,
            },
            {
                "stock_code": "600036",
                "predicted_score": 2.0,
                "y_tau": 1.0,
                "y_on": 0.5,
                "y_hl": 1.0,
            },
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={},
            sell_prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertFalse(
            any(
                s.get("stock_code") == "600036" and s.get("action") != "skip"
                for s in (out.get("buys") or [])
            )
        )
        buy_skip = next(
            s
            for s in out["skips"]
            if s.get("stock_code") == "600036" and s.get("side") == "buy"
        )
        self.assertIn("无有效报价", buy_skip.get("reason") or "")

    def test_zero_fuse_exits(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        out = plan_rank_lot_day(
            scored=[{"stock_code": "600000", "y_oo_fuse": 0.0, "y_on": 0.0}],
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(float(out["sells"][0]["shares"]), 200)
        self.assertIn("清仓", out["sells"][0]["reason"])
        self.assertEqual(out["holds"], [])

    def test_fail_enter_clears_when_held_le_100(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "shares": 100,
            "lots": [
                {
                    "shares": 100,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        out = plan_rank_lot_day(
            scored=[{"stock_code": "600000", "y_oo_fuse": 0.5, "y_on": 0.0}],
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(float(out["sells"][0]["shares"]), 100)
        self.assertIn("清仓", out["sells"][0]["reason"])
        self.assertEqual(out["holds"], [])

    def test_hard_reject_exits_even_if_fuse_positive(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        out = plan_rank_lot_day(
            scored=[
                {
                    "stock_code": "600000",
                    "y_oo_fuse": 2.0,
                    "y_on": 0.0,
                    "hard_reject": True,
                    "reject_reason": "日线数据不足",
                }
            ],
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(out["sells"][0]["reason"], "日线数据不足")

    def test_held_exit_reason_unit(self):
        from core.paper.rebalance.rank_lots import held_exit_reason

        self.assertEqual(held_exit_reason({}, None), "fuse 缺失 清仓")
        self.assertEqual(held_exit_reason({"hard_reject": True}, 0.02), "hard_reject 清仓")
        self.assertEqual(
            held_exit_reason(
                {"hard_reject": True, "reject_reason": "可预测性非A档 清仓"},
                0.02,
            ),
            "可预测性非A档 清仓",
        )
        self.assertIsNone(held_exit_reason({}, 0.0))
        self.assertIsNone(held_exit_reason({}, 0.001))
        self.assertIn("<0%", held_exit_reason({}, -0.001) or "")

    def test_display_enter_skip_reason_uses_raw_fuse_and_score(self):
        from core.paper.rebalance.rank_lots import _display_enter_skip_reason

        cfg = {"fuse_enter": 0.01}
        # 原始过线、先验后不过：原因写原始 fuse，不写假不等式。
        self.assertEqual(
            _display_enter_skip_reason(
                {},
                cfg,
                rs_raw=0.0105,
                decided="fuse=0.950%<1% 未过入场",
            ),
            "fuse=1.050% 未过入场",
        )

    def test_held_fail_enter_exits(self):
        """已持仓未过入场：清仓，不续持。"""
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [{"stock_code": "600000", "predicted_score": 0.8, "y_tau": 0.8, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(fuse_enter=0.012, fuse_strong=0.012),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(float(out["sells"][0]["shares"]), 200)
        self.assertEqual(out["buys"], [])
        self.assertEqual(out["holds"], [])

    def test_negative_oo_exits_if_fuse_below_enter(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [{"stock_code": "600000", "predicted_score": -0.2, "y_tau": 1.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")
        self.assertEqual(float(out["sells"][0]["shares"]), 200)
        self.assertEqual(out["buys"], [])

    def test_stale_paper_hard_reject_does_not_block_open(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600869",
                "stock_name": "远东股份",
                "predicted_score": 2.588,
                "y_tau": 0.143,
                "paper_hard_reject": True,
                "paper_reject_reason": "近5日涨幅过大",
            }
        ]
        opened = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600869": 22.0},
            cfg=_cfg(fuse_enter=0.0),
        )
        self.assertTrue(opened["buys"])
        self.assertEqual(opened["buys"][0]["stock_code"], "600869")

        # 已持市值须低于强档×120%，否则加仓会被单票上限跳过（与本测无关）
        held = {
            "stock_code": "600869",
            "stock_name": "远东股份",
            "shares": 100,
            "lots": [
                {
                    "shares": 100,
                    "bought_at": "2026-09-07T09:30:00.000",
                    "bought_date": "2026-09-07",
                }
            ],
        }
        held_out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600869": 22.0},
            cfg=_cfg(fuse_enter=0.0),
            as_of="2026-09-09",
        )
        self.assertEqual(held_out["sells"], [])
        self.assertTrue(held_out["buys"])
        self.assertEqual(held_out["buys"][0]["stock_code"], "600869")

    def test_oc_weight_zero_ignores_tau_on_exit(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [{"stock_code": "600000", "predicted_score": -0.2, "y_tau": 1.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(fusion_w_oo=1.0, fusion_w_oc=0.0),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")

    def test_positive_oo_exits_if_oc_sinks_fuse(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [{"stock_code": "600000", "predicted_score": 0.1, "y_tau": -2.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["action"], "exit")

    def test_t1_skip_same_day_buy(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "stock_name": "测",
            "shares": 200,
            "lots": [
                {
                    "shares": 200,
                    "bought_at": "2026-03-10T09:30:00.000",
                    "bought_date": "2026-03-10",
                }
            ],
        }
        scored = [{"stock_code": "600000", "y_oo_fuse": -0.2, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=800_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
            as_of="2026-03-10",
        )
        self.assertEqual(out["sells"], [])
        self.assertTrue(
            any(
                "T+1" in str(s.get("reason") or "") or "不可卖" in str(s.get("reason") or "")
                for s in out["skips"]
            )
        )
        self.assertEqual(out["skips"][0].get("side"), "sell")

    def test_not_in_top_still_holds_if_fuse_above_enter(self):
        """过入场但不进 top_k：不发「持」动作、不清仓，仓位继续留着。"""
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "600000",
            "shares": 100,
            "lots": [
                {
                    "shares": 100,
                    "bought_at": "2026-03-09T09:30:00.000",
                    "bought_date": "2026-03-09",
                }
            ],
        }
        scored = [
            {"stock_code": "600001", "y_oo_fuse": 3.0, "y_on": 0.0},
            {"stock_code": "600000", "y_oo_fuse": 1.5, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=1_000_000,
            prices={"600000": 10.0, "600001": 10.0},
            cfg=_cfg(top_k=1),
            as_of="2026-03-10",
        )
        self.assertEqual(out["sells"], [])
        self.assertEqual(out["holds"], [])
        buy_codes = [b["stock_code"] for b in out["buys"]]
        self.assertEqual(buy_codes, ["600001"])

    def test_cash_floor_skips_buy(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [{"stock_code": "600000", "y_oo_fuse": 2.0, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=500_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
        )
        self.assertEqual(out["buys"], [])
        self.assertTrue(
            any("地板" in str(s.get("reason") or "") for s in out["skips"])
        )
        self.assertEqual(out["skips"][0].get("side"), "buy")
        self.assertEqual(out["skips"][0].get("action"), "skip")

    def test_enter_skip_is_logged_on_plan(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "y_oo": -1.0,
                "y_oc": -1.0,
                "y_hl": -0.4,
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(fuse_enter=0.001, cash_floor=0.0),
        )
        self.assertEqual(out["buys"], [])
        self.assertTrue(
            any("fuse" in str(s.get("reason") or "") for s in out["skips"]),
            out["skips"],
        )

    def test_zero_floor_skips_when_cash_short(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [{"stock_code": "600000", "y_oo_fuse": 2.0, "y_on": 0.0}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=500,
            prices={"600000": 10.0},
            cfg=_cfg(cash_floor=0.0),
        )
        self.assertEqual(out["buys"], [])
        self.assertTrue(
            any("现金不足" in str(s.get("reason") or "") for s in out["skips"])
        )

    def test_clips_buy_shares_when_cash_short_after_exit(self):
        """清仓进账后仍不够整手：缩到整百买入，不跳过。"""
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        held = {
            "stock_code": "601606",
            "stock_name": "长城军工",
            "shares": 2000,
            "lots": [
                {
                    "shares": 2000,
                    "bought_at": "2026-09-04T09:30:00.000",
                    "bought_date": "2026-09-04",
                }
            ],
        }
        scored = [
            {"stock_code": "601606", "y_oo_fuse": 0.2},
            {"stock_code": "600183", "y_oo_fuse": 3.0, "y_tau": 3.0, "y_hl": 1.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[held],
            cash=131_000.0,
            prices={"601606": 34.28, "600183": 150.0},
            cfg=_cfg(cash_floor=0.0, lot_base_amount=300000, lot_strong_amount=300000, fuse_enter=0.012, fuse_strong=0.018),
            as_of="2026-09-07",
        )
        self.assertEqual(len(out["sells"]), 1)
        self.assertEqual(out["sells"][0]["stock_code"], "601606")
        buys = [b for b in out["buys"] if b.get("stock_code") == "600183"]
        self.assertEqual(len(buys), 1, out)
        self.assertEqual(float(buys[0]["shares"]), 1300)
        self.assertEqual(buys[0].get("lot_kind"), "clipped")
        self.assertIn("现金不够2000", buys[0].get("reason") or "")
        self.assertFalse(
            any(
                s.get("stock_code") == "600183" and "现金不足" in str(s.get("reason") or "")
                for s in out["skips"]
            )
        )

    def test_oos_blocks_new_buys(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {
                "stock_code": "600000",
                "y_oo_fuse": 3.0,
                "y_on": 0.0,
                "oos_failed": True,
                "return_model_source": "oos_failed_heuristic",
            }
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(),
        )
        self.assertEqual(out["buys"], [])
        self.assertTrue(any("OOS" in str(s.get("reason") or "") for s in out["skips"]))

    def test_pool_cap_allows_more_than_paper_max_positions(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        n = 25
        scored = [
            {"stock_code": f"{600000 + i}", "y_oo_fuse": 1.5, "y_on": 0.0} for i in range(n)
        ]
        prices = {f"{600000 + i}": 10.0 for i in range(n)}
        capped = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=2_000_000,
            prices=prices,
            cfg=_cfg(top_k=20),
        )
        full = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=2_000_000,
            prices=prices,
            cfg=_cfg(top_k=n),
        )
        self.assertEqual(len(capped["buys"]), 20)
        self.assertEqual(len(full["buys"]), n)

    def test_holdings_mv_cap_skips_buy_that_would_exceed(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [
            {"stock_code": "600000", "y_oo_fuse": 1.2, "y_on": 0.0},
            {"stock_code": "600001", "y_oo_fuse": 1.2, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[],
            cash=1_000_000,
            prices={"600000": 200.0, "600001": 200.0},
            cfg=_cfg(holdings_mv_cap=50_000, lot_base_amount=40000, lot_strong_amount=40000),
        )
        self.assertEqual(len(out["buys"]), 1)
        self.assertTrue(
            any("持仓市值将超过上限" in str(s.get("reason") or "") for s in out["skips"])
        )

    def test_stock_mv_cap_skips_add_over_strong_120pct(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        # 已持 2 万；入场再买 1 万 → 3 万 > 强档 2 万×120%=2.4 万 → 跳过
        scored = [
            {"stock_code": "600000", "stock_name": "重仓", "y_oo_fuse": 1.2, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[{"stock_code": "600000", "stock_name": "重仓", "shares": 200}],
            cash=1_000_000,
            prices={"600000": 100.0},
            cfg=_cfg(
                cash_floor=0.0,
                lot_base_amount=10000,
                lot_strong_amount=20000,
            ),
        )
        self.assertEqual(out["buys"], [])
        self.assertAlmostEqual(float(out.get("stock_mv_cap") or 0), 24_000.0)
        skips = [s for s in out.get("skips") or [] if s.get("stock_code") == "600000"]
        self.assertTrue(skips)
        self.assertIn("单票市值将超过强档", str(skips[0].get("reason") or ""))

    def test_stock_mv_cap_allows_add_under_strong_120pct(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        # 已持 1 万；再买 1 万 → 2 万 ≤ 2.4 万 → 可加
        scored = [
            {"stock_code": "600000", "stock_name": "轻仓", "y_oo_fuse": 1.2, "y_on": 0.0},
        ]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=[{"stock_code": "600000", "stock_name": "轻仓", "shares": 100}],
            cash=1_000_000,
            prices={"600000": 100.0},
            cfg=_cfg(
                cash_floor=0.0,
                lot_base_amount=10000,
                lot_strong_amount=20000,
            ),
        )
        self.assertEqual(len(out["buys"]), 1)
        self.assertEqual(out["buys"][0]["action"], "add")
        self.assertEqual(float(out["buys"][0]["shares"]), 100)

    def test_t0_open_leg_skips_exit(self):
        from core.paper.rebalance.rank_lots import plan_rank_lot_day

        scored = [{"stock_code": "600000", "y_oo_fuse": -1.0, "y_on": 0.0}]
        holdings = [{"stock_code": "600000", "stock_name": "测", "shares": 200}]
        out = plan_rank_lot_day(
            scored=scored,
            holdings=holdings,
            cash=1_000_000,
            prices={"600000": 10.0},
            cfg=_cfg(t0_sell_blocks={"600000": "未平做 T 腿"}),
        )
        self.assertEqual(out["sells"], [])
        self.assertTrue(
            any("未平做 T 腿" in str(s.get("reason") or "") for s in out["skips"])
        )
        self.assertFalse(any(h.get("action") == "hold" for h in out["holds"]))

class TestGetRankLotCfg(unittest.TestCase):
    def test_live_top_k_is_watching_pool(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg
        from core.watching.store import WATCHING_MAX_SIZE

        cfg = get_rank_lot_cfg({"rules": {"max_positions": 20}})
        self.assertEqual(cfg["top_k"], WATCHING_MAX_SIZE)
        self.assertAlmostEqual(float(cfg["holdings_mv_cap"]), 150_000.0)
        # 单票帽 = 强档6万×120% = 7.2 万（高阈已退役）
        self.assertAlmostEqual(float(cfg["stock_mv_cap"]), 72_000.0)

    def test_live_ignores_stored_cash_floor(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg

        cfg = get_rank_lot_cfg(
            {
                "initial_cash": 198_854.75,
                "cash": 175_479.6,
                "holdings": [
                    {"stock_code": "600150", "shares": 400, "cost": 37.82}
                ],
                "rules": {
                    "execution": {
                        "rebalance_timing": {
                            "rank_lots": {"cash_floor": 500_000.0}
                        }
                    }
                },
            }
        )
        self.assertEqual(float(cfg["cash_floor"]), 0.0)
        self.assertNotIn("cash_floor_scaled", cfg)
        self.assertNotIn("cash_floor_configured", cfg)

    def test_live_cash_floor_is_zero(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg

        cfg = get_rank_lot_cfg({"initial_cash": 1_000_000, "cash": 1_000_000})
        self.assertEqual(float(cfg["cash_floor"]), 0.0)

    def test_explicit_top_k_can_cover_watching_pool(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg
        from core.watching.store import WATCHING_MAX_SIZE

        cfg = get_rank_lot_cfg({"rules": {"max_positions": 20}}, top_k=100)
        self.assertEqual(cfg["top_k"], 100)
        cfg_full = get_rank_lot_cfg(None, top_k=WATCHING_MAX_SIZE)
        self.assertEqual(cfg_full["top_k"], WATCHING_MAX_SIZE)

    def test_live_reads_saved_lot_sizes(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg

        cfg = get_rank_lot_cfg(
            {
                "rules": {
                    "execution": {
                        "rebalance_timing": {
                            "rank_lots": {"lot_base_amount": 30000, "lot_strong_amount": 50000}
                        }
                    }
                }
            }
        )
        self.assertEqual(int(cfg["lot_base_amount"]), 30000)
        self.assertEqual(int(cfg["lot_strong_amount"]), 50000)

    def test_live_lot_default_is_50000_60000(self):
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg

        cfg = get_rank_lot_cfg({"initial_cash": 1_000_000, "cash": 1_000_000})
        self.assertEqual(int(cfg["lot_base_amount"]), 50000)
        self.assertEqual(int(cfg["lot_strong_amount"]), 60000)

class TestYTauOf(unittest.TestCase):
    def test_reads_y_τc_not_y_tau(self):
        from core.paper.rebalance.rank_lots import y_tau_of

        self.assertEqual(y_tau_of({"y_tau": 0.4, "y_τc": 0.9}), 0.9)
        self.assertEqual(y_tau_of({"y_τc": 0.9}), 0.9)
        self.assertIsNone(y_tau_of({"predicted_score_tau": 0.9}))
        self.assertIsNone(y_tau_of({"score_rem": 0.3}))
        self.assertIsNone(y_tau_of({}))

class TestEnterGates(unittest.TestCase):
    def _item(self, **extra):
        row = {
            "predicted_score": 2.0,
            "y_tau": 1.0,
            "y_hl": 1.0,
        }
        row.update(extra)
        return row

    def _cfg(self, **extra):
        base = {
            "fuse_enter": 0.001,
        }
        base.update(extra)
        return base

    def test_fuse_enter_threshold(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        item = self._item()
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                item,
                self._cfg(fuse_enter=0.01),
                rs=0.015,
            )
        )
        skip = rank_lot_enter_skip_reason(
            item,
            self._cfg(fuse_enter=0.02),
            rs=0.015,
        )
        self.assertIsNotNone(skip)
        self.assertIn("fuse", skip)

    def test_legacy_alt_keys_ignored(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        # 旧门槛2 键不再参与 OR：只看 fuse_enter
        skip = rank_lot_enter_skip_reason(
            self._item(),
            self._cfg(fuse_enter=0.02),
            rs=0.015,
        )
        self.assertIsNotNone(skip)
        self.assertIn("fuse", skip)

    def test_y_oo_enter_ignored(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(predicted_score=0.05),
                self._cfg(y_oo_enter=0.1, y_oo_enter_alt=0.1, y_oc_enter=0.1),
                rs=0.02,
            )
        )

    def test_y_oo_gt0_blocks_when_enabled(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        # y_*>0：任一现有头 ≤0 即拦；旧 y_τc_gt0=True 并入同闸
        skip_oo = rank_lot_enter_skip_reason(
            self._item(predicted_score=-0.05, y_tau=1.0),
            self._cfg(y_oo_gt0=True),
            rs=0.02,
        )
        self.assertIsNotNone(skip_oo)
        self.assertIn("y_oo", skip_oo)
        skip_oc = rank_lot_enter_skip_reason(
            self._item(predicted_score=2.0, y_τc=-0.05),
            self._cfg(y_τc_gt0=True),
            rs=0.02,
        )
        self.assertIsNotNone(skip_oc)
        self.assertIn("y_τc", skip_oc)
        skip_rank = rank_lot_enter_skip_reason(
            self._item(
                predicted_score=2.0,
                y_tau=1.0,
                y_oo_rank_score=-0.1,
                y_tc_rank_score=0.4,
            ),
            self._cfg(y_oo_gt0=True),
            rs=0.02,
        )
        self.assertIsNone(skip_rank)
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(
                    predicted_score=2.0,
                    y_tau=1.0,
                    y_oo_rank_score=0.4,
                    y_tc_rank_score=0.4,
                ),
                self._cfg(y_oo_gt0=True),
                rs=0.02,
            )
        )

    def test_y_oo_gt0_off_ignores_sign(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(predicted_score=-0.05, y_tau=-0.05),
                self._cfg(y_oo_gt0=False, y_τc_gt0=False),
                rs=0.02,
            )
        )

    def test_missing_y_oo_does_not_block_when_gt0_on(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        self.assertIsNone(
            rank_lot_enter_skip_reason(
                {"y_tau": 1.0, "y_hl": 1.0},
                self._cfg(y_oo_gt0=True),
                rs=0.02,
            )
        )

    def test_missing_y_oo_does_not_block(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        self.assertIsNone(
            rank_lot_enter_skip_reason(
                {"y_tau": 1.0, "y_hl": 1.0},
                self._cfg(y_oo_enter=0.1),
                rs=0.02,
            )
        )

    def test_y_hl_sign_does_not_block(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        item = self._item(y_hl=-5.0)
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                item,
                self._cfg(),
                rs=0.02,
            )
        )

    def test_oo_rank_max_blocks_when_not_inside(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        cfg = self._cfg(oo_rank_max=6, fuse_strong=0.05)
        skip = rank_lot_enter_skip_reason(
            self._item(y_oo_rank=7, y_tc_rank=3),
            cfg,
            rs=0.02,
        )
        self.assertIsNotNone(skip)
        self.assertIn("须≤6", skip or "")
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=5, y_tc_rank=3),
                cfg,
                rs=0.02,
            )
        )

    def test_oo_rank_max_uses_worse_head(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        cfg = self._cfg(oo_rank_max=6, fuse_strong=0.05)
        skip = rank_lot_enter_skip_reason(
            self._item(y_oo_rank=8, y_tc_rank=2),
            cfg,
            rs=0.02,
        )
        self.assertIsNotNone(skip)
        self.assertIn("oo_rank", skip or "")
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=5, y_tc_rank=2),
                cfg,
                rs=0.02,
            )
        )
        # 只来一头：看这一头
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=5),
                cfg,
                rs=0.02,
            )
        )
        self.assertIsNotNone(
            rank_lot_enter_skip_reason(
                self._item(y_tc_rank=7),
                cfg,
                rs=0.02,
            )
        )
        cfg_tc = self._cfg(
            oo_rank_max=6,
            fuse_strong=0.05,
        )
        self.assertIsNotNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=8, y_tc_rank=1, y_tc_rank_score=0.9),
                cfg_tc,
                rs=0.02,
            )
        )

    def test_oo_rank_both_missing_does_not_block(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(),
                self._cfg(oo_rank_max=6, fuse_strong=0.05),
                rs=0.02,
            )
        )

    def test_oo_rank_null_disables_gate(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        cfg = self._cfg(oo_rank_max=None, fuse_strong=0.05)
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=40, y_tc_rank=40),
                cfg,
                rs=0.02,
            )
        )

    def test_oo_rank_blank_strings_disable_gate(self):
        from core.paper.rebalance.rank_lots import (
            oo_rank_max_from_cfg,
            rank_lot_enter_skip_reason,
        )

        for raw in ("", "  ", "null", "None", "NaN", "undefined"):
            self.assertIsNone(
                oo_rank_max_from_cfg({"oo_rank_max": raw}),
                msg=repr(raw),
            )
            self.assertIsNone(
                rank_lot_enter_skip_reason(
                    self._item(y_oo_rank=40, y_tc_rank=40),
                    self._cfg(oo_rank_max=raw, fuse_strong=0.05),
                    rs=0.02,
                ),
                msg=repr(raw),
            )

    def test_oo_rank_skip_ignores_nonfinite_thr(self):
        from core.paper.rebalance.rank_lots import _rank_pos_skip

        item = self._item(y_oo_rank=40, y_tc_rank=40)
        self.assertIsNone(_rank_pos_skip(item, None))
        self.assertIsNone(_rank_pos_skip(item, float("nan")))

    def test_high_gate_retired_no_longer_rescues(self):
        """旧高阈键已退役：fuse_high 不能再救 rank 门槛。"""
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        item = self._item(
            y_oo_rank=8,
            y_tc_rank=8,
            predicted_score=1.0,
        )
        cfg = self._cfg(
            fuse_enter=0.002,
            fuse_strong=0.003,
            oo_rank_max=6,
            oo_rank_strong_max=6,
            fuse_high=0.01,
            oo_tc_score_high_min=0.05,
            lot_high_amount=100000,
            y_oo_gt0=False,
            y_τc_gt0=False,
        )
        self.assertIsNotNone(rank_lot_enter_skip_reason(item, cfg, rs=0.012))

    def test_y_oo_gt0_still_blocks(self):
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        item = self._item(
            predicted_score=-0.283,
            y_τc=3.56,
            y_oo_rank_score=0.38,
            y_tc_rank_score=0.36,
        )
        cfg = self._cfg(
            fuse_enter=0.001,
            fuse_strong=0.002,
            y_oo_gt0=True,
            y_τc_gt0=True,
        )
        skip = rank_lot_enter_skip_reason(item, cfg, rs=0.01254)
        self.assertIsNotNone(skip)
        self.assertIn("y_oo", skip or "")
        cfg_off = dict(cfg, y_oo_gt0=False, y_τc_gt0=False)
        self.assertIsNone(rank_lot_enter_skip_reason(item, cfg_off, rs=0.01254))

    def test_legacy_y_τc_gt0_merges_into_y_star(self):
        """旧单头 y_τc_gt0 并入 y_*>0，仍拦负 ŷ_τc。"""
        from core.paper.rebalance.rank_lots import rank_lot_enter_skip_reason

        item = self._item(
            predicted_score=1.2,
            y_τc=-0.05,
            y_oo_rank_score=0.4,
            y_tc_rank_score=0.4,
        )
        cfg = self._cfg(
            fuse_enter=0.001,
            y_oo_gt0=False,
            y_τc_gt0=True,
        )
        skip = rank_lot_enter_skip_reason(item, cfg, rs=0.015)
        self.assertIsNotNone(skip)
        self.assertIn("y_τc", skip or "")


    def test_fuse_strong_uses_strong_score_gate(self):
        from core.paper.rebalance.rank_lots import (
            rank_lot_enter_skip_reason,
            rank_lot_strong_tier_met,
        )

        item = self._item(y_oo_rank=8, y_tc_rank=8)
        cfg = self._cfg(
            oo_rank_max=6,
            oo_rank_strong_max=12,
            fuse_strong=0.01,
        )
        # 过强档：fuse+名次同档 ≤12 → 放行
        self.assertIsNone(rank_lot_enter_skip_reason(item, cfg, rs=0.02))
        self.assertTrue(rank_lot_strong_tier_met(item, cfg, rs=0.02))
        # 显式关掉强档名次
        open_cfg = dict(cfg, oo_rank_strong_max=None)
        self.assertIsNone(
            rank_lot_enter_skip_reason(
                self._item(y_oo_rank=40, y_tc_rank=40),
                open_cfg,
                rs=0.02,
            )
        )
        # 等于强档仍看入场名次（须 > fuse_strong）
        skip_eq = rank_lot_enter_skip_reason(item, cfg, rs=0.01)
        self.assertIsNotNone(skip_eq)
        self.assertIn("须≤6", skip_eq or "")
        self.assertFalse(rank_lot_strong_tier_met(item, cfg, rs=0.01))
        # 未过强档仍拦；y_oo>0 不因强档放行
        skip_base = rank_lot_enter_skip_reason(
            self._item(predicted_score=-0.05, y_oo_rank=1, y_tc_rank=1),
            self._cfg(oo_rank_max=6, fuse_strong=0.01, y_oo_gt0=True),
            rs=0.02,
        )
        self.assertIsNotNone(skip_base)
        self.assertIn("y_oo", skip_base or "")

    def test_strong_tier_falls_back_to_enter_rank(self):
        """强档 fuse+名次不过 → 再验入场；宽入场/严强档可退入场档。"""
        from core.paper.rebalance.rank_lots import (
            rank_lot_enter_skip_reason,
            rank_lot_strong_tier_met,
        )

        item = self._item(y_oo_rank=7, y_tc_rank=3)
        cfg = self._cfg(
            fuse_enter=0.001,
            fuse_strong=0.001,  # 双档 fuse 塌缩也仍可退入场名次
            oo_rank_max=10,
            oo_rank_strong_max=6,
        )
        self.assertFalse(rank_lot_strong_tier_met(item, cfg, rs=0.0033))
        self.assertIsNone(rank_lot_enter_skip_reason(item, cfg, rs=0.0033))
        # 入场名次也不过 → 跳过（原因写最终入场闸）
        skip = rank_lot_enter_skip_reason(
            self._item(y_oo_rank=12, y_tc_rank=2),
            cfg,
            rs=0.0059,
        )
        self.assertIsNotNone(skip)
        self.assertIn("须≤10", skip or "")
        # 强档 fuse+名次都过 → 强档档
        strong_item = self._item(y_oo_rank=4, y_tc_rank=2)
        self.assertTrue(rank_lot_strong_tier_met(strong_item, cfg, rs=0.008))
        self.assertIsNone(rank_lot_enter_skip_reason(strong_item, cfg, rs=0.008))


# --- from test_path_matrix.py ---
class TestPathMatrix(unittest.TestCase):
    def _cfg(self, **kwargs):
        from core.paper.rebalance.path_matrix import get_path_matrix_cfg

        base = {
            "enabled": True,
            "mode": "rank_lots",
        }
        base.update(kwargs)
        return get_path_matrix_cfg({"path_matrix": base})

    def test_fuse_pct(self):
        from core.signal.yhat_windows import fuse_pct

        self.assertAlmostEqual(fuse_pct(1.0, 3.0, w_left=0.5, w_right=0.5), 2.0)
        self.assertAlmostEqual(fuse_pct(1.0, None), 1.0)
        self.assertIsNone(fuse_pct(None, None))

    def test_ranking_fuses_oo_oc(self):
        from core.signal.yhat_windows import (
            invert_price_over_close,
            residual_pct,
            y_oo_fuse_pct,
        )

        item = {"predicted_score": 2.0, "y_τc": 1.0}
        self.assertAlmostEqual(y_oo_fuse_pct(item), 1.5)
        self.assertAlmostEqual(y_oo_fuse_pct(item), 1.5)  # y_oo_fuse
        self.assertAlmostEqual(invert_price_over_close(1.0), round((1.0 / 1.01 - 1.0) * 100.0, 10))
        item_r = {"y_τc": 1.0, "y_tau": 2.0, "ret_open_to_tau": 0.0}
        self.assertAlmostEqual(residual_pct(item_r), 1.0)
        from core.signal.yhat_windows import t0_residual_pct

        self.assertIsNone(t0_residual_pct({"y_tau": 2.0}))
        self.assertAlmostEqual(t0_residual_pct(item_r), 1.0)

    def test_reads_rank_lots_key_first(self):
        from core.paper.rebalance.path_matrix import get_path_matrix_cfg

        cfg = get_path_matrix_cfg(
            {
                "rank_lots": {"fuse_enter": 0.02, "fusion_w_oo": 0.6, "fusion_w_oc": 0.4},
                "path_matrix": {"fuse_enter": 0.012, "fusion_w_oo": 0.4},
            }
        )
        self.assertAlmostEqual(cfg["fuse_enter"], 0.02)
        self.assertAlmostEqual(cfg["fuse_enter"], 0.02)
        self.assertAlmostEqual(cfg["fusion_w_oo"], 0.6)
        self.assertEqual(cfg["mode"], "rank_lots")

    def test_rank_weight_defaults_and_high_gate_retired(self):
        from core.paper.rebalance.path_matrix import get_path_matrix_cfg

        cfg = get_path_matrix_cfg({"rank_lots": {}})
        self.assertNotIn("fusion_w_oo_rank", cfg)
        self.assertNotIn("fusion_w_tc_rank", cfg)
        self.assertNotIn("fuse_high", cfg)
        self.assertNotIn("lot_high_amount", cfg)
        self.assertNotIn("oo_tc_score_high_min", cfg)
        self.assertFalse(cfg["sentiment_gate_enabled"])
        # 旧盘 True 读盘恒关；旧高阈键读盘丢掉
        cfg_on = get_path_matrix_cfg(
            {
                "rank_lots": {
                    "sentiment_gate_enabled": True,
                    "fuse_high": 0.02,
                    "lot_high_amount": 120000,
                    "oo_tc_score_high_min": 0.25,
                }
            }
        )
        self.assertFalse(cfg_on["sentiment_gate_enabled"])
        self.assertNotIn("fuse_high", cfg_on)
        self.assertNotIn("lot_high_amount", cfg_on)
        self.assertNotIn("oo_tc_score_high_min", cfg_on)

    def test_execution_default_has_rank_lots(self):
        from core.execution import DEFAULT_REBALANCE_TIMING

        lots = DEFAULT_REBALANCE_TIMING.get("rank_lots") or {}
        self.assertIn("enabled", lots)
        self.assertTrue(lots["enabled"])
        self.assertEqual(lots.get("mode"), "rank_lots")
        self.assertIn("fuse_enter", lots)
        self.assertIn("fuse_enter", lots)
        self.assertIn("cash_floor", lots)
        self.assertAlmostEqual(float(lots.get("cash_floor")), 0.0)
        self.assertNotIn("y_on_alpha", lots)
        self.assertNotIn("fusion_w_trade", lots)
        self.assertNotIn("fusion_w_nowcast", lots)
        self.assertAlmostEqual(float(lots.get("fuse_enter")), 0.001)
        self.assertAlmostEqual(float(lots.get("fuse_strong")), 0.001)
        self.assertNotIn("fuse_high", lots)
        self.assertNotIn("rank_exit", lots)
        self.assertNotIn("lot_reduce", lots)
        self.assertAlmostEqual(float(lots.get("holdings_mv_cap")), 150000.0)
        self.assertNotIn("y_oo_enter", lots)
        self.assertNotIn("y_oc_enter", lots)
        self.assertNotIn("y_hl_enter", lots)
        self.assertNotIn("y_hl_gt0", lots)
        self.assertFalse(lots.get("y_oo_gt0"))
        self.assertNotIn("y_τc_gt0", lots)
        self.assertEqual(int(lots.get("oo_rank_max")), 10)
        self.assertEqual(int(lots.get("oo_rank_strong_max")), 6)
        self.assertNotIn("oo_tc_score_min", lots)
        self.assertNotIn("oo_tc_score_strong_min", lots)
        self.assertNotIn("oo_tc_score_high_min", lots)
        self.assertNotIn("fusion_w_oo_rank", lots)
        self.assertNotIn("fusion_w_tc_rank", lots)
        self.assertNotIn("oo_rank_high_max", lots)
        self.assertNotIn("oo_rank_top_frac", lots)
        self.assertEqual(lots.get("fill_clock"), "09:30")
        self.assertEqual(int(lots.get("lot_base_amount") or 0), 50000)
        self.assertEqual(int(lots.get("lot_strong_amount") or 0), 60000)
        self.assertNotIn("lot_high_amount", lots)
        self.assertFalse(lots.get("sentiment_gate_enabled"))
        # 旧键仍与 rank_lots 同结构，读盘兼容
        pm = DEFAULT_REBALANCE_TIMING.get("path_matrix") or {}
        self.assertEqual(pm.get("mode"), "rank_lots")
        self.assertAlmostEqual(float(pm.get("holdings_mv_cap")), 150000.0)
        self.assertEqual(int(pm.get("lot_base_amount") or 0), 50000)
        self.assertEqual(int(pm.get("lot_strong_amount") or 0), 60000)
        self.assertNotIn("lot_high_amount", pm)
        self.assertNotIn("fuse_high", pm)
        self.assertEqual(int(pm.get("oo_rank_max")), 10)
        self.assertEqual(int(pm.get("oo_rank_strong_max")), 6)
        self.assertNotIn("fusion_w_oo_rank", pm)
        self.assertNotIn("oo_tc_score_min", pm)
        self.assertNotIn("oo_rank_high_max", pm)
        self.assertNotIn("oo_rank_top_frac", pm)
        self.assertFalse(pm.get("sentiment_gate_enabled"))

    def test_save_rules_persists_rank_fusion_weights(self):
        """rank 权重须进校验白名单并落盘；旧高阈键丢弃。"""
        from core.execution import apply_execution_patch_to_paper, validate_execution_patch

        patch = {
            "rebalance_timing": {
                "rank_lots": {
                    "fuse_enter": 0.002,
                    "fuse_strong": 0.003,
                    "fusion_w_oo_rank": 0.7,
                    "fusion_w_tc_rank": 0.3,
                    "fuse_high": 0.015,
                    "oo_tc_score_high_min": 0.25,
                    "lot_high_amount": 120000,
                    "lot_base_amount": 50000,
                    "lot_strong_amount": 100000,
                }
            }
        }
        ok, norm, errs = validate_execution_patch(patch)
        self.assertTrue(ok, errs)
        saved = (norm.get("rebalance_timing") or {}).get("rank_lots") or {}
        self.assertNotIn("fusion_w_oo_rank", saved)
        self.assertNotIn("fusion_w_tc_rank", saved)
        self.assertNotIn("fuse_high", saved)
        self.assertNotIn("oo_tc_score_high_min", saved)
        self.assertNotIn("lot_high_amount", saved)

        paper = {
            "rules": {
                "execution": {
                    "rebalance_timing": {
                        "rank_lots": {
                            "fuse_enter": 0.002,
                            "fuse_strong": 0.003,
                            "lot_base_amount": 50000,
                            "lot_strong_amount": 100000,
                        }
                    }
                }
            }
        }
        applied = apply_execution_patch_to_paper(paper, patch)
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertNotIn("fusion_w_oo_rank", lots)
        self.assertNotIn("fusion_w_tc_rank", lots)
        self.assertNotIn("fuse_high", lots)
        self.assertNotIn("oo_tc_score_high_min", lots)
        self.assertNotIn("lot_high_amount", lots)

    def test_save_rules_persists_oo_rank_max(self):
        from core.execution import apply_execution_patch_to_paper, validate_execution_patch

        ok, norm, errs = validate_execution_patch(
            {"rebalance_timing": {"rank_lots": {"oo_rank_max": 8}}}
        )
        self.assertTrue(ok, errs)
        saved = (norm.get("rebalance_timing") or {}).get("rank_lots") or {}
        self.assertEqual(int(saved.get("oo_rank_max") or 0), 8)
        self.assertNotIn("oo_tc_score_min", saved)
        self.assertNotIn("oo_rank_top_frac", saved)

        paper = {"rules": {}}
        applied = apply_execution_patch_to_paper(
            paper,
            {"rebalance_timing": {"rank_lots": {"oo_rank_max": 8}}},
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertEqual(int(lots.get("oo_rank_max") or 0), 8)
        self.assertNotIn("oo_tc_score_min", lots)

        cleared = apply_execution_patch_to_paper(
            paper,
            {"rebalance_timing": {"rank_lots": {"oo_rank_max": None}}},
        )
        self.assertTrue(cleared.get("ok"), cleared)
        lots2 = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertIsNone(lots2.get("oo_rank_max"))

        # 显式 null=关须能盖过默认 10，否则 UI 保存关闸后回读又变回 10
        from core.execution import resolve_effective_execution

        bundle = resolve_effective_execution(
            strategy="short_conservative",
            paper=paper,
            channel="paper",
        )
        eff = ((bundle.get("rebalance_timing") or {}).get("rank_lots") or {})
        self.assertIsNone(eff.get("oo_rank_max"))
        self.assertIn("oo_rank_max", eff)

    def test_save_rules_strips_retired_high_gate_keys(self):
        """旧高阈键保存后须从生效配置剔除。"""
        from core.execution import apply_execution_patch_to_paper, validate_execution_patch
        from core.paper.rebalance.path_matrix import get_path_matrix_cfg

        cfg = get_path_matrix_cfg(
            {
                "rank_lots": {
                    "fuse_high": 0.01,
                    "oo_tc_score_high_min": None,
                    "lot_high_amount": 100000,
                }
            }
        )
        self.assertNotIn("fuse_high", cfg)
        self.assertNotIn("oo_tc_score_high_min", cfg)
        self.assertNotIn("lot_high_amount", cfg)

        ok, norm, errs = validate_execution_patch(
            {
                "rebalance_timing": {
                    "rank_lots": {
                        "fuse_high": 0.01,
                        "oo_tc_score_high_min": None,
                        "lot_high_amount": 100000,
                        "fusion_w_oo_rank": 0.55,
                        "fusion_w_tc_rank": 0.45,
                    }
                }
            }
        )
        self.assertTrue(ok, errs)
        saved = (norm.get("rebalance_timing") or {}).get("rank_lots") or {}
        self.assertNotIn("fuse_high", saved)
        self.assertNotIn("oo_tc_score_high_min", saved)
        self.assertNotIn("lot_high_amount", saved)
        self.assertNotIn("fusion_w_oo_rank", saved)

        paper = {"rules": {}}
        applied = apply_execution_patch_to_paper(
            paper,
            {
                "rebalance_timing": {
                    "rank_lots": {
                        "fuse_high": 0.01,
                        "oo_tc_score_high_min": None,
                        "fusion_w_oo_rank": 0.55,
                        "fusion_w_tc_rank": 0.45,
                    }
                }
            },
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertNotIn("fuse_high", lots)
        self.assertNotIn("oo_tc_score_high_min", lots)
        self.assertNotIn("fusion_w_oo_rank", lots)

    def test_resolve_prefers_rank_lots_null_over_path_matrix(self):
        """rank_lots 显式 null 须盖过 path_matrix 残留默认/旧值。"""
        from core.execution import resolve_effective_execution

        paper = {
            "strategy_id": "short_conservative",
            "rules": {
                "execution": {
                    "rebalance_timing": {
                        "path_matrix": {"oo_rank_max": 6},
                        "rank_lots": {"oo_rank_max": None},
                    }
                }
            },
        }
        bundle = resolve_effective_execution(
            strategy="short_conservative",
            paper=paper,
            channel="paper",
        )
        timing = bundle.get("rebalance_timing") or {}
        rl = timing.get("rank_lots") or {}
        pm = timing.get("path_matrix") or {}
        self.assertIsNone(rl.get("oo_rank_max"))
        self.assertIsNone(pm.get("oo_rank_max"))
        self.assertEqual(rl, pm)
        self.assertIn("oo_rank_max", rl)
        self.assertNotIn("oo_tc_score_min", rl)

    def test_save_rules_keeps_rank_max_and_drops_score_gate(self):
        """名次门槛落盘；旧分数闸与 top_frac 丢掉。"""
        from core.execution import apply_execution_patch_to_paper, validate_execution_patch

        ok, norm, errs = validate_execution_patch(
            {
                "rebalance_timing": {
                    "rank_lots": {
                        "oo_tc_score_min": 0.3,
                        "oo_rank_top_frac": 0.5,
                        "oo_rank_max": 10,
                    }
                }
            }
        )
        self.assertTrue(ok, errs)
        saved = (norm.get("rebalance_timing") or {}).get("rank_lots") or {}
        self.assertNotIn("oo_rank_top_frac", saved)
        self.assertNotIn("oo_tc_score_min", saved)
        self.assertEqual(int(saved.get("oo_rank_max") or 0), 10)

        paper = {
            "rules": {
                "execution": {
                    "rebalance_timing": {
                        "rank_lots": {
                            "fuse_enter": 0.001,
                            "oo_rank_max": 6,
                            "oo_rank_high_max": 100,
                        }
                    }
                }
            }
        }
        applied = apply_execution_patch_to_paper(
            paper,
            {"rebalance_timing": {"rank_lots": {"oo_tc_score_min": 0.35}}},
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertNotIn("oo_tc_score_min", lots)
        self.assertEqual(int(lots.get("oo_rank_max") or 0), 6)
        self.assertNotIn("oo_rank_high_max", lots)
        self.assertNotIn("oo_rank_top_frac", lots)

    def test_fill_clock_passthrough(self):
        cfg = self._cfg(fill_clock="09:40")
        self.assertEqual(cfg["fill_clock"], "09:40")
        cfg_bad = self._cfg(fill_clock="11:00")
        self.assertEqual(cfg_bad["fill_clock"], "09:30")

    def test_lot_amounts_passthrough(self):
        cfg = self._cfg(lot_base_amount=30000, lot_strong_amount=50000)
        self.assertEqual(cfg["lot_base_amount"], 30000)
        self.assertEqual(cfg["lot_strong_amount"], 50000)
        cfg_clip = self._cfg(lot_base_amount=350, lot_strong_amount=80)
        self.assertEqual(cfg_clip["lot_base_amount"], 1000)
        self.assertEqual(cfg_clip["lot_strong_amount"], 1000)
        cfg0 = self._cfg()
        self.assertEqual(cfg0["lot_base_amount"], 50000)
        self.assertEqual(cfg0["lot_strong_amount"], 60000)

    def test_old_y_on_alpha_is_dropped(self):
        cfg = self._cfg(y_on_alpha=0.4)
        self.assertNotIn("y_on_alpha", cfg)

    def test_legacy_rank_thresholds_coerced_to_net(self):
        cfg = self._cfg(fuse_enter=1.01, fuse_strong=1.02)
        self.assertAlmostEqual(cfg["fuse_enter"], 0.01)
        self.assertAlmostEqual(cfg["fuse_strong"], 0.02)
        self.assertAlmostEqual(cfg["fuse_enter"], 0.01)
        self.assertAlmostEqual(cfg["fuse_strong"], 0.02)
        cfg0 = self._cfg(fuse_enter=0.01, fuse_strong=0.20)
        self.assertAlmostEqual(cfg0["fuse_enter"], 0.01)
        self.assertAlmostEqual(cfg0["fuse_enter"], 0.01)
        self.assertAlmostEqual(cfg0["fuse_strong"], 0.02)

    def test_old_trade_weights_do_not_fill_oo_oc(self):
        cfg = self._cfg(fusion_w_trade=0.7, fusion_w_nowcast=0.3)
        self.assertAlmostEqual(cfg["fusion_w_oo"], 0.6)
        self.assertAlmostEqual(cfg["fusion_w_oc"], 0.4)
        self.assertNotIn("fusion_w_trade", cfg)
        self.assertNotIn("fusion_w_nowcast", cfg)

    def test_stale_y_oo_oc_enter_stripped(self):
        from core.execution import apply_execution_patch_to_paper
        from core.paper.rebalance.path_matrix import get_path_matrix_cfg

        gone = (
            "y_oo_enter",
            "y_oc_enter",
            "y_oo_enter_alt",
            "y_oc_enter_alt",
            "y_hl_enter",
            "y_oo_oc_enabled",
            "y_oo_oc_enter",
            "y_hl_gt0",
        )
        cfg = get_path_matrix_cfg(
            {
                "rank_lots": {
                    "y_oo_enter": 0.5,
                    "y_oc_enter": 0.5,
                    "y_oo_enter_alt": 0.4,
                    "y_oc_enter_alt": 0.4,
                    "y_hl_enter": 0.2,
                }
            }
        )
        for k in gone:
            self.assertNotIn(k, cfg)
        self.assertNotIn("y_hl_gt0", cfg)
        self.assertFalse(cfg.get("y_oo_gt0"))

        cfg_on = get_path_matrix_cfg(
            {"rank_lots": {"y_oo_oc_enabled": True, "y_oo_oc_enter": 0.3}}
        )
        self.assertFalse(cfg_on["y_oo_gt0"])
        self.assertNotIn("y_τc_gt0", cfg_on)
        self.assertNotIn("y_oo_oc_enabled", cfg_on)
        self.assertNotIn("y_oo_oc_enter", cfg_on)

        paper = {
            "rules": {
                "execution": {
                    "rebalance_timing": {
                        "rank_lots": {"y_oo_enter": 0.5, "y_oc_enter": 0.5, "y_hl_enter": 0.2},
                    }
                }
            }
        }
        applied = apply_execution_patch_to_paper(
            paper,
            {"rebalance_timing": {"rank_lots": {"y_oo_gt0": True}}},
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        for k in gone:
            self.assertNotIn(k, lots)
        self.assertNotIn("y_hl_gt0", lots)
        self.assertTrue(lots.get("y_oo_gt0"))

    def test_save_rules_persists_lot_amounts(self):
        from core.execution import apply_execution_patch_to_paper, validate_execution_patch

        ok, norm, errs = validate_execution_patch(
            {
                "rebalance_timing": {
                    "rank_lots": {"lot_base_amount": 30000, "lot_strong_amount": 50000}
                }
            }
        )
        self.assertTrue(ok, errs)
        saved = (norm.get("rebalance_timing") or {}).get("rank_lots") or {}
        self.assertEqual(int(saved.get("lot_base_amount") or 0), 30000)
        self.assertEqual(int(saved.get("lot_strong_amount") or 0), 50000)

        paper = {"rules": {}}
        applied = apply_execution_patch_to_paper(
            paper,
            {"rebalance_timing": {"rank_lots": {"lot_base_amount": 30000, "lot_strong_amount": 50000}}},
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertEqual(int(lots.get("lot_base_amount") or 0), 30000)
        self.assertEqual(int(lots.get("lot_strong_amount") or 0), 50000)

    def test_live_start_clock_patch_keeps_backtest_fill_clock(self):
        from core.execution import apply_execution_patch_to_paper

        paper = {
            "rules": {
                "execution": {
                    "rebalance_timing": {
                        "rank_lots": {
                            "fill_clock": "09:40",
                            "live_fill_clock": "09:30",
                            "fuse_enter": 0.005,
                        },
                        "path_matrix": {
                            "fill_clock": "09:40",
                            "live_fill_clock": "09:30",
                            "fuse_enter": 0.005,
                        },
                    }
                }
            }
        }
        applied = apply_execution_patch_to_paper(
            paper,
            {
                "rebalance_timing": {
                    "rank_lots": {"live_fill_clock": "09:35"},
                }
            },
            note="follow live 启动时间",
        )
        self.assertTrue(applied.get("ok"), applied)
        lots = paper["rules"]["execution"]["rebalance_timing"]["rank_lots"]
        self.assertEqual(lots.get("live_fill_clock"), "09:35")
        self.assertEqual(lots.get("fill_clock"), "09:40")
        self.assertAlmostEqual(float(lots.get("fuse_enter") or 0), 0.005)


if __name__ == "__main__":
    unittest.main()
