"""离线验证：大盘闸门归因诊断（不碰 L2 立方 · 不入库）。

核心思路：
  1. 从本地日线 cache 组装 oo（alpha158）+ τc 因子面板
  2. Ridge fit 时 cross_section_zscore=True，**内存里按日截面做 z-score**
     → 彻底绕开 cs_z_matrix_prefer_cube 的 L2 立方 MaterializeRequired 硬拦
  3. 分 train/test（test = holdout 90 天）
  4. 预测 → fuse → 按全池 open gap 中位数分三组 → 算分组 IC / hit / avg

输出：
  - 分组归因表（stdout）
  - data/reports/regime_gate_ablation.json（报告）

不碰 L2 立方 / 不写 SQLite / 不写 data/paper.json / 不调 live worker。

用法（quantlab/ 根目录）::

    .venv/bin/python scripts/run_regime_gate_ablation.py \\
        --holdout-days 90 --max-names 300 --crash-threshold -3.0

环境变量::

    REGIME_LOOKBACK         日线总回看（默认 holdout_days + 特征垫窗）
    REGIME_TRAIN_DAYS       训练窗交易日数（默认 lookback - holdout_days）
    REGIME_INITIAL_CASH     初始现金（默认 200000，仅用于注入 replay 时）
    REGIME_REPORT_DIR       报告目录（默认 data/reports）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ──────────────────────────────────────────────────────────────────────
# 参数
# ──────────────────────────────────────────────────────────────────────


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="regime gate ablation (memory zscore, no cube)")
    p.add_argument("--holdout-days", type=int, default=90, help="回测交易日数（默认 90）")
    p.add_argument("--max-names", type=int, default=300, help="观察池上限（默认 300）")
    p.add_argument("--crash-threshold", type=float, default=-3.0,
                   help="暴跌日定义：全池 open gap 中位数 ≤ 此值（%，默认 -3.0）")
    p.add_argument("--weak-threshold", type=float, default=-1.0,
                   help="弱日上界：gap 中位数 ≤ 此值且 > crash（默认 -1.0）")
    p.add_argument("--ridge-lambda", type=float, default=1.0)
    p.add_argument("--fusion-w-oo", type=float, default=0.6)
    p.add_argument("--fusion-w-oc", type=float, default=0.4)
    p.add_argument("--topk-buy", type=int, default=10,
                   help="分组归因：取 fuse 排名前 N 只买腿（默认 10）")
    p.add_argument("--no-paper-replay", action="store_true",
                   help="只做分组归因，不注入 replay（更快、最彻底不碰 L2）")
    p.add_argument("--seed", type=int, default=20261201)
    return p.parse_args()


# ──────────────────────────────────────────────────────────────────────
# 面板组装（与 pack_vs_baseline_replay.py 同构）
# ──────────────────────────────────────────────────────────────────────


def _load_items(max_names: int, lookback: int) -> List[Tuple[str, list]]:
    from core.watching.store import read_watching
    from core.research.portfolio_bars import load_portfolio_stock_bars
    from core.signal.factors.alpha_oo import ALPHA_OO_MIN_BARS
    from core.signal.factors.alpha_tc import ALPHA_TC_MIN_BARS

    uni = read_watching()
    pool = [str(c).strip() for c in (uni.get("watchlist") or []) if str(c).strip()]
    if not pool:
        raise RuntimeError("观察池为空")
    pool = pool[: max(8, int(max_names))]

    stock_bars_dict, _f, _s = load_portfolio_stock_bars(
        pool,
        lookback=int(lookback),
        offline_ok=True,
        fetch_fundamentals=False,
    )
    need = max(int(ALPHA_OO_MIN_BARS), int(ALPHA_TC_MIN_BARS)) + 2
    items = [(c, b) for c, b in stock_bars_dict.items() if len(b) >= need]
    print(f"  加载 {len(pool)} → 有效 {len(items)} 只（lookback={lookback}）")
    return items


def _assemble_oo(items: Sequence[Tuple[str, list]]):
    from core.research.oo_model_compact import _oo_stock_job, _stack_blocks
    from core.signal.factors.alpha_oo import (
        alpha_oo_core_raw_names, apply_aoo_core_policy, is_alpha_oo_raw_key,
    )
    from core.signal.factors.z_oo import is_z_oo_key

    parts = []
    codes_flat: List[str] = []
    for code, bars in items:
        part = _oo_stock_job((str(code), list(bars or []), 1, False))
        if part is None:
            continue
        # _oo_stock_job 返回 (x, y, names, dates) — 4 元组
        _x_p, _y_p, _n_p, dn = part
        codes_flat.extend([str(code)] * len(dn))
        parts.append(part)
    if not parts:
        raise RuntimeError("oo panel assemble empty")

    x, y, names, dates, _ = _stack_blocks(parts, aoo_core_only=False)

    oo_feat_names = []
    have = set(names)
    for n in names:
        if is_z_oo_key(n):
            oo_feat_names.append(n)
    # 补 aoo_core raw
    core = apply_aoo_core_policy(list(oo_feat_names) + list(alpha_oo_core_raw_names()))
    oo_feat_names = [n for n in core if n in have]

    return (np.ascontiguousarray(x), np.ascontiguousarray(y),
            list(names), [str(d)[:10] for d in dates], codes_flat, oo_feat_names)


def _assemble_tc(items: Sequence[Tuple[str, list]]):
    from core.research.panel_matrix import collect_tau_compact
    from core.signal.factors.alpha_tc import ALPHA_TC_MIN_BARS
    from core.research.tc_model import TAU_FIT_DROP_ALIASES, TAU_Z_FEATURES
    from core.signal.factors.z_tc import Z_TC_MINUTE_KEYS
    from core.signal.minute_tau_feats import MINUTE_TAU_ALL_KEYS

    # collect_tau_compact 接收 Sequence[Dict] 格式
    stock_bars_list = [{"code": str(c), "bars": list(bars or [])} for c, bars in items]

    z_seed = [
        k for k in TAU_Z_FEATURES
        if k not in TAU_FIT_DROP_ALIASES
        and k not in Z_TC_MINUTE_KEYS
        and k not in MINUTE_TAU_ALL_KEYS
    ]

    X_tc, names_tc, ys_tc, dates_tc, metas_tc, n_st = collect_tau_compact(
        stock_bars_list,
        z_seed,
        min_history=int(ALPHA_TC_MIN_BARS),
        gap_trigger_pct=2.0,
        tau_hm="open",
        include_alpha_tc=True,
        head="y_tc_regime_gate_scan",
    )

    # codes / 日期列表从 metas_tc 和 dates_tc 展开
    codes_tc: List[str] = []
    for m in metas_tc:
        c = ""
        if isinstance(m, dict):
            c = str(m.get("stock_code") or m.get("code") or "")
        codes_tc.append(c)

    tc_feat_names = list(names_tc)  # collect_tau_compact 自动选好的列

    return X_tc, list(names_tc), list(ys_tc), [str(d)[:10] for d in dates_tc], codes_tc, list(metas_tc), tc_feat_names


def _ridge_fit_predict(X, names, y, dates, codes, feat_names, tr_idx, te_idx,
                       ridge_lambda: float = 1.0):
    """纯 numpy Ridge + 内存 cross-sectional z-score。"""
    from core.research.panel_matrix import named_columns

    X_fit, kept = named_columns(np.asarray(X), names, list(feat_names))

    arr_dates = np.asarray(dates)
    train_idx_arr = np.asarray(tr_idx, dtype=np.int64)
    test_idx_arr = np.asarray(te_idx, dtype=np.int64)

    def _cs_zscore(X_sub, dates_sub, ref_X, ref_dates):
        """截面 z-score：按每个 date 用**当天所有票**的截面 μ/σ。
        不跨日、不看未来。ref_X/ref_dates 是完整面板（含所有日期），
        这样 train 和 test 当天的 μ/σ 口径一致（真实截面 z-score）。
        """
        out = np.empty_like(X_sub, dtype=np.float64)
        unique_dates = np.unique(dates_sub)
        ref_dates_arr = np.asarray(ref_dates)
        for d in unique_dates:
            # 从完整面板取当天所有票的截面
            ref_mask = ref_dates_arr == d
            if ref_mask.sum() < 5:
                # 截面不足 5 只 → 用 0（退化为原值）
                out[dates_sub == d] = 0.0
                continue
            mu = np.nanmean(ref_X[ref_mask], axis=0)
            sigma = np.nanstd(ref_X[ref_mask], axis=0)
            sigma = np.where(sigma < 1e-8, 1e-8, sigma)
            sub_mask = dates_sub == d
            out[sub_mask] = (X_sub[sub_mask] - mu) / sigma
        out = np.where(np.isfinite(out), out, 0.0)
        return out

    X_train_z = _cs_zscore(X_fit[train_idx_arr], arr_dates[train_idx_arr],
                            X_fit, arr_dates)
    y_train = np.asarray(y, dtype=np.float64)[train_idx_arr]

    finite_mask = np.isfinite(y_train) & np.all(np.isfinite(X_train_z), axis=1)
    X_train_z = X_train_z[finite_mask]
    y_train = y_train[finite_mask]

    if len(y_train) < 24:
        raise RuntimeError(f"numpy Ridge: train samples={len(y_train)} too few")

    # Closed-form Ridge: w = (X^T X + λI)^(-1) X^T y
    n_feat = X_train_z.shape[1]
    XtX = X_train_z.T @ X_train_z
    Xty = X_train_z.T @ y_train
    reg = float(ridge_lambda) * np.eye(n_feat)
    w = np.linalg.solve(XtX + reg, Xty)
    intercept = float(np.mean(y_train) - np.mean(X_train_z, axis=0) @ w)

    # 预测：test 当天的截面 z-score 同样用完整面板当天截面算
    X_test_z = _cs_zscore(X_fit[test_idx_arr], arr_dates[test_idx_arr],
                          X_fit, arr_dates)
    preds = X_test_z @ w + intercept

    out: Dict[Tuple[str, str], float] = {}
    for local_i, global_i in enumerate(test_idx_arr):
        try:
            pv = float(preds[local_i])
        except (TypeError, ValueError, IndexError):
            continue
        if not np.isfinite(pv):
            continue
        code = codes[global_i] if global_i < len(codes) else ""
        day = str(dates[global_i])[:10]
        if code and day:
            out[(day, code)] = pv
    return out


# ──────────────────────────────────────────────────────────────────────
# 全池 open gap 中位数
# ──────────────────────────────────────────────────────────────────────


def _load_stock_bars_dict(items) -> Dict[str, List[dict]]:
    return {c: list(b or []) for c, b in items}


def _median_open_gap_by_day(stock_bars: Dict[str, List[dict]]) -> Dict[str, float]:
    all_dates: set = set()
    by_code_date: Dict[str, Dict[str, dict]] = {}
    for code, bars in stock_bars.items():
        m: Dict[str, dict] = {}
        for b in bars or []:
            d = str(b.get("date") or "")[:10]
            if d:
                all_dates.add(d)
                m[d] = b
        by_code_date[code] = m

    sorted_dates = sorted(all_dates)
    median_by_day: Dict[str, float] = {}
    for idx in range(1, len(sorted_dates)):
        prev_day = sorted_dates[idx - 1]
        day = sorted_dates[idx]
        gaps: List[float] = []
        for code, dm in by_code_date.items():
            today = dm.get(day)
            prev = dm.get(prev_day)
            if not today or not prev:
                continue
            o = today.get("open") or today.get("price")
            c = prev.get("close")
            if not o or not c or c <= 0:
                continue
            try:
                gap = (float(o) - float(c)) / float(c) * 100.0
                if np.isfinite(gap):
                    gaps.append(gap)
            except Exception:
                continue
        if gaps:
            median_by_day[day] = float(np.median(gaps))
    return median_by_day


def _group_days(median_by_day: Dict[str, float],
                *, crash_threshold: float, weak_threshold: float):
    groups: Dict[str, List[str]] = {"bull": [], "weak": [], "crash": []}
    for day, g in median_by_day.items():
        if g <= crash_threshold:
            groups["crash"].append(day)
        elif g <= weak_threshold:
            groups["weak"].append(day)
        else:
            groups["bull"].append(day)
    for k in groups:
        groups[k].sort()
    return groups


# ──────────────────────────────────────────────────────────────────────
# 次日真实收益
# ──────────────────────────────────────────────────────────────────────


def _next_day_realized(stock_bars: Dict[str, List[dict]]) -> Dict[Tuple[str, str], float]:
    """(day, code) → 次日 close vs 当日 open 的收益率 %（ŷ_oo 口径）。"""
    by_code_date: Dict[str, Dict[str, dict]] = {}
    for code, bars in stock_bars.items():
        m: Dict[str, dict] = {}
        for b in bars or []:
            d = str(b.get("date") or "")[:10]
            if d:
                m[d] = b
        by_code_date[code] = m

    realized: Dict[Tuple[str, str], float] = {}
    for code, dm in by_code_date.items():
        sorted_days = sorted(dm.keys())
        for idx in range(len(sorted_days) - 1):
            day = sorted_days[idx]
            next_day = sorted_days[idx + 1]
            today = dm.get(day)
            tmr = dm.get(next_day)
            if not today or not tmr:
                continue
            open_today = today.get("open")
            close_next = tmr.get("close")
            if not open_today or not close_next or float(open_today) <= 0:
                continue
            try:
                ret = (float(close_next) - float(open_today)) / float(open_today) * 100.0
                realized[(day, code)] = ret
            except Exception:
                continue
    return realized


# ──────────────────────────────────────────────────────────────────────
# 分组归因
# ──────────────────────────────────────────────────────────────────────


def _spearman_ic(y_true, y_pred) -> Optional[float]:
    if len(y_true) < 5:
        return None
    try:
        from scipy.stats import spearmanr
        r, _ = spearmanr(np.asarray(y_true, dtype=float), np.asarray(y_pred, dtype=float))
        if np.isfinite(r):
            return float(r)
    except Exception:
        pass
    # manual fallback
    def _rank(arr):
        return np.asarray(arr, dtype=float).argsort().argsort().astype(float)
    ra = _rank(y_true)
    rb = _rank(y_pred)
    try:
        return float(np.corrcoef(ra, rb)[0, 1])
    except Exception:
        return None


def _topk_by_day(fuses: Dict[Tuple[str, str], float],
                 realized: Dict[Tuple[str, str], float],
                 topk: int) -> Dict[str, List[Tuple[float, float]]]:
    """每天取 fuse 前 N，返回 [(realized, fuse), ...]。"""
    by_day: Dict[str, List[Tuple[str, float, float]]] = defaultdict(list)
    for (day, code), fv in fuses.items():
        rv = realized.get((day, code))
        if rv is None or not np.isfinite(fv) or not np.isfinite(rv):
            continue
        by_day[day].append((code, fv, rv))
    out: Dict[str, List[Tuple[float, float]]] = {}
    for day, rows in by_day.items():
        rows.sort(key=lambda r: r[1], reverse=True)
        out[day] = [(rv, fv) for _, fv, rv in rows[:topk]]
    return out


def _attribute_by_group(topk_rows: Dict[str, List[Tuple[float, float]]],
                        day_groups: Dict[str, List[str]]) -> Dict[str, Any]:
    results: Dict[str, Any] = {}
    for label, days in day_groups.items():
        y_true: List[float] = []
        y_pred: List[float] = []
        days_with_trades = 0
        for d in days:
            rows = topk_rows.get(d)
            if not rows:
                continue
            days_with_trades += 1
            for rv, fv in rows:
                y_true.append(rv)
                y_pred.append(fv)

        ic = _spearman_ic(y_true, y_pred)
        avg = float(np.mean(y_true)) if y_true else None
        med = float(np.median(y_true)) if y_true else None
        hits = sum(1 for y in y_true if y > 0)
        hr = hits / len(y_true) if y_true else None

        results[label] = {
            "days_in_group": len(days),
            "days_with_trades": days_with_trades,
            "n_trades": len(y_true),
            "ic": ic,
            "hit_rate": hr,
            "avg_realized_pct": avg,
            "median_realized_pct": med,
            "wins": hits,
            "losses": len(y_true) - hits,
        }
    return results


# ──────────────────────────────────────────────────────────────────────
# 入口
# ──────────────────────────────────────────────────────────────────────


def main() -> int:
    args = _parse_args()
    report_dir = Path(os.environ.get("REGIME_REPORT_DIR", "data/reports"))
    report_dir.mkdir(parents=True, exist_ok=True)

    # 训练窗 = lookback - holdout
    lookback = int(os.environ.get("REGIME_LOOKBACK", 0))
    if lookback <= 0:
        lookback = max(args.holdout_days + 200, args.holdout_days + 180)  # 垫够因子窗
    train_days = int(os.environ.get("REGIME_TRAIN_DAYS", lookback - args.holdout_days))
    if train_days < 30:
        train_days = lookback - args.holdout_days

    print("=" * 76)
    print(f"大盘闸门离线验证（内存 z-score，不碰 L2 立方）")
    print(f"  pool≤{args.max_names}  holdout={args.holdout_days}d  "
          f"train={train_days}d  lookback={lookback}d")
    print(f"  crash={args.crash_threshold}%  weak={args.weak_threshold}%  "
          f"topk_buy={args.topk_buy}")
    print("=" * 76)

    # ── Step 1: 加载日线 ──────────────────────────────────────────────
    t0 = time.time()
    print(f"\n[1/6] 加载日线  lookback={lookback}  pool≤{args.max_names}...")
    items = _load_items(args.max_names, lookback)
    if len(items) < 8:
        print("✗ 有效股票不足 8")
        return 2
    stock_bars = _load_stock_bars_dict(items)

    # ── Step 2: 组装因子面板 ─────────────────────────────────────────
    print(f"\n[2/6] 组装因子面板...")
    print("  · OO alpha158 (内存 z-score，不碰 L2 open 立方)...")
    X_oo, y_oo, names_oo, dates_oo, codes_oo, oo_feat = _assemble_oo(items)
    print(f"    oo: X={X_oo.shape}  n_codes={len(set(codes_oo))}  feat={len(oo_feat)}")

    print("  · τc (内存 z-score)...")
    X_tc, col_tc, ys_tc, dates_tc, codes_tc, metas_tc, tc_feat = _assemble_tc(items)
    print(f"    tc: X={X_tc.shape}  n_codes={len(set(codes_tc))}  feat={len(tc_feat)}")

    # ── Step 3: 切分 train/test ────────────────────────────────────────
    print(f"\n[3/6] Holdout 切分  train={train_days}  test={args.holdout_days}...")
    from core.research.holdout import resolve_ridge_split
    cal_all = sorted(set(d for d in dates_oo + dates_tc))

    tr_o, te_o, split_o = resolve_ridge_split(
        dates_oo, holdout_trading_days=args.holdout_days, calendar_dates=cal_all
    )
    tr_t, te_t, split_t = resolve_ridge_split(
        dates_tc, holdout_trading_days=args.holdout_days, calendar_dates=cal_all
    )
    print(f"  oo split: train={len(tr_o)} rows  test={len(te_o)} rows  "
          f"test_days=[{split_o.get('first_holdout')}..{split_o.get('last_holdout')}]")
    print(f"  tc split: train={len(tr_t)} rows  test={len(te_t)} rows  "
          f"test_days=[{split_t.get('first_holdout')}..{split_t.get('last_holdout')}]")
    print(f"  DEBUG oo: X.shape={X_oo.shape}  len(dates)={len(dates_oo)}  len(codes)={len(codes_oo)}  "
          f"len(y)={len(y_oo)}  max_tr_o={max(tr_o) if tr_o else 'N/A'}")

    # ── Step 4: Ridge fit + predict ────────────────────────────────────
    print(f"\n[4/6] Ridge fit → predict（cross_section_zscore=True 内存 z-score）...")
    print("  · OO head...")
    preds_oo = _ridge_fit_predict(
        X_oo, names_oo, y_oo, dates_oo, codes_oo, oo_feat,
        tr_o, te_o, ridge_lambda=args.ridge_lambda,
    )
    print(f"    oo preds: {len(preds_oo)} rows in holdout")

    print("  · τc head...")
    preds_tc = _ridge_fit_predict(
        X_tc, col_tc, ys_tc, dates_tc, codes_tc, tc_feat,
        tr_t, te_t, ridge_lambda=args.ridge_lambda,
    )
    print(f"    tc preds: {len(preds_tc)} rows in holdout")

    # fuse
    from core.signal.yhat_windows import fuse_pct
    fuse_w_oo = float(args.fusion_w_oo)
    fuse_w_tc = float(args.fusion_w_oc)
    fuses: Dict[Tuple[str, str], float] = {}
    keys = set(preds_oo) | set(preds_tc)
    for key in keys:
        yo = preds_oo.get(key)
        yt = preds_tc.get(key)
        f = fuse_pct(yo, yt, w_left=fuse_w_oo, w_right=fuse_w_tc)
        if f is not None:
            fuses[key] = float(f)
    print(f"  · fuse({fuse_w_oo}·oo + {fuse_w_tc}·tc) → {len(fuses)} rows")

    # ── Step 5: 全池 open gap 中位数 + 分组 ───────────────────────────
    print(f"\n[5/6] 全池 open gap 中位数 + 分组...")
    median_by_day = _median_open_gap_by_day(stock_bars)
    day_groups = _group_days(
        median_by_day,
        crash_threshold=args.crash_threshold,
        weak_threshold=args.weak_threshold,
    )

    # 只保留 holdout 窗口内的 day
    holdout_days_set_oo = set(str(d) for d in [dates_oo[i] for i in te_o])
    holdout_days_set_tc = set(str(d) for d in [dates_tc[i] for i in te_t])
    holdout_days_set = holdout_days_set_oo | holdout_days_set_tc

    day_groups_filtered = {
        k: sorted(set(d for d in v if d in holdout_days_set))
        for k, v in day_groups.items()
    }

    print(f"  holdout 窗口 {len(holdout_days_set)} 交易日")
    for k in ("bull", "weak", "crash"):
        raw = day_groups[k]
        filtered = day_groups_filtered[k]
        gaps_raw = [median_by_day[d] for d in raw if d in median_by_day]
        gaps_filtered = [median_by_day[d] for d in filtered if d in median_by_day]
        if gaps_raw:
            print(f"  · {k}: 全池 {len(gaps_raw)}d  gap∈[{min(gaps_raw):.2f}%, {max(gaps_raw):.2f}%]  "
                  f"holdout内 {len(gaps_filtered)}d  gap∈[{min(gaps_filtered):.2f}%, {max(gaps_filtered):.2f}%]")
        else:
            print(f"  · {k}: 0d")

    # ── Step 6: 分组归因 ──────────────────────────────────────────────
    print(f"\n[6/6] 分组归因：取 fuse 前 {args.topk_buy} 只 → IC / 命中率 / 平均收益...")
    realized = _next_day_realized(stock_bars)
    topk_rows = _topk_by_day(fuses, realized, topk=args.topk_buy)
    analysis = _attribute_by_group(topk_rows, day_groups_filtered)

    # 打印归因表
    print("\n  ┌─ 阶段 1 · 归因诊断 ───────────────────────────────────────────────────────────┐")
    header = f"  │ {'分组':<12} {'天':>4} {'交易':>4} {'IC':>7} {'命中率':>7} {'均值%':>8} {'中位%':>8} │"
    print(header)
    print("  │" + "─" * (len(header) - 3) + "│")
    for label in ("bull", "weak", "crash"):
        g = analysis.get(label, {})
        ic_s = f"{g['ic']:+.3f}" if g.get("ic") is not None else "     N/A"
        hr_s = f"{g['hit_rate']:.1%}" if g.get("hit_rate") is not None else "   N/A"
        av_s = f"{g['avg_realized_pct']:+.3f}" if g.get("avg_realized_pct") is not None else "   N/A"
        md_s = f"{g['median_realized_pct']:+.3f}" if g.get("median_realized_pct") is not None else "   N/A"
        print(f"  │ {label:<12} {g.get('days_in_group', 0):>4} {g.get('n_trades', 0):>4} "
              f"{ic_s:>7} {hr_s:>7} {av_s:>8} {md_s:>8} │")
    print("  └────────────────────────────────────────────────────────────────────────────┘")

    # 判定
    crash_ic = analysis.get("crash", {}).get("ic")
    crash_avg = analysis.get("crash", {}).get("avg_realized_pct")
    crash_hr = analysis.get("crash", {}).get("hit_rate")
    confirmed_failure = (
        crash_ic is not None and crash_ic <= 0.0
    ) or (
        crash_avg is not None and crash_avg <= 0.0
    )
    bull_ic = analysis.get("bull", {}).get("ic")
    print(f"\n  暴跌日(≤{args.crash_threshold}%): n={analysis.get('crash', {}).get('days_in_group', 0)}  "
          f"IC={crash_ic}  avg={crash_avg}%  hit={crash_hr}")
    print(f"  正常日(>-{args.weak_threshold}%): n={analysis.get('bull', {}).get('days_in_group', 0)}  "
          f"IC={bull_ic}")
    print(f"  → {'确认暴跌日失效 ✅' if confirmed_failure else '暴跌日样本不足或 IC 未 ≤0（可能需扩大回看窗覆盖 10 月底）'}")

    # ── 报告 ───────────────────────────────────────────────────────────
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seed": args.seed,
        "elapsed_s": round(time.time() - t0, 1),
        "params": {
            "holdout_days": args.holdout_days,
            "max_names": args.max_names,
            "crash_threshold_pct": args.crash_threshold,
            "weak_threshold_pct": args.weak_threshold,
            "lookback": lookback,
            "ridge_lambda": args.ridge_lambda,
            "fusion_w_oo": fuse_w_oo,
            "fusion_w_tc": fuse_w_tc,
            "topk_buy": args.topk_buy,
        },
        "day_groups": {k: len(v) for k, v in day_groups_filtered.items()},
        "gap_stats_by_group": {
            k: {
                "median_gap_min": min((median_by_day[d] for d in v), default=None),
                "median_gap_max": max((median_by_day[d] for d in v), default=None),
                "median_gap_mean": float(np.mean([median_by_day[d] for d in v])) if v else None,
            }
            for k, v in day_groups_filtered.items()
        },
        "analysis": analysis,
        "diagnosis": {
            "confirmed_crash_failure": confirmed_failure,
            "crash_ic": crash_ic,
            "crash_avg_realized_pct": crash_avg,
            "crash_hit_rate": crash_hr,
            "note": "暴跌日样本不足（holdout 窗内 gap≤crash_threshold 的天数=0）时，结论不具统计效力。"
                    "建议扩大回看窗覆盖 2026-10 月底暴跌段再跑。",
        },
    }
    out_path = report_dir / "regime_gate_ablation.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    print(f"\n  ✓ 报告已写 {out_path}")

    print("\n" + "=" * 76)
    if confirmed_failure:
        print("结论：暴跌日 IC ≤ 0 → 闸门策略值得在实盘前做进一步验证")
    else:
        print("结论：暴跌日 IC 未显著 ≤ 0（可能 holdout 窗内没有暴跌日）→")
        print("      建议扩大回看窗（--holdout-days 180）覆盖 2026-10 月底暴跌段再跑")
    print("=" * 76)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
