"""观察池日线缓存覆盖与仅刷新日线（数据中心）。"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.data.policy import BARS_DAILY_LOOKBACK
from core.numbers import date_key
from core.watching.store import WATCHING_MAX_SIZE

logger = logging.getLogger(__name__)


def bars_daily_fetch_limit(lookback: int = BARS_DAILY_LOOKBACK) -> int:
    """拉日 K 的条数：lookback 个交易日，再垫 alpha_oo 特征窗。"""
    lb = max(40, int(lookback or BARS_DAILY_LOOKBACK))
    pad = 62
    try:
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        pad = max(35, int(ALPHA_OO_PANEL_WINDOW))
    except Exception:  # noqa: BLE001
        logger.debug("cluster daily fetch pad fallback", exc_info=True)
    return lb + pad





def _lake_has_any_family(code: str) -> bool:
    """盘上是否仍有任意 L1 family（无 oo meta 时也要能失效 tc* / hz_*）。"""
    try:
        from core.research.feature_lake import panel_npz_exists, peek_stock_dates
        from core.research.lake_bridge import (
            FAMILY_OO,
            FAMILY_OO_RANK,
            list_hz_l1_families,
            list_tc_l1_families,
        )

        fams = [
            FAMILY_OO,
            FAMILY_OO_RANK,
            *list(list_tc_l1_families() or ()),
            *list(list_hz_l1_families() or ()),
        ]
        for fam in fams:
            try:
                if panel_npz_exists(fam, code):
                    return True
            except Exception:  # noqa: BLE001
                try:
                    exists, _ = peek_stock_dates(fam, code)
                    if exists:
                        return True
                except Exception:  # noqa: BLE001
                    continue
        return False
    except Exception:  # noqa: BLE001
        logger.debug("lake family probe failed code=%s", code, exc_info=True)
        return False


def _current_bars_and_fp(
    code: str, *, fetch_limit: int
) -> Tuple[List[dict], str]:
    """刷新后的本地日线序列与价量指纹。读失败返回 ``([], "")``。"""
    try:
        from core.data.facade import bars_and_source
        from core.research.panel_fingerprint import bars_fingerprint

        bars, _src = bars_and_source(
            code,
            limit=max(40, int(fetch_limit or 40)),
            offline_ok=True,
            offline_only=True,
        )
        seq = [b for b in (bars or []) if isinstance(b, dict)]
        return seq, bars_fingerprint(seq)
    except Exception:  # noqa: BLE001
        logger.debug("bars fingerprint after refresh failed code=%s", code, exc_info=True)
        return [], ""


def expected_latest_daily_bar_date(*, now: Optional[datetime] = None) -> str:
    """研究侧期望的最新完整日线日期（A 股 15:05 前仍用上一交易日）。"""
    from core.market.calendar import expected_latest_daily_bar_date as _as_of

    return _as_of(now=now)


def _daily_cover_for_code(code: str) -> Dict[str, Optional[str]]:
    """只读 meta 的末 bar 日和写入时间，不拉全日线。"""
    empty: Dict[str, Optional[str]] = {"date_max": None, "fetched_at": None}
    try:
        from core.ports.market import resolve_market_code
        from core.store import peek_daily_cache_meta

        market, sym = resolve_market_code(code)
        meta = peek_daily_cache_meta(market, sym)
        if not meta:
            return empty
        fetched = str(meta.get("fetched_at") or "").strip()[:19] or None
        return {
            "date_max": date_key(meta.get("date_max")) or None,
            "fetched_at": fetched,
        }
    except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
        return empty


def _last_bar_date_for_code(code: str) -> Optional[str]:
    """只读 meta.date_max，不拉全日线（覆盖状态热路径）。"""
    return _daily_cover_for_code(code).get("date_max")


def _cached_daily_bar_count(code: str) -> Optional[int]:
    """本地日 K 条数；读不到 meta 时返回 None（不当成短仓）。"""
    try:
        from core.ports.market import resolve_market_code
        from core.store import peek_daily_cache_meta

        market, sym = resolve_market_code(code)
        meta = peek_daily_cache_meta(market, sym)
        if not meta or meta.get("bar_count") is None:
            return None
        return int(meta.get("bar_count") or 0)
    except Exception:  # noqa: BLE001
        return None


def build_bars_status(*, watching_limit: int = WATCHING_MAX_SIZE) -> Dict[str, Any]:
    """汇总观察池截断后的日线末 bar 覆盖。"""
    from core.market.calendar import prev_trading_day
    from quant.research.bars_daily import (
        bars_session_date,
        needs_force_latest_bars,
        read_force_latest_bars_marker,
    )
    from quant.research.watching_universe import clamp_watching_limit, merge_cluster_universe

    limit = clamp_watching_limit(watching_limit, WATCHING_MAX_SIZE)
    watchlist: List[Any] = []
    try:
        from core.watching.store import read_watching

        watchlist = list((read_watching() or {}).get("watchlist") or [])
    except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
        watchlist = []

    uni = merge_cluster_universe(
        watchlist,
        [],
        watching_limit=limit,
        universe_mode="watching",
    )
    codes = [str(c).strip() for c in (uni.get("codes") or []) if str(c).strip()]
    expected = expected_latest_daily_bar_date()
    session = bars_session_date()

    at_expected = 0
    stale = 0
    missing = 0
    date_counts: Dict[str, int] = {}
    lag_counts: Dict[int, int] = {}
    last_min = ""
    last_max = ""
    last_fetched = ""
    fetched_days: List[str] = []

    def _trading_lag(last: str, expect: str) -> int:
        if not last or not expect or last >= expect:
            return 0
        n = 0
        d = expect
        while d and d > last and n < 30:
            d = str(prev_trading_day(d) or "")[:10]
            n += 1
        return n

    for code in codes:
        cover = _daily_cover_for_code(code)
        lb = cover.get("date_max")
        fetched = str(cover.get("fetched_at") or "")
        if fetched:
            fetched_days.append(fetched[:10])
        if fetched and fetched > last_fetched:
            last_fetched = fetched
        if not lb:
            missing += 1
            lag_counts[-1] = lag_counts.get(-1, 0) + 1
            continue
        date_counts[lb] = date_counts.get(lb, 0) + 1
        if not last_min or lb < last_min:
            last_min = lb
        if not last_max or lb > last_max:
            last_max = lb
        if expected and lb >= expected:
            at_expected += 1
            lag_counts[0] = lag_counts.get(0, 0) + 1
        else:
            stale += 1
            lag = _trading_lag(lb, expected) if expected else 1
            lag_counts[lag] = lag_counts.get(lag, 0) + 1

    total = len(codes)
    coverage_ok = bool(total) and stale == 0 and missing == 0
    dist = sorted(date_counts.items(), key=lambda x: (-x[1], x[0]))[:6]
    marker = read_force_latest_bars_marker()

    span_days = 0
    if last_min and last_max:
        try:
            d0 = datetime.strptime(last_min[:10], "%Y-%m-%d")
            d1 = datetime.strptime(last_max[:10], "%Y-%m-%d")
            span_days = max(0, (d1 - d0).days)
        except (ValueError, TypeError):
            span_days = 0

    try:
        from core.store import bars_backend

        backend = bars_backend()
    except Exception:  # noqa: BLE001
        backend = "unknown"

    lag_distribution = [
        {
            "lag": int(k),
            "label": "Missing" if int(k) < 0 else ("齐" if int(k) == 0 else f"缺{int(k)}"),
            "count": int(v),
        }
        for k, v in sorted(lag_counts.items(), key=lambda x: (x[0] < 0, x[0]))
        if v
    ]

    return {
        "success": True,
        "session_date": session,
        "expected_latest_bar": expected or None,
        "watching_limit": limit,
        "universe_count": total,
        "universe_mode": "watching",
        "at_expected": at_expected,
        "stale": stale,
        "missing": missing,
        "coverage_ok": coverage_ok,
        "coverage_pct": round((100 * at_expected) / total, 1) if total else 0.0,
        "needs_force_latest_bars": bool(needs_force_latest_bars(session_date=session)),
        "last_bar_min": last_min or None,
        "last_bar_max": last_max or None,
        "last_fetched_at": last_fetched or None,
        # 与 last_fetched_at 同一写入日的票数：避免单票补拉把「上次更新」显示成全池
        "last_fetched_count": (
            sum(1 for d in fetched_days if d == last_fetched[:10])
            if last_fetched
            else 0
        ),
        "last_bar_span_days": span_days,
        "last_bar_aligned": bool(
            coverage_ok
            and expected
            and last_min
            and last_max
            and last_min == last_max == expected
        ),
        "bars_backend": backend,
        "bar_fields": ["open", "high", "low", "close", "volume"],
        "as_of_rule": "trading_day_before_1505_prev",
        "date_distribution": [{"date": d, "count": c} for d, c in dist],
        "lag_distribution": lag_distribution,
        "forced_marker": marker if marker else None,
        "refresh_job": _safe_bars_refresh_job_snapshot(),
        "bars_diff": _bars_refresh_diff_snapshot(),
        "sina_latency": _sina_daily_latency_snapshot(),
    }


def _sina_daily_latency_snapshot() -> Dict[str, Any]:
    try:
        from adapters.market.sina_latency import sina_daily_latency_snapshot

        snap = sina_daily_latency_snapshot()
        if isinstance(snap, dict):
            return snap
    except Exception:  # noqa: BLE001
        logger.debug("sina daily latency snapshot failed", exc_info=True)
    return {"n": 0, "window": 60}


def _bars_refresh_diff_snapshot() -> Optional[Dict[str, Any]]:
    try:
        from quant.research.bars_diff import read_bars_refresh_diff

        return read_bars_refresh_diff()
    except Exception:  # noqa: BLE001
        logger.debug("bars diff snapshot for status failed", exc_info=True)
        return None


def _bars_refresh_job_snapshot() -> Optional[Dict[str, Any]]:
    from core.platform.job_progress import bars_refresh_job
    from core.platform.job_progress import public_refresh_job_snapshot

    return public_refresh_job_snapshot(
        bars_refresh_job,
        result_summary_key="bars_refresh",
    )


def _safe_bars_refresh_job_snapshot() -> Optional[Dict[str, Any]]:
    try:
        return _bars_refresh_job_snapshot()
    except Exception:  # noqa: BLE001 — 覆盖状态不因 Job 槽读失败整页空白
        logger.debug("bars refresh job snapshot failed", exc_info=True)
        return None


def _prune_watching_still_missing_daily(
    codes: Sequence[str],
    *,
    aligned_before: int,
    remote_n: int,
) -> Optional[Dict[str, Any]]:
    """刷新后仍无本地日 K meta 的票：剔出观察池，并按 max_size 补齐。

    安全闸：池大体健康才自动剔（避免整仓读失败时误删大半观察池）。
    """
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    n = len(code_list)
    if n < 1:
        return None
    still_missing = [c for c in code_list if not _last_bar_date_for_code(c)]
    if not still_missing:
        return None
    # 本批大体成功：已齐或远端成功覆盖过半，且缺失只数不大
    healthy = int(aligned_before or 0) + int(remote_n or 0)
    max_drop = max(8, int(0.02 * n))
    if healthy < max(1, int(0.5 * n)) or len(still_missing) > max_drop:
        logger.info(
            "skip auto-prune missing daily: missing=%s healthy=%s/%s max_drop=%s",
            len(still_missing),
            healthy,
            n,
            max_drop,
        )
        return {
            "skipped": True,
            "reason": "pool_unhealthy_or_too_many_missing",
            "missing_count": len(still_missing),
            "missing_sample": still_missing[:12],
            "healthy": healthy,
            "universe": n,
            "max_drop": max_drop,
        }
    try:
        from core.watching.store import remove_watchlist_items

        out = remove_watchlist_items(still_missing, refill=True, blacklist=True)
    except Exception:  # noqa: BLE001
        logger.exception("auto-prune watching missing daily failed")
        return {
            "skipped": True,
            "reason": "prune_failed",
            "missing_count": len(still_missing),
            "missing_sample": still_missing[:12],
        }
    removed = list(out.get("removed") or [])
    return {
        "skipped": False,
        "removed_count": int(out.get("removed_count") or len(removed)),
        "added": int(out.get("added") or 0),
        "removed": removed[:20],
        "message": str(out.get("message") or ""),
        "count": int(out.get("count") or 0),
    }


def refresh_bars_only(
    *,
    watching_limit: int = WATCHING_MAX_SIZE,
    lookback: int = BARS_DAILY_LOOKBACK,
    mode: str = "topup",
    progress_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    """仅更新观察池日线，不跑 OLS 分组。

    ``mode=topup``：末 bar 未齐 as-of 的只补新日期（已有日不动）；本地太短或前复权重锚则整窗替换。
    ``mode=full``：全池整窗替换（仓坏/复权问题兜底）。
    走进程池并行拉取，避免主进程 ak_lock 把 4 线程串成单通道后 360s 超时。
    刷新后仍无本地日 K 的票会自动剔出观察池（池大体健康时），并按目标只数补齐。
    """
    from quant.research.bars_daily import (
        bars_session_date,
        mark_force_latest_bars_done,
        read_force_latest_bars_marker,
    )
    from quant.research.watching_universe import clamp_watching_limit, merge_cluster_universe

    limit = clamp_watching_limit(watching_limit, WATCHING_MAX_SIZE)
    lb = max(40, int(lookback or BARS_DAILY_LOOKBACK))
    fetch_limit = bars_daily_fetch_limit(lb)
    mode_s = str(mode or "topup").strip().lower()
    if mode_s not in ("full", "topup"):
        mode_s = "topup"
    do_full = mode_s == "full"
    watchlist: List[Any] = []
    try:
        from core.watching.store import read_watching

        watchlist = list((read_watching() or {}).get("watchlist") or [])
    except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
        watchlist = []

    uni = merge_cluster_universe(
        watchlist,
        [],
        watching_limit=limit,
        universe_mode="watching",
    )
    codes = [str(c).strip() for c in (uni.get("codes") or []) if str(c).strip()]
    n_codes = len(codes)
    if n_codes < 1:
        return {
            "success": False,
            "error": "观察池为空，无法更新日线",
            "watching_limit": limit,
            "universe_count": 0,
            "mode": mode_s,
        }

    bars_session = bars_session_date()
    expected = expected_latest_daily_bar_date()

    def _on_progress(msg: str, cur: int = 0, tot: int = 0) -> None:
        if not progress_cb:
            return
        try:
            progress_cb(msg, int(cur or 0), int(tot or n_codes or 1))
        except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
            pass

    # full_codes：整窗（无仓、条数短于拉取窗、或 mode=full）。末根已齐时增量会跳过远端，短仓必须整窗。
    # tail_codes：末 bar 落后，但本地条数已够，只补缺口。
    full_codes: List[str] = []
    tail_codes: List[str] = []
    aligned_n = 0
    if do_full:
        full_codes = list(codes)
    else:
        for code in codes:
            lb_date = _last_bar_date_for_code(code)
            stale = (not lb_date) or bool(expected and lb_date < expected)
            n_bars = _cached_daily_bar_count(code)
            thin = n_bars is not None and n_bars < fetch_limit
            if not stale and not thin:
                aligned_n += 1
                continue
            if thin or not lb_date:
                full_codes.append(code)
            else:
                tail_codes.append(code)

    need = full_codes + tail_codes
    before_series = None
    try:
        from quant.research.bars_diff import load_cn_qfq_series

        before_series = load_cn_qfq_series(codes)
    except Exception:  # noqa: BLE001
        logger.exception("bars diff snapshot failed")
        before_series = None
    remote_n = 0
    failed_n = 0
    chunk = 32
    n_need = len(need)
    pulled = 0

    def _pull(part_codes: List[str], *, incremental: bool) -> None:
        nonlocal remote_n, failed_n, pulled
        if not part_codes or svc is None:
            return
        for i in range(0, len(part_codes), chunk):
            part = part_codes[i : i + chunk]
            try:
                packs = svc.get_bars_batch(
                    part,
                    limit=fetch_limit,
                    cache_max_age_hours=0,
                    incremental=incremental,
                    # L0 是唯一允许写仓的批量路径：显式放行，避免被消费上下文误禁
                    write_cache=True,
                    timeout=60.0,
                )
            except Exception:  # noqa: BLE001
                logger.exception("bars batch refresh failed at offset %s", i)
                packs = []
                failed_n += len(part)
            for code, pack in zip(part, packs or []):
                if not isinstance(pack, dict):
                    failed_n += 1
                    continue
                src = str(pack.get("data_source") or "")
                bars = pack.get("bars") or []
                # 远端失败退回旧仓时来源是 cache:stale：有 K 线也不算成功
                if src == "cache:stale" or src.startswith("cache:stale"):
                    failed_n += 1
                elif bars and (
                    "akshare" in src
                    or (src and not src.startswith("cache"))
                ):
                    remote_n += 1
                elif not bars:
                    failed_n += 1
            pulled += len(part)
            _on_progress(
                f"拉日线 {pulled}/{n_need}（远端 {remote_n} · 失败 {failed_n} · 已齐 {aligned_n} · 窗 {lb} 日）",
                aligned_n + pulled,
                n_codes,
            )

    svc = None
    if n_need:
        _on_progress(
            f"拉日线 0/{n_need}（已齐 {aligned_n} · 窗 {lb} 日 · 进程池并行）",
            aligned_n,
            n_codes,
        )
        try:
            from core.data.service import get_research_service

            svc = get_research_service()
        except Exception:  # noqa: BLE001
            logger.exception("research service unavailable for bars refresh")
            svc = None
        if svc is None:
            failed_n = n_need
        else:
            _pull(full_codes, incremental=False)
            _pull(tail_codes, incremental=True)
    else:
        _on_progress(
            f"日线已齐 as-of {expected or '—'}（{aligned_n}/{n_codes} · 窗 {lb} 日）",
            n_codes,
            n_codes,
        )

    bars_refresh = {
        "requested": True,
        "force_latest": not do_full,
        "full_window": do_full,
        "mode": mode_s,
        "remote_count": int(remote_n),
        "total": int(n_codes),
        "cache_count": int(aligned_n),
        "gap_count": int(n_need),
        "full_count": len(full_codes),
        "tail_count": len(tail_codes),
        "fetch_limit": int(fetch_limit),
        "failed_count": int(failed_n),
        "note": (
            f"{'强更日 K（L0）' if do_full else '增量补齐（L0）'}"
            f"（窗 {lb} 日 · 拉 {fetch_limit} 根 · 整窗 {len(full_codes)} · 缺口 {len(tail_codes)} · 已齐 {aligned_n}）"
        ),
        "manual_refresh": True,
        "session_date": bars_session,
        "pool": "process",
    }
    if need:
        try:
            from core.research.feature_lake import read_stock_meta
            from core.research.lake_bridge import FAMILY_OO, invalidate_l1_many
            from core.research.materialize.coverage import l1_invalidate_decision
            from quant.research.bars_diff import daily_bars_change, series_from_bars

            stale: List[str] = []
            since: Dict[str, str] = {}
            tail_kept = 0
            for code in need:
                try:
                    meta = read_stock_meta(FAMILY_OO, code)
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "read oo meta for invalidate failed code=%s", code, exc_info=True
                    )
                    meta = None
                stored = (
                    str(meta.get("bars_fp") or "")
                    if isinstance(meta, dict)
                    else None
                )
                if stored is None:
                    # 无 oo meta：日线已动且盘上仍有 tc*/hz_* 等 → 仍失效
                    if _lake_has_any_family(code):
                        stale.append(code)
                    continue
                if not stored:
                    # 旧湖没有价量指纹，无法判断追尾还是改写 → 保守整票作废
                    stale.append(code)
                    continue
                bars, current = _current_bars_and_fp(code, fetch_limit=fetch_limit)
                if not l1_invalidate_decision(stored, current):
                    continue
                kind, changed_day = daily_bars_change(
                    (before_series or {}).get(code) if before_series else None,
                    series_from_bars(bars),
                )
                if kind in ("tail", "same"):
                    # 只追尾/无历史改写：保留 L1，让物化走后缀 merge，L2 历史立方不动
                    tail_kept += 1
                    continue
                stale.append(code)
                if kind == "revised" and changed_day:
                    since[code] = changed_day
            if stale:
                dropped = invalidate_l1_many(stale, since_by_code=since)
                if isinstance(dropped, dict):
                    bars_refresh["l2_dates_dropped"] = int(dropped.get("l2_dates_dropped") or 0)
                    bars_refresh["l2_hashes_pruned"] = int(dropped.get("l2_hashes_pruned") or 0)
            bars_refresh["l1_invalidated"] = len(stale)
            bars_refresh["l1_tail_kept"] = int(tail_kept)
        except Exception:  # noqa: BLE001
            logger.debug("feature lake invalidate after bars refresh failed", exc_info=True)

    if failed_n <= 0:
        mark_force_latest_bars_done(
            session_date=bars_session,
            remote_count=int(remote_n),
            total=int(n_codes),
        )
    else:
        # 本批有失败：清掉盘中误写的同会话标记，避免 UI 仍显示「今日已刷」
        try:
            from core.paths import BARS_FORCED_SESSION_PATH

            if os.path.isfile(BARS_FORCED_SESSION_PATH):
                marked = read_force_latest_bars_marker()
                if str(marked.get("session_date") or "")[:10] == bars_session:
                    os.remove(BARS_FORCED_SESSION_PATH)
        except Exception:  # noqa: BLE001
            logger.debug("clear forced bars marker on failure skipped", exc_info=True)
    if before_series is not None:
        try:
            from quant.research.bars_diff import (
                diff_daily_series,
                load_cn_qfq_series,
                write_bars_refresh_diff,
            )

            after_series = load_cn_qfq_series(codes)
            if after_series is not None:
                diff = diff_daily_series(
                    before_series,
                    after_series,
                    mode=mode_s,
                    universe_count=n_codes,
                )
                write_bars_refresh_diff(diff)
                bars_refresh["diff"] = {
                    "headline": diff.get("headline"),
                    "price_count": diff.get("price_count"),
                    "volume_count": diff.get("volume_count"),
                    "tail_count": diff.get("tail_count"),
                    "unchanged_count": diff.get("unchanged_count"),
                    "compared": diff.get("compared"),
                }
        except Exception:  # noqa: BLE001
            logger.exception("bars diff compare failed")
    try:
        from core.store import bars_backend
        from core.store_bars_sqlite import checkpoint_bars_db

        if bars_backend() == "sqlite":
            bars_refresh["bars_wal"] = checkpoint_bars_db(mode="TRUNCATE")
    except Exception:  # noqa: BLE001
        logger.debug("bars wal checkpoint after refresh failed", exc_info=True)

    prune_meta = _prune_watching_still_missing_daily(
        codes,
        aligned_before=aligned_n,
        remote_n=remote_n,
    )
    if prune_meta:
        bars_refresh["watching_pruned"] = prune_meta

    status = build_bars_status(watching_limit=limit)
    return {
        "success": True,
        "task": "bars_refresh",
        "mode": mode_s,
        "watching_limit": limit,
        "universe_count": int(status.get("universe_count") or n_codes),
        "lookback": lb,
        "bars_refresh": bars_refresh,
        "status": status,
        "watching_pruned": prune_meta or None,
    }
