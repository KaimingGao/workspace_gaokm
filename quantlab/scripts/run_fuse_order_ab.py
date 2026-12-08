"""离线 A/B：fuse 买序 / 放宽名次闸（不入库）。

对照（相对 paper.json 现网）：
  live                 — 现网阈值 + rank_score 买序
  live_rank20          — 现网 fuse；oo_rank_max=20 / strong=15
  live_fuse_order      — 现网阈值；买序改 fuse 降序（monkeypatch，不改源码语义入库）
  live_rank20_fuse     — 名次 20/15 + fuse 买序

只读日线 / 回测分缓存；不写 paper.json、不落权重、不调 worker。
可选 --out 写报告 JSON。

用法::

  PYTHONUNBUFFERED=1 .venv/bin/python scripts/run_fuse_order_ab.py \\
      --lookback 60 --max-names 300
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="fuse-order / rank-gate A/B (offline)")
    p.add_argument("--lookback", type=int, default=60)
    p.add_argument("--max-names", type=int, default=300)
    p.add_argument("--initial-cash", type=float, default=200_000.0)
    p.add_argument(
        "--out",
        default="",
        help="可选报告路径；默认不写盘",
    )
    p.add_argument(
        "--variants",
        default="live,live_rank20,live_fuse_order,live_rank20_fuse",
        help="逗号分隔变体名",
    )
    return p.parse_args()


def _log(msg: str) -> None:
    print(msg, flush=True)


def _live_lots() -> Dict[str, Any]:
    from core.paper.ledger import load_paper
    from core.paper.rebalance.path_matrix import get_path_matrix_cfg

    paper = load_paper() or {}
    return dict(get_path_matrix_cfg(paper=paper))


def _metrics(res: Dict[str, Any]) -> Dict[str, Any]:
    m = res.get("metrics") if isinstance(res.get("metrics"), dict) else {}
    cons = res.get("constraints_hit") if isinstance(res.get("constraints_hit"), dict) else {}
    params = res.get("params") if isinstance(res.get("params"), dict) else {}
    eq = res.get("equity_curve") or []
    navs: List[float] = []
    for row in eq:
        if isinstance(row, dict) and row.get("nav") is not None:
            try:
                navs.append(float(row["nav"]))
            except (TypeError, ValueError):
                pass
    max_dd = None
    if navs:
        peak = navs[0]
        dd = 0.0
        for n in navs:
            peak = max(peak, n)
            if peak > 0:
                dd = min(dd, n / peak - 1.0)
        max_dd = round(dd * 100.0, 3)
    ret = None
    if navs and navs[0]:
        ret = round((navs[-1] / navs[0] - 1.0) * 100.0, 3)
    trades = res.get("sim_trades") or res.get("trades") or []
    n_open = n_add = n_exit = n_strong = n_base = 0
    hit_n = hit_hits = 0
    for t in trades:
        if not isinstance(t, dict):
            continue
        act = str(t.get("action") or "")
        if act == "open":
            n_open += 1
        elif act == "add":
            n_add += 1
        elif act in ("exit", "reduce"):
            n_exit += 1
        kind = str(t.get("lot_kind") or "")
        if kind == "strong":
            n_strong += 1
        elif kind == "base":
            n_base += 1
        # open/add accuracy vs realized_oo
        if act in ("open", "add"):
            ro = t.get("realized_oo")
            try:
                if ro is not None:
                    hit_n += 1
                    if float(ro) > 0:
                        hit_hits += 1
            except (TypeError, ValueError):
                pass
    return {
        "success": bool(res.get("success")),
        "error": res.get("error"),
        "total_return_pct": ret if ret is not None else m.get("total_return_pct"),
        "max_drawdown_pct": max_dd if max_dd is not None else m.get("max_drawdown_pct"),
        "accuracy_pct": m.get("accuracy_pct"),
        "hit_rate_pct": m.get("hit_rate_pct"),
        "open_add_hit_pct": round(100.0 * hit_hits / hit_n, 1) if hit_n else None,
        "open_add_hit_n": hit_n,
        "n_trades": res.get("sim_trade_count") or len(trades),
        "n_open": n_open,
        "n_add": n_add,
        "n_exit": n_exit,
        "n_lot_strong": n_strong,
        "n_lot_base": n_base,
        "morph_skips": cons.get("morph_skips"),
        "rebalance_days": cons.get("rebalance_days") or m.get("rebalance_days"),
        "fuse_enter": params.get("fuse_enter"),
        "fuse_strong": params.get("fuse_strong"),
        "oo_rank_max": params.get("oo_rank_max"),
        "oo_rank_strong_max": params.get("oo_rank_strong_max"),
    }


def _variants(live: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    def _b(x: Any, d: Any) -> Any:
        return d if x is None else x

    live_kw = {
        "fuse_enter": float(_b(live.get("fuse_enter"), 0.001)),
        "fuse_strong": float(_b(live.get("fuse_strong"), 0.002)),
        "lot_base_amount": float(_b(live.get("lot_base_amount"), 50_000)),
        "lot_strong_amount": float(_b(live.get("lot_strong_amount"), 50_000)),
        "y_oo_gt0": bool(live.get("y_oo_gt0")),
        "morph_gate_enabled": bool(live.get("morph_gate_enabled")),
        "oo_rank_max": live.get("oo_rank_max", 6),
        "oo_rank_strong_max": live.get("oo_rank_strong_max", 8),
        "fusion_w_oo": float(_b(live.get("fusion_w_oo"), 0.6)),
        "fusion_w_oc": float(_b(live.get("fusion_w_oc"), 0.4)),
    }
    return {
        "live": {
            **live_kw,
            "buy_order": "rank_score",
            "note": "现网：rank_score 买序 · 名次闸现网",
        },
        "live_rank20": {
            **live_kw,
            "oo_rank_max": 20,
            "oo_rank_strong_max": 15,
            "buy_order": "rank_score",
            "note": "现网 fuse · 名次闸 20/15 · rank_score 买序",
        },
        "live_fuse_order": {
            **live_kw,
            "buy_order": "fuse",
            "note": "现网阈值 · fuse 买序（名次闸不变）",
        },
        "live_rank20_fuse": {
            **live_kw,
            "oo_rank_max": 20,
            "oo_rank_strong_max": 15,
            "buy_order": "fuse",
            "note": "名次 20/15 + fuse 买序",
        },
    }


def _run_one(
    stock_bars: Dict[str, list],
    *,
    lookback: int,
    initial_cash: float,
    spec: Dict[str, Any],
) -> Dict[str, Any]:
    import core.paper.rebalance.rank_lots as rank_lots
    from core.backtest.paper_replay import backtest_paper_replay

    buy_order = str(spec.get("buy_order") or "rank_score")
    kw = {
        k: v
        for k, v in spec.items()
        if k not in ("buy_order", "note") and v is not None
    }

    # fuse 买序：令 combined_rank_score 恒为 None → plan 内 sort 回退到 y_oo_fuse 降序
    orig_crs = rank_lots.combined_rank_score
    if buy_order == "fuse":

        def _none_rank(*_a: Any, **_k: Any) -> None:
            return None

        rank_lots.combined_rank_score = _none_rank  # type: ignore[assignment]
    try:
        return backtest_paper_replay(
            stock_bars,
            top_k=len(stock_bars),
            lookback=lookback,
            cost_model="simple_cn",
            initial_cash=float(initial_cash),
            cash_floor=0.0,
            fill_clock="09:30",
            include_session_day=False,
            **kw,
        )
    finally:
        rank_lots.combined_rank_score = orig_crs  # type: ignore[assignment]


def main() -> int:
    args = _parse()
    from core.research.portfolio_bars import load_portfolio_stock_bars
    from core.universe.feature_sets import load_csi300_codes

    live = _live_lots()
    want = [s.strip() for s in str(args.variants).split(",") if s.strip()]
    grid = _variants(live)
    missing = [n for n in want if n not in grid]
    if missing:
        _log(f"ERROR: unknown variants {missing}; choose from {sorted(grid)}")
        return 1

    codes = load_csi300_codes(fetch=False) or []
    codes = [str(c).strip() for c in codes if str(c).strip()][
        : max(8, int(args.max_names))
    ]
    _log(
        f"离线 fuse/名次 A/B · HS300 前 {len(codes)} · lookback={args.lookback} · "
        f"variants={want} · 不入库"
    )
    _log(
        "现网快照: "
        + json.dumps(
            {
                k: live.get(k)
                for k in (
                    "fuse_enter",
                    "fuse_strong",
                    "oo_rank_max",
                    "oo_rank_strong_max",
                    "lot_base_amount",
                    "lot_strong_amount",
                    "morph_gate_enabled",
                )
            },
            ensure_ascii=False,
        )
    )
    loaded, _fail, _fund = load_portfolio_stock_bars(
        codes,
        lookback=int(args.lookback) + 40,
        fetch_fundamentals=False,
        offline_ok=True,
    )
    stock_bars = {
        str(c): bars
        for c, bars in (loaded or {}).items()
        if isinstance(bars, list) and len(bars) >= 30
    }
    _log(f"有效日线 {len(stock_bars)}")
    if len(stock_bars) < 8:
        _log("ERROR: 有效股票不足 8")
        return 1

    rows: List[Dict[str, Any]] = []
    for name in want:
        spec = grid[name]
        _log(f"… {name}: {spec.get('note')}")
        t0 = time.time()
        try:
            res = _run_one(
                stock_bars,
                lookback=int(args.lookback),
                initial_cash=float(args.initial_cash),
                spec=spec,
            )
        except Exception as e:  # noqa: BLE001
            _log(f"  FAIL {name}: {e}")
            rows.append(
                {
                    "label": name,
                    "success": False,
                    "error": str(e),
                    "note": spec.get("note"),
                    "buy_order": spec.get("buy_order"),
                    "elapsed_s": round(time.time() - t0, 1),
                }
            )
            continue
        row = {
            "label": name,
            "note": spec.get("note"),
            "buy_order": spec.get("buy_order"),
            "cfg_oo_rank_max": spec.get("oo_rank_max"),
            "cfg_oo_rank_strong_max": spec.get("oo_rank_strong_max"),
            "elapsed_s": round(time.time() - t0, 1),
            **_metrics(res if isinstance(res, dict) else {}),
        }
        rows.append(row)
        _log(
            f"  ret={row.get('total_return_pct')}% dd={row.get('max_drawdown_pct')}% "
            f"acc={row.get('accuracy_pct')} hit={row.get('open_add_hit_pct')} "
            f"trades={row.get('n_trades')} open/add/exit="
            f"{row.get('n_open')}/{row.get('n_add')}/{row.get('n_exit')} "
            f"lot strong/base={row.get('n_lot_strong')}/{row.get('n_lot_base')} "
            f"({row.get('elapsed_s')}s)"
        )

    payload = {
        "lookback": int(args.lookback),
        "n_codes": len(stock_bars),
        "initial_cash": float(args.initial_cash),
        "live_snapshot": {
            k: live.get(k)
            for k in (
                "fuse_enter",
                "fuse_strong",
                "lot_base_amount",
                "lot_strong_amount",
                "y_oo_gt0",
                "morph_gate_enabled",
                "oo_rank_max",
                "oo_rank_strong_max",
            )
        },
        "note": "offline only · 不写 paper / 不落权重 · fuse买序靠 monkeypatch",
        "rows": rows,
    }
    _log("")
    _log("=== summary ===")
    _log(
        f"{'label':20s} {'ret%':>8} {'dd%':>8} {'acc%':>7} {'hit%':>7} "
        f"{'trades':>7} {'strong/base':>12}"
    )
    for r in rows:
        _log(
            f"{str(r.get('label')):20s} "
            f"{str(r.get('total_return_pct')):>8} "
            f"{str(r.get('max_drawdown_pct')):>8} "
            f"{str(r.get('accuracy_pct')):>7} "
            f"{str(r.get('open_add_hit_pct')):>7} "
            f"{str(r.get('n_trades')):>7} "
            f"{str(r.get('n_lot_strong'))}/{str(r.get('n_lot_base')):>10}"
        )

    out = str(args.out or "").strip()
    if out:
        path = Path(out)
        if not path.is_absolute():
            path = ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _log(f"wrote {path}")
    else:
        _log("(未写盘；需要报告可加 --out data/reports/fuse_order_ab.json)")
    return 0 if all(r.get("success") for r in rows) else 2


if __name__ == "__main__":
    os.environ.setdefault("QUANT_OFFLINE", "1")
    raise SystemExit(main())
