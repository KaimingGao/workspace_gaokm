"""离线 A/B：rank_lots 审计建议 vs 现网 / 代码默认（不入库）。

对照：
  live          — data/paper.json 当前 rank_lots
  code_defaults — 代码默认（fuse 0.1%/0.1%，名次 10/6，金额 5万/6万）
  audit_fix  — 旧建议对照：fuse_strong=0.005，名次 6/12，金额 1万/2万
  live_cash20   — 现网规则 + min_cash_pct=0.20（live 现金底仓口径）

只读日线 / L2；不写 paper.json、不落权重、不调 worker。
可选 --out 写 data/reports JSON。

用法::

  PYTHONUNBUFFERED=1 .venv/bin/python scripts/run_rank_lots_audit_ab.py \\
      --lookback 60 --max-names 80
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
    p = argparse.ArgumentParser(description="rank_lots audit A/B (offline, no persist)")
    p.add_argument("--lookback", type=int, default=60)
    p.add_argument("--max-names", type=int, default=80)
    p.add_argument("--initial-cash", type=float, default=200_000.0)
    p.add_argument(
        "--out",
        default="",
        help="可选报告路径；默认不写盘。例: data/reports/rank_lots_audit_ab.json",
    )
    p.add_argument(
        "--variants",
        default="live,code_defaults,audit_fix,live_cash20",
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
    trades = res.get("trades") or []
    n_open = n_add = n_exit = n_strong = n_base = 0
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
    return {
        "success": bool(res.get("success")),
        "error": res.get("error"),
        "total_return_pct": ret if ret is not None else m.get("total_return_pct"),
        "max_drawdown_pct": max_dd if max_dd is not None else m.get("max_drawdown_pct"),
        "n_trades": res.get("sim_trade_count") or len(trades),
        "n_open": n_open,
        "n_add": n_add,
        "n_exit": n_exit,
        "n_lot_strong": n_strong,
        "n_lot_base": n_base,
        "morph_skips": cons.get("morph_skips"),
        "cash_floor_skips": cons.get("cash_floor_skips"),
        "rebalance_days": cons.get("rebalance_days"),
        "fuse_enter": params.get("fuse_enter"),
        "fuse_strong": params.get("fuse_strong"),
        "lot_base_amount": params.get("lot_base_amount"),
        "lot_strong_amount": params.get("lot_strong_amount"),
    }


def _variants(live: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    def _b(x: Any, d: Any) -> Any:
        return d if x is None else x

    live_kw = {
        "fuse_enter": float(_b(live.get("fuse_enter"), 0.003)),
        "fuse_strong": float(_b(live.get("fuse_strong"), 0.001)),
        "lot_base_amount": float(_b(live.get("lot_base_amount"), 50_000)),
        "lot_strong_amount": float(_b(live.get("lot_strong_amount"), 60_000)),
        "y_oo_gt0": bool(live.get("y_oo_gt0")),
        "morph_gate_enabled": bool(live.get("morph_gate_enabled")),
        "oo_rank_max": live.get("oo_rank_max", 10),
        "oo_rank_strong_max": live.get("oo_rank_strong_max", 6),
        "fusion_w_oo": float(_b(live.get("fusion_w_oo"), 0.6)),
        "fusion_w_oc": float(_b(live.get("fusion_w_oc"), 0.4)),
        "min_cash_pct": None,
    }
    return {
        "live": {**live_kw, "note": "paper.json 现网"},
        "code_defaults": {
            "fuse_enter": 0.001,
            "fuse_strong": 0.001,
            "lot_base_amount": 50_000.0,
            "lot_strong_amount": 60_000.0,
            "y_oo_gt0": False,
            "morph_gate_enabled": False,
            "oo_rank_max": 10,
            "oo_rank_strong_max": 6,
            "fusion_w_oo": 0.6,
            "fusion_w_oc": 0.4,
            "min_cash_pct": None,
            "note": "代码默认：入场宽/强档严 · 金额 5万/6万",
        },
        "audit_fix": {
            "fuse_enter": 0.001,
            "fuse_strong": 0.005,
            "lot_base_amount": 10_000.0,
            "lot_strong_amount": 20_000.0,
            "y_oo_gt0": False,
            "morph_gate_enabled": False,
            "oo_rank_max": 6,
            "oo_rank_strong_max": 12,
            "fusion_w_oo": 0.6,
            "fusion_w_oc": 0.4,
            "min_cash_pct": None,
            "note": "旧建议对照：强档 0.5%，名次 6/12，金额 1万/2万",
        },
        "live_cash20": {
            **live_kw,
            "min_cash_pct": 0.20,
            "note": "现网规则 + live 20% 现金底仓",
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

    min_cash = spec.get("min_cash_pct")
    kw = {
        k: v
        for k, v in spec.items()
        if k not in ("min_cash_pct", "note") and v is not None
    }
    # paper_replay 每次函数内 from rank_lots import plan_rank_lot_day，须打模块属性
    orig = rank_lots.plan_rank_lot_day

    def _wrapped(*args: Any, **kwargs: Any):
        if min_cash is not None and kwargs.get("min_cash_pct") is None:
            kwargs["min_cash_pct"] = float(min_cash)
        return orig(*args, **kwargs)

    if min_cash is not None:
        rank_lots.plan_rank_lot_day = _wrapped  # type: ignore[assignment]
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
        if min_cash is not None:
            rank_lots.plan_rank_lot_day = orig  # type: ignore[assignment]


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
    codes = [str(c).strip() for c in codes if str(c).strip()][: max(8, int(args.max_names))]
    _log(
        f"离线 A/B · HS300 前 {len(codes)} · lookback={args.lookback} · "
        f"variants={want} · 不入库"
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
                    "elapsed_s": round(time.time() - t0, 1),
                    **{k: v for k, v in spec.items() if k != "note"},
                }
            )
            continue
        row = {
            "label": name,
            "note": spec.get("note"),
            "elapsed_s": round(time.time() - t0, 1),
            "cfg_min_cash_pct": spec.get("min_cash_pct"),
            **_metrics(res if isinstance(res, dict) else {}),
        }
        rows.append(row)
        _log(
            f"  ret={row.get('total_return_pct')}% dd={row.get('max_drawdown_pct')}% "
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
        "note": "offline only · 不写 paper / 不落权重",
        "rows": rows,
    }
    _log("")
    _log("=== summary ===")
    for r in rows:
        _log(
            f"{r.get('label'):16s} ret={r.get('total_return_pct')} "
            f"dd={r.get('max_drawdown_pct')} trades={r.get('n_trades')} "
            f"strong/base={r.get('n_lot_strong')}/{r.get('n_lot_base')}"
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
        _log("(未写盘；需要报告可加 --out data/reports/rank_lots_audit_ab.json)")
    return 0 if all(r.get("success") for r in rows) else 2


if __name__ == "__main__":
    # 避免被外部 LIVE 标志拖进联网
    os.environ.setdefault("QUANT_OFFLINE", "1")
    raise SystemExit(main())
