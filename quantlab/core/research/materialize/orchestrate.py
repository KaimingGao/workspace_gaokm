"""一键物化：可选 L1 → L2。"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.data.policy import BARS_DAILY_LOOKBACK
from core.research.materialize.catalog import (
    catalog_payload,
    normalize_clocks,
    normalize_families,
    suggested_tau_clocks,
)
from core.research.materialize.cover_policy import (
    L2_MINUTE_LOOKBACK,
    resolve_minute_lookback,
)
from core.research.materialize.l1_jobs import materialize_l1, materialize_l1_tau_grid
from core.research.materialize.l2_jobs import materialize_l2
from core.watching.store import WATCHING_MAX_SIZE

logger = logging.getLogger(__name__)

ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]


_OPEN_CLOCKS = frozenset({"", "open", "09:30", "0930"})


def resolve_l2_lookback(lookback: int, *, minute: bool) -> int:
    """L2 交易日回看：日线跟 ``lookback``；分钟钟用内部 ``L2_MINUTE_LOOKBACK``。

    open 窗 = 请求 ``lookback``（与 L1 决策日跨度对齐）。垫窗只在
    ``load_portfolio_stock_bars`` / 拟合拉日线时加一次，这里禁止再 +pad。
    """
    if minute:
        return int(resolve_minute_lookback())
    try:
        lb = int(lookback or 0)
    except (TypeError, ValueError):
        lb = 0
    if lb <= 0:
        lb = int(BARS_DAILY_LOOKBACK)
    return max(2, min(1500, lb))


def request_has_minute_clock(
    clocks: Sequence[str] | None,
    *,
    do_l1_tau_grid: bool = False,
) -> bool:
    if do_l1_tau_grid:
        return True
    for raw in clocks or []:
        key = str(raw or "").strip().lower()
        if key not in _OPEN_CLOCKS:
            return True
    return False


def merge_l2_universe_reports(
    named_parts: Sequence[tuple],
) -> Dict[str, Any]:
    """多套宇宙的 L2 报告合成一份。

    一套时保留原 ``by_clock``。多套时同一钟 ``ok`` 相与，
    ``cubes_hit`` / ``cubes_built`` 取最小，避免只看到先写完的那套。
    """
    names: List[str] = []
    parts: List[Dict[str, Any]] = []
    for name, part in named_parts or []:
        names.append(str(name or ""))
        if isinstance(part, dict):
            parts.append(part)
        else:
            parts.append({"ok": False, "error": "L2 report invalid", "by_clock": {}})
    if not parts:
        return {"ok": False, "error": "L2 未完成", "by_clock": {}, "feature_sets": []}

    def _num(row: Dict[str, Any], key: str) -> int:
        try:
            return int(row.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    feature_sets = [
        {
            "name": names[i] or f"set{i}",
            "ok": bool(parts[i].get("ok")),
            "n_codes": int(parts[i].get("n_codes") or 0),
            "by_clock": parts[i].get("by_clock")
            if isinstance(parts[i].get("by_clock"), dict)
            else {},
            "error": str(parts[i].get("error") or ""),
        }
        for i in range(len(parts))
    ]
    if len(parts) == 1:
        head = dict(parts[0])
        head["feature_sets"] = feature_sets
        head["feature_set_codes"] = [int(parts[0].get("n_codes") or 0)]
        return head

    clock_order: List[str] = []
    seen_clk: set = set()
    for part in parts:
        by = part.get("by_clock") if isinstance(part.get("by_clock"), dict) else {}
        for key in by:
            clk = str(key or "").strip()
            if clk and clk not in seen_clk:
                seen_clk.add(clk)
                clock_order.append(clk)
    merged: Dict[str, Any] = {}
    for clk in clock_order:
        rows: List[Optional[Dict[str, Any]]] = []
        for part in parts:
            by = part.get("by_clock") if isinstance(part.get("by_clock"), dict) else {}
            row = by.get(clk)
            rows.append(row if isinstance(row, dict) else None)
        present = [r for r in rows if isinstance(r, dict)]
        ok = bool(present) and len(present) == len(parts) and all(
            bool(r.get("ok")) and not str(r.get("error") or "").strip() for r in present
        )
        err = ""
        for r in rows:
            if not isinstance(r, dict):
                err = err or f"{clk} missing"
                continue
            bit = str(r.get("error") or "").strip()
            if bit:
                err = err or bit
            elif not r.get("ok"):
                err = err or f"{clk} 未完成"
        base = dict(min(present, key=lambda r: _num(r, "cubes_hit"))) if present else {}
        base["ok"] = ok
        base["cubes_hit"] = min((_num(r, "cubes_hit") for r in present), default=0)
        base["cubes_built"] = min((_num(r, "cubes_built") for r in present), default=0)
        base["days"] = max((_num(r, "days") for r in present), default=0)
        if ok:
            base.pop("error", None)
        else:
            base["error"] = err or f"{clk} 未完成"
        merged[clk] = base
    head = dict(parts[0])
    head["by_clock"] = merged
    head["ok"] = all(bool(p.get("ok")) for p in parts) and all(
        bool(r.get("ok")) for r in merged.values()
    )
    elapsed = 0.0
    for part in parts:
        try:
            elapsed += float(part.get("elapsed_s") or 0.0)
        except (TypeError, ValueError):
            pass
    head["elapsed_s"] = round(elapsed, 2)
    if head["ok"]:
        head.pop("error", None)
    else:
        head["error"] = next(
            (str(p.get("error") or "") for p in parts if not p.get("ok") and p.get("error")),
            next((str(r.get("error") or "") for r in merged.values() if r.get("error")), "L2 未完成"),
        )
    head["feature_sets"] = feature_sets
    head["feature_set_codes"] = [int(p.get("n_codes") or 0) for p in parts]
    if any(p.get("open_promoted") for p in parts):
        head["open_promoted"] = True
        for part in parts:
            if part.get("open_promote_line"):
                head["open_promote_line"] = part.get("open_promote_line")
                break
    return head


def _merge_l2(parts: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """两次 L2（open 全日窗 + 分钟短窗）合成一份报告。

    同 clock 保留先写入的行（open 长窗先入），禁止短窗结果覆盖。
    """
    by_clock: Dict[str, Any] = {}
    elapsed = 0.0
    ok = True
    error = ""
    for part in parts:
        if not isinstance(part, dict):
            ok = False
            continue
        ok = ok and bool(part.get("ok"))
        try:
            elapsed += float(part.get("elapsed_s") or 0.0)
        except (TypeError, ValueError):
            pass
        err = str(part.get("error") or "").strip()
        if err and err != "cancelled" and not error:
            error = err
        rows = part.get("by_clock")
        if isinstance(rows, dict):
            for key, row in rows.items():
                clk = str(key or "").strip()
                if not clk:
                    continue
                if clk in by_clock:
                    continue
                by_clock[clk] = row
    out: Dict[str, Any] = {
        "ok": ok,
        "by_clock": by_clock,
        "elapsed_s": round(elapsed, 2),
    }
    if error:
        out["error"] = error
    for part in parts:
        if not isinstance(part, dict):
            continue
        tails = part.get("open_tails")
        if isinstance(tails, list) and tails and "open_tails" not in out:
            out["open_tails"] = tails
        minute_tails = part.get("minute_tails")
        if isinstance(minute_tails, list) and minute_tails and "minute_tails" not in out:
            out["minute_tails"] = minute_tails
        sets = part.get("feature_sets")
        if isinstance(sets, list) and sets and "feature_sets" not in out:
            out["feature_sets"] = sets
        set_codes = part.get("feature_set_codes")
        if set_codes and "feature_set_codes" not in out:
            out["feature_set_codes"] = set_codes
    return out


def _ymd_list(raw: Sequence[Any] | None) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in raw or []:
        day = str(item or "")[:10]
        if len(day) < 10 or day[4] != "-" or day[7] != "-" or day in seen:
            continue
        seen.add(day)
        out.append(day)
    return out


def open_dates_for_universe(
    codes: Sequence[str],
    *,
    explicit: Sequence[str] | None,
    lookback_days: int,
    touched: Sequence[str] | None = None,
    dropped: Sequence[str] | None = None,
    dropped_all: bool = False,
) -> List[str]:
    """该套 open 立方要覆盖的交易日。

    调用方指定了日期就只用这些日期。否则用该套够格成交日，再并上这次
    L1 改写的决策日和本批删掉的 open 日期。``touched_dates`` 不能替换整窗。

    起点取 ``max(日线够格窗起点, oo∩tc 首个可建截面日)``；读不到覆盖或 L1
    截面不可用时返回空列表（由编排 fail-closed），禁止垫窗/日历硬撑。
    """
    from core.research.materialize.coverage import first_buildable_day
    from core.research.materialize.l2_jobs import _resolve_dates

    explicit_days = _ymd_list(explicit)
    if explicit_days:
        return _resolve_dates(
            explicit_days,
            lookback_days=lookback_days,
            codes=codes,
            allow_calendar_fallback=False,
        )
    base = list(
        _resolve_dates(
            None,
            lookback_days=lookback_days,
            codes=codes,
            allow_calendar_fallback=False,
        )
        or []
    )
    if not base:
        return []
    buildable = first_buildable_day(codes, base, families=("oo", "tc"))
    # L1 截面不可用时禁止退回日线起点（与 docstring fail-closed 一致）。
    if buildable is None:
        return []
    start = str(buildable)[:10]
    if dropped_all:
        return [day for day in base if day >= start]
    extra = _ymd_list(list(touched or []) + list(dropped or []))
    if not extra:
        return [day for day in base if day >= start]
    combined = sorted(set(base).union(extra))
    return [day for day in combined if day >= start]


def list_cube_npz_days(codes: Sequence[str], clock: str = "open") -> tuple:
    """该套哈希目录里已有的指定钟 ``.npz`` 日期，升序。"""
    from core.research.day_cube import _disk_paths
    from core.research.feature_registry import universe_hash

    listed = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    uh = universe_hash(listed)
    if not uh or uh == "empty":
        return ()
    clk = str(clock or "open").strip() or "open"
    root = (_disk_paths(uh, clk, "1970-01-01").get("dir") or "")
    if not root or not os.path.isdir(root):
        return ()
    try:
        names = os.listdir(root)
    except OSError:
        logger.warning("cube listdir failed clock=%s %s", clk, root, exc_info=True)
        return ()
    return tuple(
        sorted(
            {
                name[:10]
                for name in names
                if name.endswith(".npz")
                and len(name) >= 14
                and name[4] == "-"
                and name[7] == "-"
            }
        )
    )


def list_open_npz_days(codes: Sequence[str]) -> tuple:
    """该套哈希目录里已有的 open ``.npz`` 日期，升序。"""
    return list_cube_npz_days(codes, "open")


def missing_open_days(codes: Sequence[str], expected: Sequence[str]) -> List[str]:
    have = set(list_open_npz_days(codes))
    return [day for day in _ymd_list(expected) if day not in have]


def missing_cube_days(
    codes: Sequence[str], expected: Sequence[str], *, clock: str
) -> List[str]:
    have = set(list_cube_npz_days(codes, clock))
    return [day for day in _ymd_list(expected) if day not in have]


def _open_tail_error(name: str, missing: Sequence[str], have: Sequence[str]) -> str:
    label = str(name or "").strip() or "universe"
    shown = ",".join(list(missing)[:8])
    if len(missing) > 8:
        shown = f"{shown} 等{len(missing)}日"
    end = str(have[-1])[:10] if have else "无"
    return f"{label} open 缺 {shown}（目录末端 {end}）"


def close_open_tails(
    report: Dict[str, Any],
    universes: Sequence[tuple],
    day_lists: Sequence[Sequence[str]],
    *,
    rewrite: Optional[Callable[..., Dict[str, Any]]] = None,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """两套都返回之后按目录核对 open 立方。缺日补写一轮，仍缺则本钟失败。

    循环里的 hit/built 在文件被删后仍是旧数字，不能当作齐套。
    """
    if rewrite is None:
        rewrite = materialize_l2
    if not isinstance(report, dict):
        report = {"ok": False, "error": "L2 report invalid", "by_clock": {}}
    else:
        report = dict(report)

    def _cancelled() -> bool:
        if not cancel_cb:
            return False
        try:
            return bool(cancel_cb())
        except Exception:  # noqa: BLE001
            return False

    universe_rows = list(universes or [])
    expected_rows = list(day_lists or [])
    if len(universe_rows) != len(expected_rows):
        report["ok"] = False
        report["error"] = "open 日期窗与宇宙套数不一致"
        report["open_tails"] = []
        return report

    planned: List[Dict[str, Any]] = []
    for (name, raw_codes), days in zip(universe_rows, expected_rows):
        codes = [str(c).strip() for c in (raw_codes or []) if str(c or "").strip()]
        expected = _ymd_list(days)
        planned.append(
            {
                "name": str(name or ""),
                "codes": codes,
                "expected": expected,
                "missing": missing_open_days(codes, expected) if expected else [],
            }
        )
    empty_expected = [row for row in planned if row["codes"] and not row["expected"]]
    if empty_expected:
        report["ok"] = False
        report["error"] = "行情/期望窗不可用（open expected 为空）"
        report["open_tails"] = [
            {
                "name": row["name"],
                "open_end": "",
                "missing_n": 0,
                "missing": [],
                "n_codes": len(row["codes"]),
                "error": report["error"] if row in empty_expected else "",
            }
            for row in planned
        ]
        by = dict(report.get("by_clock") or {})
        by["open"] = {"ok": False, "error": report["error"]}
        report["by_clock"] = by
        return report
    # 先按补写前的缺口各写一轮。补写过程若再删到别的哈希，不在这里接着写，
    # 留给下面的统一列目录把整单判失败。
    if any(row["missing"] for row in planned) and not _cancelled():
        if progress_cb:
            _emit(progress_cb, 0, 1, "补 open 缺日…")
        for row in planned:
            missing = row["missing"]
            if not missing:
                continue
            logger.info(
                "open tail repair set=%s days=%s",
                row["name"] or "universe",
                len(missing),
            )
            try:
                rewrite(
                    list(row["codes"]),
                    dates=list(missing),
                    clocks=["open"],
                    lookback_days=max(2, len(missing)),
                    require_horizon_names=False,
                    cancel_cb=cancel_cb,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "open tail repair failed set=%s",
                    row["name"] or "universe",
                    exc_info=True,
                )
    tails: List[Dict[str, Any]] = []
    errors: List[str] = []
    for row in planned:
        missing = (
            missing_open_days(row["codes"], row["expected"]) if row["expected"] else []
        )
        have = list_open_npz_days(row["codes"])
        note = _open_tail_error(row["name"], missing, have) if missing else ""
        tails.append(
            {
                "name": row["name"],
                "open_end": str(have[-1])[:10] if have else "",
                "missing_n": len(missing),
                "missing": list(missing[:12]),
                "n_codes": len(row["codes"]),
                "error": note,
            }
        )
        if note:
            errors.append(note)
    report["open_tails"] = tails
    sets = report.get("feature_sets")
    if isinstance(sets, list):
        stamped = []
        for i, row in enumerate(sets):
            item = dict(row) if isinstance(row, dict) else {"name": f"set{i}"}
            if i < len(tails):
                item["open_end"] = tails[i]["open_end"]
                item["open_missing"] = tails[i]["missing_n"]
                if tails[i]["missing_n"]:
                    item["ok"] = False
                    item["error"] = tails[i]["error"]
            stamped.append(item)
        report["feature_sets"] = stamped
    if str(report.get("error") or "") == "cancelled":
        return report
    if not errors:
        return report
    err = "；".join(errors)
    by = dict(report.get("by_clock") or {})
    marked = False
    for key, row in list(by.items()):
        if str(key).strip().lower() not in ("open", "09:30", "0930"):
            continue
        nxt = dict(row) if isinstance(row, dict) else {}
        nxt["ok"] = False
        nxt["error"] = err
        by[key] = nxt
        marked = True
    if not marked:
        by["open"] = {"ok": False, "error": err}
    report["by_clock"] = by
    report["ok"] = False
    report["error"] = err
    return report


def _minute_tail_error(
    name: str, clock: str, missing: Sequence[str], have: Sequence[str]
) -> str:
    label = str(name or "").strip() or "universe"
    clk = str(clock or "").strip() or "?"
    shown = ",".join(list(missing)[:8])
    if len(missing) > 8:
        shown = f"{shown} 等{len(missing)}日"
    end = str(have[-1])[:10] if have else "无"
    return f"{label} {clk} 缺 {shown}（目录末端 {end}）"


def close_minute_tails(
    report: Dict[str, Any],
    universes: Sequence[tuple],
    day_lists: Sequence[Sequence[str]],
    clocks: Sequence[str],
    *,
    rewrite: Optional[Callable[..., Dict[str, Any]]] = None,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """多宇宙分钟钟写完后按目录核对。缺日补写一轮，仍缺则该钟失败。

    与 ``close_open_tails`` 同构：循环里的 hit/built 不能代替目录齐套。
    """
    if rewrite is None:
        rewrite = materialize_l2
    if not isinstance(report, dict):
        report = {"ok": False, "error": "L2 report invalid", "by_clock": {}}
    else:
        report = dict(report)

    def _cancelled() -> bool:
        if not cancel_cb:
            return False
        try:
            return bool(cancel_cb())
        except Exception:  # noqa: BLE001
            return False

    minute_clocks = [
        str(c).strip()
        for c in (clocks or [])
        if str(c or "").strip()
        and str(c).strip().lower() not in ("open", "09:30", "0930")
    ]
    universe_rows = list(universes or [])
    expected_rows = list(day_lists or [])
    if not minute_clocks:
        return report
    if len(universe_rows) != len(expected_rows):
        report["ok"] = False
        report["error"] = "分钟日期窗与宇宙套数不一致"
        report["minute_tails"] = []
        return report

    planned: List[Dict[str, Any]] = []
    for (name, raw_codes), days in zip(universe_rows, expected_rows):
        codes = [str(c).strip() for c in (raw_codes or []) if str(c or "").strip()]
        expected = _ymd_list(days)
        missing_by_clock: Dict[str, List[str]] = {}
        for clk in minute_clocks:
            missing_by_clock[clk] = (
                missing_cube_days(codes, expected, clock=clk) if expected else []
            )
        planned.append(
            {
                "name": str(name or ""),
                "codes": codes,
                "expected": expected,
                "missing_by_clock": missing_by_clock,
            }
        )

    need_repair = any(
        days for row in planned for days in (row["missing_by_clock"] or {}).values()
    )
    if need_repair and not _cancelled():
        if progress_cb:
            _emit(progress_cb, 0, 1, "补分钟钟缺日…")
        for row in planned:
            # 各钟缺日取并集一次 rewrite（materialize_l2 按 clocks 扫）
            union: List[str] = []
            seen = set()
            for clk in minute_clocks:
                for day in row["missing_by_clock"].get(clk) or []:
                    if day not in seen:
                        seen.add(day)
                        union.append(day)
            if not union:
                continue
            logger.info(
                "minute tail repair set=%s days=%s clocks=%s",
                row["name"] or "universe",
                len(union),
                len(minute_clocks),
            )
            try:
                rewrite(
                    list(row["codes"]),
                    dates=list(union),
                    clocks=list(minute_clocks),
                    lookback_days=max(2, len(union)),
                    require_horizon_names=True,
                    cancel_cb=cancel_cb,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "minute tail repair failed set=%s",
                    row["name"] or "universe",
                    exc_info=True,
                )

    tails: List[Dict[str, Any]] = []
    errors: List[str] = []
    clock_errors: Dict[str, List[str]] = {clk: [] for clk in minute_clocks}
    for row in planned:
        per_clock: Dict[str, Any] = {}
        set_missing_n = 0
        set_notes: List[str] = []
        for clk in minute_clocks:
            missing = (
                missing_cube_days(row["codes"], row["expected"], clock=clk)
                if row["expected"]
                else []
            )
            have = list_cube_npz_days(row["codes"], clk)
            note = (
                _minute_tail_error(row["name"], clk, missing, have) if missing else ""
            )
            per_clock[clk] = {
                "end": str(have[-1])[:10] if have else "",
                "missing_n": len(missing),
                "missing": list(missing[:12]),
                "error": note,
            }
            set_missing_n += len(missing)
            if note:
                set_notes.append(note)
                errors.append(note)
                clock_errors[clk].append(note)
        tails.append(
            {
                "name": row["name"],
                "n_codes": len(row["codes"]),
                "missing_n": set_missing_n,
                "by_clock": per_clock,
                "error": "；".join(set_notes),
            }
        )
    report["minute_tails"] = tails
    sets = report.get("feature_sets")
    if isinstance(sets, list):
        stamped = []
        for i, row in enumerate(sets):
            item = dict(row) if isinstance(row, dict) else {"name": f"set{i}"}
            if i < len(tails):
                item["minute_missing"] = tails[i]["missing_n"]
                ends = {
                    clk: (tails[i]["by_clock"].get(clk) or {}).get("end") or ""
                    for clk in minute_clocks
                }
                item["minute_ends"] = ends
                if tails[i]["missing_n"]:
                    item["ok"] = False
                    item["error"] = tails[i]["error"] or item.get("error") or ""
            stamped.append(item)
        report["feature_sets"] = stamped
    if str(report.get("error") or "") == "cancelled":
        return report
    if not errors:
        return report
    err = "；".join(errors[:6])
    if len(errors) > 6:
        err = f"{err} 等{len(errors)}处"
    by = dict(report.get("by_clock") or {})
    for clk, notes in clock_errors.items():
        if not notes:
            continue
        nxt = dict(by.get(clk)) if isinstance(by.get(clk), dict) else {}
        nxt["ok"] = False
        nxt["error"] = "；".join(notes[:3])
        by[clk] = nxt
    report["by_clock"] = by
    report["ok"] = False
    report["error"] = err
    return report


def _emit(cb: ProgressCb, cur: int, tot: int, msg: str) -> None:
    if not cb:
        return
    try:
        cb(int(cur), max(1, int(tot)), str(msg or ""))
    except Exception:  # noqa: BLE001
        logger.debug("materialize orchestrate progress failed", exc_info=True)


def resolve_materialize_codes(
    *,
    codes: Sequence[str] | None = None,
    watching_limit: int = WATCHING_MAX_SIZE,
) -> List[str]:
    if codes:
        out = []
        seen = set()
        for raw in codes:
            c = str(raw or "").strip()
            if c and c not in seen:
                seen.add(c)
                out.append(c)
        return out[: max(2, int(watching_limit or WATCHING_MAX_SIZE))]
    try:
        from core.research_universe import resolve_model_fit_codes

        resolved = resolve_model_fit_codes(watching_limit=watching_limit)
        return list(resolved.get("codes") or [])
    except Exception:  # noqa: BLE001
        logger.debug("resolve_model_fit_codes failed", exc_info=True)
    try:
        from core.watching.store import read_watching

        doc = read_watching() or {}
        raw_list = doc.get("watchlist") if isinstance(doc, dict) else None
        out: List[str] = []
        seen = set()
        for raw in raw_list or []:
            if isinstance(raw, dict):
                c = str(raw.get("stock_code") or raw.get("code") or "").strip()
            else:
                c = str(raw or "").strip()
            if c and c not in seen:
                seen.add(c)
                out.append(c)
        return out[: max(2, int(watching_limit or WATCHING_MAX_SIZE))]
    except Exception:  # noqa: BLE001
        return []


def _run_materialize(
    *,
    families: Sequence[str] | None = None,
    clocks: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    dates: Sequence[str] | None = None,
    do_l1: bool = True,
    do_l2: bool = True,
    do_l1_tau_grid: bool = False,
    do_session_open_l2: bool = False,
    cycle_day: Optional[str] = None,
    lookback: int = BARS_DAILY_LOOKBACK,
    watching_limit: int = WATCHING_MAX_SIZE,
    horizon_days: int = 1,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """独立物化入口。L1 票级 raw →（可选）τ 网格 L1 → L2 日/钟截面 μ/σ。

    ``do_session_open_l2``：经 ``ensure_session_open_l2`` 写会话日 open 立方
    （日线齐→lake 终态；否则行情临时立方）。
    """
    t0 = time.perf_counter()
    if do_session_open_l2:
        from core.research.pit_session import ensure_session_open_l2
        from core.research.materialize.track import build_materialize_track

        _emit(progress_cb, 0, 1, "补齐会话日开盘 L2…")
        session = ensure_session_open_l2(
            cycle_day=cycle_day,
            codes=codes,
            watching_limit=watching_limit,
            progress_cb=progress_cb,
            prefer="auto",
        )
        out: Dict[str, Any] = {
            "success": bool(session.get("ok")),
            "ok": bool(session.get("ok")),
            "catalog": catalog_payload(),
            "codes_n": int(session.get("n_universe") or 0),
            "do_l1": False,
            "do_l1_tau_grid": False,
            "do_l2": True,
            "do_session_open_l2": True,
            "cycle_day": session.get("cycle_day") or cycle_day,
            "l1": None,
            "l1_tau_grid": None,
            "l2": session,
            "session_open_l2": session,
            "elapsed_s": float(session.get("elapsed_s") or round(time.perf_counter() - t0, 2)),
        }
        if session.get("needs_final"):
            out["needs_final"] = True
        if session.get("open_promoted"):
            out["open_promoted"] = True
        if not out["ok"]:
            out["error"] = str(session.get("error") or "会话日开盘 L2 补齐失败")
        out["track"] = build_materialize_track(out)
        done_msg = "已补齐开盘 L2"
        if out["ok"] and out.get("needs_final"):
            done_msg = "已补齐开盘 L2（临时·待终态）"
        elif not out["ok"]:
            done_msg = out.get("error") or "补齐失败"
        _emit(progress_cb, 1, 1, done_msg)
        return out

    fams = normalize_families(families) if do_l1 else []
    clks = normalize_clocks(clocks) if do_l2 else []
    # τ 网格 L2 时钟契约：见 cover_policy.resolve_tau_l2_clocks（仅分钟钟，不含 open）
    if do_l1_tau_grid and do_l2:
        from core.research.materialize.cover_policy import resolve_tau_l2_clocks

        clks = resolve_tau_l2_clocks(clks)
    code_list = resolve_materialize_codes(
        codes=codes, watching_limit=watching_limit
    )
    l2_sets: List[tuple] = []
    if codes is None:
        from core.universe.feature_sets import materialize_universes

        named = materialize_universes(fetch=True)
        if named:
            seen = set()
            union: List[str] = []
            for _name, lst in named:
                for code in lst:
                    if code in seen:
                        continue
                    seen.add(code)
                    union.append(code)
            if len(union) >= 2:
                code_list = union
            l2_sets = [
                (str(name), list(lst))
                for name, lst in named
                if len(lst) >= 2
            ]
    if not l2_sets:
        l2_sets = [("", code_list)]
    out = {
        "success": False,
        "ok": False,
        "catalog": catalog_payload(),
        "codes_n": len(code_list),
        "do_l1": bool(do_l1),
        "do_l1_tau_grid": bool(do_l1_tau_grid),
        "do_l2": bool(do_l2),
        "do_session_open_l2": False,
        "l1": None,
        "l1_tau_grid": None,
        "l2": None,
        "elapsed_s": 0.0,
    }
    if len(code_list) < 2:
        out["error"] = "观察池/宇宙不足 2 只"
        from core.research.materialize.track import build_materialize_track

        out["track"] = build_materialize_track(out)
        return out

    steps = (1 if do_l1 else 0) + (1 if do_l1_tau_grid else 0) + (1 if do_l2 else 0)
    step = 0

    def _cancelled() -> bool:
        if not cancel_cb:
            return False
        try:
            return bool(cancel_cb())
        except Exception:  # noqa: BLE001
            return False

    tot_steps = max(1, steps)

    def _finish_early(error: str) -> Dict[str, Any]:
        from core.research.materialize.track import build_materialize_track

        out["error"] = error
        out["elapsed_s"] = round(time.perf_counter() - t0, 2)
        out["ok"] = False
        out["success"] = False
        out["track"] = build_materialize_track(out)
        return out

    if do_l1:
        if _cancelled():
            return _finish_early("cancelled")
        _emit(progress_cb, step, tot_steps, "物化 L1…")

        def _pcb(c: int, t: int, m: str = "") -> None:
            # 子进度原样送出。Job 层按 planned 折成百分比，不把票数写成 total。
            _emit(progress_cb, c, t, m or "L1…")

        out["l1"] = materialize_l1(
            fams,
            code_list,
            lookback=int(lookback or BARS_DAILY_LOOKBACK),
            horizon_days=int(horizon_days or 1),
            progress_cb=_pcb,
            cancel_cb=cancel_cb,
        )
        step += 1
        l1_row = out.get("l1") if isinstance(out.get("l1"), dict) else {}
        if l1_row.get("ok"):
            _emit(progress_cb, step, tot_steps, "L1 完成")
        else:
            _emit(
                progress_cb,
                step,
                tot_steps,
                str(l1_row.get("error") or "L1 未完成"),
            )

    if do_l1_tau_grid:
        if _cancelled():
            return _finish_early("cancelled")
        _emit(progress_cb, step, tot_steps, "物化 L1 τ 网格…")

        def _pcb_tau(c: int, t: int, m: str = "") -> None:
            _emit(progress_cb, c, t, m or "L1 τ…")

        tau_clocks = [c for c in clks if str(c).lower() not in ("open", "09:30", "0930")]
        if not tau_clocks:
            tau_clocks = suggested_tau_clocks()
        # 与分钟 L2 同窗：禁止用日线长 lookback 写一长段无立方可消费的 tc_HHMM
        tau_lb = resolve_l2_lookback(int(lookback or 0), minute=True)
        out["l1_tau_grid"] = materialize_l1_tau_grid(
            code_list,
            lookback=int(tau_lb),
            clocks=tau_clocks,
            progress_cb=_pcb_tau,
            cancel_cb=cancel_cb,
        )
        step += 1
        _emit(progress_cb, step, tot_steps, "L1 τ 完成")

    l1_failed = bool(do_l1) and not bool((out.get("l1") or {}).get("ok"))
    tau_failed = bool(do_l1_tau_grid) and not bool(
        (out.get("l1_tau_grid") or {}).get("ok")
    )
    # 日线 L1 失败 → 不写 open；τ L1 失败 → 不写分钟钟（对称，禁止啃旧/残湖）
    skip_open_l2 = bool(l1_failed)
    skip_minute_l2 = bool(tau_failed)
    if do_l2:
        if _cancelled():
            return _finish_early("cancelled")

        def _pcb2(c: int, t: int, m: str = "") -> None:
            _emit(progress_cb, c, t, m or "L2…")

        # open 用日线 lookback；分钟钟用近端短窗。
        # 1) 日线 L1 + 分钟 L1 同开：即使 resolve 后 clks 已无 open，仍拆两次；
        # 2) 同单 clocks 混有 open+分钟：同样拆窗，禁止分钟短窗裁 open。
        open_clks = [
            c
            for c in clks
            if str(c).strip().lower() in ("open", "09:30", "0930")
        ]
        minute_clks = [
            c
            for c in clks
            if str(c).strip().lower() not in ("open", "09:30", "0930")
        ]
        dual_cards = bool(do_l1 and do_l1_tau_grid)
        universe_lists = l2_sets
        l1_doc = out.get("l1") if isinstance(out.get("l1"), dict) else {}
        touched_days = _ymd_list(l1_doc.get("touched_dates")) if l1_doc.get("ok") else []
        dropped_days = _ymd_list(l1_doc.get("open_dates_dropped"))
        dropped_all = bool(l1_doc.get("open_dates_dropped_all"))

        def _l2_skipped(error: str) -> Dict[str, Any]:
            return {
                "ok": False,
                "skipped": True,
                "by_clock": {},
                "error": error,
            }

        def _l2_many(**kwargs: Any) -> Dict[str, Any]:
            clocks_now = list(kwargs.get("clocks") or [])
            open_only = bool(clocks_now) and all(
                str(c).strip().lower() in ("open", "09:30", "0930") for c in clocks_now
            )
            kwargs = dict(kwargs)
            lookback_days = int(kwargs.get("lookback_days") or 0)
            explicit_dates = kwargs.get("dates")
            groups: List[List[str]] = []
            day_lists: List[List[str]] = []
            if open_only:
                # 每套用自己的够格成交日，再并上本批改写和删掉的日期。
                # 分钟钟不进这里，仍用调用方自己的短窗。
                for _name, lst in universe_lists:
                    codes = [
                        str(c).strip() for c in (lst or []) if str(c or "").strip()
                    ]
                    groups.append(codes)
                    day_lists.append(
                        open_dates_for_universe(
                            codes,
                            explicit=explicit_dates,
                            lookback_days=lookback_days,
                            touched=touched_days,
                            dropped=dropped_days,
                            dropped_all=dropped_all,
                        )
                    )

            named_parts: List[tuple] = []

            def _each() -> Dict[str, Any]:
                nonlocal named_parts
                named_parts = []
                for i, (name, lst) in enumerate(universe_lists):
                    call = dict(kwargs)
                    if open_only:
                        call["dates"] = day_lists[i]
                    named_parts.append((str(name), materialize_l2(list(lst), **call)))
                return merge_l2_universe_reports(named_parts)

            if open_only and len(universe_lists) > 1:
                from core.research.materialize.cube_spill import shared_open_read

                with shared_open_read(groups, day_lists):
                    report = _each()
            else:
                report = _each()
            if open_only:
                return close_open_tails(
                    report,
                    universe_lists,
                    day_lists,
                    progress_cb=kwargs.get("progress_cb"),
                    cancel_cb=kwargs.get("cancel_cb"),
                )
            # 分钟钟：用各套实际 minute_day_list 回读目录验齐套
            minute_day_lists: List[List[str]] = []
            for _name, part in named_parts:
                if isinstance(part, dict):
                    minute_day_lists.append(
                        _ymd_list(part.get("minute_day_list") or [])
                    )
                else:
                    minute_day_lists.append([])
            return close_minute_tails(
                report,
                universe_lists,
                minute_day_lists,
                clocks_now,
                progress_cb=kwargs.get("progress_cb"),
                cancel_cb=kwargs.get("cancel_cb"),
            )

        _emit(progress_cb, step, tot_steps, "物化 L2…")
        if dual_cards or (open_clks and minute_clks):
            open_lb = resolve_l2_lookback(int(lookback or 0), minute=False)
            minute_lb = resolve_l2_lookback(int(lookback or 0), minute=True)
            # 双卡：即使 resolve 后 clks 已无 open，仍建长窗 open。
            open_use = list(open_clks) or (["open"] if dual_cards else [])
            # 分钟列表为空时补 suggested；禁止 fallback 到 open（短窗盖长窗）。
            minute_use = list(minute_clks)
            if dual_cards and not minute_use:
                minute_use = [
                    c
                    for c in suggested_tau_clocks()
                    if str(c).strip().lower() not in _OPEN_CLOCKS
                ]
            if skip_open_l2:
                open_use = []
            if skip_minute_l2:
                minute_use = []
            parts: List[Dict[str, Any]] = []
            if open_use:
                parts.append(
                    _l2_many(
                        dates=dates,
                        clocks=open_use,
                        lookback_days=open_lb,
                        progress_cb=_pcb2,
                        cancel_cb=cancel_cb,
                        require_horizon_names=False,
                    )
                )
            elif skip_open_l2 and (dual_cards or open_clks):
                parts.append(_l2_skipped("L1 未完成，未写 open 立方"))
            if minute_use:
                parts.append(
                    _l2_many(
                        dates=dates,
                        clocks=minute_use,
                        lookback_days=minute_lb,
                        progress_cb=_pcb2,
                        cancel_cb=cancel_cb,
                        require_horizon_names=True,
                    )
                )
            elif skip_minute_l2 and (dual_cards or minute_clks or do_l1_tau_grid):
                parts.append(_l2_skipped("L1 τ 未完成，未写分钟立方"))
            if not parts:
                out["l2"] = {
                    "ok": False,
                    "error": "L2 无可用钟（open/分钟均为空）",
                    "by_clock": {},
                    "elapsed_s": 0.0,
                }
            elif len(parts) == 1:
                out["l2"] = parts[0]
            else:
                out["l2"] = _merge_l2(parts)
        elif skip_open_l2 and not minute_clks:
            out["l2"] = _l2_skipped("L1 未完成，未写 open 立方")
        elif skip_minute_l2 and not open_clks:
            out["l2"] = _l2_skipped("L1 τ 未完成，未写分钟立方")
        elif skip_open_l2 and skip_minute_l2:
            out["l2"] = _l2_skipped("L1/L1 τ 未完成，未写 L2")
        else:
            # 单轨：若仅一侧失败，剥掉对应钟再写
            use_clks = list(clks)
            if skip_open_l2:
                use_clks = [
                    c
                    for c in use_clks
                    if str(c).strip().lower() not in ("open", "09:30", "0930")
                ]
            if skip_minute_l2:
                use_clks = [
                    c
                    for c in use_clks
                    if str(c).strip().lower() in ("open", "09:30", "0930")
                ]
            if not use_clks:
                err = (
                    "L1 τ 未完成，未写分钟立方"
                    if skip_minute_l2
                    else "L1 未完成，未写 open 立方"
                )
                out["l2"] = _l2_skipped(err)
            else:
                l2_lb = resolve_l2_lookback(
                    int(lookback or 0),
                    minute=request_has_minute_clock(
                        use_clks, do_l1_tau_grid=False
                    ),
                )
                out["l2"] = _l2_many(
                    dates=dates,
                    clocks=use_clks,
                    lookback_days=l2_lb,
                    progress_cb=_pcb2,
                    cancel_cb=cancel_cb,
                    require_horizon_names=bool(
                        (do_l1_tau_grid and not skip_minute_l2) or minute_clks
                    )
                    and not skip_minute_l2
                    and any(
                        str(c).strip().lower() not in ("open", "09:30", "0930")
                        for c in use_clks
                    ),
                )
                if skip_minute_l2 or skip_open_l2:
                    # 一侧跳过仍须整单失败；把跳过原因挂到 error 前缀
                    l2_doc = out.get("l2") if isinstance(out.get("l2"), dict) else {}
                    skip_note = (
                        "L1 τ 未完成，未写分钟立方"
                        if skip_minute_l2
                        else "L1 未完成，未写 open 立方"
                    )
                    if l2_doc.get("ok"):
                        l2_doc = dict(l2_doc)
                        l2_doc["ok"] = False
                        l2_doc["skipped_partial"] = True
                        prev = str(l2_doc.get("error") or "").strip()
                        l2_doc["error"] = (
                            f"{skip_note}" + (f" · {prev}" if prev else "")
                        )
                        out["l2"] = l2_doc
                    elif not l2_doc.get("error"):
                        l2_doc = dict(l2_doc or {})
                        l2_doc["error"] = skip_note
                        out["l2"] = l2_doc
        step += 1
        l2_doc = out.get("l2") if isinstance(out.get("l2"), dict) else {}
        if l2_doc.get("ok"):
            l2_tail = "L2 完成"
        else:
            l2_tail = str(l2_doc.get("error") or "L2 未完成")
        _emit(progress_cb, step, tot_steps, l2_tail)

    l1_ok = (not do_l1) or bool((out.get("l1") or {}).get("ok"))
    tau_ok = (not do_l1_tau_grid) or bool((out.get("l1_tau_grid") or {}).get("ok"))
    l2_ok = (not do_l2) or bool((out.get("l2") or {}).get("ok"))
    out["ok"] = bool(l1_ok and tau_ok and l2_ok)
    out["success"] = out["ok"]
    out["elapsed_s"] = round(time.perf_counter() - t0, 2)
    if not out["ok"] and not out.get("error"):
        from core.research.materialize.cover_policy import first_nested_error

        errs = []
        if do_l1 and not l1_ok:
            errs.append("l1")
        if do_l1_tau_grid and not tau_ok:
            errs.append("l1_tau_grid")
        if do_l2 and not l2_ok:
            errs.append("l2")
        detail = first_nested_error(
            out.get("l1") if do_l1 and not l1_ok else None,
            out.get("l1_tau_grid") if do_l1_tau_grid and not tau_ok else None,
            out.get("l2") if do_l2 and not l2_ok else None,
        )
        out["error"] = "materialize failed: " + ",".join(errs)
        if detail:
            out["error"] = f"{out['error']} · {detail}"
    if (out.get("l2") or {}).get("open_promoted") or (
        out.get("session_open_l2") or {}
    ).get("open_promoted"):
        out["open_promoted"] = True
    from core.research.materialize.track import build_materialize_track

    out["track"] = build_materialize_track(out)
    done_label = "物化完成" if out["ok"] else "物化失败"
    _emit(progress_cb, tot_steps, tot_steps, f"{done_label} · {out['elapsed_s']}s")
    logger.info(
        "materialize done ok=%s codes=%s l1=%s tau_grid=%s l2=%s elapsed=%.1fs track=%s",
        out["ok"],
        len(code_list),
        do_l1,
        do_l1_tau_grid,
        do_l2,
        out["elapsed_s"],
        (out.get("track") or {}).get("headline") or "",
    )
    return out


def run_materialize(
    *,
    families: Sequence[str] | None = None,
    clocks: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    dates: Sequence[str] | None = None,
    do_l1: bool = True,
    do_l2: bool = True,
    do_l1_tau_grid: bool = False,
    do_session_open_l2: bool = False,
    cycle_day: Optional[str] = None,
    lookback: int = BARS_DAILY_LOOKBACK,
    watching_limit: int = WATCHING_MAX_SIZE,
    horizon_days: int = 1,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
) -> Dict[str, Any]:
    """独立物化入口。写入方不受并发消费只读开关影响。"""
    from core.research.materialize.consumer import materialize_writer

    with materialize_writer():
        return _run_materialize(
            families=families,
            clocks=clocks,
            codes=codes,
            dates=dates,
            do_l1=do_l1,
            do_l2=do_l2,
            do_l1_tau_grid=do_l1_tau_grid,
            do_session_open_l2=do_session_open_l2,
            cycle_day=cycle_day,
            lookback=lookback,
            watching_limit=watching_limit,
            horizon_days=horizon_days,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
        )


__all__ = [
    "catalog_payload",
    "L2_MINUTE_LOOKBACK",
    "resolve_l2_lookback",
    "request_has_minute_clock",
    "resolve_materialize_codes",
    "merge_l2_universe_reports",
    "run_materialize",
]
