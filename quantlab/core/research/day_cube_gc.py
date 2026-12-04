"""L2 DayCube 回收：过期日期作废，冷宇宙与旧 schema 目录删除。

保留集是观察池读取名单与拟合名单的 ``universe_hash``。任一侧读取抛错，或两边都不足 2 只时，不回收冷目录。
日期作废默认扫当前 schema 下每个宇宙的每个钟；带票上下文时只扫包含该票的宇宙
（一票复权不应把无关宇宙整窗作废）。``QUANTLAB_DAY_CUBE_GC=0`` 或
``QUANTLAB_DAY_CUBE=0`` 时两个动作都不做。
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional, Sequence, Set

logger = logging.getLogger(__name__)

_ENV_GC = "QUANTLAB_DAY_CUBE_GC"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BATCH: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "l2_drop_batch",
    default=None,
)
# 进程池工人：看不到父进程 ``_BATCH``，作废只攒本地，由 job 带回再 note。
_STALE_DEFER = False
_DEFERRED_STALE: Set[str] = set()
_DEFERRED_ALL = False
_LOCK = threading.Lock()


def enable_stale_defer() -> None:
    """进程池 initializer：本进程 note_stale 只攒不删，等 drain 回父进程。"""
    global _STALE_DEFER, _DEFERRED_ALL
    with _LOCK:
        _STALE_DEFER = True
        _DEFERRED_STALE.clear()
        _DEFERRED_ALL = False


def disable_stale_defer() -> None:
    """单测或父进程复位；工人进程一般不调用。"""
    global _STALE_DEFER, _DEFERRED_ALL
    with _LOCK:
        _STALE_DEFER = False
        _DEFERRED_STALE.clear()
        _DEFERRED_ALL = False


def drain_deferred_stale() -> Dict[str, Any]:
    """取出并清空本进程攒下的过期日。``all_dates`` 为 True 时父进程应 note_all_dates。"""
    global _DEFERRED_ALL
    with _LOCK:
        dates = set(_DEFERRED_STALE)
        _DEFERRED_STALE.clear()
        all_dates = bool(_DEFERRED_ALL)
        _DEFERRED_ALL = False
    return {"dates": dates, "all_dates": all_dates}


def _implicit_test_process() -> bool:
    """``python -m unittest`` / pytest 且未设置回收开关时，不扫本机立方。

    只认启动程序本身，不扫整条命令行，避免参数里出现这些词就把回收关掉。
    """
    if _ENV_GC in os.environ:
        return False
    argv = [str(a) for a in (sys.argv or [])]
    if not argv:
        return False
    prog = os.path.basename(argv[0]).lower()
    if prog in {"pytest", "py.test"}:
        return True
    if prog == "__main__.py":
        folder = os.path.basename(os.path.dirname(os.path.abspath(argv[0]))).lower()
        if folder in {"unittest", "pytest"}:
            return True
    return False


def gc_enabled() -> bool:
    """落盘关闭、回收开关关闭，或未显式打开的单测进程，不做删除。"""
    if _implicit_test_process():
        return False
    try:
        from core.research.day_cube import enabled as cube_enabled

        if not cube_enabled():
            return False
    except Exception:  # noqa: BLE001
        logger.debug("day cube gc enabled check failed", exc_info=True)
        return False
    raw = str(os.environ.get(_ENV_GC, "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _cube_root() -> str:
    from core.research.day_cube import _root

    return str(_root())


def _schema_name() -> str:
    from core.research.feature_registry import FEATURE_SCHEMA

    return f"v{FEATURE_SCHEMA}"


def _is_schema_dir(name: str) -> bool:
    return len(name) > 1 and name.startswith("v") and name[1:].isdigit()


def _normalize_dates(dates: Sequence[str] | Set[str] | None) -> Set[str]:
    out: Set[str] = set()
    for raw in dates or ():
        day = str(raw or "").strip()
        head = day[:10]
        if len(day) > 10 and day[10] not in "T ":
            continue
        if _DAY.fullmatch(head):
            out.add(head)
    return out


def universe_hash_index(
    codes: Sequence[str],
) -> Optional[Dict[str, Set[str]]]:
    """当前 schema 下「票 → 含它的宇宙 hash」。

    某哈希目录缺 ``universe.json`` 时无法判定名单，按「含全部待作废代码」
    处理，宁可多删不可漏删。schema 根或目录列表读不出时返回 ``None``，
    调用方按全部宇宙作废。
    """
    wanted = {str(c or "").strip() for c in (codes or []) if str(c or "").strip()}
    index: Dict[str, Set[str]] = {code: set() for code in wanted}
    if not wanted:
        return index
    schema_root = os.path.join(_cube_root(), _schema_name())
    if not os.path.isdir(schema_root) or os.path.islink(schema_root):
        return None
    try:
        names = list(os.listdir(schema_root))
    except OSError:
        logger.warning("day cube universe index listdir failed", exc_info=True)
        return None
    from core.research.day_cube import _read_json

    for uh in names:
        uh_path = _child_dir(schema_root, uh)
        if uh_path is None:
            continue
        note = _read_json(os.path.join(uh_path, "universe.json"))
        listed = note.get("codes") if isinstance(note, dict) else None
        if not isinstance(listed, list) or not listed:
            for code in wanted:
                index[code].add(uh)
            continue
        present = {str(c or "").strip() for c in listed}
        for code in wanted & present:
            index[code].add(uh)
    return index


def universe_hashes_for_codes(codes: Sequence[str]) -> Optional[Set[str]]:
    """含任一给定票的宇宙 hash 并集；无法判定返回 ``None``。"""
    index = universe_hash_index(codes)
    if index is None:
        return None
    union: Set[str] = set()
    for hashes in index.values():
        union.update(hashes)
    return union


def _contained(root: str, path: str) -> bool:
    """``path`` 解析后必须落在 ``root`` 里面。符号链接不算在内。"""
    if os.path.islink(path):
        return False
    root_real = os.path.realpath(root)
    path_real = os.path.realpath(path)
    return path_real == root_real or path_real.startswith(root_real + os.sep)


def _child_dir(parent: str, name: str) -> Optional[str]:
    if (
        not name
        or name.startswith(".")
        or name in {".", ".."}
        or os.sep in name
        or (os.altsep and os.altsep in name)
    ):
        return None
    path = os.path.join(parent, name)
    if os.path.islink(path) or not os.path.isdir(path):
        return None
    if not _contained(parent, path):
        logger.warning("day cube gc skip linked dir %s", path)
        return None
    return path


def _clock_dirs(schema_root: str) -> list:
    found = []
    if not os.path.isdir(schema_root) or os.path.islink(schema_root):
        return found
    try:
        hashes = os.listdir(schema_root)
    except OSError:
        return found
    for uh in hashes:
        uh_path = _child_dir(schema_root, uh)
        if uh_path is None:
            continue
        try:
            clocks = os.listdir(uh_path)
        except OSError:
            continue
        for clock in clocks:
            clock_path = _child_dir(uh_path, clock)
            if clock_path is not None:
                found.append(clock_path)
    return found


def _cube_file(clock_dir: str, day: str, suffix: str) -> Optional[str]:
    if not _DAY.fullmatch(day):
        return None
    path = os.path.join(clock_dir, day + suffix)
    if os.path.islink(path):
        return path
    if not _contained(clock_dir, path):
        logger.warning("day cube gc skip path %s", path)
        return None
    return path


def _date_from_filename(name: str) -> Optional[str]:
    if name.endswith(".meta.json"):
        day = name[: -len(".meta.json")]
    elif name.endswith(".npz"):
        day = name[:-4]
    else:
        return None
    if len(day) >= 10:
        return day[:10]
    return None


def _unlink_file(path: str) -> bool:
    """直接 unlink；缺失视为已无。避免先 islink/isfile 的双 lstat。"""
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        logger.warning("day cube gc unlink failed %s", path, exc_info=True)
        return False


def _remove_old_tmp(clock_dir: str) -> None:
    """清掉崩溃留下的临时文件。一小时内的临时文件可能还在写，留下。"""
    try:
        names = os.listdir(clock_dir)
    except OSError:
        return
    cutoff = time.time() - 3600
    for name in names:
        if not (name.startswith(".cube_") and name.endswith(".tmp")):
            continue
        path = os.path.join(clock_dir, name)
        if not os.path.islink(path) and not _contained(clock_dir, path):
            continue
        try:
            if os.path.getmtime(path) >= cutoff:
                continue
        except OSError:
            continue
        _unlink_file(path)


def _remove_empty_dirs(schema_root: str) -> None:
    """日期删光后去掉空的钟点目录和宇宙目录。schema 根留下。"""
    if not os.path.isdir(schema_root) or os.path.islink(schema_root):
        return
    try:
        hashes = list(os.listdir(schema_root))
    except OSError:
        return
    for uh in hashes:
        uh_path = _child_dir(schema_root, uh)
        if uh_path is None:
            continue
        try:
            clocks = list(os.listdir(uh_path))
        except OSError:
            continue
        for clock in clocks:
            clock_path = _child_dir(uh_path, clock)
            if clock_path is None:
                continue
            _remove_old_tmp(clock_path)
            try:
                if not os.listdir(clock_path):
                    os.rmdir(clock_path)
            except OSError:
                logger.debug("day cube gc rmdir clock failed %s", clock_path, exc_info=True)
        try:
            if os.path.isdir(uh_path) and not os.listdir(uh_path):
                os.rmdir(uh_path)
        except OSError:
            logger.debug("day cube gc rmdir hash failed %s", uh_path, exc_info=True)


def _clear_memory() -> None:
    try:
        from core.research.day_cube import clear_memory

        clear_memory()
    except Exception:  # noqa: BLE001
        logger.warning("day cube gc clear memory failed", exc_info=True)


def _clock_names(clocks: Sequence[str] | None) -> Optional[Set[str]]:
    """``None`` 表示每个钟。空序列表示一个钟都不碰。``09:30`` 视为 open。"""
    if clocks is None:
        return None
    from core.research.day_cube import _safe_clock

    out: Set[str] = set()
    for raw in clocks:
        key = _safe_clock(str(raw or ""))
        if key in {"0930", "930"}:
            key = "open"
        if key:
            out.add(key)
    return out


def _finish(
    files_removed: int,
    dates_dropped: int,
    *,
    clear: bool,
    schema_root: str,
    forget: Optional[Set[str]] = None,
    forget_clocks: Optional[Set[str]] = None,
) -> Dict[str, int]:
    if files_removed:
        _remove_empty_dirs(schema_root)
    if clear:
        _clear_memory()
    elif forget_clocks is not None and forget is None:
        try:
            from core.research.day_cube import forget_clocks as drop_memory_clocks

            drop_memory_clocks(forget_clocks)
        except Exception:  # noqa: BLE001
            logger.warning("day cube gc forget clocks failed", exc_info=True)
            _clear_memory()
    elif forget:
        try:
            from core.research.day_cube import forget_dates

            forget_dates(
                forget,
                clocks=None if forget_clocks is None else forget_clocks,
            )
        except Exception:  # noqa: BLE001
            logger.warning("day cube gc forget dates failed", exc_info=True)
            _clear_memory()
    if files_removed or dates_dropped:
        logger.info(
            "day cube gc drop dates=%s files=%s",
            dates_dropped,
            files_removed,
        )
    return {"dates_dropped": int(dates_dropped), "files_removed": int(files_removed)}


def _remove_tree(path: str, root: str) -> bool:
    """删目录或符号链接本身。链接不跟着走，解析后跑出 ``root`` 的路径留下。"""
    if os.path.islink(path):
        try:
            os.unlink(path)
            return True
        except OSError:
            logger.warning("day cube gc unlink link failed %s", path, exc_info=True)
            return False
    if not os.path.isdir(path):
        return False
    if not _contained(root, path):
        logger.warning("day cube gc skip outside path %s", path)
        return False
    try:
        shutil.rmtree(path)
    except OSError:
        logger.warning("day cube gc rmtree failed %s", path, exc_info=True)
        return False
    return not os.path.exists(path)


def drop_dates(
    dates: Sequence[str] | Set[str] | None,
    *,
    clocks: Sequence[str] | None = None,
    universe_hashes: Optional[Sequence[str]] = None,
) -> Dict[str, int]:
    """删当前 schema 下这些日期的立方。

    ``clocks`` 缺省时同一天在每个宇宙、每个钟各删一次。给定时只删这些钟
    （目录名与 ``_safe_clock`` 对齐，``09:30`` 视为 open）。
    ``universe_hashes`` 给定时只删这些宇宙；空集表示没有宇宙受影响，不删。
    日期很多时先 ``listdir`` 再删，避免对不存在路径发起海量 syscall。
    """
    if not gc_enabled():
        return {"dates_dropped": 0, "files_removed": 0}
    wanted = _normalize_dates(dates)
    if not wanted:
        return {"dates_dropped": 0, "files_removed": 0}
    allowed = _clock_names(clocks)
    if allowed is not None and not allowed:
        return {"dates_dropped": 0, "files_removed": 0}
    scope: Optional[Set[str]] = None
    if universe_hashes is not None:
        scope = {str(h or "").strip() for h in universe_hashes if str(h or "").strip()}
        if not scope:
            return {"dates_dropped": 0, "files_removed": 0}
    schema_root = os.path.join(_cube_root(), _schema_name())
    removed_days: Set[str] = set()
    files = 0
    use_index = len(wanted) >= 32
    for clock_dir in _clock_dirs(schema_root):
        if scope is not None and os.path.basename(os.path.dirname(clock_dir)) not in scope:
            continue
        if allowed is not None and os.path.basename(clock_dir) not in allowed:
            continue
        present: Optional[Set[str]] = None
        if use_index:
            try:
                present = set(os.listdir(clock_dir))
            except OSError:
                logger.warning("day cube gc listdir failed %s", clock_dir, exc_info=True)
                present = set()
        for day in wanted:
            for suffix in (".npz", ".meta.json"):
                name = day + suffix
                if present is not None and name not in present:
                    continue
                path = _cube_file(clock_dir, day, suffix)
                if path and _unlink_file(path):
                    files += 1
                    removed_days.add(day)
    return _finish(
        files,
        len(removed_days),
        clear=False,
        schema_root=schema_root,
        forget=wanted,
        forget_clocks=allowed,
    )


def drop_all_dates(
    *,
    clocks: Sequence[str] | None = None,
    universe_hashes: Optional[Sequence[str]] = None,
) -> Dict[str, int]:
    """当前 schema 下全部日期作废。L1 日期读不出来时用。

    ``clocks`` 给定时只作废这些钟，其它钟的立方和进程内缓存留着。
    ``universe_hashes`` 给定时只作废这些宇宙；空集表示没有宇宙受影响。
    """
    if not gc_enabled():
        return {"dates_dropped": 0, "files_removed": 0}
    allowed = _clock_names(clocks)
    if allowed is not None and not allowed:
        return {"dates_dropped": 0, "files_removed": 0}
    scope: Optional[Set[str]] = None
    if universe_hashes is not None:
        scope = {str(h or "").strip() for h in universe_hashes if str(h or "").strip()}
        if not scope:
            return {"dates_dropped": 0, "files_removed": 0}
    schema_root = os.path.join(_cube_root(), _schema_name())
    removed_days: Set[str] = set()
    files = 0
    for clock_dir in _clock_dirs(schema_root):
        if scope is not None and os.path.basename(os.path.dirname(clock_dir)) not in scope:
            continue
        if allowed is not None and os.path.basename(clock_dir) not in allowed:
            continue
        try:
            names = os.listdir(clock_dir)
        except OSError:
            logger.warning("day cube gc listdir failed %s", clock_dir, exc_info=True)
            continue
        for name in names:
            day = _date_from_filename(name)
            if day is None or not _DAY.fullmatch(day):
                continue
            path = _cube_file(clock_dir, day, ".npz" if name.endswith(".npz") else ".meta.json")
            if path is None or os.path.basename(path) != name:
                continue
            if _unlink_file(path):
                files += 1
                removed_days.add(day)
    if allowed is None:
        return _finish(files, len(removed_days), clear=True, schema_root=schema_root)
    return _finish(
        files,
        len(removed_days),
        clear=False,
        schema_root=schema_root,
        forget_clocks=allowed,
    )


def resolve_keep_hashes(
    extra_codes: Optional[Sequence[str]] = None,
) -> Optional[Set[str]]:
    """观察池读取键与拟合键。任一来源抛错，或两边都不足 2 只，则 None。

    只拿到其中一边时不删冷目录，避免把另一边仍在读的宇宙清掉。
    """
    from core.research.feature_registry import universe_hash

    failed = False
    keep: Set[str] = set()
    try:
        from core.t0.score_policy import _watching_codes_for_z

        codes = [str(c).strip() for c in (_watching_codes_for_z() or []) if str(c or "").strip()]
        if len(codes) >= 2:
            keep.add(universe_hash(codes))
    except Exception:  # noqa: BLE001
        failed = True
        logger.warning("day cube keep hash watching failed", exc_info=True)
    try:
        from core.research_universe import resolve_model_fit_codes

        raw = (resolve_model_fit_codes() or {}).get("codes") or []
        codes = [str(c).strip() for c in raw if str(c or "").strip()]
        if len(codes) >= 2:
            keep.add(universe_hash(codes))
    except Exception:  # noqa: BLE001
        failed = True
        logger.warning("day cube keep hash fit failed", exc_info=True)
    if failed:
        return None
    extra: list = []
    seen: Set[str] = set()
    for raw in extra_codes or []:
        code = str(raw or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        extra.append(code)
    if len(extra) >= 2:
        keep.add(universe_hash(extra))
    try:
        from core.universe.feature_sets import materialize_universes

        for _name, lst in materialize_universes(fetch=False):
            if len(lst) >= 2:
                keep.add(universe_hash(lst))
    except Exception:  # noqa: BLE001
        logger.debug("day cube keep hash feature sets failed", exc_info=True)
    if not keep:
        return None
    return keep


def prune_cold(
    extra_codes: Optional[Sequence[str]] = None,
    keep_hashes: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """删旧 schema 目录，以及当前 schema 里不在保留集的宇宙目录。

    ``keep_hashes`` 给定时不再读观察池。空集视为保留集未解析，一个目录都不删。
    """
    empty = {"skipped": True, "hashes_pruned": 0, "schemas_pruned": 0}
    if not gc_enabled():
        return {"enabled": False, **empty}
    if keep_hashes is None:
        keep = resolve_keep_hashes(extra_codes)
    else:
        keep = {str(h).strip() for h in keep_hashes if str(h or "").strip()} or None
    if not keep:
        logger.info("day cube gc prune skipped: keep unresolved")
        return {**empty, "reason": "keep unresolved"}
    root = _cube_root()
    schemas = 0
    hashes = 0
    current = _schema_name()
    if os.path.isdir(root) and not os.path.islink(root):
        try:
            top = list(os.listdir(root))
        except OSError:
            logger.warning("day cube gc listdir failed %s", root, exc_info=True)
            top = []
        for name in top:
            if name.startswith(".") or not _is_schema_dir(name) or name == current:
                continue
            path = os.path.join(root, name)
            if _remove_tree(path, root):
                schemas += 1
        schema_root = os.path.join(root, current)
        if os.path.isdir(schema_root) and not os.path.islink(schema_root):
            try:
                names = list(os.listdir(schema_root))
            except OSError:
                logger.warning("day cube gc listdir failed %s", schema_root, exc_info=True)
                names = []
            for name in names:
                if name.startswith(".") or name in keep:
                    continue
                path = os.path.join(schema_root, name)
                if _remove_tree(path, schema_root):
                    hashes += 1
    if schemas or hashes:
        _clear_memory()
        logger.info(
            "day cube gc prune hashes=%s schemas=%s keep=%s",
            hashes,
            schemas,
            len(keep),
        )
    return {
        "skipped": False,
        "hashes_pruned": hashes,
        "schemas_pruned": schemas,
        "keep": sorted(keep),
    }


def _current_batch() -> Optional[Dict[str, Any]]:
    return _BATCH.get()


def note_stale_dates(
    dates: Sequence[str] | Set[str] | None,
    *,
    universe_hashes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """批次优先；否则进程池 defer 只攒；否则立即删。

    父进程有 ``l2_invalidation_batch`` 时即使曾 enable defer 也进批次
    （apply_deferred_stale 在父进程调用）。

    ``universe_hashes`` 给定时只作废这些宇宙的立方（某票只影响包含它的
    横截面），空集表示没有宇宙受影响。defer 桶不带宇宙信息，仍按全局攒。
    """
    if not gc_enabled():
        return {"enabled": False, "dates_dropped": 0, "files_removed": 0}
    cleaned = _normalize_dates(dates)
    if not cleaned:
        return {"dates_dropped": 0, "files_removed": 0}
    scope: Optional[Set[str]] = None
    if universe_hashes is not None:
        scope = {str(h or "").strip() for h in universe_hashes if str(h or "").strip()}
        if not scope:
            return {"dates_dropped": 0, "files_removed": 0}
    with _LOCK:
        bucket = _current_batch()
        if bucket is not None:
            if scope is None:
                bucket["dates"].update(cleaned)
            else:
                scoped = bucket.setdefault("scoped", {})
                for uh in scope:
                    scoped.setdefault(uh, set()).update(cleaned)
            return {"batched": True, "dates": len(cleaned)}
        if _STALE_DEFER:
            _DEFERRED_STALE.update(cleaned)
            return {"deferred": True, "dates": len(cleaned)}
    return drop_dates(cleaned, universe_hashes=scope)


def note_all_dates(
    *,
    universe_hashes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """L1 有 meta 但日期读失败：当前 schema 的立方全部作废。

    ``universe_hashes`` 给定时只作废这些宇宙；空集不删。
    """
    if not gc_enabled():
        return {"enabled": False, "dates_dropped": 0, "files_removed": 0}
    scope: Optional[Set[str]] = None
    if universe_hashes is not None:
        scope = {str(h or "").strip() for h in universe_hashes if str(h or "").strip()}
        if not scope:
            return {"dates_dropped": 0, "files_removed": 0}
    with _LOCK:
        bucket = _current_batch()
        if bucket is not None:
            if scope is None:
                bucket["all_dates"] = True
            else:
                bucket.setdefault("all_scoped", set()).update(scope)
            return {"batched": True, "all_dates": True}
        if _STALE_DEFER:
            global _DEFERRED_ALL
            _DEFERRED_ALL = True
            return {"deferred": True, "all_dates": True}
    return drop_all_dates(universe_hashes=scope)


def apply_deferred_stale(payload: Optional[Dict[str, Any]]) -> None:
    """父进程把工人带回的 defer 结果写入当前 batch（或立即删）。"""
    if not isinstance(payload, dict):
        return
    try:
        if payload.get("all_dates"):
            note_all_dates()
            return
        dates = payload.get("dates") or ()
        if dates:
            note_stale_dates(dates)
    except Exception:  # noqa: BLE001
        logger.warning("apply deferred l2 stale failed", exc_info=True)


def apply_stale_from_exc(exc: BaseException) -> None:
    """``MaterializeRequired.payload['_deferred_l2_stale']`` 在抛出前由工人塞入。"""
    payload = getattr(exc, "payload", None)
    if not isinstance(payload, dict):
        return
    deferred = payload.get("_deferred_l2_stale")
    if deferred:
        apply_deferred_stale(deferred if isinstance(deferred, dict) else None)


def attach_deferred_to_exc(exc: BaseException, deferred: Optional[Dict[str, Any]]) -> None:
    """把 drain 结果挂到可 pickle 的 ``MaterializeRequired.payload`` 上。"""
    if not isinstance(deferred, dict):
        return
    if not (deferred.get("dates") or deferred.get("all_dates")):
        return
    payload = getattr(exc, "payload", None)
    if not isinstance(payload, dict):
        return
    dates = deferred.get("dates") or ()
    payload["_deferred_l2_stale"] = {
        "dates": sorted(str(d)[:10] for d in dates if str(d or "").strip()),
        "all_dates": bool(deferred.get("all_dates")),
    }


def _flush_bucket(bucket: Dict[str, Any]) -> Dict[str, int]:
    with _LOCK:
        all_dates = bool(bucket.get("all_dates"))
        all_scoped = set(bucket.get("all_scoped") or ())
        dates = set(bucket.get("dates") or ())
        scoped = {
            str(uh): set(days or ())
            for uh, days in (bucket.get("scoped") or {}).items()
        }
        clocks = bucket.get("clocks")
        bucket["dates"] = set()
        bucket["scoped"] = {}
        bucket["all_scoped"] = set()
        bucket["all_dates"] = False
    if not gc_enabled():
        return {"dates_dropped": 0, "files_removed": 0}
    stats = {"dates_dropped": 0, "files_removed": 0}

    def _merge(part: Dict[str, int]) -> None:
        stats["dates_dropped"] += int((part or {}).get("dates_dropped") or 0)
        stats["files_removed"] += int((part or {}).get("files_removed") or 0)

    if all_dates:
        _merge(drop_all_dates(clocks=clocks))
    for uh in all_scoped:
        _merge(drop_all_dates(clocks=clocks, universe_hashes={uh}))
    if dates:
        _merge(drop_dates(dates, clocks=clocks))
    for uh, days in scoped.items():
        if days:
            _merge(drop_dates(days, clocks=clocks, universe_hashes={uh}))
    return stats


@contextmanager
def l2_invalidation_batch(
    clocks: Sequence[str] | None = None,
) -> Iterator[Dict[str, Any]]:
    """物化整段 L1 时合并日期，退出时删一次盘。嵌套调用交给外层 flush。

    ``clocks`` 缺省删每个钟（K 线失效）。日线物化传 ``["open"]``，
    分钟 τ 物化传本次要写的分钟钟：只拆接着会重建的钟。
    嵌套沿用外层钟范围，内层再传的钟不收窄、也不放大。

    外层进入时关闭本进程 stale defer，避免父进程误把 note 攒进 defer 桶。
    L1 冷路径已走 ProcessPool：工人用 defer / ``_deferred_l2_stale`` 回传，
    不再依赖线程池可见的进程内 batch 镜像。
    """
    outer = _current_batch()
    if outer is not None:
        yield outer
        return
    disable_stale_defer()
    bucket: Dict[str, Any] = {
        "dates": set(),
        # 按宇宙 hash 收窄的作废日；某票只影响包含它的横截面。
        "scoped": {},
        "all_scoped": set(),
        "all_dates": False,
        "dates_dropped": 0,
        "files_removed": 0,
        # None：每个钟。调用方传入的序列原样留给 ``_clock_names``。
        "clocks": None if clocks is None else list(clocks),
    }
    token = _BATCH.set(bucket)
    try:
        yield bucket
    finally:
        try:
            stats = _flush_bucket(bucket)
        except Exception:  # noqa: BLE001
            logger.warning("l2 invalidation flush failed", exc_info=True)
            stats = {"dates_dropped": 0, "files_removed": 0}
        finally:
            _BATCH.reset(token)
        bucket.update(stats)
