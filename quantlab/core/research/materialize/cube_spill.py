"""开盘 L2：每只 L1 只解开一次，切到未压缩临时文件，再按块写立方。

内存里只留当前一块。整窗装进进程会超过上限时直接拒绝。
临时目录在成功、失败、取消时都删掉。
"""

from __future__ import annotations

import atexit
import contextvars
import json
import logging
import os
import shutil
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# 三族当前一块大约 350MB。超过这个数就不要装进进程。
CHUNK_BYTE_LIMIT = 700 * 1024 * 1024

# 进程被打断时，with 的清理可能来不及。退出时再扫一遍还留着的临时目录。
_LIVE_SPILLS: set = set()


def _cleanup_live_spills() -> None:
    for root in list(_LIVE_SPILLS):
        shutil.rmtree(root, ignore_errors=True)
    _LIVE_SPILLS.clear()


atexit.register(_cleanup_live_spills)

ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]

# 多套 open 宇宙共用一次 L1 解开。编排在调用 materialize_l2 之前放进来，
# 真正的读取发生在第一次 warmup，测试替换 materialize_l2 时不会碰到湖。
_SHARED_OPEN: contextvars.ContextVar = contextvars.ContextVar(
    "ql_shared_open_spill", default=None
)


def resident_block_bytes(
    n_days: int,
    n_codes: int,
    widths: Sequence[int],
) -> int:
    """一块日期 × 股票 × 列宽的 float64 字节数。"""
    days = max(0, int(n_days))
    codes = max(0, int(n_codes))
    total = 0
    for raw in widths or []:
        try:
            width = int(raw)
        except (TypeError, ValueError):
            width = 0
        if width > 0:
            total += days * codes * width * 8
    return int(total)


def refuse_resident_block(
    n_days: int,
    n_codes: int,
    widths: Sequence[int],
    *,
    limit: int = CHUNK_BYTE_LIMIT,
) -> None:
    """整块超过上限就拒绝。调用方应缩小日期块，而不是把全窗留在内存里。"""
    nbytes = resident_block_bytes(n_days, n_codes, widths)
    cap = max(1, int(limit))
    if nbytes > cap:
        raise MemoryError(
            f"拒绝把 {int(n_days)} 日 × {int(n_codes)} 只装进内存"
            f"（{nbytes} 字节，上限 {cap}）"
        )


def _cancelled(cb: CancelCb) -> bool:
    if not cb:
        return False
    try:
        return bool(cb())
    except Exception:  # noqa: BLE001
        return False


def _safe_code(code: str) -> str:
    text = "".join(ch for ch in str(code or "") if ch.isalnum())
    return text or "unknown"


def _emit(cb: ProgressCb, cur: int, tot: int, msg: str) -> None:
    if not cb:
        return
    try:
        cb(int(cur), max(1, int(tot)), str(msg or ""))
    except Exception:  # noqa: BLE001
        logger.debug("cube spill progress failed", exc_info=True)


