"""L1 Feature Lake 物化：按 family 写穿（复用 assemble / collect）。"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.data.policy import BARS_DAILY_LOOKBACK
from core.research.lake_bridge import (
    FAMILY_OO,
    FAMILY_OO_RANK,
    FAMILY_TC,
)
from core.research.materialize.catalog import normalize_families
from core.research.materialize.consumer import MaterializeRequired
from core.research.portfolio_bars import load_portfolio_stock_bars

logger = logging.getLogger(__name__)

ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]


def _emit(cb: ProgressCb, cur: int, tot: int, msg: str) -> None:
    if not cb:
        return
    try:
        cb(int(cur), max(1, int(tot)), str(msg or ""))
    except Exception:  # noqa: BLE001
        logger.debug("materialize l1 progress_cb failed", exc_info=True)


def _step_progress(outer: ProgressCb, index: int, n_steps: int):
    """把一步内部的 done/total 折成整段里的位置。total 用 n*1000，避开宏步骤 2。"""
    from core.research.materialize.progress import emit_scaled

    def _cb(done: int = 0, total: int = 1, message: str = "") -> None:
        emit_scaled(outer, index, n_steps, done, total, message)

    return _cb


def _cancelled(cb: CancelCb) -> bool:
    if not cb:
        return False
    try:
        return bool(cb())
    except Exception:  # noqa: BLE001
        return False


def _load_coverage_ok(
    n_requested: int,
    failures: Sequence[str] | None,
) -> Tuple[bool, str]:
    """日线加载失败比例硬门槛。默认 >2% 失败。"""
    import os

    failed = [str(c).strip() for c in (failures or []) if str(c or "").strip()]
    n_req = max(0, int(n_requested or 0))
    n_fail = len(failed)
    if n_req < 1:
        return False, "codes < 1"
    try:
        limit = float(os.environ.get("QUANTLAB_MATERIALIZE_LOAD_FAIL_MAX", "0.02"))
    except (TypeError, ValueError):
        limit = 0.02
    limit = max(0.0, min(1.0, limit))
    ratio = float(n_fail) / float(n_req)
    if ratio > limit:
        sample = ",".join(failed[:8])
        return (
            False,
            f"日线加载失败 {n_fail}/{n_req}（>{limit:.0%}）"
            + (f"：{sample}" if sample else ""),
        )
    return True, ""


def _rank_skip_on_no_write(parent_stats: Dict[str, Any] | None) -> bool:
    """主族无写入时跳过派生 rank（on_change）。``QUANTLAB_RANK_ON_CHANGE=0`` 关闭。"""
    import os

    raw = str(os.environ.get("QUANTLAB_RANK_ON_CHANGE", "1") or "1").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    row = parent_stats if isinstance(parent_stats, dict) else {}
    try:
        n_written = int(row.get("n_written") or 0)
        n_full = int(row.get("n_full_recompute") or 0)
        n_failed = int(row.get("n_failed") or 0)
        n_hits = int(row.get("hits") or 0)
    except (TypeError, ValueError):
        return False
    # 有命中且无写入/全量/失败 → 纯增量命中，rank 可跳过。
    return n_written == 0 and n_full == 0 and n_failed == 0 and n_hits > 0


def _stamp_load_stats(
    dest: Dict[str, Any],
    *,
    n_requested: int,
    n_loaded: int,
    failures: Sequence[str] | None,
) -> None:
    failed = [str(c).strip() for c in (failures or []) if str(c or "").strip()]
    dest["n_requested"] = int(n_requested)
    dest["n_loaded"] = int(n_loaded)
    dest["n_load_failed"] = len(failed)
    if failed:
        dest["load_failed_codes"] = failed[:20]


def _stock_bar_items(
    codes: Sequence[str],
    *,
    lookback: int,
) -> Tuple[Dict[str, List[dict]], List[str], List[Tuple[str, List[dict]]]]:
    from core.research.portfolio_bars import materialize_alpha_pad

    if materialize_alpha_pad() is None:
        raise MaterializeRequired(
            {
                "error": "alpha 垫窗不可用/过短，拒绝物化",
                "layer": "l1",
                "hint": "alpha_oo pad",
            }
        )
    stock_bars, failures, _fund = load_portfolio_stock_bars(
        list(codes),
        lookback=int(lookback),
        fetch_fundamentals=False,
    )
    items: List[Tuple[str, List[dict]]] = []
    for code in list(stock_bars.keys()):
        bars = stock_bars.get(code) or []
        if isinstance(bars, list) and bars:
            items.append((str(code), list(bars)))
    return stock_bars, [str(c) for c in (failures or [])], items


def l1_family_ok(summary: Dict[str, Any] | None, *, label: str) -> Tuple[bool, str]:
    """够格票必须全部命中或写穿。没给 ``n_eligible`` 时退回「有行且至少 2 只」。"""
    doc = summary if isinstance(summary, dict) else {}
    n_failed = int(doc.get("n_failed") or 0)
    n_rows = int(doc.get("n_rows") or 0)
    n_stocks = int(doc.get("n_stocks") or 0)
    n_hit = int(doc.get("hits") or 0)
    n_written = int(doc.get("n_written") or 0)
    failed = [str(c) for c in (doc.get("failed_codes") or []) if str(c or "").strip()]
    if n_failed:
        sample = ",".join(failed[:8])
        tail = f" {sample}" if sample else ""
        return False, f"L1 {label} 未写完 failed={n_failed}{tail}"
    if "n_eligible" in doc:
        n_eligible = int(doc.get("n_eligible") or 0)
        covered = n_hit + n_written
        if n_eligible < 2 or n_rows <= 0 or covered < n_eligible:
            return (
                False,
                f"L1 {label} 覆盖不足 {covered}/{n_eligible} rows={n_rows}",
            )
        return True, ""
    if n_rows > 0 and n_stocks >= 2:
        return True, ""
    return False, f"L1 {label} 空面板（stocks={n_stocks} rows={n_rows}）"


def _copy_write_stats(src: Dict[str, Any], dest: Dict[str, Any]) -> None:
    for key in (
        "n_eligible",
        "n_written",
        "n_failed",
        "n_skipped",
        "failed_codes",
        "touched_dates",
        "n_full_recompute",
        "tail_days",
    ):
        if key in src:
            dest[key] = src.get(key)


def _items_from_bars(
    codes: Sequence[str],
    stock_bars: Dict[str, List[dict]],
) -> List[Tuple[str, List[dict]]]:
    items: List[Tuple[str, List[dict]]] = []
    for code in codes:
        bars = stock_bars.get(str(code)) or []
        if isinstance(bars, list) and bars:
            items.append((str(code), list(bars)))
    return items


def _materialize_oo(
    codes: Sequence[str],
    *,
    lookback: int,
    horizon_days: int,
    progress_cb: ProgressCb,
    stock_bars: Optional[Dict[str, List[dict]]] = None,
    failures: Optional[List[str]] = None,
) -> Dict[str, Any]:
    from core.research.oo_model_compact import assemble_oo_panels

    t0 = time.perf_counter()
    if stock_bars is None:
        _emit(progress_cb, 0, 1, "L1 oo：加载日线…")
        _, failures, items = _stock_bar_items(codes, lookback=lookback)
    else:
        failures = list(failures or [])
        items = _items_from_bars(codes, stock_bars)
    if len(items) < 2:
        out_fail = {
            "family": FAMILY_OO,
            "ok": False,
            "error": f"有效日线不足（失败 {len(failures)}）",
            "n_stocks": len(items),
            "failures": failures[:8],
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
        _stamp_load_stats(
            out_fail,
            n_requested=len([str(c).strip() for c in (codes or []) if str(c or "").strip()]),
            n_loaded=len(items),
            failures=failures,
        )
        return out_fail
    _emit(progress_cb, 0, 1, f"L1 oo：assemble {len(items)} 只…")

    def _pcb(done: int, total: int, message: str = "") -> None:
        _emit(
            progress_cb,
            done,
            total,
            message or f"L1 oo {int(done)}/{int(total)}",
        )

    summary: Dict[str, Any] = {}
    _x_mat, _y_mat, feat_names, _dates = assemble_oo_panels(
        items,
        horizon_days=int(horizon_days),
        progress_cb=_pcb,
        release_rows=True,
        stats_out=summary,
    )
    n_rows = int(summary.get("n_rows") or 0)
    n_features = int(summary.get("n_cols") or 0) or len(feat_names or [])
    n_dates = len(summary.get("dates") or [])
    n_stocks = int(summary.get("n_stocks") or 0)
    ok, err = l1_family_ok(summary, label="oo")
    out: Dict[str, Any] = {
        "family": FAMILY_OO,
        "ok": ok,
        "n_stocks": n_stocks if n_stocks else len(items),
        "n_rows": n_rows,
        "n_features": n_features,
        "n_dates": n_dates,
        "hits": int(summary.get("hits") or 0),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }
    _copy_write_stats(summary, out)
    _stamp_load_stats(
        out,
        n_requested=len([str(c).strip() for c in (codes or []) if str(c or "").strip()]),
        n_loaded=len(items),
        failures=failures,
    )
    if not ok:
        out["error"] = err or (
            f"L1 oo 空面板（stocks={n_stocks} rows={n_rows} dates={n_dates}）"
        )
    return out


def _materialize_tc(
    codes: Sequence[str],
    *,
    lookback: int,
    progress_cb: ProgressCb,
    stock_bars: Optional[Dict[str, List[dict]]] = None,
    failures: Optional[List[str]] = None,
) -> Dict[str, Any]:
    from core.research.panel_matrix import collect_tau_compact
    from core.yhat.keys import TAU_Z_FEATURES

    t0 = time.perf_counter()
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    if stock_bars is None:
        _emit(progress_cb, 0, 1, "L1 tc：加载日线…")
        stock_bars, failures, _ = _stock_bar_items(code_list, lookback=lookback)
    else:
        failures = list(failures or [])
    packs = [
        {"stock_code": c, "code": c, "bars": stock_bars.get(c) or []}
        for c in code_list
        if stock_bars.get(c)
    ]
    if len(packs) < 2:
        err = f"有效日线不足（失败 {len(failures)}）"
        out_fail = {
            "family": FAMILY_TC,
            "ok": False,
            "error": err,
            "n_stocks": len(packs),
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "tc_rank": {
                "family": "tc_rank",
                "ok": False,
                "error": err,
                "elapsed_s": 0.0,
            },
        }
        _stamp_load_stats(
            out_fail,
            n_requested=len(code_list),
            n_loaded=len(packs),
            failures=failures,
        )
        return out_fail
    # 浅隔层：新 dict、bars 列表共用。挡住 collect_tau_compact(release_rows)
    # 对命中票的 it.pop("bars")，避免第二遍 tc_rank 拿到空面板；不深拷贝 bars。
    rank_packs = [
        {
            "stock_code": r.get("stock_code") or r.get("code"),
            "code": r.get("code") or r.get("stock_code"),
            "bars": r.get("bars") or [],
        }
        for r in packs
    ]
    _emit(progress_cb, 0, 1, f"L1 tc：collect_tau_compact {len(packs)} 只…")

    def _pcb(done: int, total: int, message: str = "") -> None:
        _emit(
            progress_cb,
            done,
            total,
            message or f"L1 tc {int(done)}/{int(total)}",
        )

    tc_stats: Dict[str, Any] = {}
    _x, col_names, _ys, _dates, _metas, n_stocks = collect_tau_compact(
        packs,
        list(TAU_Z_FEATURES),
        tau_hm="open",
        include_alpha_tc=True,
        head="y_tc",
        cache_head="tc",
        progress_cb=_pcb,
        release_rows=True,
        stats_out=tc_stats,
    )
    tc_elapsed = round(time.perf_counter() - t0, 2)
    tc_rows = int(tc_stats.get("n_rows") or 0)
    tc_ok, tc_err = l1_family_ok(tc_stats, label="tc")
    # on_change：tc 无写入时跳过 tc_rank（纯命中重跑）。
    if tc_ok and _rank_skip_on_no_write(tc_stats):
        rank_row = {
            "family": "tc_rank",
            "ok": True,
            "skipped": True,
            "tc_rank_skipped": True,
            "hits": int(tc_stats.get("hits") or 0),
            "n_written": 0,
            "elapsed_s": 0.0,
            "error": None,
        }
    else:
        rank_row = _materialize_tc_rank(rank_packs, progress_cb=progress_cb)
    rank_ok = bool(rank_row.get("ok"))
    # tc_rank 永远可选：失败不拖垮 P0 / 不触发整窗作废（与隐式 oo_rank 同）。
    ok = bool(tc_ok)
    out: Dict[str, Any] = {
        "family": FAMILY_TC,
        "ok": ok,
        "n_stocks": int(tc_stats.get("n_stocks") or n_stocks),
        "n_rows": tc_rows,
        "n_features": int(tc_stats.get("n_cols") or 0) or len(col_names or []),
        "n_dates": int(tc_stats.get("n_dates") or 0),
        "hits": int(tc_stats.get("hits") or 0),
        "elapsed_s": tc_elapsed,
        "x_shape": [
            tc_rows,
            int(tc_stats.get("n_cols") or 0) or len(col_names or []),
        ],
        "tc_rank": rank_row,
    }
    _copy_write_stats(tc_stats, out)
    _stamp_load_stats(
        out,
        n_requested=len(code_list),
        n_loaded=len(packs),
        failures=failures,
    )
    if rank_row.get("tc_rank_skipped") or rank_row.get("skipped"):
        out["tc_rank_skipped"] = True
    elif tc_ok and (not rank_ok):
        out["tc_rank_optional_failed"] = True
        logger.warning(
            "optional tc_rank failed after tc ok: %s",
            rank_row.get("error") or "unknown",
        )
    if not ok:
        out["error"] = tc_err or f"L1 tc 空面板（rows={tc_rows}）"
    return out


def _materialize_tc_rank(
    packs: Sequence[dict],
    *,
    progress_cb: ProgressCb,
) -> Dict[str, Any]:
    """开盘 tc_rank 与 tc 一起写。日线由调用方浅隔层传入，这里不再读一遍。"""
    from core.research.panel_matrix import collect_tau_compact
    from core.yhat.keys import TAU_Z_FEATURES

    t0 = time.perf_counter()
    packs = [row for row in (packs or []) if isinstance(row, dict)]
    if len(packs) < 2:
        return {
            "family": "tc_rank",
            "ok": False,
            "error": "有效日线不足",
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    _emit(progress_cb, 0, 1, f"L1 tc_rank：collect {len(packs)} 只…")

    def _pcb(done: int, total: int, message: str = "") -> None:
        _emit(
            progress_cb,
            done,
            total,
            message or f"L1 tc_rank {int(done)}/{int(total)}",
        )

    try:
        rank_stats: Dict[str, Any] = {}
        _x, _names, _ys, _dates, _metas, n_stocks = collect_tau_compact(
            packs,
            list(TAU_Z_FEATURES),
            tau_hm="open",
            include_alpha_tc=True,
            head="y_tc_rank",
            cache_head="tc_rank",
            progress_cb=_pcb,
            release_rows=True,
            stats_out=rank_stats,
        )
        n_rows = int(rank_stats.get("n_rows") or 0)
        n_stocks = int(rank_stats.get("n_stocks") or n_stocks)
    except Exception as exc:  # noqa: BLE001
        return {
            "family": "tc_rank",
            "ok": False,
            "error": str(exc),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    ok, err = l1_family_ok(rank_stats, label="tc_rank")
    out = {
        "family": "tc_rank",
        "ok": ok,
        "n_stocks": int(n_stocks),
        "n_rows": n_rows,
        "hits": int(rank_stats.get("hits") or 0),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "error": None if ok else (err or "empty tc_rank"),
    }
    _copy_write_stats(rank_stats, out)
    return out


def _materialize_oo_rank(
    codes: Sequence[str],
    *,
    lookback: int,
    horizon_days: int,
    progress_cb: ProgressCb,
    stock_bars: Optional[Dict[str, List[dict]]] = None,
    failures: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """oo_rank：默认同口径读 oo 的 L1；超额或无法复用 oo 指纹时才现算并写穿。"""
    from core.research.rank_day_panels import build_rank_day_panels

    t0 = time.perf_counter()
    if stock_bars is None:
        _emit(progress_cb, 0, 1, "L1 oo_rank：加载日线…")
        stock_bars, failures, _ = _stock_bar_items(codes, lookback=lookback)
    else:
        failures = list(failures or [])
    packs = [
        {"stock_code": c, "code": c, "bars": list(stock_bars.get(c) or [])}
        for c in codes
        if stock_bars.get(c)
    ]
    if len(packs) < 2:
        return {
            "family": FAMILY_OO_RANK,
            "ok": False,
            "error": f"有效日线不足（失败 {len(failures)}）",
            "n_stocks": len(packs),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    _emit(progress_cb, 0, 1, f"L1 oo_rank：build panels {len(packs)} 只…")

    def _pcb(done: int, total: int, message: str = "") -> None:
        _emit(
            progress_cb,
            done,
            total,
            message or f"L1 oo_rank {int(done)}/{int(total)}",
        )

    try:
        panels = build_rank_day_panels(
            packs,
            family="oo_rank",
            horizon_days=int(horizon_days),
            progress_cb=_pcb,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "family": FAMILY_OO_RANK,
            "ok": False,
            "error": str(exc),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    n = len(panels) if isinstance(panels, (list, dict)) else 0
    return {
        "family": FAMILY_OO_RANK,
        "ok": n > 0,
        "n_panels": n,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "error": None if n > 0 else "empty panels",
    }


def _eligible_minute_span(packs: Sequence[dict]) -> tuple:
    """有分钟线的股票数，以及这些分钟线覆盖的交易日数。"""
    days = set()
    eligible = 0
    for row in packs or []:
        if not isinstance(row, dict):
            continue
        bars = row.get("minute_bars")
        if not isinstance(bars, list) or not bars:
            continue
        eligible += 1
        for bar in bars:
            if not isinstance(bar, dict):
                continue
            day = str(bar.get("date") or "")[:10]
            if len(day) >= 10:
                days.add(day)
    return eligible, len(days)


def _clock_reaches_lake(row: dict, *, n_eligible: int, n_days: int) -> bool:
    """单钟：票数达 ``LAKE_COVER_FRAC``；天数与 L2 对齐为按日齐套。"""
    from core.research.materialize.cover_policy import cover_reaches, dates_reach_span

    try:
        stocks = int(row.get("n_stocks") or 0)
        dates = int(row.get("n_dates") or 0)
        need_days = int(n_days or 0)
    except (TypeError, ValueError):
        return False
    if not cover_reaches(stocks, n_eligible, minimum=2):
        return False
    return dates_reach_span(dates, need_days)


def _attach_minute_bars(packs: List[dict]) -> int:
    """给 packs 挂本地 5m；返回挂上分钟的票数。

    实现委托 ``panel_matrix.attach_minute_bars_slice``（测试可仍 patch 本函数）。
    """
    from core.research.panel_matrix import attach_minute_bars_slice

    return int(attach_minute_bars_slice(packs, 0, len(packs) if packs else 0))


def _tau_grid_clocks(clocks: Sequence[str] | None) -> List[str]:
    """分钟 τ 网格钟。未传时用建议网格。open / 09:30 不进这张表。"""
    from core.research.materialize.catalog import suggested_tau_clocks

    raw = clocks if clocks else suggested_tau_clocks()
    out: List[str] = []
    seen: set = set()
    for item in raw or []:
        key = str(item or "").strip()
        if not key or key.lower() in ("open", "09:30", "0930") or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def materialize_l1_tau_grid(
    codes: Sequence[str],
    *,
    lookback: int = 0,
    clocks: Sequence[str] | None = None,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """H1：按训练网格写 ``tc_HHMM`` L1（τc∪窗头列）。须本地 5m。

    ``lookback`` 忽略；固定 ``resolve_minute_lookback()``（与分钟 L2 同窗）。
    作废只落在这些分钟钟上。open 立方不读 ``tc_HHMM``，留着给日线物化。
    """
    from core.research.day_cube_gc import l2_invalidation_batch
    from core.research.materialize.cover_policy import resolve_minute_lookback

    _ = lookback
    with l2_invalidation_batch(clocks=_tau_grid_clocks(clocks)):
        return _materialize_l1_tau_grid_body(
            codes,
            lookback=int(resolve_minute_lookback()),
            clocks=clocks,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
        )


def _materialize_l1_tau_grid_body(
    codes: Sequence[str],
    *,
    lookback: int = 0,
    clocks: Sequence[str] | None = None,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    from core.research.materialize.cover_policy import resolve_minute_lookback
    from core.research.materialize.horizon_names import horizon_l1_feature_names
    from core.research.panel_matrix import collect_tau_grid_panels

    t0 = time.perf_counter()
    lookback = int(resolve_minute_lookback())
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    clock_list = _tau_grid_clocks(clocks)
    report: Dict[str, Any] = {
        "ok": False,
        "n_codes": len(code_list),
        "clocks": clock_list,
        "by_clock": {},
        "minute_attached": 0,
        "elapsed_s": 0.0,
    }
    if len(code_list) < 2 or not clock_list:
        report["error"] = "codes < 2 or empty tau clocks"
        return report

    _emit(progress_cb, 0, 1, "L1 τ 网格：加载日线…")
    try:
        stock_bars, failures, _ = _stock_bar_items(code_list, lookback=lookback)
    except Exception as exc:  # noqa: BLE001
        logger.warning("l1 tau grid bars failed: %s", exc)
        logger.debug("l1 tau grid bars failed", exc_info=True)
        report["error"] = str(exc) or type(exc).__name__
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        _emit(progress_cb, 1, 1, f"L1 τ 网格未完成 · {report['error']}")
        return report
    packs = [
        {"stock_code": c, "code": c, "bars": stock_bars.get(c) or []}
        for c in code_list
        if isinstance(stock_bars, dict) and stock_bars.get(c)
    ]
    if len(packs) < 2:
        report["error"] = f"有效日线不足（失败 {len(failures)}）"
        report["failures"] = list(failures or [])[:8]
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        return report

    # 仅探测首批是否够用；整池 5m 由 collect_tau_grid_panels 按批挂载
    from core.research.panel_matrix import _TAU_POOL_BATCH

    probe_n = min(len(packs), max(4, int(_TAU_POOL_BATCH)))
    probe = packs[:probe_n]
    try:
        attached_probe = _attach_minute_bars(probe)
    except Exception as exc:  # noqa: BLE001
        logger.warning("l1 tau grid minutes failed: %s", exc)
        logger.debug("l1 tau grid minutes failed", exc_info=True)
        report["error"] = str(exc) or type(exc).__name__
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        _emit(progress_cb, 1, 1, f"L1 τ 网格未完成 · {report['error']}")
        return report
    if attached_probe < 2:
        for row in probe:
            if isinstance(row, dict):
                row.pop("minute_bars", None)
        report["minute_attached"] = 0
        report["error"] = "本地 5m 不足（请先分钟增量/强更）"
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        return report
    eligible_probe, span_probe = _eligible_minute_span(probe)
    from core.research.materialize.cover_policy import (
        clamp_span_days,
        format_l1_clock_cover_error,
        scale_eligible_stocks,
    )

    # 有分钟的票数可按池比例外推；交易日跨度是共享日历，禁止 ×(池/探针)
    eligible = scale_eligible_stocks(
        eligible_probe, probe_n=probe_n, pool_n=len(packs)
    )
    span_days = int(span_probe or 0)
    for row in probe:
        if isinstance(row, dict):
            row.pop("minute_bars", None)

    feat_names = horizon_l1_feature_names()
    ok_n = 0
    if _cancelled(cancel_cb):
        report["error"] = "cancelled"
        report["ok"] = False
        report["minute_attached"] = 0
    else:
        try:
            summary = collect_tau_grid_panels(
                packs,
                feat_names,
                clock_list,
                include_alpha_tc=True,
                include_alpha_th=True,
                progress_cb=progress_cb,
                cancel_cb=cancel_cb,
            )
        except MaterializeRequired:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("l1 tau grid collect failed: %s", exc)
            logger.debug("l1 tau grid collect failed", exc_info=True)
            report["error"] = str(exc) or type(exc).__name__
            report["elapsed_s"] = round(time.perf_counter() - t0, 2)
            _emit(progress_cb, 1, 1, f"L1 τ 网格未完成 · {report['error']}")
            return report
        attached = int(summary.get("minute_attached") or 0)
        report["minute_attached"] = attached
        if attached > 0:
            eligible = max(eligible, attached)
        if summary.get("cancelled"):
            report["error"] = "cancelled"
            report["ok"] = False
        max_written_dates = 0
        for hm in clock_list:
            raw = (summary.get("by_clock") or {}).get(hm) or {}
            try:
                max_written_dates = max(max_written_dates, int(raw.get("n_dates") or 0))
            except (TypeError, ValueError):
                pass
        span_days = clamp_span_days(span_days, max_written_dates)
        report["lake_eligible"] = int(eligible)
        report["lake_span_days"] = int(span_days)
        for hm in clock_list:
            row = dict((summary.get("by_clock") or {}).get(hm) or {})
            if not row:
                row = {"ok": False, "error": "sparse"}
            report["by_clock"][hm] = row
            if _clock_reaches_lake(row, n_eligible=eligible, n_days=span_days):
                row["ok"] = True
                ok_n += 1
            else:
                row["ok"] = False
                row["error"] = row.get("error") or format_l1_clock_cover_error(
                    hm,
                    n_stocks=int(row.get("n_stocks") or 0),
                    n_dates=int(row.get("n_dates") or 0),
                    n_eligible=eligible,
                    n_days=span_days,
                )

    if report.get("error") == "cancelled":
        report["ok"] = False
    else:
        report["ok"] = bool(clock_list) and ok_n == len(clock_list)
        if not report["ok"] and not report.get("error"):
            sample = ""
            for hm in clock_list:
                bit = str((report.get("by_clock") or {}).get(hm, {}).get("error") or "")
                if bit:
                    sample = bit
                    break
            report["error"] = (
                f"τ 网格 L1 覆盖不足 ok={ok_n}/{len(clock_list)}"
                + (f" · {sample}" if sample else "")
            )
    report["clocks_ok"] = ok_n
    report["elapsed_s"] = round(time.perf_counter() - t0, 2)
    if report.get("error") == "cancelled":
        tail = "L1 τ 网格已取消"
    elif not report["ok"]:
        tail = f"L1 τ 网格未完成 · {report['elapsed_s']}s"
    else:
        tail = f"L1 τ 网格完成 · {report['elapsed_s']}s"
    _emit(progress_cb, 1, 1, tail)
    return report


def _batch_dates(bucket: Dict[str, Any] | None) -> List[str]:
    """作废批次里已记下、尚未落盘删除的决策日。"""
    if not isinstance(bucket, dict):
        return []
    out: List[str] = []
    seen = set()
    for raw in bucket.get("dates") or []:
        day = str(raw or "")[:10]
        if len(day) < 10 or day[4] != "-" or day[7] != "-" or day in seen:
            continue
        seen.add(day)
        out.append(day)
    out.sort()
    return out


def _open_window_start(codes: Sequence[str], lookback: int) -> str | None:
    """与 ``open_dates_for_universe`` 同源：oo∩tc 首个可建截面日。

    读不到覆盖或截面不可用时返回 ``None``（调用方 fail-closed）。
    """
    try:
        from core.research.materialize.coverage import (
            first_buildable_day,
            recent_pool_bar_dates,
        )

        base = recent_pool_bar_dates(int(lookback or 0), list(codes or []))
    except Exception:  # noqa: BLE001
        logger.error("open window start resolve failed", exc_info=True)
        return None
    if len(base) < 2:
        return None
    return first_buildable_day(list(codes or []), base, families=("oo", "tc"))


def _clip_dates_to_lookback(
    dates: Sequence[str],
    codes: Sequence[str],
    lookback: int,
    *,
    window_start: str | None = None,
) -> List[str]:
    """丢掉早于 lookback / 可建截面起点的日期（特征垫窗触达日）。

    优先用调用方传入的 ``window_start``（应与编排 ``first_buildable_day`` 同源）；
    未传时自行解析。覆盖日读不到或异常时返回空列表（fail-closed），
    禁止放行未裁剪垫窗日。
    """
    out: List[str] = []
    seen = set()
    for raw in dates or []:
        day = str(raw or "")[:10]
        if len(day) < 10 or day[4] != "-" or day[7] != "-" or day in seen:
            continue
        seen.add(day)
        out.append(day)
    if not out:
        return []
    start = str(window_start or "")[:10]
    if len(start) >= 10 and start[4] == "-" and start[7] == "-":
        return sorted(day for day in out if day >= start)
    start = str(_open_window_start(codes, lookback) or "")[:10]
    if len(start) < 10 or start[4] != "-" or start[7] != "-":
        logger.error(
            "clip touched to lookback: window start unavailable codes=%s lookback=%s",
            len(list(codes or [])),
            lookback,
        )
        return []
    return sorted(day for day in out if day >= start)


def _order_l1_families(families: Sequence[str]) -> List[str]:
    """含 oo 时把 oo_rank 放到队尾（P0 先齐，可选 rank 失败/取消不拖垮主族）。"""
    items = [str(f) for f in families]
    if FAMILY_OO not in items:
        return [f for f in items if f != FAMILY_OO_RANK] or items
    core = [f for f in items if f != FAMILY_OO_RANK]
    return core + [FAMILY_OO_RANK]


def materialize_l1(
    families: Sequence[str],
    codes: Sequence[str],
    *,
    lookback: int = BARS_DAILY_LOOKBACK,
    horizon_days: int = 1,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """按 family 物化 L1。返回 ``by_family`` 与汇总。

    作废只落在 open。分钟钟立方由分钟线物化自己拆、自己建。
    作废前先把会话日临时 open 立方抄走，供晋升后对照。
    """
    from core.research.day_cube_gc import l2_invalidation_batch

    try:
        from core.research.open_promote_report import hold_provisional_opens

        hold_provisional_opens()
    except Exception:  # noqa: BLE001
        logger.debug("hold provisional open before l1 failed", exc_info=True)
    with l2_invalidation_batch(clocks=["open"]) as bucket:
        report = _materialize_l1_body(
            families,
            codes,
            lookback=lookback,
            horizon_days=horizon_days,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
        )
        # flush 会清空 bucket。先把本批将要删的 open 日期留在报告上，
        # 编排按这个名单把每一套宇宙的立方写回去。垫窗触达日裁掉，避免
        # 把 open 期望窗拉到 lookback 之前。
        if isinstance(report, dict):
            ws = report.get("open_window_start")
            if not (isinstance(ws, str) and len(ws) >= 10):
                ws = _open_window_start(codes, int(lookback or 0))
            report["open_window_start"] = ws
            report["open_dates_dropped"] = _clip_dates_to_lookback(
                _batch_dates(bucket),
                codes,
                int(lookback or 0),
                window_start=ws if isinstance(ws, str) else None,
            )
            if bucket.get("all_dates"):
                report["open_dates_dropped_all"] = True
        return report


def _materialize_l1_body(
    families: Sequence[str],
    codes: Sequence[str],
    *,
    lookback: int = BARS_DAILY_LOOKBACK,
    horizon_days: int = 1,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    requested = normalize_families(families)
    implicit_rank = FAMILY_OO in requested and FAMILY_OO_RANK not in requested
    fams = _order_l1_families(requested)
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    p0_requested = [f for f in requested if f != FAMILY_OO_RANK]
    report: Dict[str, Any] = {
        "ok": True,
        "families": fams,
        "n_codes": len(code_list),
        "by_family": {},
        "elapsed_s": 0.0,
    }
    if len(code_list) < 2:
        report["ok"] = False
        report["error"] = "codes < 2"
        return report
    t0 = time.perf_counter()
    n = len(fams)
    shared_bars: Optional[Dict[str, List[dict]]] = None
    shared_failures: List[str] = []
    shared_loaded_n = 0
    if any(
        fam in fams
        for fam in (FAMILY_OO, FAMILY_TC, FAMILY_OO_RANK)
    ):
        _emit(progress_cb, 0, max(1, n), "L1：加载日线…")
        shared_bars, shared_failures, shared_items = _stock_bar_items(
            code_list, lookback=lookback
        )
        shared_loaded_n = len(shared_items)
        _stamp_load_stats(
            report,
            n_requested=len(code_list),
            n_loaded=shared_loaded_n,
            failures=shared_failures,
        )
        load_ok, load_err = _load_coverage_ok(len(code_list), shared_failures)
        if shared_failures and load_ok:
            logger.warning(
                "L1 daily load partial failed=%s/%s sample=%s",
                len(shared_failures),
                len(code_list),
                ",".join(shared_failures[:8]),
            )
        if not load_ok:
            # 尚未写湖：旧立方仍对旧湖。整窗作废只会逼千日冷建，这里只失败返回。
            report["ok"] = False
            report["p0_failed"] = True
            report["error"] = load_err
            report["elapsed_s"] = round(time.perf_counter() - t0, 2)
            _emit(progress_cb, max(1, n), max(1, n), load_err)
            return report

    def _p0_ok() -> bool:
        if not p0_requested:
            return False
        return all(
            bool((report["by_family"].get(f) or {}).get("ok")) for f in p0_requested
        )

    from core.research.materialize.pool import shared_worker_pool
    from core.research.oo_model_compact import _resolve_workers

    pool_n = _resolve_workers(max(len(code_list), 1), None)
    with shared_worker_pool(pool_n):
        for i, fam in enumerate(fams):
            if _cancelled(cancel_cb):
                # 显式未要 oo_rank：P0 已齐时取消只跳过可选 rank，不把整次 L1 打失败
                # （否则日线物化卡在 oo_rank 加载日线时一取消，oo/tc 成果也算失败）。
                if fam == FAMILY_OO_RANK and implicit_rank and _p0_ok():
                    report["note"] = "cancelled during optional oo_rank"
                    logger.info("L1 cancel during optional oo_rank; P0 kept")
                    break
                report["ok"] = False
                report["error"] = "cancelled"
                break
            if (
                fam == FAMILY_OO_RANK
                and implicit_rank
                and not (report["by_family"].get(FAMILY_OO) or {}).get("ok")
            ):
                continue
            fam_cb = _step_progress(progress_cb, i, n)
            fam_cb(0, 1, f"L1 {fam}（{i + 1}/{n}）…")
            try:
                if fam == FAMILY_OO:
                    row = _materialize_oo(
                        code_list,
                        lookback=lookback,
                        horizon_days=horizon_days,
                        progress_cb=fam_cb,
                        stock_bars=shared_bars,
                        failures=shared_failures,
                    )
                elif fam == FAMILY_TC:
                    row = _materialize_tc(
                        code_list,
                        lookback=lookback,
                        progress_cb=fam_cb,
                        stock_bars=shared_bars,
                        failures=shared_failures,
                    )
                elif fam == FAMILY_OO_RANK:
                    oo_row = report["by_family"].get(FAMILY_OO) or {}
                    if oo_row.get("ok") and _rank_skip_on_no_write(oo_row):
                        row = {
                            "family": FAMILY_OO_RANK,
                            "ok": True,
                            "skipped": True,
                            "oo_rank_skipped": True,
                            "hits": int(oo_row.get("hits") or 0),
                            "n_written": 0,
                            "elapsed_s": 0.0,
                            "error": None,
                        }
                    else:
                        row = _materialize_oo_rank(
                            code_list,
                            lookback=lookback,
                            horizon_days=horizon_days,
                            progress_cb=fam_cb,
                            stock_bars=shared_bars,
                            failures=shared_failures,
                        )
                else:
                    row = {"family": fam, "ok": False, "error": "unknown family"}
            except MaterializeRequired:
                raise
            except Exception as exc:  # noqa: BLE001 — 一族失败仍留下报告，后面的族继续
                logger.exception("L1 %s failed", fam)
                row = {
                    "family": fam,
                    "ok": False,
                    "error": str(exc) or type(exc).__name__,
                }
            report["by_family"][fam] = row
            if row.get("tc_rank_optional_failed"):
                report["tc_rank_optional_failed"] = True
            if row.get("tc_rank_skipped"):
                report["tc_rank_skipped"] = True
            if row.get("oo_rank_skipped") or (
                row.get("skipped") and fam == FAMILY_OO_RANK
            ):
                report["oo_rank_skipped"] = True
            if not row.get("ok"):
                if fam == FAMILY_OO_RANK and implicit_rank and _p0_ok():
                    report["oo_rank_optional_failed"] = True
                    logger.warning(
                        "optional oo_rank failed after P0 ok: %s",
                        row.get("error") or "unknown",
                    )
                else:
                    report["ok"] = False
                    if not str(report.get("error") or "").strip():
                        report["error"] = str(
                            row.get("error") or f"L1 {fam} 未完成"
                        )
            # 一族做完就丢掉面板/立方缓存，避免 800×多 family 叠在同一进程把 web 拖死
            try:
                from core.research.day_cube import clear_memory

                clear_memory()
            except Exception:  # noqa: BLE001
                logger.debug("clear day cube memory after %s failed", fam, exc_info=True)
            try:
                import gc

                gc.collect()
            except Exception:  # noqa: BLE001
                pass
    touched: set = set()
    full_n = 0
    tail_days = 0
    seconds: Dict[str, Any] = {}
    for fam, row in (report.get("by_family") or {}).items():
        if not isinstance(row, dict):
            continue
        try:
            seconds[str(fam)] = float(row.get("elapsed_s") or 0.0)
        except (TypeError, ValueError):
            seconds[str(fam)] = 0.0
        if str(fam) not in (FAMILY_OO, FAMILY_TC):
            continue
        for raw in row.get("touched_dates") or []:
            day = str(raw or "")[:10]
            if len(day) >= 10:
                touched.add(day)
        full_n += int(row.get("n_full_recompute") or 0)
        tail_days = max(tail_days, int(row.get("tail_days") or 0))
        rank = row.get("tc_rank") if isinstance(row.get("tc_rank"), dict) else None
        if rank:
            try:
                seconds["tc_rank"] = float(rank.get("elapsed_s") or 0.0)
            except (TypeError, ValueError):
                seconds["tc_rank"] = 0.0
    report["seconds"] = seconds
    # 全量重算会把特征垫窗日也写进 touched；open 立方只跟可建截面起点对齐编排。
    ws = _open_window_start(code_list, int(lookback or 0))
    report["open_window_start"] = ws
    report["touched_dates"] = _clip_dates_to_lookback(
        sorted(touched),
        code_list,
        int(lookback or 0),
        window_start=ws,
    )
    report["n_full_recompute"] = full_n
    report["tail_days"] = tail_days
    report["elapsed_s"] = round(time.perf_counter() - t0, 2)
    # P0 = oo/tc 主族；rank 降级不记 p0_failed，避免整窗作废。
    p0_failed = False
    for fam in (FAMILY_OO, FAMILY_TC):
        if fam not in fams:
            continue
        row = report.get("by_family", {}).get(fam)
        if isinstance(row, dict) and not row.get("ok"):
            p0_failed = True
            break
    if str(report.get("error") or "") == "cancelled":
        p0_failed = False
    report["p0_failed"] = bool(p0_failed)
    if p0_failed:
        # 够格票没写上时，本窗 open 立方里的 μ/σ 已经不能用。先整段作废，
        # 编排不再把这批日期建成终态。取消 / 仅 rank 降级不砸窗。
        try:
            from core.research.day_cube_gc import note_stale_dates
            from core.research.materialize.coverage import recent_pool_bar_dates

            days = recent_pool_bar_dates(int(lookback or 0), code_list)
            if days:
                note_stale_dates(days)
        except Exception:  # noqa: BLE001
            logger.debug("drop open window after l1 failure failed", exc_info=True)
    from core.research.materialize.progress import STEP_SCALE

    if report.get("ok"):
        tail = f"L1 完成 · {report['elapsed_s']}s"
    elif str(report.get("error") or "") == "cancelled":
        tail = "L1 已取消"
    else:
        tail = str(report.get("error") or "L1 未完成")
    _emit(
        progress_cb,
        max(1, n) * STEP_SCALE,
        max(1, n) * STEP_SCALE,
        tail,
    )
    return report
