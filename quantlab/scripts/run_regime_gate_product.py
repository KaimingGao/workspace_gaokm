"""离线验证 v2：用 product paper_replay（L2 立方 z-score）的 sim_trades 做归因。

与 run_regime_gate_ablation.py（numpy Ridge 内存 z-score）的区别：
  - 这里直接调 backtest_paper_replay，让它用 product 自己的 fit_oo_ridge_matrix
    + cs_z_matrix_prefer_cube（L2 立方）打分 → 口径与实盘 100% 一致
  - 物化更新后 L2 open 立方已补齐 τc 列，MaterializeRequired 不再触发

不入库：只读日线 cache + L2 立方，不写 data/paper.json，不调 live worker。

用法::
    .venv/bin/python scripts/run_regime_gate_product.py \\
        --holdout-days 60 --max-names 300 --crash-threshold -1.0 --weak-threshold -0.3
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--holdout-days", type=int, default=60)
    p.add_argument("--max-names", type=int, default=300)
    p.add_argument("--crash-threshold", type=float, default=-1.0)
    p.add_argument("--weak-threshold", type=float, default=-0.3)
    p.add_argument("--topk-buy", type=int, default=10)
    p.add_argument("--lookback", type=int, default=None)
    p.add_argument("--seed", type=int, default=20261201)
    return p.parse_args()


def _load_bars(max_names: int, lookback: int) -> Dict[str, list]:
    from core.watching.store import read_watching
    from core.research.portfolio_bars import load_portfolio_stock_bars
    uni = read_watching()
    pool = [str(c).strip() for c in (uni.get("watchlist") or []) if str(c).strip()][:max_names]
    loaded, _, _ = load_portfolio_stock_bars(pool, lookback=lookback,
                                              fetch_fundamentals=False, offline_ok=True)
    return {c: b for c, b in loaded.items() if isinstance(b, list) and len(b) >= 30}


def _median_open_gap_by_day(stock_bars: Dict[str, list]) -> Dict[str, float]:
    by_code_date: Dict[str, Dict[str, dict]] = {}
    for code, bars in stock_bars.items():
        m: Dict[str, dict] = {}
        for b in bars or []:
            d = str(b.get("date") or "")[:10]
            if d:
                m[d] = b
        by_code_date[code] = m
    all_dates = sorted(set(d for dm in by_code_date.values() for d in dm.keys()))
    out: Dict[str, float] = {}
    for i in range(1, len(all_dates)):
        prev, day = all_dates[i - 1], all_dates[i]
        gs = []
        for code, dm in by_code_date.items():
            t, y = dm.get(day), dm.get(prev)
            if not t or not y:
                continue
            o, c = t.get("open"), y.get("close")
            if not o or not c or c <= 0:
                continue
            try:
                g = (float(o) - float(c)) / float(c) * 100
                if np.isfinite(g):
                    gs.append(g)
            except Exception:
                pass
        if gs:
            out[day] = float(np.median(gs))
    return out


def _group_days(median_by_day, crash_th, weak_th):
    g = {"bull": [], "weak": [], "crash": []}
    for day, v in median_by_day.items():
        if v <= crash_th:
            g["crash"].append(day)
        elif v <= weak_th:
            g["weak"].append(day)
        else:
            g["bull"].append(day)
    for k in g:
        g[k].sort()
    return g


def _spearman(a, b):
    if len(a) < 5:
        return None
    try:
        from scipy.stats import spearmanr
        r, _ = spearmanr(np.asarray(a, float), np.asarray(b, float))
        if np.isfinite(r):
            return float(r)
    except Exception:
        pass
    ra = np.asarray(a, float).argsort().argsort().astype(float)
    rb = np.asarray(b, float).argsort().argsort().astype(float)
    try:
        return float(np.corrcoef(ra, rb)[0, 1])
    except Exception:
        return None


def _attribute(sim_trades: List[dict], day_groups: Dict[str, List[str]], topk: int):
    """从 sim_trades 取 buy 腿，按日 fuse 排名前 topk，分组算 IC/hit/avg。"""
    # sim_trades 每条有 as_of, side, y_oo_fuse, realized_oo, stock_code
    by_day: Dict[str, List[dict]] = defaultdict(list)
    for t in sim_trades:
        if not isinstance(t, dict):
            continue
        if str(t.get("side") or "").lower() != "buy":
            continue
        day = str(t.get("as_of") or "")[:10]
        fv = t.get("y_oo_fuse")
        rv = t.get("realized_oo")
        if fv is None or rv is None:
            continue
        try:
            fv, rv = float(fv), float(rv)
            if not np.isfinite(fv) or not np.isfinite(rv):
                continue
        except Exception:
            continue
        by_day[day].append((rv, fv))

    results = {}
    for label, days in day_groups.items():
        y_true, y_pred = [], []
        days_with = 0
        for d in days:
            rows = by_day.get(d)
            if not rows:
                continue
            days_with += 1
            rows.sort(key=lambda r: r[1], reverse=True)
            for rv, fv in rows[:topk]:
                y_true.append(rv)
                y_pred.append(fv)
        results[label] = {
            "days": len(days),
            "days_with_trades": days_with,
            "n_trades": len(y_true),
            "ic": _spearman(y_true, y_pred),
            "hit_rate": (sum(1 for y in y_true if y > 0) / len(y_true)) if y_true else None,
            "avg_realized_pct": float(np.mean(y_true)) if y_true else None,
            "median_realized_pct": float(np.median(y_true)) if y_true else None,
            "wins": sum(1 for y in y_true if y > 0),
        }
    return results


def main():
    args = _parse_args()
    lookback = args.lookback or (args.holdout_days + int(os.environ.get("REGIME_TRAIN_DAYS", 200)))
    report_dir = Path(os.environ.get("REGIME_REPORT_DIR", "data/reports"))
    report_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 76)
    print(f"大盘闸门验证 v2（product paper_replay + L2 立方 z-score）")
    print(f"  pool≤{args.max_names}  holdout={args.holdout_days}d  lookback={lookback}d")
    print(f"  crash={args.crash_threshold}%  weak={args.weak_threshold}%  topk={args.topk_buy}")
    print("=" * 76)

    t0 = time.time()
    print(f"\n[1/4] 加载日线  lookback={lookback}...")
    stock_bars = _load_bars(args.max_names, lookback)
    print(f"  有效 {len(stock_bars)} 只")

    print(f"\n[2/4] 全池 open gap 中位数 + 分组...")
    median_by_day = _median_open_gap_by_day(stock_bars)
    day_groups = _group_days(median_by_day, args.crash_threshold, args.weak_threshold)
    for k in ("bull", "weak", "crash"):
        gs = [median_by_day[d] for d in day_groups[k] if d in median_by_day]
        if gs:
            print(f"  · {k}: {len(gs)}d  gap∈[{min(gs):.2f}%, {max(gs):.2f}%]  median={np.median(gs):.2f}%")

    print(f"\n[3/4] product paper_replay（L2 立方 z-score，与实盘同口径）...")
    from core.backtest.paper_replay import backtest_paper_replay
    res = backtest_paper_replay(
        dict(stock_bars), top_k=None, lookback=lookback,
        initial_cash=200000, cost_model="simple_cn", include_session_day=False,
    )
    if not res.get("success"):
        print(f"  ✗ paper_replay 失败: {res.get('error')}")
        return 2
    sim_trades = list(res.get("sim_trades") or [])
    metrics = res.get("metrics") or {}
    print(f"  ✓ sim_trades={len(sim_trades)}  "
          f"ret={metrics.get('total_return_pct')}%  "
          f"dd={metrics.get('max_drawdown_pct')}%  "
          f"elapsed={time.time()-t0:.0f}s")

    # 取 holdout 窗口内的 sim_trades
    rebalance_days = sorted(set(str(t.get("as_of") or "")[:10]
                                 for t in sim_trades if isinstance(t, dict)))
    if rebalance_days:
        cut = rebalance_days[-args.holdout_days - 1] if len(rebalance_days) > args.holdout_days else rebalance_days[0]
        # 只保留最后 holdout_days+1 天
        keep_days = set(rebalance_days[-(args.holdout_days + 1):])
        sim_trades = [t for t in sim_trades if str(t.get("as_of") or "")[:10] in keep_days]
        print(f"  截取 holdout 窗口 {len(keep_days)} 天 → {len(sim_trades)} 条 sim_trades")

    day_groups_h = {k: [d for d in v if d in keep_days] for k, v in day_groups.items()}

    print(f"\n[4/4] 分组归因（product Ridge + L2 z-score）...")
    analysis = _attribute(sim_trades, day_groups_h, args.topk_buy)

    print("\n  ┌─ 归因诊断（product 口径）──────────────────────────────────────────────────────┐")
    print(f"  │ {'分组':<12} {'天':>4} {'交易':>4} {'IC':>8} {'命中率':>7} {'均值%':>8} {'中位%':>8} │")
    print("  │" + "─" * 62 + "│")
    for label in ("bull", "weak", "crash"):
        g = analysis.get(label, {})
        ic = f"{g['ic']:+.3f}" if g.get("ic") is not None else "     N/A"
        hr = f"{g['hit_rate']:.1%}" if g.get("hit_rate") is not None else "   N/A"
        av = f"{g['avg_realized_pct']:+.3f}" if g.get("avg_realized_pct") is not None else "   N/A"
        md = f"{g['median_realized_pct']:+.3f}" if g.get("median_realized_pct") is not None else "   N/A"
        print(f"  │ {label:<12} {g.get('days',0):>4} {g.get('n_trades',0):>4} {ic:>8} {hr:>7} {av:>8} {md:>8} │")
    print("  └────────────────────────────────────────────────────────────────────────────┘")

    crash_ic = analysis.get("crash", {}).get("ic")
    bull_ic = analysis.get("bull", {}).get("ic")
    print(f"\n  crash IC={crash_ic}  bull IC={bull_ic}")

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backend": "product_paper_replay_l2_cube",
        "params": vars(args),
        "metrics": metrics,
        "analysis": analysis,
    }
    out = report_dir / "regime_gate_product.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    print(f"\n  ✓ 报告 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