class LakeSpill:
    """一个临时目录。``write`` 每只只 ``np.load`` 一次；``read`` 只取出要的日期。"""

    def __init__(self, root: str) -> None:
        self.root = str(root)
        if self.root:
            _LIVE_SPILLS.add(self.root)

    def close(self) -> None:
        path = self.root
        self.root = ""
        if path:
            _LIVE_SPILLS.discard(path)
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)

    def _dir(self, key: str) -> str:
        folder = os.path.join(self.root, _safe_code(key))
        os.makedirs(folder, exist_ok=True)
        return folder

    def write(
        self,
        key: str,
        family: str,
        codes: Sequence[str],
        days: Sequence[str],
        *,
        progress_cb: ProgressCb = None,
        cancel_cb: CancelCb = None,
        label: str = "",
    ) -> bool:
        """解开这一族。取消时返回 False。单票失败跳过，不中断其余股票。"""
        from core.research.feature_lake import load_stock_panel

        want = {str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10}
        code_list: List[str] = []
        seen = set()
        for raw in codes or []:
            code = str(raw or "").strip()
            if not code or code in seen:
                continue
            seen.add(code)
            code_list.append(code)
        folder = self._dir(key)
        n_codes = len(code_list)
        prefix = str(label or key)
        for done, code in enumerate(code_list, start=1):
            if _cancelled(cancel_cb):
                return False
            if done == 1 or done == n_codes or done % 32 == 0:
                _emit(
                    progress_cb,
                    done,
                    max(1, n_codes),
                    f"{prefix} · 解开 L1 {key} {done}/{max(1, n_codes)}",
                )
            if not want:
                continue
            try:
                pack = load_stock_panel(family, code, fingerprint=None)
            except Exception:  # noqa: BLE001
                logger.debug("cube spill load failed %s %s", key, code, exc_info=True)
                continue
            if not pack:
                continue
            try:
                names = [str(n) for n in (pack.get("names") or [])]
                X = np.asarray(pack.get("X"))
                if X.ndim != 2 or not names:
                    continue
                kept_idx: List[int] = []
                kept_days: List[str] = []
                seen_days = set()
                n_rows = int(X.shape[0])
                for i, raw_day in enumerate(pack.get("dates") or []):
                    if i >= n_rows:
                        break
                    day = str(raw_day)[:10]
                    if day not in want or day in seen_days:
                        continue
                    seen_days.add(day)
                    kept_idx.append(i)
                    kept_days.append(day)
                if not kept_idx:
                    continue
                block = np.asarray(X[np.asarray(kept_idx, dtype=np.int64)], dtype=np.float64)
                stem = os.path.join(folder, _safe_code(code))
                np.save(stem + ".npy", block)
                with open(stem + ".json", "w", encoding="utf-8") as fh:
                    json.dump(
                        {"names": names, "dates": kept_days},
                        fh,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
            except Exception:  # noqa: BLE001
                logger.warning("cube spill write failed %s %s", key, code, exc_info=True)
            finally:
                pack = None
        return True

    def width(self, key: str) -> int:
        folder = os.path.join(self.root, _safe_code(key))
        if not os.path.isdir(folder):
            return 0
        widest = 0
        for name in os.listdir(folder):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    payload = json.load(fh)
            except (OSError, ValueError, TypeError):
                continue
            names = payload.get("names") if isinstance(payload, dict) else None
            if isinstance(names, list):
                widest = max(widest, len(names))
        return int(widest)

    def read(
        self,
        key: str,
        codes: Sequence[str],
        days: Sequence[str],
    ) -> Dict[str, tuple]:
        """``code -> (names, {date: row})``。只装 ``days`` 里的行。"""
        want = {str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10}
        folder = os.path.join(self.root, _safe_code(key))
        out: Dict[str, tuple] = {}
        if not want or not os.path.isdir(folder):
            return out
        refuse_resident_block(len(want), len(list(codes or [])), [self.width(key)])
        for raw in codes or []:
            code = str(raw or "").strip()
            if not code:
                continue
            stem = os.path.join(folder, _safe_code(code))
            meta_path = stem + ".json"
            npy_path = stem + ".npy"
            if not os.path.isfile(meta_path) or not os.path.isfile(npy_path):
                continue
            try:
                with open(meta_path, encoding="utf-8") as fh:
                    payload = json.load(fh)
                names = [str(n) for n in (payload.get("names") or [])]
                stored = [str(d)[:10] for d in (payload.get("dates") or [])]
                arr = np.load(npy_path)
            except (OSError, ValueError, TypeError, KeyError):
                logger.debug("cube spill read failed %s %s", key, code, exc_info=True)
                continue
            if arr.ndim != 2 or not names:
                continue
            by_day: Dict[str, np.ndarray] = {}
            n_rows = int(arr.shape[0])
            for i, day in enumerate(stored):
                if i >= n_rows or day not in want:
                    continue
                by_day[day] = np.array(arr[i], dtype=np.float64, copy=True)
            if by_day:
                out[code] = (names, by_day)
        return out


def open_lake_spill():
    """临时目录。离开 ``with`` 时删除，包括异常和取消。"""
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        root = tempfile.mkdtemp(prefix="ql-cube-spill-")
        spill = LakeSpill(root)
        try:
            yield spill
        finally:
            spill.close()

    return _ctx()


def warmup_clock_from_spill(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    clock: str,
    family_oo: str,
    family_tc: str,
    min_items: int,
    require_oo_item: bool,
    require_tc_day: bool,
    progress_cb: ProgressCb = None,
    cancel_cb: CancelCb = None,
    day_pos: Optional[Dict[str, int]] = None,
    n_days: int = 0,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
    as_of: Optional[str] = None,
) -> Dict[str, int]:
    """先扫哪些日子缺立方，oo / tc 各解开一次，再按 80 天一块向量化落盘。

    ``as_of``：一次性日线终点，避免逐日重复查日线库。
    不走逐票 item。返回 ``cubes_hit`` / ``cubes_built``。
    """
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    day_list = [str(d)[:10] for d in (days or []) if len(str(d or "")[:10]) >= 10]
    shared = _SHARED_OPEN.get()
    if shared is not None and str(clock).strip().lower() in ("open", "09:30", "0930"):
        shared_stats = _warmup_on_shared_spill(
            shared,
            code_list,
            day_list,
            clock=clock,
            family_oo=family_oo,
            family_tc=family_tc,
            min_items=min_items,
            require_oo_item=require_oo_item,
            require_tc_day=require_tc_day,
            progress_cb=progress_cb,
            cancel_cb=cancel_cb,
            day_pos=day_pos if isinstance(day_pos, dict) else None,
            n_days=int(n_days or len(day_list)),
            slim_by_day=slim_by_day,
            as_of=as_of,
        )
        if shared_stats is not None:
            return shared_stats
    stats, pending = _partition_open_days(
        code_list,
        day_list,
        clock=clock,
        cancel_cb=cancel_cb,
        as_of=as_of,
    )
    if len(code_list) < 2 or not day_list or not pending or _cancelled(cancel_cb):
        return stats
    index = day_pos if isinstance(day_pos, dict) else {}
    total = max(1, int(n_days or len(day_list)))
    label = f"预热 DayCube {clock}"
    families = (
        ("oo", family_oo),
        ("tc", family_tc),
    )
    _spill_build_one(
        code_list,
        pending,
        clock=clock,
        family_oo=family_oo,
        family_tc=family_tc,
        min_items=min_items,
        require_oo_item=require_oo_item,
        require_tc_day=require_tc_day,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
        index=index,
        total=total,
        label=label,
        stats=stats,
        families=families,
        slim_by_day=slim_by_day,
    )
    return stats


def _partition_open_days(
    code_list: Sequence[str],
    day_list: Sequence[str],
    *,
    clock: str,
    cancel_cb: CancelCb = None,
    as_of: Optional[str] = None,
) -> Tuple[Dict[str, int], List[str]]:
    """终态且截面够的日子计 hit。其余进 pending。"""
    from core.research.day_cube import day_cube_status
    from core.research.materialize.consumer import consumer_read_only
    from core.research.materialize.flags import require_day_cube

    stats = {
        "cubes_hit": 0,
        "cubes_built": 0,
        "days_skipped": 0,
        "slim_reject": 0,
    }
    pending: List[str] = []
    if len(code_list) < 2 or not day_list:
        return stats, pending
    load_failed = 0
    for day in day_list:
        if _cancelled(cancel_cb):
            return stats, pending
        try:
            status = day_cube_status(day, code_list, clock=clock)
        except Exception:  # noqa: BLE001
            load_failed += 1
            if load_failed == 1:
                logger.warning(
                    "warmup spill status failed day=%s clock=%s",
                    day,
                    clock,
                    exc_info=True,
                )
            continue
        if status == "ok":
            force_rebuild = False
            if str(clock) == "open":
                from core.research.pit_session import (
                    force_open_rebuild_after_status_ok,
                )

                force_rebuild = force_open_rebuild_after_status_ok(
                    day, code_list, clock=str(clock), as_of=as_of
                )
            if not force_rebuild:
                stats["cubes_hit"] += 1
                continue
            logger.info(
                "warmup spill force rebuild provisional/legacy open cube day=%s",
                day,
            )
        try:
            blocked = require_day_cube() or consumer_read_only()
        except Exception:  # noqa: BLE001
            blocked = False
        if blocked:
            continue
        pending.append(day)
    return stats, pending


def _spill_chunk_build_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    """进程池：从 spill 根目录读一块再建方（不关闭目录）。"""
    from core.research.day_cube import clear_memory
    from core.research.materialize.cube_batch import build_day_cubes_from_lake

    root = str(payload.get("spill_root") or "")
    codes = list(payload.get("codes") or [])
    chunk = list(payload.get("chunk") or [])
    spill = LakeSpill.__new__(LakeSpill)
    spill.root = root
    try:
        oo_s = spill.read("oo", codes, chunk)
        tc_s = spill.read("tc", codes, chunk)
        slim_by_day = payload.get("slim_by_day")
        slim_slice = None
        if isinstance(slim_by_day, dict) and slim_by_day:
            slim_slice = {
                d: slim_by_day[d]
                for d in chunk
                if isinstance(slim_by_day.get(d), dict)
            }
        return build_day_cubes_from_lake(
            codes,
            chunk,
            family_oo=str(payload.get("family_oo") or ""),
            family_tc=str(payload.get("family_tc") or ""),
            clock=str(payload.get("clock") or "open"),
            universe_codes=codes,
            min_items=int(payload.get("min_items") or 2),
            require_oo_item=bool(payload.get("require_oo_item")),
            require_tc_day=bool(payload.get("require_tc_day")),
            on_items=None,
            progress_cb=None,
            cancel_cb=None,
            progress_total=int(payload.get("progress_total") or len(chunk)),
            progress_index=payload.get("progress_index"),
            label=str(payload.get("label") or "DayCube"),
            swallow_ensure_errors=True,
            replace_existing=True,
            shared_oo=oo_s,
            shared_tc=tc_s,
            slim_by_day=slim_slice,
            allow_parallel=False,
        )
    finally:
        try:
            clear_memory()
        except Exception:  # noqa: BLE001
            pass


def _spill_build_one(
    code_list: Sequence[str],
    pending: Sequence[str],
    *,
    clock: str,
    family_oo: str,
    family_tc: str,
    min_items: int,
    require_oo_item: bool,
    require_tc_day: bool,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    index: Dict[str, int],
    total: int,
    label: str,
    stats: Dict[str, int],
    families: Sequence[tuple],
    spill: Any = None,
    write: bool = True,
    build: bool = True,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """把 pending 写成立方。传入 spill 时不开关临时目录（多宇宙共用一次读取）。"""
    from core.research.materialize.cube_batch import (
        CUBE_FILL_CHUNK_DAYS,
        _cube_build_workers,
        build_day_cubes_from_lake,
        day_chunks,
    )

    def _merge_filled(filled: Any) -> None:
        if not isinstance(filled, dict):
            filled = {}
        for key in ("cubes_built", "days_skipped", "slim_reject", "slim_merged"):
            stats[key] = int(stats.get(key) or 0) + int(filled.get(key) or 0)
        for key in ("slice_ms", "build_ms", "write_ms"):
            try:
                stats[key] = float(stats.get(key) or 0) + float(filled.get(key) or 0)
            except (TypeError, ValueError):
                pass

    def _run(active) -> bool:
        if write:
            anchor = index.get(pending[0], 1) if pending else 1
            for key, fam in families:
                if _cancelled(cancel_cb):
                    return False
                if not str(fam or "").strip():
                    continue
                wrote = active.write(
                    key,
                    fam,
                    code_list,
                    pending,
                    progress_cb=progress_cb,
                    cancel_cb=cancel_cb,
                    label=f"{label} {anchor}/{total}",
                )
                if not wrote:
                    return False
        if not build:
            return True
        chunks = day_chunks(list(pending), CUBE_FILL_CHUNK_DAYS)
        workers = _cube_build_workers()
        use_pool = (
            workers >= 2
            and len(chunks) >= 2
            and bool(getattr(active, "root", ""))
            and not _cancelled(cancel_cb)
        )
        if use_pool:
            from concurrent.futures import ProcessPoolExecutor, as_completed

            payloads = []
            for chunk in chunks:
                widths = [active.width(key) for key, _fam in families]
                refuse_resident_block(len(chunk), len(code_list), widths)
                payloads.append(
                    {
                        "spill_root": str(active.root),
                        "codes": list(code_list),
                        "chunk": list(chunk),
                        "family_oo": family_oo,
                        "family_tc": family_tc,
                        "clock": clock,
                        "min_items": min_items,
                        "require_oo_item": require_oo_item,
                        "require_tc_day": require_tc_day,
                        "progress_total": total,
                        "progress_index": index,
                        "label": label,
                        "slim_by_day": slim_by_day,
                    }
                )
            try:
                with ProcessPoolExecutor(max_workers=workers) as pool:
                    futs = {
                        pool.submit(_spill_chunk_build_task, p): p for p in payloads
                    }
                    for fut in as_completed(futs):
                        if _cancelled(cancel_cb):
                            return False
                        try:
                            _merge_filled(fut.result())
                        except Exception:  # noqa: BLE001
                            logger.warning(
                                "spill parallel chunk failed", exc_info=True
                            )
                    stats["build_workers"] = workers
                    last = index.get(chunks[-1][-1], total) if chunks else total
                    _emit(progress_cb, last, total, f"{label} {last}/{total}")
                    return True
            except Exception:  # noqa: BLE001
                logger.warning(
                    "spill parallel build failed; falling back to serial",
                    exc_info=True,
                )
        for chunk in chunks:
            if _cancelled(cancel_cb):
                return False
            widths = [active.width(key) for key, _fam in families]
            refuse_resident_block(len(chunk), len(code_list), widths)
            oo_s = active.read("oo", code_list, chunk)
            tc_s = active.read("tc", code_list, chunk)
            try:
                filled = build_day_cubes_from_lake(
                    code_list,
                    chunk,
                    family_oo=family_oo,
                    family_tc=family_tc,
                    clock=clock,
                    universe_codes=code_list,
                    min_items=min_items,
                    require_oo_item=bool(require_oo_item),
                    require_tc_day=bool(require_tc_day),
                    on_items=None,
                    progress_cb=progress_cb,
                    cancel_cb=cancel_cb,
                    progress_total=total,
                    progress_index=index,
                    label=label,
                    swallow_ensure_errors=True,
                    replace_existing=True,
                    shared_oo=oo_s,
                    shared_tc=tc_s,
                    slim_by_day=slim_by_day,
                    allow_parallel=False,
                )
            finally:
                oo_s = None
                tc_s = None
            _merge_filled(filled)
            last = index.get(chunk[-1], total)
            _emit(progress_cb, last, total, f"{label} {last}/{total}")
        return True

    try:
        if spill is not None:
            return _run(spill)
        with open_lake_spill() as owned:
            return _run(owned)
    except MemoryError:
        logger.warning(
            "warmup spill refused resident block clock=%s days=%s",
            clock,
            len(list(pending)),
        )
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "warmup spill failed clock=%s days=%s",
            clock,
            len(list(pending)),
            exc_info=True,
        )
        stats["error"] = str(exc).strip() or type(exc).__name__
        return False


def _recent_first(days: Sequence[str]) -> List[str]:
    from core.t0.score_policy import order_cube_days

    return order_cube_days(days, recent_first=True)


class _SharedOpenSpill:
    """几套宇宙的分区结果和同一份临时面板。"""

    def __init__(
        self,
        groups: Sequence[Sequence[str]],
        day_lists: Optional[Sequence[Sequence[str]]] = None,
    ) -> None:
        self.groups = [
            tuple(str(c).strip() for c in (codes or []) if str(c or "").strip())
            for codes in (groups or [])
        ]
        self.day_lists: Dict[tuple, List[str]] = {}
        for codes, days in zip(self.groups, day_lists or []):
            self.day_lists[codes] = _recent_first(days)
        self.rows: Optional[Dict[tuple, tuple]] = None
        self.spill: Any = None
        self.error = ""


def shared_open_read(
    groups: Sequence[Sequence[str]],
    day_lists: Optional[Sequence[Sequence[str]]] = None,
):
    """编排层包住多次 materialize_l2。第一次 warmup 才解开并集。

    ``day_lists`` 与 groups 对齐。每套用自己的交易日分区，避免先跑的宇宙
    把另一套近端日子裁掉。
    """
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        state = _SharedOpenSpill(groups, day_lists)
        token = _SHARED_OPEN.set(state)
        try:
            yield state
        finally:
            spill = state.spill
            state.spill = None
            if spill is not None:
                spill.close()
            _SHARED_OPEN.reset(token)

    return _ctx()


def _prepare_shared_spill(
    state: _SharedOpenSpill,
    day_list: Sequence[str],
    *,
    clock: str,
    family_oo: str,
    family_tc: str,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    as_of: Optional[str] = None,
) -> None:
    if state.rows is not None:
        return
    rows: Dict[tuple, tuple] = {}
    union_codes: List[str] = []
    seen_codes: set = set()
    union_days: List[str] = []
    seen_days: set = set()
    for codes in state.groups:
        own_days = state.day_lists.get(codes) or list(day_list)
        stats, pending = _partition_open_days(
            codes,
            own_days,
            clock=clock,
            cancel_cb=cancel_cb,
            as_of=as_of,
        )
        rows[codes] = (stats, pending)
        for code in codes:
            if code not in seen_codes:
                seen_codes.add(code)
                union_codes.append(code)
        for day in pending:
            if day not in seen_days:
                seen_days.add(day)
                union_days.append(day)
    state.rows = rows
    if not union_days or _cancelled(cancel_cb):
        return
    root = tempfile.mkdtemp(prefix="ql-cube-spill-")
    state.spill = LakeSpill(root)
    families = (("oo", family_oo), ("tc", family_tc))
    index = {day: i + 1 for i, day in enumerate(day_list)}
    dummy = {"cubes_hit": 0, "cubes_built": 0, "days_skipped": 0, "slim_reject": 0}
    wrote = _spill_build_one(
        union_codes,
        union_days,
        clock=clock,
        family_oo=family_oo,
        family_tc=family_tc,
        min_items=2,
        require_oo_item=False,
        require_tc_day=False,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
        index=index,
        total=max(1, len(list(day_list))),
        label=f"预热 DayCube {clock}",
        stats=dummy,
        families=families,
        spill=state.spill,
        write=True,
        build=False,
    )
    if not wrote:
        state.error = str(dummy.get("error") or "").strip() or "shared spill write failed"


def _warmup_on_shared_spill(
    state: _SharedOpenSpill,
    code_list: Sequence[str],
    day_list: Sequence[str],
    *,
    clock: str,
    family_oo: str,
    family_tc: str,
    min_items: int,
    require_oo_item: bool,
    require_tc_day: bool,
    progress_cb: ProgressCb,
    cancel_cb: CancelCb,
    day_pos: Optional[Dict[str, int]],
    n_days: int,
    slim_by_day: Optional[Dict[str, Dict[str, Any]]] = None,
    as_of: Optional[str] = None,
) -> Optional[Dict[str, int]]:
    """命中共享面板时返回这套宇宙的统计。对不上这批股票就返回 None，调用方自己写。"""
    key = tuple(code_list)
    if key not in state.groups:
        return None
    _prepare_shared_spill(
        state,
        day_list,
        clock=clock,
        family_oo=family_oo,
        family_tc=family_tc,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
        as_of=as_of,
    )
    found = (state.rows or {}).get(key)
    if found is None:
        return None
    stats, pending = found
    if state.error and pending:
        stats["error"] = state.error
        return stats
    if not pending or state.spill is None or _cancelled(cancel_cb):
        return stats
    index = day_pos if isinstance(day_pos, dict) else {
        day: i + 1 for i, day in enumerate(day_list)
    }
    _spill_build_one(
        list(code_list),
        pending,
        clock=clock,
        family_oo=family_oo,
        family_tc=family_tc,
        min_items=min_items,
        require_oo_item=require_oo_item,
        require_tc_day=require_tc_day,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
        index=index,
        total=max(1, int(n_days or len(day_list))),
        label=f"预热 DayCube {clock}",
        stats=stats,
        families=(("oo", family_oo), ("tc", family_tc)),
        spill=state.spill,
        write=False,
        build=True,
        slim_by_day=slim_by_day,
    )
    return stats
