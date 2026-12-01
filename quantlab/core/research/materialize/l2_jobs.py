"""L2 DayCube 物化：按日 × 宇宙 × clock ensure。"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.research.materialize.catalog import normalize_clocks
from core.research.materialize.cover_policy import LAKE_COVER_FRAC

logger = logging.getLogger(__name__)

ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]

# 收尾补扫单轮最多补建多少天，避免某个持续失败日把耗时拖长
_OPEN_BACKFILL_MAX_DAYS = 20


def _emit(cb: ProgressCb, cur: int, tot: int, msg: str) -> None:
    if not cb:
        return
    try:
        cb(int(cur), max(1, int(tot)), str(msg or ""))
    except Exception:  # noqa: BLE001
        logger.debug("materialize l2 progress_cb failed", exc_info=True)


def _cancelled(cb: CancelCb) -> bool:
    if not cb:
        return False
    try:
        return bool(cb())
    except Exception:  # noqa: BLE001
        return False


def _resolve_dates(
    dates: Sequence[str] | None,
    *,
    lookback_days: int,
    codes: Sequence[str] | None = None,
    allow_calendar_fallback: bool = True,
) -> List[str]:
    """未指定日期时跟本地够格成交日；可选再退交易日日历。

    物化链路传 ``allow_calendar_fallback=False``：codes 非空但覆盖空 → ``[]``，
    禁止用自然日生成没有行情的期望窗。
    """
    explicit = sorted(
        {str(d)[:10] for d in (dates or []) if len(str(d or "")[:10]) >= 10}
    )
    if explicit:
        return explicit
    try:
        n = int(lookback_days or 60)
    except (TypeError, ValueError):
        n = 60
    n = max(2, min(1500, n))
    from core.research.materialize.coverage import (
        recent_pool_bar_dates,
        recent_trading_days,
    )

    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    pooled = recent_pool_bar_dates(n, code_list)
    if len(pooled) >= 2:
        return pooled
    # codes 非空却读不到覆盖时，物化链路禁止用自然日硬撑期望窗。
    if (not allow_calendar_fallback) and code_list:
        return []
    return recent_trading_days(n)


def _open_slim_by_day(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    window_days: Optional[Sequence[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """一次性算出 open 立方要用的 τ 池 slim（按日）。

    只覆盖 ``days``（待办日）；``window_days`` 是整体回看窗，用来把每票日线
    限制到「最早待办日→窗末」这一段，避免全历史重扫。
    """
    day_list = [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    if not day_list:
        return {}
    window = sorted(
        {
            str(d)[:10]
            for d in (window_days or days)
            if len(str(d or "")[:10]) >= 10
        }
    )
    earliest = min(day_list)
    span = [d for d in window if d >= earliest] or day_list
    try:
        from core.t0.score_policy import (
            build_tau_pool_by_date,
            load_bars_by_code_for_tau_pool,
        )
    except Exception:  # noqa: BLE001
        logger.warning("open slim imports failed", exc_info=True)
        return {}
    # +2 日留出前一日缺口所需的 bar
    limit = max(20, min(1500, len(span) + 2))
    try:
        bars = load_bars_by_code_for_tau_pool(codes, limit=limit)
        pool = build_tau_pool_by_date(bars) or {}
    except Exception:  # noqa: BLE001
        logger.warning("open slim tau pool failed", exc_info=True)
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for day in day_list:
        slim = pool.get(day) if isinstance(pool, dict) else None
        if isinstance(slim, dict) and slim:
            out[day] = slim
    return out


def _meta_missing_tau_slim(meta: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(meta, dict):
        return True
    slim = meta.get("slim") if isinstance(meta.get("slim"), dict) else {}
    if slim.get("pool_gaps"):
        return False
    if slim.get("sector_gap_breadth") is not None:
        return False
    return True


def _days_missing_open_slim(
    codes: Sequence[str], days: Sequence[str]
) -> List[str]:
    """命中旧立方但 meta 无 τ 池 slim 的日期（需残差 attach）。"""
    try:
        from core.research.day_cube import read_day_cube_meta
    except Exception:  # noqa: BLE001
        return [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    need: List[str] = []
    for raw in days or []:
        day = str(raw or "")[:10]
        if len(day) < 10:
            continue
        try:
            meta = read_day_cube_meta(day, codes, clock="open")
        except Exception:  # noqa: BLE001
            need.append(day)
            continue
        if _meta_missing_tau_slim(meta):
            need.append(day)
    return need


def _days_pending_open(
    codes: Sequence[str], days: Sequence[str], *, as_of: Optional[str] = None
) -> List[str]:
    """尚未建成、或命中但需强制重建的 open 日（决定是否需要预计算 slim）。"""
    from core.research.day_cube import day_cube_status
    from core.research.pit_session import force_open_rebuild_after_status_ok

    out: List[str] = []
    for raw in days or []:
        day = str(raw or "")[:10]
        if len(day) < 10:
            continue
        try:
            status = day_cube_status(day, codes, clock="open")
        except Exception:  # noqa: BLE001
            out.append(day)
            continue
        if status != "ok":
            out.append(day)
            continue
        try:
            if force_open_rebuild_after_status_ok(
                day, codes, clock="open", as_of=as_of
            ):
                out.append(day)
        except Exception:  # noqa: BLE001
            out.append(day)
    return out


def _open_cube_mtime(day: str, codes: Sequence[str]) -> float:
    """open 立方 npz 的落盘时间（epoch 秒）；读不到返回 0。"""
    try:
        import os

        from core.research.day_cube import _disk_paths
        from core.research.feature_registry import universe_hash

        paths = _disk_paths(universe_hash(list(codes)), "open", str(day)[:10])
        return float(os.path.getmtime(paths["npz"]))
    except Exception:  # noqa: BLE001
        return 0.0


def _backfill_open_promotion(
    code_list: Sequence[str],
    day_list: Sequence[str],
    *,
    lake_frac: float,
    since: float,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
    max_days: int = _OPEN_BACKFILL_MAX_DAYS,
) -> Dict[str, Any]:
    """收尾补扫：重建「日线已齐、命中但非终态」且本轮没碰过的 open 日。

    只处理 ``day_cube_status == ok`` 的非终态残留（provisional / legacy）；
    缺立方属于正常 pending，由主流程负责。``since`` 是本轮开始时间，本轮刚
    重建过（哪怕仍失败）的天跳过，避免同轮重复劳动；单轮最多补 ``max_days``
    天，其余留给下一轮。
    """
    days = [str(d)[:10] for d in (day_list or []) if len(str(d or "")[:10]) >= 10]
    out: Dict[str, Any] = {
        "scanned": 0,
        "candidates": 0,
        "deferred": 0,
        "promoted": 0,
        "remaining": 0,
    }
    if not days or len(code_list) < 2:
        return out
    try:
        from core.research.day_cube import day_cube_status
        from core.research.materialize.coverage import complete_daily_as_of
        from core.research.pit_session import force_open_rebuild_after_status_ok
    except Exception:  # noqa: BLE001
        logger.debug("open backfill imports failed", exc_info=True)
        return out
    as_of: Optional[str] = None
    try:
        as_of = str(complete_daily_as_of(code_list) or "")[:10] or None
    except Exception:  # noqa: BLE001
        logger.debug("open backfill daily as_of failed", exc_info=True)

    leftovers: List[str] = []
    for day in days:
        if _cancelled(cancel_cb):
            break
        out["scanned"] += 1
        try:
            if day_cube_status(day, code_list, clock="open") != "ok":
                continue
            if not force_open_rebuild_after_status_ok(
                day, code_list, clock="open", as_of=as_of
            ):
                continue
        except Exception:  # noqa: BLE001
            continue
        if _open_cube_mtime(day, code_list) >= float(since or 0) - 2.0:
            continue
        leftovers.append(day)
    out["candidates"] = len(leftovers)
    if not leftovers:
        return out
    keep = max(1, int(max_days or 1))
    picked = leftovers[:keep]
    out["deferred"] = max(0, len(leftovers) - len(picked))
    try:
        from core.t0.score_policy import warmup_watching_day_cubes

        slim = _open_slim_by_day(code_list, picked, window_days=days)
        warm = warmup_watching_day_cubes(
            code_list,
            picked,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            min_lake_frac=lake_frac,
            prefetch_l1=False,
            seed_pool=False,
            recent_first=True,
            slim_by_day=slim,
            as_of=as_of,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("open backfill build failed: %s", exc)
        logger.debug("open backfill build failed", exc_info=True)
        out["error"] = str(exc).strip()[:200] or "backfill failed"
        out["remaining"] = len(picked)
        return out
    out["built"] = int((warm or {}).get("cubes_built") or 0)
    for day in picked:
        try:
            still = day_cube_status(day, code_list, clock="open") != "ok" or bool(
                force_open_rebuild_after_status_ok(
                    day, code_list, clock="open", as_of=as_of
                )
            )
        except Exception:  # noqa: BLE001
            still = True
        if still:
            out["remaining"] += 1
        else:
            out["promoted"] += 1
    return out


def _attach_open_slim(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """用日线开盘缺口把 slim 并进已有 open 立方。

    只处理调用方给出的日期（通常是「命中且缺 slim」）。新建天应在建方时合并。
    返回 ``{ok_days, failed_days, n_ok}``。按 ``CUBE_FILL_CHUNK_DAYS`` 分块写盘。
    """
    out: Dict[str, Any] = {"ok_days": [], "failed_days": [], "n_ok": 0}
    try:
        from core.research.day_cube import attach_slim, clear_memory, forget_dates
        from core.research.materialize.cube_batch import (
            CUBE_FILL_CHUNK_DAYS,
            day_chunks,
        )
    except Exception:  # noqa: BLE001
        logger.warning("open slim imports failed", exc_info=True)
        return out
    day_list = [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    if not day_list:
        return out
    pool = slim_by_day if isinstance(slim_by_day, dict) else None
    if pool is None:
        pool = _open_slim_by_day(codes, day_list)
    n = 0
    failed: List[str] = []
    try:
        for chunk in day_chunks(day_list, CUBE_FILL_CHUNK_DAYS):
            for day in chunk:
                slim = pool.get(str(day)[:10]) if isinstance(pool, dict) else None
                if not isinstance(slim, dict) or not slim:
                    continue
                try:
                    if attach_slim(str(day)[:10], codes, clock="open", slim=slim):
                        n += 1
                        out["ok_days"].append(str(day)[:10])
                except Exception:  # noqa: BLE001
                    failed.append(str(day)[:10])
                    logger.warning("attach open slim failed day=%s", day, exc_info=True)
            forget_dates(chunk)
    finally:
        clear_memory()
        pool = None
    out["n_ok"] = n
    out["failed_days"] = failed[:32]
    if len(failed) > max(3, len(day_list) // 20):
        logger.warning(
            "open slim attach failures=%s/%s sample=%s",
            len(failed),
            len(day_list),
            ",".join(failed[:8]),
        )
    return out


def _clock_reaches_days(row: dict, *, n_days: int) -> bool:
    """单钟：请求窗内每一天都要 hit 或 built（与消费 assess 按日齐套对齐）。

    单日截面票数门槛由构建侧 ``LAKE_COVER_FRAC`` / ``min_items`` 约束。
    """
    from core.research.materialize.cover_policy import dates_reach_span

    try:
        hit = int(row.get("cubes_hit") or 0) + int(row.get("cubes_built") or 0)
    except (TypeError, ValueError):
        hit = 0
    return dates_reach_span(hit, n_days)


def _mark_clock_cover_short(
    report: Dict[str, Any],
    row: dict,
    clock: str,
    *,
    n_days: int,
) -> None:
    """写入统一覆盖不足文案（含 need / slim_reject）。"""
    from core.research.materialize.cover_policy import format_cube_cover_error

    row["ok"] = False
    row["error"] = row.get("error") or format_cube_cover_error(
        clock,
        hit=int(row.get("cubes_hit") or 0),
        built=int(row.get("cubes_built") or 0),
        n_days=n_days,
        slim_reject=int(row.get("slim_reject") or 0),
        skipped=int(row.get("days_skipped") or 0),
    )
    report["ok"] = False
    if not report.get("error"):
        report["error"] = row["error"]


def _warmup_open_clock(
    report: Dict[str, Any],
    code_list: Sequence[str],
    day_list: Sequence[str],
    clock: str,
    *,
    lake_frac: float,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
) -> None:
    """一个开盘钟的 warmup。失败只记这一钟，调用方继续后面的钟。"""
    import time as _time

    from core.t0.score_policy import warmup_watching_day_cubes

    days = [str(d)[:10] for d in (day_list or []) if len(str(d or "")[:10]) >= 10]
    # 日线终点与具体 day 无关：整轮只算一次，逐日判定直接比较。
    as_of: Optional[str] = None
    if days and len(code_list) >= 2:
        try:
            from core.research.materialize.coverage import complete_daily_as_of

            as_of = str(complete_daily_as_of(code_list) or "")[:10] or None
        except Exception:  # noqa: BLE001
            logger.debug("open warmup daily as_of failed", exc_info=True)
            as_of = None
    # 全部命中且已有 slim 时无需重算 τ 池；有新建/重建或旧立方缺 slim 才算。
    need_slim_pre = _days_missing_open_slim(code_list, days)
    pending = _days_pending_open(code_list, days, as_of=as_of)
    t_slim = _time.perf_counter()
    slim_days = list(
        dict.fromkeys(
            list(pending)
            + [str(d)[:10] for d in (need_slim_pre or []) if len(str(d)[:10]) >= 10]
        )
    )
    slim_by_day = (
        _open_slim_by_day(code_list, slim_days, window_days=days)
        if slim_days
        else {}
    )
    slim_prep_s = round(_time.perf_counter() - t_slim, 3)
    try:
        warm = warmup_watching_day_cubes(
            code_list,
            days,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            min_lake_frac=lake_frac,
            prefetch_l1=False,
            seed_pool=False,
            recent_first=True,
            slim_by_day=slim_by_day,
            as_of=as_of,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("l2 open warmup failed: %s", exc)
        logger.debug("l2 open warmup failed", exc_info=True)
        report["ok"] = False
        report["by_clock"][clock] = {"ok": False, "error": str(exc)}
        return
    try:
        from core.research.day_cube import clear_memory

        clear_memory()
    except Exception:  # noqa: BLE001
        logger.debug("clear day_cube memory after warmup failed", exc_info=True)
    # 新建天已在 _keep_cube 合并 slim；这里按 warmup 后的 meta 只补旧立方。
    t_attach = _time.perf_counter()
    need_slim = _days_missing_open_slim(code_list, days)
    slim = (
        _attach_open_slim(code_list, need_slim, slim_by_day=slim_by_day)
        if need_slim
        else {"ok_days": [], "failed_days": [], "n_ok": 0}
    )
    slim_attach_s = round(_time.perf_counter() - t_attach, 3)
    slim_n = int((slim or {}).get("n_ok") or 0)
    slim_merged = int((warm or {}).get("slim_merged") or 0)
    row = {
        "ok": True,
        "slim_days": slim_n + slim_merged,
        "slim_merged": slim_merged,
        "slim_attach_n": slim_n,
        "slim_failed_n": len((slim or {}).get("failed_days") or []),
        "slim_write_merged": True,
        "slim_sec": round(slim_prep_s + slim_attach_s, 3),
        "slim_prep_sec": slim_prep_s,
        "slim_attach_sec": slim_attach_s,
        **dict(warm or {}),
    }
    # warm 可能覆盖 slim_*；再盖回去
    row["slim_days"] = slim_n + slim_merged
    row["slim_merged"] = slim_merged
    row["slim_attach_n"] = slim_n
    row["slim_write_merged"] = True
    row["slim_sec"] = round(slim_prep_s + slim_attach_s, 3)
    spill_err = str((warm or {}).get("error") or "").strip()
    if spill_err:
        row["ok"] = False
        row["error"] = spill_err
        report["ok"] = False
        if not report.get("error"):
            report["error"] = spill_err
        report["by_clock"][clock] = row
        return
    failed_slim = list((slim or {}).get("failed_days") or [])
    if failed_slim:
        msg = (
            f"open slim 附加失败 {len(failed_slim)} 天: "
            + ",".join(str(d)[:10] for d in failed_slim[:8])
        )
        row["ok"] = False
        row["error"] = msg
        report["ok"] = False
        if not report.get("error"):
            report["error"] = msg
        report["by_clock"][clock] = row
        return
    if days and not _clock_reaches_days(row, n_days=len(days)):
        _mark_clock_cover_short(report, row, clock, n_days=len(days))
    report["by_clock"][clock] = row


def _materialize_l2_open_only(
    report: Dict[str, Any],
    code_list: Sequence[str],
    day_list: Sequence[str],
    clock_list: Sequence[str],
    *,
    n_clocks: int,
    lake_frac: float,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    emit_scaled: Callable[..., None],
) -> None:
    """开盘钟：按钟 warmup。没有分钟钟时走这条，进度刻度与原来一致。"""
    # recent_first：warmup 内部从新到旧写，取消后近端已经落盘。
    warm_days = list(day_list or [])
    try:
        from core.research.open_promote_report import hold_provisional_opens

        hold_provisional_opens()
    except Exception:  # noqa: BLE001
        logger.debug("hold provisional open before l2 open failed", exc_info=True)
    for ci, clock in enumerate(clock_list):
        if _cancelled(cancel_cb):
            report["ok"] = False
            report["error"] = "cancelled"
            break
        clock_index = ci

        def _clock_emit(
            done: int,
            total: int,
            message: str,
            index: int = clock_index,
            steps: int = n_clocks,
        ) -> None:
            emit_scaled(progress_cb, index, steps, done, total, message)

        _clock_emit(0, 1, f"L2 {clock}（{clock_index + 1}/{n_clocks}）…")

        def _pcb(done: int, total: int, message: str = "") -> None:
            _clock_emit(done, total, message or "L2 open")

        _warmup_open_clock(
            report,
            code_list,
            warm_days,
            str(clock),
            lake_frac=lake_frac,
            progress_cb=_pcb,
            cancel_cb=cancel_cb,
        )


def _minute_store_days(
    codes: Sequence[str],
    day_list: Sequence[str],
    *,
    min_codes: int,
) -> tuple:
    """未指定日期时，只留本地 5m 里达到截面人数、且落在回看窗内的交易日。

    返回 ``(days, note)``。``note`` 非空表示没有可写的日子。
    """
    try:
        from core.store import list_minute_covered_dates

        covered = list_minute_covered_dates(codes, min_codes=min_codes)
    except Exception:  # noqa: BLE001
        logger.warning("l2 minute dates failed", exc_info=True)
        return [], "分钟线日期读取失败"
    if covered is None:
        return [], "分钟线日期读取失败"
    window = {str(d)[:10] for d in day_list if len(str(d or "")[:10]) >= 10}
    days = [str(d)[:10] for d in covered if str(d)[:10] in window]
    if days:
        return days, ""
    if covered:
        return [], "分钟线不在回看窗内"
    return [], "本地 5m 没有够格的交易日"


def _clip_minute_days_to_l1(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    family: str,
    min_codes: int,
) -> tuple:
    """自动 5m 窗再按 τ L1 截面裁日。

    分钟仓够格、但 ``tc_HHMM`` 写不满 ``min_codes`` 的日子（常见窗头）建立方必
    skip，按日齐套会整窗失败。湖里读不到任何日期时不裁（测试/空湖保底）。

    返回 ``(kept, dropped)``，顺序与 ``days`` 一致。
    """
    day_list = [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    fam = str(family or "").strip()
    if not day_list or not fam:
        return day_list, []
    try:
        need = max(1, int(min_codes or 0))
    except (TypeError, ValueError):
        need = 1
    try:
        from core.research.feature_lake import peek_stock_dates
    except Exception:  # noqa: BLE001
        logger.debug("clip minute days: feature_lake unavailable", exc_info=True)
        return day_list, []

    want = set(day_list)
    counts = {d: 0 for d in day_list}
    for code in codes or []:
        key = str(code or "").strip()
        if not key:
            continue
        try:
            ok, found = peek_stock_dates(fam, key)
        except Exception:  # noqa: BLE001
            continue
        if not ok or not found:
            continue
        for raw in found:
            day = str(raw)[:10]
            if day in want:
                counts[day] = int(counts.get(day) or 0) + 1
    # 窗内完全没有 L1 命中 → 湖与本窗无关（单测/空对齐），不裁
    if not any(int(v or 0) > 0 for v in counts.values()):
        return day_list, []

    kept: List[str] = []
    dropped: List[str] = []
    for day in day_list:
        if int(counts.get(day) or 0) >= need:
            kept.append(day)
        else:
            dropped.append(day)
    return kept, dropped


def _clip_minute_days_to_l1_all_clocks(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    families: Sequence[str],
    min_codes: int,
) -> tuple:
    """对全部分钟钟 family 取 L1 够格日交集。

    任一钟湖内有命中则参与裁剪；全空的钟不收紧（与单钟空湖保底一致）。
    返回 ``(kept, dropped)``，顺序与 ``days`` 一致。
    """
    day_list = [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    fams = [str(f or "").strip() for f in (families or []) if str(f or "").strip()]
    if not day_list or not fams:
        return day_list, []
    kept_sets: List[set] = []
    for fam in fams:
        kept, _dropped = _clip_minute_days_to_l1(
            codes, day_list, family=fam, min_codes=min_codes
        )
        # 空湖保底：kept==day_list 且未真正裁 → 仍加入（不收紧）
        kept_sets.append(set(kept))
    if not kept_sets:
        return day_list, []
    inter = set(day_list)
    for part in kept_sets:
        inter &= part
    kept = [d for d in day_list if d in inter]
    dropped = [d for d in day_list if d not in inter]
    return kept, dropped


def _fail_minute_clocks(report: Dict[str, Any], clocks: Sequence[str], note: str) -> None:
    for clock in clocks:
        report["by_clock"][str(clock)] = {
            "ok": False,
            "error": note,
            "cubes_hit": 0,
            "cubes_built": 0,
            "days_skipped": 0,
            "days": 0,
        }
    report["ok"] = False
    report["error"] = note


def _clock_bucket(report: Dict[str, Any], clock: str, fam: str, n_days: int) -> Dict[str, Any]:
    row = report["by_clock"].get(clock)
    if row is None:
        row = {
            "ok": True,
            "cubes_hit": 0,
            "cubes_built": 0,
            "days_skipped": 0,
            "slim_reject": 0,
            "days": n_days,
            "tc_family": fam,
        }
        report["by_clock"][clock] = row
    return row


def _materialize_l2_with_minute(
    report: Dict[str, Any],
    code_list: Sequence[str],
    day_list: Sequence[str],
    clock_list: Sequence[str],
    minute_clocks: Sequence[str],
    *,
    lake_frac: float,
    clip_minute_store: bool,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    emit_scaled: Callable[..., None],
) -> None:
    """分钟钟：整窗 oo 读一次，每个钟的 tc 只读一次，再按日写立方。

    ``clip_minute_store``：没人指定日期时，只覆盖本地 5m 够格的交易日。
    """
    from core.research.day_cube import load_day_cube
    from core.research.feature_lake import slice_stock_panels
    from core.research.lake_bridge import FAMILY_OO, family_for_tc
    from core.research.materialize.cube_batch import build_day_cubes_from_lake
    from core.research.materialize.horizon_names import (
        HORIZON_COVER_FRAC,
        minute_horizon_required_names,
        names_cover_horizon,
    )

    open_clocks = [c for c in clock_list if str(c) == "open"]
    need = max(2, int(len(code_list) * lake_frac + 0.999))
    minute_days = [str(d)[:10] for d in day_list if len(str(d or "")[:10]) >= 10]
    minute_note = ""
    if clip_minute_store:
        minute_days, minute_note = _minute_store_days(
            code_list, day_list, min_codes=need
        )
    fams = {str(clock): family_for_tc(tau_hm=str(clock)) for clock in minute_clocks}
    # 自动 5m 窗：按全部分钟钟 τ L1 够格日取交集（显式 dates 不裁）
    if clip_minute_store and minute_days and minute_clocks:
        gate_fams = [
            str(fams.get(str(clock)) or family_for_tc(tau_hm=str(clock)))
            for clock in minute_clocks
        ]
        kept, dropped = _clip_minute_days_to_l1_all_clocks(
            code_list,
            minute_days,
            families=gate_fams,
            min_codes=need,
        )
        if dropped:
            report["minute_l1_clipped"] = list(dropped)
            logger.info(
                "l2 minute window L1-clip drop=%s keep=%s fams=%s need≥%s",
                len(dropped),
                len(kept),
                ",".join(gate_fams[:4]) + ("…" if len(gate_fams) > 4 else ""),
                need,
            )
        minute_days = list(kept)
    # 升序名单供多宇宙末端核对；近端烘烤另 reverse
    report["minute_day_list"] = list(minute_days)
    if clip_minute_store:
        report["minute_days"] = len(minute_days)
        report["minute_span"] = (
            f"{minute_days[0]}→{minute_days[-1]}" if minute_days else ""
        )
        if minute_note:
            report["minute_skip"] = minute_note
            logger.info("l2 minute window skipped: %s", minute_note)
        elif not minute_days:
            minute_note = "τ L1 截面不够，自动 5m 窗为空"
            report["minute_skip"] = minute_note
            logger.info("l2 minute window skipped: %s", minute_note)
        else:
            logger.info(
                "l2 minute window %s days %s (lookback %s)",
                len(minute_days),
                report["minute_span"],
                len(day_list),
            )
    # 近端优先：做 T 回测先吃最近交易日，避免千日回看从 2022 慢慢烘到今天
    if minute_days:
        minute_days = list(reversed(minute_days))
    open_steps = 1 if open_clocks else 0
    n_clocks = max(1, len(minute_clocks))
    n_steps = open_steps + n_clocks
    n_days = max(1, len(minute_days))
    def _minute_horizon_ok(cube: Any) -> bool:
        # 真 DayCube 必有 names；无该属性的探测桩视为「已存在」。
        # names=[] 的空立方不当覆盖通过（须重建）。
        if cube is None:
            return False
        if not hasattr(cube, "names"):
            return True
        try:
            names = list(getattr(cube, "names") or [])
        except TypeError:
            return False
        if not names:
            return False
        return bool(
            names_cover_horizon(
                cube,
                min_frac=HORIZON_COVER_FRAC,
                need=minute_horizon_required_names(),
            )
        )

    horizon_ok = _minute_horizon_ok
    load_logged: set = set()
    cover_logged: set = set()

    def _step_emit(step: int, done: int, total: int, message: str) -> None:
        emit_scaled(progress_cb, step, n_steps, done, total, message)

    if open_clocks:
        if _cancelled(cancel_cb):
            report["ok"] = False
            report["error"] = "cancelled"
            return
        try:
            from core.research.open_promote_report import hold_provisional_opens

            hold_provisional_opens()
        except Exception:  # noqa: BLE001
            logger.debug("hold provisional open before mixed l2 failed", exc_info=True)

        def _open_pcb(done: int, total: int, message: str = "") -> None:
            _step_emit(0, done, total, message or "L2 open")

        _step_emit(0, 0, 1, "L2 open…")
        # open 始终用日线回看窗；分钟短窗不得裁 open（混钟同单时的兜底）
        open_days = list(day_list)
        if open_days:
            open_days = list(reversed(open_days))
        for clock in open_clocks:
            _warmup_open_clock(
                report,
                code_list,
                open_days,
                str(clock),
                lake_frac=lake_frac,
                progress_cb=_open_pcb,
                cancel_cb=cancel_cb,
            )
        if _cancelled(cancel_cb):
            report["ok"] = False
            report["error"] = "cancelled"
            return

    if not minute_days:
        note = minute_note or "本地 5m 没有够格的交易日"
        _emit(progress_cb, 1, 1, note)
        _fail_minute_clocks(report, minute_clocks, note)
        return

    def _mark_cancelled(clock: str) -> None:
        row = report["by_clock"].get(clock)
        if row is not None:
            row["ok"] = False
            row["error"] = "cancelled"
        report["ok"] = False
        report["error"] = "cancelled"

    pending: Dict[str, List[str]] = {}
    short: Dict[str, List[str]] = {}
    stopped = False
    for clock_i, clock in enumerate(minute_clocks):
        if _cancelled(cancel_cb):
            report["ok"] = False
            report["error"] = "cancelled"
            stopped = True
            break
        step = open_steps + clock_i
        label = f"L2 {clock}（{clock_i + 1}/{n_clocks}）"
        _step_emit(step, 0, 1, label)
        row = _clock_bucket(report, str(clock), fams[str(clock)], n_days)
        pend: List[str] = []
        sh: List[str] = []
        for day in minute_days:
            try:
                existing = load_day_cube(
                    day,
                    code_list,
                    clock=clock,
                    remember=False,
                    names_only=True,
                )
            except Exception:  # noqa: BLE001
                if clock not in load_logged:
                    load_logged.add(clock)
                    logger.warning(
                        "l2 day_cube load failed clock=%s day=%s",
                        clock,
                        day,
                        exc_info=True,
                    )
                row["load_errors"] = int(row.get("load_errors") or 0) + 1
                row["days_skipped"] = int(row.get("days_skipped") or 0) + 1
                continue
            if existing is not None:
                try:
                    covered = bool(horizon_ok(existing))
                except Exception:  # noqa: BLE001
                    if clock not in cover_logged:
                        cover_logged.add(clock)
                        logger.warning(
                            "l2 horizon check failed clock=%s day=%s",
                            clock,
                            day,
                            exc_info=True,
                        )
                    covered = False
                if not covered:
                    sh.append(day)
                    if _cancelled(cancel_cb):
                        _mark_cancelled(str(clock))
                        stopped = True
                        break
                    continue
                row["cubes_hit"] = int(row.get("cubes_hit") or 0) + 1
                if _cancelled(cancel_cb):
                    _mark_cancelled(str(clock))
                    stopped = True
                    break
                continue
            pend.append(day)
            if _cancelled(cancel_cb):
                _mark_cancelled(str(clock))
                stopped = True
                break
        if stopped:
            break
        pending[str(clock)] = pend
        short[str(clock)] = sh

    def _fail_unread(key: str) -> None:
        row = report["by_clock"].get(key)
        if row is None:
            return
        if int(row.get("cubes_hit") or 0) or pending.get(key) or short.get(key):
            return
        if not int(row.get("load_errors") or 0):
            return
        row["ok"] = False
        row["error"] = "立方读取失败"
        report["ok"] = False
        if not report.get("error"):
            report["error"] = row["error"]

    def _cancel_unwritten(start: int) -> None:
        for later_i in range(max(0, start), len(minute_clocks)):
            later = str(minute_clocks[later_i])
            if pending.get(later) or short.get(later):
                _mark_cancelled(later)

    if stopped:
        # 探活已结束、立方还没写。这些钟不能留 ok。
        for key, days in pending.items():
            if days or short.get(key):
                _mark_cancelled(key)
        return

    want: List[str] = []
    seen_days: set = set()
    order = {day: i for i, day in enumerate(minute_days)}
    for clock in minute_clocks:
        key = str(clock)
        for day in list(pending.get(key) or []) + list(short.get(key) or []):
            if day in seen_days:
                continue
            seen_days.add(day)
            want.append(day)
    want.sort(key=lambda day: order.get(day, 0))
    if not want:
        reused = 0
        for clock in minute_clocks:
            key = str(clock)
            _fail_unread(key)
            row = report["by_clock"].get(key) or {}
            reused += int(row.get("cubes_hit") or 0)
            if report.get("error") == "cancelled":
                continue
            if not _clock_reaches_days(row, n_days=n_days):
                _mark_clock_cover_short(report, row, key, n_days=n_days)
                report["by_clock"][key] = row
        report["l2_incremental"] = {
            "pending_days": 0,
            "cubes_reused": reused,
            "note": "全部按钟 Cube 已命中覆盖门槛，未重建（旧盘缺列时需删立方或短窗 replace）",
        }
        if reused > 0:
            logger.info(
                "l2 minute incremental skip: reused=%s clocks=%s days=%s (no rebuild)",
                reused,
                len(minute_clocks),
                n_days,
            )
        return

    # 分钟钟主依赖 tc_HHMM；oo 可空（空 dict ≠ None/取消）
    oo_s: Dict[str, tuple] = {}

    def _read_prog(done: int, n: int, fam: str) -> None:
        _step_emit(open_steps, done, max(1, n), f"L2 读 {fam} {done}/{n}")

    try:
        oo_got = slice_stock_panels(
            FAMILY_OO,
            code_list,
            want,
            progress_cb=lambda done, n: _read_prog(done, n, "oo"),
            cancel_cb=cancel_cb,
        )
        if oo_got is None:
            for clock in minute_clocks:
                key = str(clock)
                if pending.get(key) or short.get(key):
                    _mark_cancelled(key)
            return
        oo_s = oo_got if isinstance(oo_got, dict) else {}
        if not oo_s:
            logger.info(
                "minute L2 without oo panels (tc-only cubes) days=%s..%s oo=%s",
                want[0],
                want[-1],
                len(oo_s) if isinstance(oo_s, dict) else 0,
            )
    except Exception as exc:  # noqa: BLE001
        # oo 读失败不取消分钟钟：以空 panel 继续，靠每钟 tc
        logger.warning(
            "l2 shared oo slice failed; continuing tc-only days=%s..%s: %s",
            want[0],
            want[-1],
            exc,
        )
        logger.debug("l2 shared slice failed", exc_info=True)
        oo_s = {}
    if not isinstance(oo_s, dict):
        oo_s = {}

    for clock_i, clock in enumerate(minute_clocks):
        if _cancelled(cancel_cb):
            _cancel_unwritten(clock_i)
            break
        key = str(clock)
        row = _clock_bucket(report, key, fams[key], n_days)
        step = open_steps + clock_i
        label = f"L2 {n_days}日 · {clock}（{clock_i + 1}/{n_clocks}）"
        days_new = list(pending.get(key) or [])
        days_short = list(short.get(key) or [])
        if not days_new and not days_short:
            _fail_unread(key)
            if report.get("error") != "cancelled" and not _clock_reaches_days(
                row, n_days=n_days
            ):
                _mark_clock_cover_short(report, row, key, n_days=n_days)
            _step_emit(step, 1, 1, label)
            continue
        clock_days: List[str] = []
        seen_clock: set = set()
        for day in days_new + days_short:
            if day in seen_clock:
                continue
            seen_clock.add(day)
            clock_days.append(day)
        try:
            tc_s = slice_stock_panels(
                fams[key],
                code_list,
                clock_days,
                progress_cb=lambda done, n, fam=key: _read_prog(done, n, fam),
                cancel_cb=cancel_cb,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("l2 tc slice failed clock=%s", key, exc_info=True)
            note = str(exc).strip() or "tc 读取失败"
            row["ok"] = False
            row["error"] = note
            row["days_skipped"] = int(row.get("days_skipped") or 0) + len(clock_days)
            report["ok"] = False
            if not report.get("error"):
                report["error"] = note
            continue
        if tc_s is None:
            _cancel_unwritten(clock_i)
            break
        # 空 dict：仍进 build（require_tc_day 会跳日 / 覆盖闸收口）；仅记日志
        if isinstance(tc_s, dict) and not tc_s:
            logger.warning(
                "l2 tc panel empty clock=%s days=%s; build will skip/cover-fail",
                key,
                len(clock_days),
            )
        elif not isinstance(tc_s, dict):
            logger.warning(
                "l2 tc slice non-dict clock=%s type=%s; continuing",
                key,
                type(tc_s).__name__,
            )

        def _fill_prog(
            done: int,
            total: int,
            message: str = "",
            step_index: int = step,
            text: str = label,
        ) -> None:
            _step_emit(step_index, done, total, message or text)

        def _fill(days: List[str], *, replace: bool) -> Optional[Dict[str, int]]:
            if not days:
                return {}
            day_pos = {day: i + 1 for i, day in enumerate(days)}
            try:
                filled = build_day_cubes_from_lake(
                    code_list,
                    days,
                    family_oo=FAMILY_OO,
                    family_tc=fams[key],
                    clock=key,
                    universe_codes=code_list,
                    min_items=need,
                    require_tc_day=True,
                    require_oo_item=False,
                    horizon_ok=horizon_ok,
                    progress_cb=_fill_prog,
                    cancel_cb=cancel_cb,
                    progress_total=max(1, len(days)),
                    progress_index=day_pos,
                    label=label,
                    swallow_ensure_errors=True,
                    replace_existing=replace,
                    shared_oo=oo_s,
                    shared_tc=tc_s,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("l2 clock %s failed: %s", key, exc)
                logger.debug("l2 clock failed", exc_info=True)
                row["ok"] = False
                row["error"] = str(exc)
                report["ok"] = False
                return None
            return filled or {}

        def _take(stats: Dict[str, Any], *, replace: bool) -> None:
            row["cubes_built"] = int(row.get("cubes_built") or 0) + int(
                stats.get("cubes_built") or 0
            )
            # slim_reject / days_skipped 分计，勿把 skipped 并进 slim（诊断会偏）
            row["slim_reject"] = int(row.get("slim_reject") or 0) + int(
                stats.get("slim_reject") or 0
            )
            row["days_skipped"] = int(row.get("days_skipped") or 0) + int(
                stats.get("days_skipped") or 0
            )
            reasons = stats.get("skip_reasons")
            if isinstance(reasons, list) and reasons:
                bucket = row.setdefault("skip_reasons", [])
                if isinstance(bucket, list):
                    room = max(0, 32 - len(bucket))
                    if room:
                        bucket.extend(list(reasons)[:room])
            if replace:
                row["days_short_rebuild"] = int(row.get("days_short_rebuild") or 0) + int(
                    stats.get("cubes_built") or 0
                )

        filled = _fill(days_new, replace=False)
        if filled is not None:
            _take(filled, replace=False)
            replaced = _fill(days_short, replace=True)
            if replaced is not None:
                _take(replaced, replace=True)
        if report.get("error") != "cancelled" and not _clock_reaches_days(
            row, n_days=n_days
        ):
            _mark_clock_cover_short(report, row, key, n_days=n_days)
        tc_s = None
        if _cancelled(cancel_cb):
            _cancel_unwritten(clock_i)
            break



def materialize_l2(
    codes: Sequence[str],
    *,
    dates: Sequence[str] | None = None,
    clocks: Sequence[str] | None = None,
    lookback_days: int = 60,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
    min_lake_frac: float = LAKE_COVER_FRAC,
    require_horizon_names: bool = False,
) -> Dict[str, Any]:
    """Ensure DayCube for codes × dates × clocks（复用 warmup 逻辑）。

    ``require_horizon_names``：开盘钟是否按窗头列验收（编排 open=False）。
    分钟钟一律按 ``HORIZON_COVER_FRAC`` 验收窗头列。开盘钟仍走 warmup。
    分钟钟整窗 oo 读一次，每个钟的 tc 只读一次。
    ``dates is None``：按够格成交日解析；``dates == []``（或全非法）视为显式空，
    直接 ``ok=False``，禁止再退回日历把整窗跑一遍。
    """
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    clock_list = normalize_clocks(clocks)
    has_minute = any(
        str(c).strip().lower() not in ("", "open", "09:30", "0930") for c in clock_list
    )
    report: Dict[str, Any] = {
        "ok": True,
        "n_codes": len(code_list),
        "dates": [],
        "clocks": clock_list,
        "by_clock": {},
        "require_horizon_names": True if has_minute else bool(require_horizon_names),
        "elapsed_s": 0.0,
    }
    # 区分 None（未指定）与 []（显式空）：后者 fail-closed，不走 _resolve_dates。
    if dates is not None:
        day_list = sorted(
            {
                str(d)[:10]
                for d in dates
                if len(str(d or "")[:10]) >= 10
            }
        )
        explicit_dates = True
        if not day_list:
            report["ok"] = False
            report["error"] = "explicit empty dates"
            return report
    else:
        explicit_dates = False
        day_list = _resolve_dates(
            None,
            lookback_days=lookback_days,
            codes=code_list,
        )
    report["dates"] = day_list
    if len(code_list) < 2 or not day_list:
        report["ok"] = False
        report["error"] = "codes < 2 or empty dates"
        return report

    t0 = time.perf_counter()
    since_wall = time.time()
    from core.research.materialize.progress import emit_scaled

    try:
        lake_frac = float(
            min_lake_frac if min_lake_frac not in (None, "") else LAKE_COVER_FRAC
        )
    except (TypeError, ValueError):
        lake_frac = float(LAKE_COVER_FRAC)
    if not (lake_frac > 0):
        lake_frac = float(LAKE_COVER_FRAC)

    n_clocks = max(1, len(clock_list))
    minute_clocks = [c for c in clock_list if str(c) != "open"]
    try:
        if minute_clocks:
            _materialize_l2_with_minute(
                report,
                code_list,
                day_list,
                clock_list,
                minute_clocks,
                lake_frac=lake_frac,
                clip_minute_store=not explicit_dates,
                progress_cb=progress_cb,
                cancel_cb=cancel_cb,
                emit_scaled=emit_scaled,
            )
        else:
            _materialize_l2_open_only(
                report,
                code_list,
                day_list,
                clock_list,
                n_clocks=n_clocks,
                lake_frac=lake_frac,
                progress_cb=progress_cb,
                cancel_cb=cancel_cb,
                emit_scaled=emit_scaled,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("l2 failed: %s", exc)
        logger.debug("l2 failed", exc_info=True)
        report["ok"] = False
        if not report.get("error"):
            report["error"] = str(exc).strip() or "L2 失败"
    from core.research.materialize.cover_policy import finalize_l2_report

    finalize_l2_report(report, clock_list)
    if any(str(c) == "open" for c in clock_list):
        try:
            from core.research.open_promote_report import finish_open_promote

            summary = finish_open_promote()
            if summary and summary.get("line"):
                report["open_promoted"] = True
                report["open_promote_line"] = summary.get("line")
        except Exception:  # noqa: BLE001
            logger.debug("open promote summary after l2 failed", exc_info=True)
        # 收尾补扫：本轮没碰过、日线已齐但仍非终态的日子补建一次，避免残留跨轮重建。
        try:
            backfill = _backfill_open_promotion(
                code_list,
                day_list,
                lake_frac=lake_frac,
                since=since_wall,
                progress_cb=progress_cb,
                cancel_cb=cancel_cb,
            )
            if backfill.get("candidates") or backfill.get("promoted"):
                report["open_backfill"] = backfill
            if backfill.get("promoted"):
                report["open_promoted"] = True
        except Exception:  # noqa: BLE001
            logger.debug("open backfill failed", exc_info=True)
    # 开盘钟分段耗时上卷，便于 job 对比优化收益。
    open_row = report.get("by_clock", {}).get("open")
    if isinstance(open_row, dict):
        try:
            report["build_sec"] = round(
                float(open_row.get("build_ms") or 0) / 1000.0, 3
            )
        except (TypeError, ValueError):
            pass
        try:
            report["write_sec"] = round(
                float(open_row.get("write_ms") or 0) / 1000.0, 3
            )
        except (TypeError, ValueError):
            pass
        try:
            report["slim_sec"] = float(open_row.get("slim_sec") or 0)
        except (TypeError, ValueError):
            pass
        if open_row.get("slim_write_merged"):
            report["slim_write_merged"] = True
    report["elapsed_s"] = round(time.perf_counter() - t0, 2)
    if report.get("error") == "cancelled":
        tail = "L2 已取消"
    elif not report.get("ok"):
        tail = f"L2 未完成 · {report['elapsed_s']}s"
    else:
        tail = f"L2 完成 · {report['elapsed_s']}s"
    _emit(progress_cb, 1, 1, tail)
    if report.get("ok") and report.get("error") != "cancelled":
        try:
            from core.research.day_cube_gc import prune_cold

            report["gc"] = prune_cold(extra_codes=code_list)
        except Exception:  # noqa: BLE001
            logger.warning("day cube prune after l2 failed", exc_info=True)
        try:
            from core.store_bars_sqlite import checkpoint_bars_db

            report["bars_wal"] = checkpoint_bars_db(mode="TRUNCATE")
        except Exception:  # noqa: BLE001
            logger.warning("bars wal checkpoint after l2 failed", exc_info=True)
    return report
