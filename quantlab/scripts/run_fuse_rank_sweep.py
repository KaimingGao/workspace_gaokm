"""离线扫 oo_rank_max × 买序（不入库）。"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QUANT_OFFLINE", "1")


def main() -> int:
    from core.backtest.paper_replay import backtest_paper_replay
    from core.paper.ledger import load_paper
    from core.paper.rebalance.path_matrix import get_path_matrix_cfg
    from core.research.portfolio_bars import load_portfolio_stock_bars
    from core.universe.feature_sets import load_csi300_codes
    import core.paper.rebalance.rank_lots as rank_lots

    live = dict(get_path_matrix_cfg(paper=load_paper() or {}))
    base = {
        "fuse_enter": float(live.get("fuse_enter") or 0.001),
        "fuse_strong": float(live.get("fuse_strong") or 0.002),
        "lot_base_amount": float(live.get("lot_base_amount") or 50_000),
        "lot_strong_amount": float(live.get("lot_strong_amount") or 50_000),
        "y_oo_gt0": bool(live.get("y_oo_gt0")),
        "morph_gate_enabled": bool(live.get("morph_gate_enabled")),
        "fusion_w_oo": float(live.get("fusion_w_oo") or 0.6),
        "fusion_w_oc": float(live.get("fusion_w_oc") or 0.4),
    }
    codes = [
        str(c).strip()
        for c in (load_csi300_codes(fetch=False) or [])
        if str(c).strip()
    ][:300]
    loaded, _, _ = load_portfolio_stock_bars(
        codes, lookback=100, fetch_fundamentals=False, offline_ok=True
    )
    stock_bars = {
        str(c): b
        for c, b in (loaded or {}).items()
        if isinstance(b, list) and len(b) >= 30
    }
    print(
        f"bars={len(stock_bars)} live={live.get('oo_rank_max')}/"
        f"{live.get('oo_rank_strong_max')} · 不入库",
        flush=True,
    )

    def run(rank_max: int, strong_max: int, buy_order: str) -> Dict[str, Any]:
        orig = rank_lots.combined_rank_score
        if buy_order == "fuse":
            rank_lots.combined_rank_score = lambda *_a, **_k: None  # type: ignore
        try:
            res = backtest_paper_replay(
                stock_bars,
                top_k=len(stock_bars),
                lookback=60,
                cost_model="simple_cn",
                initial_cash=200_000.0,
                cash_floor=0.0,
                fill_clock="09:30",
                include_session_day=False,
                oo_rank_max=rank_max,
                oo_rank_strong_max=strong_max,
                **base,
            )
        finally:
            rank_lots.combined_rank_score = orig  # type: ignore
        if not isinstance(res, dict):
            res = {}
        m = res.get("metrics") if isinstance(res.get("metrics"), dict) else {}
        eq = res.get("equity_curve") or []
        navs = [
            float(r["nav"])
            for r in eq
            if isinstance(r, dict) and r.get("nav") is not None
        ]
        ret = m.get("total_return_pct")
        if ret is None and len(navs) >= 2 and navs[0]:
            ret = round((navs[-1] / navs[0] - 1) * 100, 2)
        peak = navs[0] if navs else 0.0
        dd = 0.0
        for n in navs:
            peak = max(peak, n)
            if peak:
                dd = min(dd, n / peak - 1)
        dd_pct = m.get("max_drawdown_pct")
        if dd_pct is None:
            dd_pct = round(dd * 100, 2)
        trades = res.get("sim_trades") or []
        n_open = sum(
            1 for t in trades if isinstance(t, dict) and t.get("action") == "open"
        )
        return {
            "rank": f"{rank_max}/{strong_max}",
            "order": buy_order,
            "success": bool(res.get("success")),
            "error": res.get("error"),
            "ret": ret,
            "dd": dd_pct,
            "acc": m.get("accuracy_pct"),
            "trades": res.get("sim_trade_count") or len(trades),
            "opens": n_open,
        }

    grid: List[Tuple[int, int, str]] = [
        (6, 8, "rank_score"),
        (6, 8, "fuse"),
        (8, 8, "rank_score"),
        (8, 8, "fuse"),
        (10, 8, "rank_score"),
        (10, 8, "fuse"),
        (10, 10, "rank_score"),
        (10, 10, "fuse"),
        (12, 10, "rank_score"),
        (12, 10, "fuse"),
    ]
    rows: List[Dict[str, Any]] = []
    print(
        f"{'rank':8} {'order':10} {'ret%':>8} {'dd%':>8} {'acc':>7} "
        f"{'trades':>7} {'opens':>6}",
        flush=True,
    )
    for rm, sm, bo in grid:
        t0 = time.time()
        r = run(rm, sm, bo)
        rows.append(r)
        if r.get("error"):
            print(
                f"{r['rank']:8} {r['order']:10} FAIL {r.get('error')} "
                f"({time.time() - t0:.0f}s)",
                flush=True,
            )
        else:
            print(
                f"{r['rank']:8} {r['order']:10} "
                f"{str(r.get('ret')):>8} {str(r.get('dd')):>8} "
                f"{str(r.get('acc')):>7} {str(r.get('trades')):>7} "
                f"{str(r.get('opens')):>6}  ({time.time() - t0:.0f}s)",
                flush=True,
            )

    out = Path("/tmp/fuse_order_rank_sweep.json")
    out.write_text(
        json.dumps(
            {
                "note": "offline only · 不入库",
                "live": {
                    k: live.get(k)
                    for k in (
                        "fuse_enter",
                        "fuse_strong",
                        "oo_rank_max",
                        "oo_rank_strong_max",
                    )
                },
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
