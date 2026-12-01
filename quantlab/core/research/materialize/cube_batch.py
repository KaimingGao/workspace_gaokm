"""按股票读 L1、按日期块凑齐，再写 DayCube。

开盘一块里每个族只打开一次，再按天算截面 μ/σ。
默认 80 天一块，避免把全部日期的矩阵同时留在内存里。
分钟钟的 L1 在块外按族读一次；写完一块就丢掉进程内立方。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

# 800 只 × 三族 × 约几百列，80 天大约两百多 MB。
CUBE_FILL_CHUNK_DAYS = 80

ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]


def _cancelled(cb: CancelCb) -> bool:
    if not cb:
        return False
    try:
        return bool(cb())
    except Exception:  # noqa: BLE001
        return False


def _note_skip(
    stats: Dict[str, Any],
    *,
    day: str,
    reason: str,
    n_items: int = 0,
    need: int = 0,
) -> None:
    stats["days_skipped"] = int(stats.get("days_skipped") or 0) + 1
    bucket = stats.setdefault("skip_reasons", [])
    if not isinstance(bucket, list) or len(bucket) >= 32:
        return
    bucket.append(
        {
            "day": str(day)[:10],
            "reason": str(reason or ""),
            "n_items": int(n_items),
            "need": int(need),
        }
    )


def _emit(cb: ProgressCb, cur: int, tot: int, msg: str) -> None:
    if not cb:
        return
    try:
        cb(int(cur), max(1, int(tot)), str(msg or ""))
    except Exception:  # noqa: BLE001
        logger.debug("cube batch progress failed", exc_info=True)


def _maybe_enrich_day_cs(
    kept: Sequence[str],
    names: Sequence[str],
    matrix: Any,
    *,
    day: str,
    clock: str,
) -> tuple:
    """组 Cube 前补截面列；失败或形变不合法时退回原矩阵。"""
    import numpy as np

    name_list = list(names)
    try:
        from core.research.tau_panel import enrich_day_matrix_cross_section

        new_names, new_mat, _added = enrich_day_matrix_cross_section(
            kept, name_list, matrix, clock=clock
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "cube CS enrich failed day=%s clock=%s; using aligned matrix",
            day,
            clock,
            exc_info=True,
        )
        return name_list, matrix
    try:
        arr = np.asarray(new_mat, dtype=np.float64)
    except (TypeError, ValueError):
        return name_list, matrix
    if (
        not isinstance(new_names, (list, tuple))
        or arr.ndim != 2
        or arr.shape[0] != len(kept)
        or arr.shape[1] != len(new_names)
    ):
        logger.warning(
            "cube CS enrich shape reject day=%s clock=%s kept=%s names=%s shape=%s",
            day,
            clock,
            len(kept),
            len(new_names) if isinstance(new_names, (list, tuple)) else "?",
            getattr(arr, "shape", None),
        )
        return name_list, matrix
    return list(new_names), arr


def _keep_cube(
    cube: Any,
    *,
    day: str,
    universe: Sequence[str],
    clock: str,
    horizon_ok: Optional[Callable[[Any], bool]],
    slim: Optional[Dict[str, Any]] = None,
) -> bool:
    """窗头通过才落盘。失败时删掉磁盘和内存里的真立方。

    ``slim``：τ 池等业务字段，在 provenance 之前并入，避免二次打开重写。
    """
    from core.research.day_cube import DayCube, discard_day_cube, save_day_cube

    if cube is None:
        return False
    if horizon_ok is not None:
        try:
            covered = bool(horizon_ok(cube))
        except Exception:  # noqa: BLE001
            logger.warning("cube batch horizon check failed day=%s", day, exc_info=True)
            covered = False
        if not covered:
            if isinstance(cube, DayCube):
                discard_day_cube(day, universe, clock=clock)
            return False
    if not isinstance(cube, DayCube):
        return True
    # 先并 τ 池 slim，再打终态 provenance（后者覆盖 phase/builder 等键）。
    if isinstance(slim, dict) and slim:
        try:
            merged = dict(cube.slim or {})
            merged.update(slim)
            cube.slim = merged
        except Exception:  # noqa: BLE001
            logger.debug("merge slim before save failed day=%s", day, exc_info=True)
    # lake 建成的 open 立方打终态 provenance（行情临时立方走 session_open）
    try:
        clk = str(clock or "").strip().lower().replace(":", "")
        if clk in ("open", "0930"):
            from core.research.pit_session import (
                BUILDER_LAKE_OPEN,
                OPEN_SOURCE_DAILY,
                PHASE_FINAL,
                stamp_cube_provenance,
            )

            stamp_cube_provenance(
                cube,
                phase=PHASE_FINAL,
                open_source=OPEN_SOURCE_DAILY,
                builder=BUILDER_LAKE_OPEN,
                eod_as_of=str(day or "")[:10],
            )
    except Exception:  # noqa: BLE001
        logger.debug("stamp lake open provenance failed day=%s", day, exc_info=True)
    try:
        return bool(save_day_cube(cube))
    except Exception:  # noqa: BLE001
        logger.warning("cube batch save failed day=%s", day, exc_info=True)
        return False


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def day_chunks(days: Sequence[str], size: int = CUBE_FILL_CHUNK_DAYS) -> List[List[str]]:
    n = max(1, _as_int(size, CUBE_FILL_CHUNK_DAYS) or CUBE_FILL_CHUNK_DAYS)
    out: List[List[str]] = []
    buf: List[str] = []
    for day in days or []:
        text = str(day or "")[:10]
        if len(text) < 10:
            continue
        buf.append(text)
        if len(buf) >= n:
            out.append(buf)
            buf = []
    if buf:
        out.append(buf)
    return out


def _feats_for(
    sliced: Dict[str, tuple],
    code: str,
    day: str,
) -> Optional[Dict[str, float]]:
    try:
        hit = sliced.get(code)
        if not hit or len(hit) < 2:
            return None
        names, by_day = hit[0], hit[1]
        if not isinstance(by_day, dict):
            return None
        row = by_day.get(day)
        if row is None:
            return None
        from core.research.feature_lake import finite_feature_dict

        feats = finite_feature_dict(names, row)
    except Exception:  # noqa: BLE001
        logger.debug("cube batch row failed code=%s day=%s", code, day, exc_info=True)
        return None
    return feats or None


_ALIAS_PLAN: Optional[tuple] = None


def _alias_plan() -> tuple:
    """别名规则与 ``features_by_code_from_items`` 的盖章顺序一致，只算一次。"""
    global _ALIAS_PLAN
    if _ALIAS_PLAN is not None:
        return _ALIAS_PLAN
    from core.signal.factors.z_oo import Z_OO_PREFIX, z_oo_legacy_keys
    from core.signal.factors.z_tc import Z_TC_LEGACY_KEYS, Z_TC_PREFIX
    from core.signal.factors.z_th import Z_TH_LEGACY_KEYS, Z_TH_PREFIX

    oo = tuple((leg, f"{Z_OO_PREFIX}{leg}") for leg in z_oo_legacy_keys())
    tc = tuple((leg, f"{Z_TC_PREFIX}{leg}") for leg in Z_TC_LEGACY_KEYS)
    th = tuple(
        (leg, f"{Z_TC_PREFIX}{leg}", f"{Z_TH_PREFIX}{leg}") for leg in Z_TH_LEGACY_KEYS
    )
    _ALIAS_PLAN = (oo, tc, th)
    return _ALIAS_PLAN


def _stack_days(
    sliced: Optional[Dict[str, tuple]],
    codes: Sequence[str],
    days: Sequence[str],
):
    """把已切开的行叠成 ``(n_codes, n_days, n_features)``。缺行是 NaN。"""
    import numpy as np

    n_codes = len(codes)
    n_days = len(days)
    names: List[str] = []
    seen = set()
    for code in codes:
        hit = (sliced or {}).get(code)
        if not hit or len(hit) < 2 or not isinstance(hit[1], dict):
            continue
        try:
            raw_names = list(hit[0] or [])
        except TypeError:
            continue
        for raw in raw_names:
            name = str(raw or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
    width = len(names)
    out = np.full((n_codes, n_days, width), np.nan, dtype=np.float64)
    if width == 0 or not sliced:
        return names, out
    pos = {name: j for j, name in enumerate(names)}
    code_pos = {code: i for i, code in enumerate(codes)}
    for code, hit in sliced.items():
        i = code_pos.get(code)
        if i is None or not hit or len(hit) < 2 or not isinstance(hit[1], dict):
            continue
        try:
            src_names = [str(raw or "") for raw in (hit[0] or [])]
        except TypeError:
            continue
        idx = [pos.get(name, -1) for name in src_names]
        aligned = src_names == names
        by_day = hit[1]
        for k, day in enumerate(days):
            row = by_day.get(day)
            if row is None:
                continue
            try:
                vec = np.asarray(row, dtype=np.float64).reshape(-1)
            except (TypeError, ValueError):
                continue
            if aligned:
                n = min(width, int(vec.shape[0]))
                if n:
                    out[i, k, :n] = vec[:n]
                continue
            n = min(len(idx), int(vec.shape[0]))
            for j in range(n):
                dest = idx[j]
                if dest >= 0:
                    out[i, k, dest] = vec[j]
    return names, out


def _overlay(cols: Dict[str, Any], n: int, names: Sequence[str], block: Any) -> None:
    import numpy as np

    if block is None or not names:
        return
    arr = np.asarray(block, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] != n:
        return
    width = min(len(names), int(arr.shape[1]))
    for j in range(width):
        name = str(names[j] or "").strip()
        if not name:
            continue
        vals = arr[:, j]
        finite = np.isfinite(vals)
        if not bool(finite.any()):
            continue
        col = cols.get(name)
        if col is None:
            col = np.full(n, np.nan, dtype=np.float64)
            cols[name] = col
        col[finite] = vals[finite]


def _row_finite(block: Any, n: int):
    import numpy as np

    if block is None:
        return np.zeros(n, dtype=bool)
    arr = np.asarray(block, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] != n or arr.shape[1] == 0:
        return np.zeros(n, dtype=bool)
    return np.isfinite(arr).any(axis=1)


def _pick_source(cols: Dict[str, Any], n: int, names: Sequence[str]):
    import numpy as np

    src = None
    for name in names:
        col = cols.get(name)
        if col is None:
            continue
        if src is None:
            src = np.array(col, dtype=np.float64, copy=True)
            continue
        need = ~np.isfinite(src) & np.isfinite(col)
        src[need] = col[need]
    return src


def _write_alias(cols: Dict[str, Any], n: int, src: Any, dest: str) -> None:
    import numpy as np

    if src is None:
        return
    mask = np.isfinite(src)
    if not bool(mask.any()):
        return
    col = cols.get(dest)
    if col is None:
        col = np.full(n, np.nan, dtype=np.float64)
        cols[dest] = col
    col[mask] = src[mask]


def _apply_pairs(cols: Dict[str, Any], n: int, pairs: Sequence[tuple], *, kind: str) -> None:
    for item in pairs:
        if kind == "th":
            leg, tc_name, th_name = item
            src = _pick_source(cols, n, (leg, tc_name, th_name))
            _write_alias(cols, n, src, th_name)
            _write_alias(cols, n, src, leg)
            continue
        leg, canon = item
        src = _pick_source(cols, n, (leg, canon))
        _write_alias(cols, n, src, canon)
        _write_alias(cols, n, src, leg)


def align_day_matrix(
    codes: Sequence[str],
    *,
    oo_names: Sequence[str],
    oo_block: Any,
    tc_names: Sequence[str],
    tc_block: Any,
    require_oo_item: bool = False,
    require_tc_day: bool = False,
    plan: Optional[tuple] = None,
):
    """一天的 oo / tc 行合成立方矩阵。

    返回 ``(codes, names, X)``。当天没有 tc、或留下的票不足调用方门槛时返回 ``None``。
    列顺序和别名与 items → ``build_day_cube`` 一致：先 oo 盖章，再盖 tc，然后 τc / τh。
    没有 oo 也没有 tc 的票不进矩阵。
    """
    import numpy as np

    code_list = [str(c) for c in codes]
    n = len(code_list)
    if n == 0:
        return None
    has_oo = _row_finite(oo_block, n)
    has_tc = _row_finite(tc_block, n)
    if require_tc_day and not bool(has_tc.any()):
        return None
    include = has_oo if require_oo_item else (has_oo | has_tc)
    if not bool(include.any()):
        return None
    rules = plan if plan is not None else _alias_plan()
    oo_pairs, tc_pairs, th_pairs = rules
    cols: Dict[str, Any] = {}
    _overlay(cols, n, oo_names, oo_block)
    _apply_pairs(cols, n, oo_pairs, kind="pair")
    _overlay(cols, n, tc_names, tc_block)
    _apply_pairs(cols, n, tc_pairs, kind="pair")
    _apply_pairs(cols, n, th_pairs, kind="th")
    order = [i for i in range(n) if bool(include[i])]
    order.sort(key=lambda i: code_list[i])
    if len(order) < 2:
        return None
    picked = np.asarray(order, dtype=int)
    names = sorted(
        name
        for name, col in cols.items()
        if bool(np.isfinite(np.asarray(col)[picked]).any())
    )
    if not names:
        return None
    kept = [code_list[i] for i in order]
    stacked = [np.asarray(cols[name], dtype=np.float64)[picked] for name in names]
    matrix = np.column_stack(stacked)
    return kept, names, matrix


def _write_vectorized_days(
    chunk: Sequence[str],
    *,
    code_list: Sequence[str],
    oo_s: Dict[str, tuple],
    tc_s: Dict[str, tuple],
    clock: str,
    univ: Sequence[str],
    need: int,
    require_tc_day: bool,
    require_oo_item: bool,
    horizon_ok: Optional[Callable[[Any], bool]],
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    total: int,
    index: Dict[str, int],
    label: str,
    anchor: int,
    replace_existing: bool,
    swallow_ensure_errors: bool,
    stats: Dict[str, int],
    plan: tuple,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """用矩阵写这一块日期。取消时返回 True，调用方应停掉整个填充。"""
    from core.research.batch_score import ensure_day_cube_for_items

    try:
        oo_names, oo_x = _stack_days(oo_s, code_list, chunk)
        tc_names, tc_x = _stack_days(tc_s, code_list, chunk)
    except Exception:  # noqa: BLE001
        logger.warning(
            "cube batch stack failed clock=%s days=%s..%s",
            clock,
            chunk[0] if chunk else "",
            chunk[-1] if chunk else "",
            exc_info=True,
        )
        if swallow_ensure_errors:
            stats["days_skipped"] += len(list(chunk))
            return False
        raise

    def _pos(day: str, fallback: int) -> int:
        try:
            got = index.get(day)
            if got is None:
                return int(fallback)
            return int(got)
        except (TypeError, ValueError):
            return int(fallback)

    for offset, day in enumerate(chunk):
        if _cancelled(cancel_cb):
            return True
        pos = _pos(day, anchor + offset)
        _emit(progress_cb, pos, total, f"{label} {pos}/{total}")
        try:
            aligned = align_day_matrix(
                code_list,
                oo_names=oo_names,
                oo_block=oo_x[:, offset, :],
                tc_names=tc_names,
                tc_block=tc_x[:, offset, :],
                require_oo_item=require_oo_item,
                require_tc_day=require_tc_day,
                plan=plan,
            )
        except Exception:  # noqa: BLE001
            logger.warning("cube batch align failed day=%s", day, exc_info=True)
            if swallow_ensure_errors:
                stats["days_skipped"] += 1
                continue
            raise
        if aligned is None or len(aligned[0]) < need:
            stats["days_skipped"] += 1
            continue
        kept, names, matrix = aligned
        clk = str(clock or "").strip() or "open"
        names, matrix = _maybe_enrich_day_cs(kept, names, matrix, day=day, clock=clk)
        try:
            cube = ensure_day_cube_for_items(
                [],
                date=day,
                clock=clock,
                persist=False,
                universe_codes=univ,
                replace=bool(replace_existing),
                aligned=(kept, names, matrix),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("cube batch ensure failed day=%s err=%s", day, exc)
            logger.debug("cube batch ensure failed day=%s", day, exc_info=True)
            if swallow_ensure_errors:
                stats["days_skipped"] += 1
                continue
            raise
        day_slim = None
        if isinstance(slim_by_day, dict):
            raw_slim = slim_by_day.get(str(day)[:10])
            day_slim = raw_slim if isinstance(raw_slim, dict) else None
        if not _keep_cube(
            cube,
            day=day,
            universe=univ,
            clock=clock,
            horizon_ok=horizon_ok,
            slim=day_slim,
        ):
            if cube is None:
                stats["days_skipped"] += 1
            else:
                stats["slim_reject"] += 1
            continue
        stats["cubes_built"] += 1
        if day_slim:
            stats["slim_merged"] = int(stats.get("slim_merged") or 0) + 1
    return False


def _cube_build_workers() -> int:
    import os

    try:
        n = int(os.environ.get("QUANTLAB_CUBE_BUILD_WORKERS", "2") or 2)
    except (TypeError, ValueError):
        n = 2
    return max(1, min(8, n))


def _build_chunk_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    """进程池：单个 chunk 自读 L1 建方。模块级以便 pickle。"""
    from core.research.day_cube import clear_memory

    try:
        return build_day_cubes_from_lake(
            payload["codes"],
            payload["chunk"],
            family_oo=payload["family_oo"],
            family_tc=payload["family_tc"],
            clock=payload["clock"],
            universe_codes=payload["universe_codes"],
            min_items=payload["min_items"],
            require_tc_day=bool(payload.get("require_tc_day")),
            require_oo_item=bool(payload.get("require_oo_item")),
            horizon_ok=None,
            on_items=None,
            progress_cb=None,
            cancel_cb=None,
            chunk_days=payload.get("chunk_days") or CUBE_FILL_CHUNK_DAYS,
            progress_total=payload.get("progress_total"),
            progress_index=payload.get("progress_index"),
            label=str(payload.get("label") or "DayCube"),
            swallow_ensure_errors=bool(payload.get("swallow_ensure_errors")),
            replace_existing=bool(payload.get("replace_existing")),
            shared_oo=None,
            shared_tc=None,
            slim_by_day=payload.get("slim_by_day"),
            allow_parallel=False,
        )
    finally:
        try:
            clear_memory()
        except Exception:  # noqa: BLE001
            pass


def _merge_cube_stats(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
    """把一次建方统计累加进 ``dst``；跳过原因截断保留。"""
    try:
        for key in ("cubes_built", "days_skipped", "slim_reject", "slim_merged"):
            dst[key] = int(dst.get(key) or 0) + int((src or {}).get(key) or 0)
        for key in ("slice_ms", "write_ms"):
            dst[key] = float(dst.get(key) or 0) + float((src or {}).get(key) or 0)
    except (TypeError, ValueError):
        pass
    reasons = (src or {}).get("skip_reasons") or []
    if isinstance(reasons, list) and reasons:
        cur = list(dst.get("skip_reasons") or [])
        cur.extend(reasons)
        dst["skip_reasons"] = cur[:32]


def build_day_cubes_from_lake(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    family_oo: str,
    family_tc: str,
    clock: str,
    universe_codes: Sequence[str],
    min_items: int,
    require_tc_day: bool = False,
    require_oo_item: bool = False,
    horizon_ok: Optional[Callable[[Any], bool]] = None,
    on_items: Optional[Callable[[str, List[dict]], None]] = None,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
    chunk_days: int = CUBE_FILL_CHUNK_DAYS,
    progress_total: Optional[int] = None,
    progress_index: Optional[Dict[str, int]] = None,
    label: str = "DayCube",
    swallow_ensure_errors: bool = False,
    replace_existing: bool = False,
    shared_oo: Optional[Dict[str, tuple]] = None,
    shared_tc: Optional[Dict[str, tuple]] = None,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
    allow_parallel: bool = True,
) -> Dict[str, int]:
    """为 ``days`` 写立方。返回 ``cubes_built`` / ``days_skipped`` / ``slim_reject``。

    ``require_oo_item``：开盘预热，没有 oo 行的票不进当天矩阵。
    ``require_tc_day``：分钟钟，当天没有任何 tc 行则整日跳过。
    ``shared_oo`` / ``shared_tc`` 已由调用方切开时不再读该族。
    没有 ``on_items`` 时按矩阵落盘，别名与 items 路径一致。
    ``progress_index`` 是日期到全列表 1-based 位置，进度条按全列表走。
    ``slim_by_day``：建方时一并写入，避免事后 ``attach_slim`` 二次重写。
    ``allow_parallel``：多 chunk 且无共享 panel / 无 horizon_ok / 无 on_items 时，
    按 ``QUANTLAB_CUBE_BUILD_WORKERS``（默认 2）进程并行；``=1`` 串行。
    """
    import time

    from core.research.batch_score import ensure_day_cube_for_items
    from core.research.day_cube import forget_dates
    from core.research.feature_lake import slice_stock_panels
    from core.research.lake_replay import assemble_item_from_lake_rows

    code_list: List[str] = []
    seen_codes: set = set()
    for raw in codes or []:
        code = str(raw or "").strip()
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        code_list.append(code)
    day_list: List[str] = []
    seen_days: set = set()
    for raw_day in days or []:
        day = str(raw_day or "")[:10]
        if len(day) < 10 or day in seen_days:
            continue
        seen_days.add(day)
        day_list.append(day)
    stats: Dict[str, Any] = {
        "cubes_built": 0,
        "days_skipped": 0,
        "slim_reject": 0,
        "slim_merged": 0,
        "skip_reasons": [],
        "slice_ms": 0.0,
        "build_ms": 0.0,
        "write_ms": 0.0,
    }
    if len(code_list) < 2 or not day_list:
        return stats

    total = max(1, _as_int(progress_total, len(day_list)) or len(day_list))
    index = progress_index if isinstance(progress_index, dict) else {}
    need = max(2, _as_int(min_items, 2))
    univ = [str(c).strip() for c in (universe_codes or []) if str(c or "").strip()]
    if len(univ) < 2:
        univ = list(code_list)
    plan = None
    if on_items is None:
        try:
            plan = _alias_plan()
        except Exception:  # noqa: BLE001
            logger.warning("cube alias plan failed; using item path", exc_info=True)
            plan = None

    def _pos(day: str, fallback: int) -> int:
        try:
            got = index.get(day)
            if got is None:
                return int(fallback)
            return int(got)
        except (TypeError, ValueError):
            return int(fallback)

    chunks = day_chunks(day_list, chunk_days)
    workers = _cube_build_workers() if allow_parallel else 1
    can_parallel = (
        workers >= 2
        and len(chunks) >= 2
        and shared_oo is None
        and shared_tc is None
        and on_items is None
        and horizon_ok is None
        and not _cancelled(cancel_cb)
    )
    if can_parallel:
        from concurrent.futures import ProcessPoolExecutor, as_completed

        t_par = time.perf_counter()
        payloads = []
        for chunk in chunks:
            slim_slice = None
            if isinstance(slim_by_day, dict) and slim_by_day:
                slim_slice = {
                    d: slim_by_day[d]
                    for d in chunk
                    if isinstance(slim_by_day.get(d), dict)
                }
            payloads.append(
                {
                    "codes": code_list,
                    "chunk": list(chunk),
                    "family_oo": family_oo,
                    "family_tc": family_tc,
                    "clock": clock,
                    "universe_codes": univ,
                    "min_items": need,
                    "require_tc_day": require_tc_day,
                    "require_oo_item": require_oo_item,
                    "chunk_days": chunk_days,
                    "progress_total": total,
                    "progress_index": index,
                    "label": label,
                    "swallow_ensure_errors": swallow_ensure_errors,
                    "replace_existing": replace_existing,
                    "slim_by_day": slim_slice,
                }
            )
        par_stats: Dict[str, Any] = {
            "cubes_built": 0,
            "days_skipped": 0,
            "slim_reject": 0,
            "slim_merged": 0,
            "skip_reasons": [],
            "slice_ms": 0.0,
            "write_ms": 0.0,
        }
        cancelled = False
        try:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                fut_map = {pool.submit(_build_chunk_task, p): p for p in payloads}
                for fut in as_completed(fut_map):
                    if _cancelled(cancel_cb):
                        cancelled = True
                        for item in fut_map:
                            item.cancel()
                        break
                    payload = fut_map.get(fut) or {}
                    try:
                        filled = fut.result() or {}
                    except Exception:  # noqa: BLE001
                        logger.warning("parallel cube chunk failed", exc_info=True)
                        if not swallow_ensure_errors:
                            raise
                        par_stats["days_skipped"] += len(payload.get("chunk") or [])
                        continue
                    _merge_cube_stats(par_stats, filled)
                    chunk = list(payload.get("chunk") or [])
                    if chunk and progress_cb is not None:
                        _emit(
                            progress_cb,
                            _pos(chunk[-1], 1),
                            total,
                            f"{label} {_pos(chunk[-1], 1)}/{total} · 建方",
                        )
        except Exception:  # noqa: BLE001
            if not swallow_ensure_errors:
                raise
            logger.warning(
                "parallel cube build failed; falling back to serial",
                exc_info=True,
            )
        else:
            stats["build_workers"] = workers
            # 并行用墙钟，避免把各 worker CPU 时间加总夸大
            stats["build_ms"] = round((time.perf_counter() - t_par) * 1000.0, 3)
            if cancelled:
                stats["cancelled"] = True
            _merge_cube_stats(stats, par_stats)
            return stats
        # 回退串行：并行部分结果已丢弃，避免 cubes_built 重复计数。

    for chunk in chunks:
        if _cancelled(cancel_cb):
            break
        anchor = _pos(chunk[0], 1)
        oo_s: Optional[Dict[str, tuple]] = None
        tc_s: Optional[Dict[str, tuple]] = None

        def _read_prog(done: int, n: int, fam: str = "") -> None:
            _emit(
                progress_cb,
                anchor,
                total,
                f"{label} {anchor}/{total} · 读 L1 {fam} {done}/{n}",
            )

        def _as_panel(raw: Any) -> Optional[Dict[str, tuple]]:
            """None=取消；明确脏类型当空 panel；其余 mapping 原样交给下游。"""
            if raw is None:
                return None
            if isinstance(raw, dict):
                return raw  # type: ignore[return-value]
            if isinstance(raw, (str, bytes, list, tuple, set, int, float, bool)):
                return {}
            # MagicMock / 自定义 mapping：保持引用
            return raw  # type: ignore[return-value]

        t_slice = time.perf_counter()
        try:
            if shared_oo is not None:
                oo_s = _as_panel(shared_oo) or {}
            else:
                oo_got = slice_stock_panels(
                    family_oo,
                    code_list,
                    chunk,
                    progress_cb=lambda d, n: _read_prog(d, n, "oo"),
                    cancel_cb=cancel_cb,
                )
                if oo_got is None:
                    return stats  # 取消
                oo_s = _as_panel(oo_got) or {}
            if shared_tc is not None:
                tc_s = _as_panel(shared_tc)
                if tc_s is None:
                    return stats
            else:
                tc_got = slice_stock_panels(
                    family_tc,
                    code_list,
                    chunk,
                    progress_cb=lambda d, n: _read_prog(d, n, "tc"),
                    cancel_cb=cancel_cb,
                )
                if tc_got is None:
                    return stats  # 取消
                tc_s = _as_panel(tc_got)
        except Exception:  # noqa: BLE001
            logger.warning(
                "cube batch slice failed clock=%s days=%s..%s",
                clock,
                chunk[0],
                chunk[-1],
            )
            logger.debug("cube batch slice failed", exc_info=True)
            stats["days_skipped"] += len(chunk)
            continue
        stats["slice_ms"] = float(stats.get("slice_ms") or 0) + (
            time.perf_counter() - t_slice
        ) * 1000.0
        # 空 dict 表示该族无行（允许 tc-only）；None 仅表示取消（上面已 return）
        if oo_s is None:
            oo_s = {}
        if tc_s is None:
            return stats
        if require_oo_item and not oo_s:
            stats["days_skipped"] += len(chunk)
            continue
        if require_tc_day and not tc_s:
            stats["days_skipped"] += len(chunk)
            continue
        t_build = time.perf_counter()
        try:
            if on_items is None and plan is not None:
                if _write_vectorized_days(
                    chunk,
                    code_list=code_list,
                    oo_s=oo_s,
                    tc_s=tc_s,
                    clock=clock,
                    univ=univ,
                    need=need,
                    require_tc_day=require_tc_day,
                    require_oo_item=require_oo_item,
                    horizon_ok=horizon_ok,
                    progress_cb=progress_cb,
                    cancel_cb=cancel_cb,
                    total=total,
                    index=index,
                    label=label,
                    anchor=anchor,
                    replace_existing=replace_existing,
                    swallow_ensure_errors=swallow_ensure_errors,
                    stats=stats,
                    plan=plan,
                    slim_by_day=slim_by_day,
                ):
                    return stats
                continue
            for offset, day in enumerate(chunk):
                if _cancelled(cancel_cb):
                    return stats
                pos = _pos(day, anchor + offset)
                _emit(progress_cb, pos, total, f"{label} {pos}/{total}")
                any_tc = False
                items: List[dict] = []
                for code in code_list:
                    oo = _feats_for(oo_s, code, day)
                    tc = _feats_for(tc_s, code, day)
                    if tc:
                        any_tc = True
                    if require_oo_item:
                        if not oo:
                            continue
                    elif not oo and not tc:
                        continue
                    try:
                        it = assemble_item_from_lake_rows(code, day, oo=oo, tc=tc)
                    except Exception:  # noqa: BLE001
                        logger.debug(
                            "cube batch assemble failed code=%s day=%s",
                            code,
                            day,
                            exc_info=True,
                        )
                        continue
                    if it is not None:
                        items.append(it)
                if require_tc_day and not any_tc:
                    _note_skip(
                        stats, day=day, reason="no_tc", n_items=len(items), need=need
                    )
                    continue
                if len(items) < need:
                    _note_skip(
                        stats,
                        day=day,
                        reason="short_cross",
                        n_items=len(items),
                        need=need,
                    )
                    continue
                try:
                    cube = ensure_day_cube_for_items(
                        items,
                        date=day,
                        clock=clock,
                        persist=False,
                        universe_codes=univ,
                        replace=bool(replace_existing),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("cube batch ensure failed day=%s err=%s", day, exc)
                    logger.debug("cube batch ensure failed day=%s", day, exc_info=True)
                    if swallow_ensure_errors:
                        _note_skip(
                            stats,
                            day=day,
                            reason="ensure_error",
                            n_items=len(items),
                            need=need,
                        )
                        continue
                    raise
                if on_items is not None and cube is not None:
                    try:
                        on_items(day, items)
                    except Exception:  # noqa: BLE001
                        logger.debug(
                            "cube batch on_items failed day=%s", day, exc_info=True
                        )
                day_slim = None
                if isinstance(slim_by_day, dict):
                    raw_slim = slim_by_day.get(str(day)[:10])
                    day_slim = raw_slim if isinstance(raw_slim, dict) else None
                t_write = time.perf_counter()
                kept = _keep_cube(
                    cube,
                    day=day,
                    universe=univ,
                    clock=clock,
                    horizon_ok=horizon_ok,
                    slim=day_slim,
                )
                stats["write_ms"] = float(stats.get("write_ms") or 0) + (
                    time.perf_counter() - t_write
                ) * 1000.0
                if not kept:
                    if cube is None:
                        _note_skip(
                            stats,
                            day=day,
                            reason="cube_none",
                            n_items=len(items),
                            need=need,
                        )
                    else:
                        stats["slim_reject"] = int(stats.get("slim_reject") or 0) + 1
                    continue
                stats["cubes_built"] += 1
                if day_slim:
                    stats["slim_merged"] = int(stats.get("slim_merged") or 0) + 1
        finally:
            stats["build_ms"] = float(stats.get("build_ms") or 0) + (
                time.perf_counter() - t_build
            ) * 1000.0
            oo_s = None
            tc_s = None
            forget_dates(chunk)
    return stats
