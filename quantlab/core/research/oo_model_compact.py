"""观察池 oo 矩阵工具（分块按 float64 叠，立方写完后整表收成 float32）。

生产 ŷ_oo 拟合走 ``oo_lgb.fit_oo_lgb_matrix``；本模块提供面板装配与旧
``fit_oo_ridge_matrix``（离线消融 / τc·排序对照复用；分档 oo 已改读落盘 LightGBM）。
Ridge / QR 在求解时再把训练片升回 float64，不把整表留在 float64。
特征 z 由 ``cross_section_zscore`` 选日截面或训练窗全局 μ/σ。标签仍是百分点。
"""

from __future__ import annotations

import logging
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# 每批结束后关掉进程，把该批的字典堆还给系统。默认 4 进程 × 批内在途≤进程数。
_POOL_BATCH = 24

from core.research.factor_ols_fit import (
    _qr_solve_np,
    clamp_ridge_lambda,
    complete_panel_min_obs,
    complete_panel_min_rows,
)
from core.signal.factors.alpha_oo import (
    alpha_oo_core_raw_names,
    is_alpha_oo_core_raw_key,
    is_alpha_oo_raw_key,
    open_aoo_z_names,
)


def _banned_factor_names() -> frozenset:
    try:
        from core.signal.factors.meta.health import unsourced_factor_names

        return unsourced_factor_names()
    except Exception:  # noqa: BLE001
        return frozenset()


def alpha_oo_raw_names(*, aoo_core_only: bool = False) -> List[str]:
    """入模 ``raw_aoo_*``。默认全量；``aoo_core_only=True`` 收 aoo_core（消融）。"""
    if aoo_core_only:
        return list(alpha_oo_core_raw_names())
    from core.signal.factors.alpha_oo import ALPHA_OO_FIELD_NAMES, ALPHA_OO_RAW_PREFIX

    return [f"{ALPHA_OO_RAW_PREFIX}{k}" for k in ALPHA_OO_FIELD_NAMES]


def _registered_ridge_names(*, drop_aoo_overlap: bool = False) -> List[str]:
    """入模列：注册日线 → ``z_oo_*``；不含 alpha_oo/alpha_tc 包。

    开盘面板再丢掉 ``alpha_th`` / ``tail_anomaly`` / ``money_flow``。
    """
    if not drop_aoo_overlap:
        from core.signal.factors.z_oo import Z_OO_SKIP_PACKS, to_z_oo_key, z_oo_legacy_keys

        out: List[str] = []
        seen = set()
        for name in z_oo_legacy_keys():
            k = to_z_oo_key(name)
            if not k or k in Z_OO_SKIP_PACKS or k in seen:
                continue
            seen.add(k)
            out.append(k)
        return out
    return open_aoo_z_names()


class OoPanelMatrix:
    """逐只追加子因子行，只保留 ŷ_oo 入模列。"""

    def __init__(self, *, aoo_core_only: bool = False) -> None:
        self.names: List[str] = []
        self._index: Dict[str, int] = {}
        self._chunks: List[np.ndarray] = []
        self._ys: List[np.ndarray] = []
        self.dates: List[str] = []
        self._banned = _banned_factor_names()
        self._aoo_core_only = bool(aoo_core_only)
        # 面板必带 raw_aoo_*：重叠 z_oo（gap_risk/momentum/overheat）一律去掉，
        # 与 Tree / apply_aoo_core 去重策略一致（不再绑死 aoo_core_only）。
        self._widen(_registered_ridge_names(drop_aoo_overlap=True))
        self._widen(alpha_oo_raw_names(aoo_core_only=self._aoo_core_only))

    def _widen(self, new_names: Sequence[str]) -> None:
        fresh = [str(n) for n in new_names if str(n) not in self._index]
        if not fresh:
            return
        add = len(fresh)
        for i, ch in enumerate(self._chunks):
            extra = np.full((ch.shape[0], add), np.nan, dtype=np.float64)
            self._chunks[i] = np.concatenate([ch, extra], axis=1)
        for name in fresh:
            self._index[name] = len(self.names)
            self.names.append(name)

    def add_stock_rows(
        self,
        rows: Sequence[Dict[str, Any]],
        ys: Sequence[float],
        dates: Sequence[str],
    ) -> None:
        """折进一只股票的面板后，调用方应丢掉 ``rows``。"""
        from core.signal.factors.z_oo import stamp_z_oo_aliases, to_legacy_key

        n_in = min(len(rows), len(ys), len(dates))
        if n_in <= 0:
            return
        discovered: List[str] = []
        seen = set()
        for i in range(n_in):
            row = rows[i]
            if not isinstance(row, dict):
                continue
            accept = (
                is_alpha_oo_core_raw_key
                if self._aoo_core_only
                else is_alpha_oo_raw_key
            )
            for key, val in row.items():
                sk = str(key)
                # aoo_core_only 时只发现 aoo_core；默认全量 raw_aoo_*
                if sk in self._index or sk in seen or not accept(sk):
                    continue
                if val is None:
                    continue
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(fv):
                    continue
                seen.add(sk)
                discovered.append(sk)
        self._widen(discovered)

        kept_rows: List[Dict[str, Any]] = []
        kept_y: List[float] = []
        kept_d: List[str] = []
        for i in range(n_in):
            row = rows[i]
            if not isinstance(row, dict):
                continue
            try:
                yf = float(ys[i])
            except (TypeError, ValueError):
                yf = float("nan")
            if not math.isfinite(yf):
                yf = float("nan")
            stamp_z_oo_aliases(row)
            kept_rows.append(row)
            kept_y.append(yf)
            kept_d.append(str(dates[i] or "")[:10])
        if not kept_rows:
            return
        width = len(self.names)
        block = np.full((len(kept_rows), width), np.nan, dtype=np.float64)
        y_arr = np.asarray(kept_y, dtype=np.float64)
        banned = self._banned
        index = self._index
        for r, row in enumerate(kept_rows):
            for key, val in row.items():
                sk = str(key)
                j = index.get(sk)
                leg = to_legacy_key(sk)
                if j is None or sk in banned or leg in banned or val is None:
                    continue
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    block[r, j] = fv
        self._chunks.append(block)
        self._ys.append(y_arr)
        self.dates.extend(kept_d)

    def finalize(self) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]]:
        """拼成一整块矩阵并释放分块。"""
        width = len(self.names)
        if not self._chunks:
            x = np.zeros((0, width), dtype=np.float64)
            y = np.zeros((0,), dtype=np.float64)
        else:
            x = np.vstack(self._chunks)
            y = np.concatenate(self._ys)
        self._chunks.clear()
        self._ys.clear()
        return x, y, list(self.names), list(self.dates)


def _fill_stock(
    panel: OoPanelMatrix,
    code: str,
    bars: Sequence[dict],
    horizon_days: int,
    *,
    keep_dates: Optional[Sequence[str]] = None,
) -> None:
    from core.research.oo_panel import collect_oo_panel

    xs, ys, dates = collect_oo_panel(
        list(bars),
        horizon_days=horizon_days,
        stock_code=code,
        pit_fundamentals=True,
        keep_dates=keep_dates,
    )
    panel.add_stock_rows(xs, ys, dates)


def _oo_stock_job(
    job: Tuple[Any, ...],
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]]:
    """子进程入口：一只股票折成矩阵后返回，字典不回传父进程。

    兼容 3 元组 ``(code, bars, horizon)`` 与 4 元组 ``(..., aoo_core_only)``：
    父进程未重启、子进程已加载新代码时，旧 3 元组不再炸 unpack。
    L1 fingerprint 命中则跳过 ``collect_oo_panel``；
    尾窗追加或历史前缀扩展时 keep_dates + merge。
    """
    from core.research.materialize.consumer import MaterializeRequired, raise_if_consumer_rebuild
    from core.research.panel_fingerprint import bars_fingerprint, make_fingerprint

    if not isinstance(job, (tuple, list)) or len(job) < 3:
        raise ValueError(f"ŷ_oo stock job 形状异常: {type(job)!r} len={len(job) if isinstance(job, (tuple, list)) else '?'}")
    if len(job) == 3:
        code, bars, horizon = job
        aoo_core_only = False
    else:
        code, bars, horizon, aoo_core_only = job[0], job[1], job[2], job[3]
    code_s = str(code)
    bars_l = list(bars or [])
    core = bool(aoo_core_only)
    try:
        horizon_i = int(horizon)
        fp = make_fingerprint(
            bars_fp=bars_fingerprint(bars_l),
            horizon=horizon_i,
            aoo_core_only=int(core),
            aoo_open="drop_const",
        )
        try:
            from core.research.lake_bridge import FAMILY_OO, load_training_matrix

            hit = load_training_matrix(FAMILY_OO, code_s, fp)
            if hit is not None:
                x, y, names, dates, src = hit
                from core.research.feature_lake import read_stock_meta
                from core.research.incremental_panel import lake_row_covers_bar_end

                meta = read_stock_meta(FAMILY_OO, code_s)
                if lake_row_covers_bar_end(dates, bars_l, meta):
                    logger.debug(
                        "oo cache hit source=%s code=%s rows=%s",
                        src,
                        code_s,
                        len(dates),
                    )
                    return x, y, names, dates
                logger.debug(
                    "oo lake misses bar end code=%s rows=%s", code_s, len(dates)
                )
        except Exception:  # noqa: BLE001
            logger.debug("oo training cache load failed code=%s", code_s, exc_info=True)
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        # 次新凑不满垫窗+horizon：没有可训行；勿因缺 L1 打断整池。
        if len(bars_l) < int(ALPHA_OO_PANEL_WINDOW) + max(1, horizon_i):
            names = OoPanelMatrix(aoo_core_only=core).names
            return (
                np.zeros((0, len(names)), dtype=np.float64),
                np.zeros((0,), dtype=np.float64),
                names,
                [],
            )

        def _oo_spec(bars_fp: str) -> str:
            return make_fingerprint(
                bars_fp=bars_fp,
                horizon=horizon_i,
                aoo_core_only=int(core),
                aoo_open="drop_const",
            )

        try:
            from core.research.incremental_panel import try_slice_shorter_lookback
            from core.research.lake_bridge import FAMILY_OO

            want_names = OoPanelMatrix(aoo_core_only=core).names
            from core.research.materialize.consumer import allow_l1_end_lag

            sliced = try_slice_shorter_lookback(
                code_s,
                bars_l,
                family=FAMILY_OO,
                spec_fp=_oo_spec,
                names=want_names,
                allow_end_lag=allow_l1_end_lag(),
            )
            if sliced is not None and int(sliced[0].shape[0]) > 0:
                return sliced
        except Exception:  # noqa: BLE001
            logger.debug("oo lookback slice failed code=%s", code_s, exc_info=True)

        raise_if_consumer_rebuild("oo", code_s)
        # 尾窗增量：stem 命中则只重算尾部决策日（读 L1 meta）
        x = y = None
        names: List[str] = []
        dates: List[str] = []
        try:
            from core.research.incremental_panel import try_incremental_merge
            from core.research.lake_bridge import FAMILY_OO

            def _oo_tail(keep_dates):
                panel_t = OoPanelMatrix(aoo_core_only=core)
                _fill_stock(
                    panel_t, code_s, bars_l, horizon_i, keep_dates=keep_dates
                )
                return panel_t.finalize()

            merged = try_incremental_merge(
                code_s,
                bars_l,
                pad=int(ALPHA_OO_PANEL_WINDOW) + max(5, horizon_i),
                overlap=max(1, horizon_i),
                collect_tail=_oo_tail,
                family=FAMILY_OO,
                spec_fp=_oo_spec,
            )
            if merged is not None:
                x, y, names, dates = merged
                logger.debug(
                    "oo incremental tail code=%s rows=%s", code_s, len(dates)
                )
        except MaterializeRequired:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("oo incremental path failed code=%s", code_s, exc_info=True)
            x = None
        if x is None:
            panel = OoPanelMatrix(aoo_core_only=core)
            _fill_stock(panel, code_s, bars_l, horizon_i)
            x, y, names, dates = panel.finalize()
            from core.research.incremental_panel import note_full_dates

            note_full_dates(dates)
    except MaterializeRequired:
        raise
    except Exception as exc:
        raise RuntimeError(f"ŷ_oo 面板失败 {code}") from exc
    if x.shape[0] != y.shape[0] or x.shape[0] != len(dates):
        raise RuntimeError(
            f"ŷ_oo 面板行数不一致 {code}: X={x.shape[0]} y={y.shape[0]} dates={len(dates)}"
        )
    try:
        from core.research.incremental_panel import stem_extra_meta
        from core.research.lake_bridge import FAMILY_OO, sync_panel_to_lake

        synced = sync_panel_to_lake(
            FAMILY_OO,
            code_s,
            X=x,
            dates=dates,
            names=names,
            fingerprint=fp,
            y=y,
            extra_meta=stem_extra_meta(bars_l, panel_dates=dates),
        )
        if not synced:
            try:
                from core.research.materialize.consumer import writer_active

                if writer_active():
                    logger.debug("oo L1 sync returned false code=%s", code_s)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        logger.debug("oo L1 sync failed code=%s", code_s, exc_info=True)
    return x, y, names, dates


def _oo_stock_job_pooled(
    job: Tuple[Any, ...],
) -> Tuple[Any, Dict[str, Any]]:
    """ProcessPool 入口：算完 drain L2 stale，交给父进程 note。"""
    from core.research.day_cube_gc import attach_deferred_to_exc, drain_deferred_stale
    from core.research.materialize.consumer import MaterializeRequired

    try:
        pack = _oo_stock_job(job)
    except MaterializeRequired as exc:
        from core.research.incremental_panel import drain_job_touch

        drain_job_touch()
        attach_deferred_to_exc(exc, drain_deferred_stale())
        raise
    except Exception:  # noqa: BLE001
        code = job[0] if isinstance(job, (tuple, list)) and job else "?"
        logger.debug("ŷ_oo 单票失败，已跳过 code=%s", code, exc_info=True)
        pack = None
    payload = drain_deferred_stale()
    from core.research.incremental_panel import drain_job_touch

    payload.update(drain_job_touch())
    return pack, payload


def _apply_oo_pool_stale(stale: Any) -> None:
    try:
        from core.research.day_cube_gc import apply_deferred_stale

        apply_deferred_stale(stale if isinstance(stale, dict) else None)
    except Exception:  # noqa: BLE001
        logger.debug("oo apply deferred l2 stale failed", exc_info=True)


def _split_oo_pool_result(raw: Any) -> Tuple[Any, Dict[str, Any]]:
    """解析工人返回值 ``(pack, stale_payload)``。"""
    if isinstance(raw, tuple) and len(raw) == 2:
        pack, stale = raw
        return pack, stale if isinstance(stale, dict) else {}
    return raw, {}


_WORKER_CAP = 8


def _default_worker_count() -> int:
    """默认同机 ``min(cpu-1, 8)``。8GB 机器用 ``OO_RIDGE_WORKERS=2`` 降下来。"""
    n = os.cpu_count() or 2
    return max(1, min(_WORKER_CAP, int(n) - 1))


def _resolve_workers(n_jobs: int, workers: Optional[int]) -> int:
    """默认按核数，硬顶 8。不满 4 只且未指定进程数时走串行。"""
    if n_jobs <= 1:
        return 1
    if workers is None:
        if n_jobs < 4:
            return 1
        raw = os.environ.get("OO_RIDGE_WORKERS", "").strip()
        if raw:
            try:
                workers = int(raw)
            except (TypeError, ValueError):
                workers = _default_worker_count()
        else:
            workers = _default_worker_count()
    return min(max(1, int(workers)), n_jobs, _WORKER_CAP)


def _stack_blocks(
    parts: Sequence[Tuple[np.ndarray, np.ndarray, List[str], List[str]]],
    *,
    aoo_core_only: bool = False,
    item_codes: Optional[Sequence[str]] = None,
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str], List[str]]:
    names = OoPanelMatrix(aoo_core_only=aoo_core_only).names
    seen = set(names)
    for i, part in enumerate(parts):
        if part is None:
            hint = ""
            if item_codes is not None and i < len(item_codes):
                hint = f" code={item_codes[i]}"
            raise RuntimeError(f"ŷ_oo 分块缺失 i={i}{hint}")
        _x, _y, names_i, _d = part
        for name in names_i:
            if name not in seen:
                seen.add(name)
                names.append(name)
    name_j = {name: i for i, name in enumerate(names)}
    chunks_x: List[np.ndarray] = []
    chunks_y: List[np.ndarray] = []
    dates: List[str] = []
    codes: List[str] = []
    for i, part in enumerate(parts):
        x, y, names_i, d = part
        if x.shape[0] == 0:
            continue
        if y.shape[0] != x.shape[0] or len(d) != x.shape[0]:
            raise RuntimeError(
                f"ŷ_oo 分块行数不一致: X={x.shape[0]} y={y.shape[0]} dates={len(d)}"
            )
        if x.ndim != 2:
            raise RuntimeError(f"ŷ_oo 分块维度异常: {x.shape}")
        if list(names_i) != names:
            aligned = np.full((x.shape[0], len(names)), np.nan, dtype=np.float64)
            for src, name in enumerate(names_i):
                dst = name_j.get(name)
                if dst is not None:
                    aligned[:, dst] = x[:, src]
            x = aligned
        chunks_x.append(x)
        chunks_y.append(y)
        dates.extend(d)
        code = ""
        if item_codes is not None and i < len(item_codes):
            code = str(item_codes[i] or "").strip()
        codes.extend([code] * int(x.shape[0]))
    width = len(names)
    if not chunks_x:
        return (
            np.zeros((0, width), dtype=np.float64),
            np.zeros((0,), dtype=np.float64),
            names,
            dates,
            codes,
        )
    return np.vstack(chunks_x), np.concatenate(chunks_y), names, dates, codes


def _release_fit_panel(x: np.ndarray) -> np.ndarray:
    """立方已用 float64 算完后，拟合面板只留一块可写的连续 float32。

    装不进 float32 的有限值会变成 inf。这里改回 nan，让后续按缺测丢掉，
    而不是当成极大数进树。原本的 nan 保持缺测。
    """
    src = np.asarray(x)
    if (
        isinstance(src, np.ndarray)
        and src.dtype == np.float32
        and src.ndim == 2
        and src.flags.c_contiguous
        and src.flags.writeable
    ):
        return src
    if getattr(src, "ndim", 0) != 2:
        with np.errstate(over="ignore"):
            out = np.ascontiguousarray(src, dtype=np.float32)
        if out.size and np.isinf(out).any():
            out = np.array(out, dtype=np.float32, copy=True)
            out[np.isinf(out)] = np.nan
        return out
    n, p = int(src.shape[0]), int(src.shape[1])
    out = np.empty((n, p), dtype=np.float32)
    chunk = 65536
    for start in range(0, n, chunk):
        stop = min(n, start + chunk)
        with np.errstate(over="ignore"):
            block = np.array(src[start:stop], dtype=np.float32, copy=True)
        bad = np.isinf(block)
        if bad.any():
            block[bad] = np.nan
        out[start:stop] = block
    return out


def _maybe_materialize_day_cubes(
    parts: Sequence[Any],
    items: Sequence[Tuple[str, Sequence[dict]]],
    x: np.ndarray,
    names: Sequence[str],
    dates: Sequence[str],
) -> None:
    """按股块还原 code 列。当天还没有 open 立方时落一份 oo 面板。

    目录键是本次组装的完整代码名单；若名单落在当前 FEATURE_SET / 观察池内，
    升到那份截面，避免按缺行子集另开哈希。当天缺行不换目录。
    已有立方不覆盖：这份面板没有 τc 列，盖上去 Arm·T 截面 z 会缺 ``z_τc_*``。
    """
    from core.research.materialize.consumer import consumer_read_only

    if consumer_read_only():
        return
    try:
        from core.research.day_cube import (
            _resolve_panel_universe,
            cubes_from_stacked_panel,
        )

        universe: List[str] = []
        seen_codes: set = set()
        for item in items:
            code = str(item[0] if isinstance(item, (tuple, list)) else "").strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            universe.append(code)
        code_rows: List[str] = []
        for part, item in zip(parts, items):
            if part is None:
                continue
            x_i = part[0]
            code = str(item[0] if isinstance(item, (tuple, list)) else "").strip()
            n_i = int(getattr(x_i, "shape", (0,))[0] or 0)
            if not code or n_i <= 0:
                continue
            code_rows.extend([code] * n_i)
        if not code_rows or len(code_rows) != int(x.shape[0]):
            if code_rows:
                logger.warning(
                    "oo assemble day_cube skipped: code_rows=%s x_rows=%s",
                    len(code_rows),
                    int(x.shape[0]),
                )
            return
        # 组装名单优先；未覆盖到当前截面时由 cubes_from_stacked_panel 再解析。
        lookup = _resolve_panel_universe(universe, code_rows)
        cubes_from_stacked_panel(
            dates,
            code_rows,
            x,
            names,
            clock="open",
            persist=True,
            universe_codes=lookup or universe,
        )
    except Exception:  # noqa: BLE001
        logger.debug("oo assemble day_cube materialize failed", exc_info=True)


def _assemble_serial(
    items: Sequence[Tuple[str, Sequence[dict]]],
    horizon_days: int,
    *,
    aoo_core_only: bool = False,
    progress_cb: Optional[Any] = None,
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str], List[str]]:
    # 与并行路径统一走 ``_oo_stock_job``，以便命中按股磁盘缓存。
    core = bool(aoo_core_only)
    parts = []
    for i, (code, bars) in enumerate(items, start=1):
        parts.append(
            _oo_stock_job(
                (str(code), list(bars or []), int(horizon_days), core)
            )
        )
        if progress_cb:
            progress_cb(i)
    item_codes = [str(code) for code, _bars in items]
    x, y, names, dates, codes = _stack_blocks(
        parts, aoo_core_only=core, item_codes=item_codes
    )
    logger.info(
        "oo ridge compact panel rows=%s cols=%s stocks=%s workers=1",
        int(y.shape[0]),
        len(names),
        len(items),
    )
    _maybe_materialize_day_cubes(parts, items, x, names, dates)
    return _release_fit_panel(x), y, names, dates, codes


def _finish_serial_from(
    items: Sequence[Tuple[str, Sequence[dict]]],
    horizon_days: int,
    results: List[Any],
    start: int,
    *,
    aoo_core_only: bool = False,
    progress_cb: Optional[Any] = None,
) -> None:
    done = sum(1 for part in results if part is not None)
    for i in range(start, len(items)):
        if results[i] is not None:
            continue
        code, bars = items[i]
        try:
            results[i] = _oo_stock_job(
                (str(code), list(bars or []), int(horizon_days), bool(aoo_core_only))
            )
        finally:
            from core.research.incremental_panel import drain_job_touch

            drain_job_touch()
        done += 1
        if progress_cb:
            try:
                progress_cb(done)
            except Exception:  # noqa: BLE001
                logger.debug("oo assemble progress_cb failed", exc_info=True)


def _drain_stock_batch(
    pool: Any,
    items: Sequence[Tuple[str, Sequence[dict]]],
    horizon_days: int,
    start: int,
    end: int,
    results: List[Any],
    n_workers: int,
    *,
    aoo_core_only: bool = False,
    on_done: Optional[Any] = None,
    swallow_stock_errors: bool = False,
    touch_bucket: Optional[Dict[str, Any]] = None,
) -> bool:
    """提交 ``[start, end)``。进程挂了则本批改串行，并返回 True。

    ``swallow_stock_errors``：物化写穿。单票失败记成空包，不把整族掀掉。
    拟合路径保持抛出。
    """
    from core.research.materialize.pool import consume_process_batch

    core = bool(aoo_core_only)

    def _job(i: int) -> Tuple[Any, ...]:
        code, bars = items[i]
        return (str(code), list(bars or []), int(horizon_days), core)

    def _submit(i: int) -> Any:
        return pool.submit(_oo_stock_job_pooled, _job(i))

    def _run(i: int) -> Any:
        # 串行回落仍在父进程：无 defer 可 drain，保持 (pack, {}) 形状。
        from core.research.materialize.consumer import MaterializeRequired

        try:
            pack = _oo_stock_job(_job(i))
            from core.research.incremental_panel import drain_job_touch

            return pack, drain_job_touch()
        except MaterializeRequired:
            from core.research.incremental_panel import drain_job_touch

            drain_job_touch()
            raise
        except Exception:
            from core.research.incremental_panel import drain_job_touch

            drain_job_touch()
            if not swallow_stock_errors:
                raise
            code = str(items[i][0]) if i < len(items) else str(i)
            logger.exception("oo release stock failed code=%s", code)
            return None, {}

    def _on_done_wrapped(i: int) -> None:
        from core.research.incremental_panel import absorb_job_touch, peel_job_touch

        pack, stale = _split_oo_pool_result(results[i])
        absorb_job_touch(touch_bucket, peel_job_touch(stale))
        _apply_oo_pool_stale(stale)
        results[i] = pack
        if on_done is not None:
            on_done(i)

    return consume_process_batch(
        start=start,
        end=end,
        n_workers=n_workers,
        results=results,
        submit=_submit,
        run_one=_run,
        label=lambda i: str(items[i][0]),
        on_done=_on_done_wrapped,
    )


def _assemble_parallel(
    items: Sequence[Tuple[str, Sequence[dict]]],
    horizon_days: int,
    n_workers: int,
    *,
    aoo_core_only: bool = False,
    progress_cb: Optional[Any] = None,
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str], List[str]]:
    from concurrent.futures import ProcessPoolExecutor

    from core.research.materialize.consumer import context_initargs, research_pool_init

    core = bool(aoo_core_only)
    results: List[Any] = [None] * len(items)
    done_n = 0

    def _on_done(_i: int) -> None:
        nonlocal done_n
        done_n += 1
        if progress_cb:
            progress_cb(done_n)

    logger.info("oo ridge workers=%s stocks=%s", n_workers, len(items))
    start = 0
    while start < len(items):
        end = min(len(items), start + _POOL_BATCH)
        try:
            pool = ProcessPoolExecutor(
                max_workers=n_workers,
                initializer=research_pool_init,
                initargs=context_initargs(),
            )
        except Exception:
            logger.exception("oo ridge process pool unavailable, using serial")
            _finish_serial_from(
                items,
                horizon_days,
                results,
                start,
                aoo_core_only=core,
                progress_cb=progress_cb,
            )
            break
        broke = False
        try:
            broke = _drain_stock_batch(
                pool,
                items,
                horizon_days,
                start,
                end,
                results,
                n_workers,
                aoo_core_only=core,
                on_done=_on_done,
            )
        finally:
            try:
                pool.shutdown(wait=True, cancel_futures=True)
            except Exception:
                logger.exception("oo ridge pool shutdown failed")
        if broke:
            break
        start = end
    if any(part is None for part in results):
        _finish_serial_from(
            items,
            horizon_days,
            results,
            0,
            aoo_core_only=core,
            progress_cb=progress_cb,
        )
    item_codes = [str(code) for code, _bars in items]
    x, y, names, dates, codes = _stack_blocks(
        results, aoo_core_only=core, item_codes=item_codes
    )
    logger.info(
        "oo ridge compact panel rows=%s cols=%s stocks=%s workers=%s",
        int(y.shape[0]),
        len(names),
        len(items),
        n_workers,
    )
    _maybe_materialize_day_cubes(results, items, x, names, dates)
    x = _release_fit_panel(x)
    return x, y, names, dates, codes


def _assemble_oo_released(
    items: Sequence[Tuple[str, Sequence[dict]]],
    horizon_days: int,
    n_workers: int,
    *,
    aoo_core_only: bool,
    progress_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    """物化专用：meta 命中不进子进程；未命中写穿 L1 后立刻丢掉矩阵。

    不堆全池 ``X``，也不写 open 立方（那一步交给 L2，避免只有 oo 列的薄立方）。
    """
    from core.research.incremental_panel import meta_covers_bars
    from core.research.lake_bridge import FAMILY_OO
    from core.research.panel_fingerprint import bars_fingerprint, make_fingerprint

    core = bool(aoo_core_only)
    horizon_i = int(horizon_days)
    summary: Dict[str, Any] = {
        "n_rows": 0,
        "n_cols": 0,
        "n_stocks": 0,
        "hits": 0,
        "n_written": 0,
        "n_eligible": 0,
        "n_failed": 0,
        "n_skipped": 0,
        "failed_codes": [],
        "names": [],
        "dates": [],
    }
    date_set = set()
    misses: List[Tuple[str, List[dict]]] = []
    done_n = 0

    def _tick() -> None:
        nonlocal done_n
        done_n += 1
        if progress_cb:
            progress_cb(done_n)

    def _take(part: Any) -> None:
        if not part or not isinstance(part, tuple) or len(part) < 4:
            return
        x, _y, names, dates = part
        try:
            rows = int(x.shape[0])
            cols = int(x.shape[1]) if getattr(x, "ndim", 0) == 2 else 0
        except (AttributeError, IndexError, TypeError):
            return
        summary["n_rows"] += rows
        summary["n_cols"] = max(int(summary["n_cols"]), cols)
        if rows > 0:
            summary["n_stocks"] += 1
        if names and not summary["names"]:
            summary["names"] = list(names)
        for raw in dates or []:
            day = str(raw)[:10]
            if len(day) >= 10:
                date_set.add(day)

    for code, bars in items:
        bars_l = list(bars or [])
        fp = make_fingerprint(
            bars_fp=bars_fingerprint(bars_l),
            horizon=horizon_i,
            aoo_core_only=int(core),
            aoo_open="drop_const",
        )
        hit = meta_covers_bars(FAMILY_OO, str(code), fp, bars_l)
        if hit is not None:
            summary["n_rows"] += int(hit["n_rows"])
            summary["n_cols"] = max(int(summary["n_cols"]), int(hit["n_cols"]))
            summary["n_stocks"] += 1
            summary["hits"] += 1
            summary["n_eligible"] += 1
            # 日期以湖面板为准，禁止用整段 bars 日期虚增 n_dates
            try:
                from core.research.feature_lake import load_stock_dates

                for day in load_stock_dates(FAMILY_OO, str(code)) or []:
                    d = str(day or "")[:10]
                    if len(d) >= 10:
                        date_set.add(d)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "oo meta-hit load_stock_dates failed code=%s",
                    code,
                    exc_info=True,
                )
            _tick()
            continue
        misses.append((str(code), bars_l))

    def _account_oo(code: str, bars_l: Sequence[dict], part: Any) -> None:
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        need = int(ALPHA_OO_PANEL_WINDOW) + max(1, horizon_i)
        if len(list(bars_l or [])) < need:
            summary["n_skipped"] = int(summary.get("n_skipped") or 0) + 1
            return
        rows = 0
        if isinstance(part, tuple) and part:
            try:
                rows = int(part[0].shape[0])
            except (AttributeError, IndexError, TypeError):
                rows = 0
        summary["n_eligible"] = int(summary.get("n_eligible") or 0) + 1
        if rows > 0:
            summary["n_written"] = int(summary.get("n_written") or 0) + 1
            return
        summary["n_failed"] = int(summary.get("n_failed") or 0) + 1
        failed = summary.get("failed_codes")
        if isinstance(failed, list) and len(failed) < 8:
            failed.append(str(code))

    def _parent_job(code: str, bars_l: Sequence[dict]) -> Any:
        from core.research.incremental_panel import absorb_job_touch, drain_job_touch

        try:
            return _oo_stock_job((code, bars_l, horizon_i, core))
        finally:
            absorb_job_touch(summary, drain_job_touch())

    if misses and n_workers > 1 and len(misses) >= 4:
        from concurrent.futures import ProcessPoolExecutor

        from core.research.materialize.consumer import context_initargs, research_pool_init
        from core.research.materialize.pool import current_shared_pool

        results: List[Any] = [None] * len(misses)
        taken: set = set()

        def _on_done(i: int) -> None:
            if i in taken:
                return
            taken.add(i)
            try:
                code_i, bars_i = misses[i]
                _account_oo(code_i, bars_i, results[i])
                _take(results[i])
                _tick()
            finally:
                results[i] = None

        from core.research.materialize.consumer import MaterializeRequired

        pool = current_shared_pool()
        own_pool = pool is None
        try:
            if own_pool:
                pool = ProcessPoolExecutor(
                    max_workers=n_workers,
                    initializer=research_pool_init,
                    initargs=context_initargs(),
                )
            _drain_stock_batch(
                pool,
                misses,
                horizon_i,
                0,
                len(misses),
                results,
                n_workers,
                aoo_core_only=core,
                on_done=_on_done,
                swallow_stock_errors=True,
                touch_bucket=summary,
            )
        except MaterializeRequired:
            raise
        except Exception:
            logger.exception("oo release pool unavailable, using serial")
            for i, (code, bars_l) in enumerate(misses):
                if i in taken:
                    continue
                try:
                    part = _parent_job(code, bars_l)
                except MaterializeRequired:
                    raise
                except Exception:
                    logger.exception("oo release stock failed code=%s", code)
                    part = None
                _account_oo(code, bars_l, part)
                _take(part)
                _tick()
        finally:
            if own_pool and pool is not None:
                try:
                    pool.shutdown(wait=True, cancel_futures=True)
                except Exception:
                    logger.exception("oo release pool shutdown failed")
    else:
        from core.research.materialize.consumer import MaterializeRequired

        for code, bars_l in misses:
            try:
                part = _parent_job(code, bars_l)
            except MaterializeRequired:
                raise
            except Exception:
                logger.exception("oo release stock failed code=%s", code)
                part = None
            _account_oo(code, bars_l, part)
            _take(part)
            _tick()
    summary["dates"] = sorted(date_set)
    summary.pop("_touch_seen", None)
    logger.info(
        "oo release rows=%s cols=%s stocks=%s hits=%s workers=%s",
        summary["n_rows"],
        summary["n_cols"],
        summary["n_stocks"],
        summary["hits"],
        n_workers if len(misses) >= 4 else 1,
    )
    return summary


def assemble_oo_panels(
    items: Sequence[Tuple[str, Sequence[dict]]],
    *,
    horizon_days: int,
    workers: Optional[int] = None,
    aoo_core_only: bool = False,
    progress_cb: Optional[Any] = None,
    release_rows: bool = False,
    stats_out: Optional[Dict[str, Any]] = None,
    return_codes: bool = False,
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]] | Tuple[
    np.ndarray, np.ndarray, List[str], List[str], List[str]
]:
    """按股票顺序堆叠。满池默认 4 子进程，在途任务不超过进程数。

    ``aoo_core_only=False``（默认）：面板 ``z_oo_* ∪ raw_aoo_*`` 全量；
    ``True`` 时只留 aoo_core + 去重叠 z_oo（消融）。
    ``release_rows=True``：物化路径。不把全池矩阵留在父进程，也不写薄立方。
    计数写入 ``stats_out``。
    ``return_codes=True``：多返回与行对齐的 ``codes``（Arm·L 因子面板用）。
    """
    seq = list(items)
    from core.research.materialize.coverage import enforce_consumer_coverage
    from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

    # 垫窗只供特征，不要求这些日子已物化；截面人数不够的早期日同样跳过。
    enforce_consumer_coverage(
        seq,
        families=["oo"],
        clocks=["open"],
        min_history=int(ALPHA_OO_PANEL_WINDOW),
    )
    n_workers = _resolve_workers(len(seq), workers)
    core = bool(aoo_core_only)

    def _tick(done: int) -> None:
        if not callable(progress_cb):
            return
        total = max(1, len(seq))
        if done != total and done != 1 and done % 10 != 0:
            return
        try:
            progress_cb(done, total, f"L1 oo {done}/{total}")
        except Exception:  # noqa: BLE001
            logger.debug("oo assemble progress_cb failed", exc_info=True)

    if release_rows:
        summary = _assemble_oo_released(
            seq,
            int(horizon_days),
            n_workers,
            aoo_core_only=core,
            progress_cb=_tick,
        )
        if isinstance(stats_out, dict):
            stats_out.clear()
            stats_out.update(summary)
        empty = (
            np.zeros((0, 1), dtype=np.float64),
            np.zeros((0,), dtype=np.float64),
            list(summary.get("names") or []),
            list(summary.get("dates") or []),
        )
        if return_codes:
            return (*empty, [])
        return empty

    if n_workers <= 1:
        x, y, names, dates, codes = _assemble_serial(
            seq, horizon_days, aoo_core_only=core, progress_cb=_tick
        )
    else:
        x, y, names, dates, codes = _assemble_parallel(
            seq,
            horizon_days,
            n_workers,
            aoo_core_only=core,
            progress_cb=_tick,
        )
    if return_codes:
        return x, y, names, dates, codes
    return x, y, names, dates


def _column_finite_stats(col: np.ndarray) -> Tuple[int, float, float]:
    finite = np.isfinite(col)
    n_obs = int(finite.sum())
    if n_obs <= 0:
        return 0, 0.0, 0.0
    vals = col[finite]
    return n_obs, float(vals.max()), float(vals.min())


def _take_column(x: np.ndarray, row_pos: Optional[np.ndarray], j: int) -> np.ndarray:
    if row_pos is None:
        return x[:, j]
    return x[row_pos, j]


def _take_columns(
    x: np.ndarray, row_pos: Optional[np.ndarray], cols: Sequence[int]
) -> np.ndarray:
    col_idx = list(cols)
    if row_pos is None:
        return x[:, col_idx]
    return x[np.ix_(row_pos, col_idx)]


def _prepare_matrix(
    x: np.ndarray,
    y: np.ndarray,
    names: Sequence[str],
    *,
    row_pos: Optional[np.ndarray] = None,
    eps: float = 1e-6,
    min_samples_over_p: int = 3,
    dtype: Any = np.float64,
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], List[str], List[str], Dict[str, Any]]:
    """与 ``_prepare_complete_panel`` 同一套剔除，只在 ndarray 上做。

    ``row_pos`` 指定训练行。按列取值，避免先把全部列复制成训练子矩阵。
    剔除缺测过多的列和真常数，不按原始标准差设下限。
    一列至少要盖住训练行的 1/4；交集仍不到 1/4 时，继续丢掉最空的列。
    """
    if row_pos is not None:
        y = np.asarray(y, dtype=np.float64)[row_pos]
    n_raw = int(y.shape[0])
    meta: Dict[str, Any] = {
        "raw_sample_count": n_raw,
        "dropped_sparse": [],
        "dropped_constant": [],
        "dropped_for_coverage": [],
        "dropped_sum_identity": [],
    }
    feature_names = [str(n) for n in names]
    if n_raw < 4:
        return None, None, [], feature_names[:], meta

    min_obs = complete_panel_min_obs(n_raw)
    name_j = {n: i for i, n in enumerate(feature_names)}
    from core.signal.factors.sum_identity import (
        drop_redundant_sum_share_names,
        prep_meta_excluded,
    )

    kept_names, dropped_id = drop_redundant_sum_share_names(feature_names)
    meta["dropped_sum_identity"] = list(dropped_id)
    candidates: List[str] = []
    for name in kept_names:
        n_obs, vmax, vmin = _column_finite_stats(_take_column(x, row_pos, name_j[name]))
        if n_obs < min_obs:
            meta["dropped_sparse"].append(name)
            continue
        if vmax - vmin <= eps:
            meta["dropped_constant"].append(name)
            continue
        candidates.append(name)
    if not candidates:
        return None, None, [], feature_names[:], meta

    active = list(candidates)
    while active:
        cols = [name_j[n] for n in active]
        sub = _take_columns(x, row_pos, cols)
        rows_mask = np.isfinite(sub).all(axis=1) & np.isfinite(y)
        rows_idx = np.flatnonzero(rows_mask)
        n = int(rows_idx.size)
        p = len(active)
        if n < complete_panel_min_rows(n_raw, p, min_samples_over_p):
            miss = sorted(
                (
                    int((~np.isfinite(_take_column(x, row_pos, name_j[name]))).sum()),
                    name,
                )
                for name in active
            )
            drop = miss[-1][1]
            active.remove(drop)
            meta["dropped_for_coverage"].append(drop)
            continue

        kept: List[str] = []
        local_j = {name: i for i, name in enumerate(active)}
        for name in active:
            col = sub[rows_idx, local_j[name]]
            if float(col.max()) - float(col.min()) <= eps:
                meta["dropped_constant"].append(name)
                continue
            kept.append(name)
        if len(kept) < len(active):
            active = kept
            if not active:
                break
            continue

        # 覆盖检查的 sub 先丢掉，峰值只留原矩阵 + 一块训练矩阵。
        # 按行分块写入：目的地连续。按列写 x_c[:, j] 是跨步，160 万行 × 百余列
        # 会把整块内存来回扫很多遍，8GB 机器上会换页到进度一直是 0。
        # 枢纽拟合传 float32；默认 float64 留给 Ridge / 旧调用。
        src_rows = (
            rows_idx
            if row_pos is None
            else np.asarray(row_pos, dtype=np.int64)[rows_idx]
        )
        del sub
        base = np.asarray(x)
        n_out = int(src_rows.shape[0])
        col_idx = np.asarray([name_j[name] for name in active], dtype=np.intp)
        out_dtype = np.dtype(dtype)
        x_c = np.empty((n_out, int(col_idx.shape[0])), dtype=out_dtype)
        chunk = 8192
        for start in range(0, n_out, chunk):
            stop = min(n_out, start + chunk)
            x_c[start:stop, :] = base[np.ix_(src_rows[start:stop], col_idx)]
        y_c = np.ascontiguousarray(y[rows_idx], dtype=np.float64)
        excluded = prep_meta_excluded(meta)
        meta["complete_sample_count"] = n
        meta["active_feature_count"] = len(active)
        meta["complete_row_indices"] = [int(i) for i in rows_idx.tolist()]
        return x_c, y_c, active, excluded, meta

    return None, None, [], prep_meta_excluded(meta), meta


def _zscore_matrix(
    x: np.ndarray,
    names: Sequence[str],
    *,
    eps: float = 1e-6,
) -> Tuple[np.ndarray, Dict[str, float], Dict[str, float]]:
    n = int(x.shape[0])
    means: Dict[str, float] = {}
    stds: Dict[str, float] = {}
    if n == 0 or not names:
        return x, means, stds
    out = np.empty_like(x)
    floor = eps * eps
    for j, name in enumerate(names):
        # float32 列的平方和会溢出。矩在 float64 里算，z 再写回原精度。
        col = np.asarray(x[:, j], dtype=np.float64)
        finite = np.isfinite(col)
        n_fin = int(finite.sum())
        if n_fin <= 0:
            means[str(name)] = 0.0
            stds[str(name)] = 1.0
            out[:, j] = 0
            continue
        vals = col[finite]
        mean = float(vals.sum()) / n_fin
        var = float(((vals - mean) ** 2).sum()) / n_fin
        if not math.isfinite(mean) or not math.isfinite(var) or var <= floor:
            std = 1.0
            if not math.isfinite(mean):
                mean = 0.0
        else:
            std = math.sqrt(var)
        z = np.zeros(n, dtype=np.float64)
        z[finite] = (vals - mean) / std
        means[str(name)] = mean
        stds[str(name)] = std
        out[:, j] = z
    return out, means, stds


def _fit_design(
    design_z: np.ndarray,
    y: np.ndarray,
    *,
    ridge_lambda: float,
    sample_weights: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    n, p_aug = design_z.shape
    p = p_aug - 1
    if n < 4 or p < 1 or n < p + 3:
        return None
    lam = clamp_ridge_lambda(ridge_lambda, 0.0)
    x_fit = design_z
    y_fit = y
    if sample_weights is not None and int(sample_weights.shape[0]) == n:
        sw = np.sqrt(np.maximum(sample_weights.astype(np.float64), 0.0))
        keep = np.isfinite(sw) & (sw > 0)
        if int(keep.sum()) < max(4, p + 3):
            return None
        x_fit = design_z[keep] * sw[keep, None]
        y_fit = y[keep] * sw[keep]
    xs: List[np.ndarray] = [x_fit]
    ys: List[np.ndarray] = [y_fit]
    if lam > 0:
        sqrt_l = math.sqrt(lam)
        extra = np.zeros((p, p_aug), dtype=np.float64)
        extra[:, 1:] = np.eye(p, dtype=np.float64) * sqrt_l
        xs.append(extra)
        ys.append(np.zeros(p, dtype=np.float64))
    if len(xs) == 1:
        beta = _qr_solve_np(xs[0], ys[0])
    else:
        beta = _qr_solve_np(np.vstack(xs), np.concatenate(ys))
    if beta is None:
        return None
    y_mean = float(y.sum()) / n
    ss_tot = float(((y - y_mean) ** 2).sum())
    pred = design_z @ beta
    ss_res = float(((y - pred) ** 2).sum())
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else None
    return {
        "intercept": round(float(beta[0]), 6),
        "beta": beta,
        "r_squared": round(r2, 4) if r2 is not None else None,
        "sample_count": n,
        "solver": "ridge" if lam > 0 else "qr",
        "ridge_lambda": lam,
    }


def _ols_matrix(
    x_z: np.ndarray,
    y: np.ndarray,
    active: List[str],
    excluded: List[str],
    *,
    ridge_lambda: float,
    sample_weights: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    lam = clamp_ridge_lambda(ridge_lambda, 0.0)
    pos = {name: i for i, name in enumerate(active)}
    work = list(active)
    dropped_collinear: List[str] = []
    fit = None
    while work:
        cols = [pos[name] for name in work]
        design = np.empty((y.shape[0], len(work) + 1), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1:] = x_z[:, cols]
        fit = _fit_design(
            design,
            y,
            ridge_lambda=lam,
            sample_weights=sample_weights,
        )
        if fit is not None:
            break
        if lam > 0:
            break
        dropped_collinear.append(work.pop())
    if fit is None:
        return None
    final_active = work
    all_excluded = list(excluded) + list(reversed(dropped_collinear))
    coef_map: Dict[str, Optional[float]] = {
        name: round(float(fit["beta"][i + 1]), 6) for i, name in enumerate(final_active)
    }
    from core.signal.factors.sum_identity import omit_redundant_from_coef_map

    return {
        "intercept": fit["intercept"],
        "coefficients": omit_redundant_from_coef_map(coef_map, all_excluded),
        "active_features": final_active,
        "excluded_features": all_excluded,
        "r_squared": fit["r_squared"],
        "sample_count": fit["sample_count"],
        "solver": fit["solver"],
        "ridge_lambda": lam,
        "dropped_collinear": dropped_collinear,
    }


def _align_row_weights(
    sample_weights: Optional[Sequence[float]],
    *,
    n_full: int,
    row_pos: Optional[np.ndarray],
    complete_idx: Optional[Sequence[int]],
) -> Optional[np.ndarray]:
    if sample_weights is None:
        return None
    w = np.asarray(sample_weights, dtype=np.float64)
    if w.ndim != 1:
        return None
    if row_pos is None:
        if int(w.shape[0]) != int(n_full):
            return None
        sliced = w
    else:
        if int(w.shape[0]) == int(row_pos.size):
            sliced = w
        elif int(w.shape[0]) == int(n_full):
            sliced = w[row_pos]
        else:
            return None
    if complete_idx is None:
        out = sliced
    else:
        idxs = [int(i) for i in complete_idx]
        if not idxs or max(idxs) >= int(sliced.shape[0]):
            return None
        out = sliced[np.asarray(idxs, dtype=np.int64)]
    out = np.where(np.isfinite(out) & (out > 0), out, 1e-6)
    return out.astype(np.float64, copy=False)


def fit_oo_ridge_matrix(
    x: np.ndarray,
    y: np.ndarray,
    names: Sequence[str],
    *,
    row_idx: Optional[Sequence[int]] = None,
    horizon_days: int = 1,
    ridge_lambda: float = 1.0,
    min_samples: int = 24,
    fitted_as_of: Optional[str] = None,
    sample_weights: Optional[Sequence[float]] = None,
    row_dates: Optional[Sequence[str]] = None,
    cross_section_zscore: bool = True,
) -> Tuple[Any, Dict[str, Any]]:
    """在矩阵上拟合 ŷ_oo，返回 ``(ReturnScoreModel | None, report)``。

    ``sample_weights`` 与全表 ``y`` 等长（或与 ``row_idx`` 等长）；√w 加权最小二乘。
    ``cross_section_zscore=False``：调用方已预 z（或单测矩阵），不再二次截面 z。
    产品拟合入口固定日截面；勿用本参开关「训练窗全局 μ/σ」。
    日截面 z 与损失用同一批行。真常数仍剔除。
    """
    from core.signal.return_score import ReturnScoreModel

    y = np.asarray(y, dtype=np.float64)
    n_full = int(y.shape[0])
    row_pos = None if row_idx is None else np.asarray(row_idx, dtype=np.int64)
    n_raw = int(n_full if row_pos is None else row_pos.size)
    need = max(8, int(min_samples or 24))
    if n_raw < need:
        return None, {
            "success": False,
            "error": f"训练样本不足（{n_raw} < {min_samples}）",
            "sample_count": n_raw,
        }

    lam = clamp_ridge_lambda(ridge_lambda, 0.0)
    feature_names = [str(n) for n in names]
    x_c, y_c, active, excluded, prep_meta = _prepare_matrix(
        x,
        y,
        feature_names,
        row_pos=row_pos,
    )
    z_means: Dict[str, float] = {}
    z_stds: Dict[str, float] = {}
    fit = None
    if x_c is not None and y_c is not None and active:
        from core.research.beta_accuracy import apply_collinearity_on_columns
        from core.signal.factors.meta.collinearity import TREND_FAMILY

        from core.signal.factors.z_oo import is_z_oo_key, to_legacy_key

        trend_set = set(TREND_FAMILY)

        def _in_trend(name: str) -> bool:
            if name in trend_set:
                return True
            if is_z_oo_key(name) and to_legacy_key(name) in trend_set:
                return True
            return False

        family = [n for n in active if _in_trend(n)]
        if len(family) >= 2:
            pos = {name: i for i, name in enumerate(active)}
            columns = {name: x_c[:, pos[name]] for name in family}
            kept, dropped_red, _meta = apply_collinearity_on_columns(
                columns,
                list(active),
                y_c,
                policy="drop_redundant",
            )
        else:
            kept, dropped_red = list(active), []
        if dropped_red:
            excluded = list(excluded) + list(dropped_red)
            keep_pos = [active.index(n) for n in kept]
            x_c = np.ascontiguousarray(x_c[:, keep_pos], dtype=np.float64)
            active = list(kept)
        if active:
            from core.research.feature_standardize import dates_for_complete_rows

            use_cs = bool(cross_section_zscore)
            date_src = row_dates if use_cs else None
            if date_src is not None and row_pos is not None:
                date_src = [str(row_dates[int(i)])[:10] for i in row_pos.tolist()]
            dates_c = dates_for_complete_rows(
                date_src, prep_meta.get("complete_row_indices") or []
            )
            row_w = _align_row_weights(
                sample_weights,
                n_full=n_full,
                row_pos=row_pos,
                complete_idx=prep_meta.get("complete_row_indices"),
            )
            if (
                use_cs
                and dates_c is not None
                and len(dates_c) == int(x_c.shape[0])
            ):
                from core.research.materialize.cube_z import (
                    align_fit_rows_to_l2,
                    cs_z_matrix_prefer_cube,
                )

                # 单票 L1 可能早于池立方；先丢掉无 L2 日再打 z（禁止现算）。
                x_c, y_c, dates_c, keep_mask = align_fit_rows_to_l2(
                    x_c, y_c, dates_c, clock="open"
                )
                if row_w is not None and keep_mask is not None and not bool(keep_mask.all()):
                    row_w = np.asarray(row_w, dtype=np.float64)[keep_mask]
                x_z = cs_z_matrix_prefer_cube(x_c, active, dates_c)
                z_means, z_stds = {}, {}
            else:
                x_z, z_means, z_stds = _zscore_matrix(x_c, active)
            fit = _ols_matrix(
                x_z,
                y_c,
                active,
                excluded,
                ridge_lambda=lam,
                sample_weights=row_w,
            )

    if not fit:
        raw_n = prep_meta.get("raw_sample_count", n_raw)
        return None, {
            "success": False,
            "error": (
                "样本不足或矩阵奇异，无法拟合 OLS"
                f"（对齐样本 {raw_n}，注册因子 {len(feature_names)}；"
                "缺测因子已尽量剔除仍不够，可加大 lookback / 研究池 / ridge λ）"
            ),
            "sample_count": raw_n,
            "horizon_days": int(horizon_days),
            "excluded_features": excluded,
            "feature_zscore": True,
            "ridge_lambda": lam,
            "solver": "ridge" if lam > 0 else "qr",
        }

    report: Dict[str, Any] = {
        "success": True,
        "horizon_days": int(horizon_days),
        "sample_count": fit["sample_count"],
        "r_squared": fit["r_squared"],
        "intercept": fit["intercept"],
        "coefficients": fit["coefficients"],
        "active_features": fit["active_features"],
        "excluded_features": fit["excluded_features"],
        "feature_zscore": True,
        "zscore_scope": "cross_section" if not z_means else "",
        "zscore_means": {k: round(v, 4) for k, v in z_means.items()},
        "zscore_stds": {k: round(v, 4) for k, v in z_stds.items()},
        "solver": fit["solver"],
        "ridge_lambda": lam,
        "ridge_lambda_selected": lam,
        "prep_meta": prep_meta,
        "weighted_ols": bool(sample_weights is not None),
    }
    if sample_weights is not None:
        aligned = _align_row_weights(
            sample_weights,
            n_full=n_full,
            row_pos=row_pos,
            complete_idx=prep_meta.get("complete_row_indices"),
        )
        if aligned is not None and aligned.size:
            report["mean_sample_weight"] = round(
                float(aligned.sum() / max(1, int(aligned.size))), 4
            )
    model = ReturnScoreModel.from_ols_report(report, fitted_as_of=fitted_as_of)
    return model, report


def predict_oo_matrix(
    model: Any,
    x: np.ndarray,
    names: Sequence[str],
    row_idx: Sequence[int],
    row_dates: Optional[Sequence[str]] = None,
) -> List[Optional[float]]:
    """与 ``ReturnScoreModel.predict`` 相同：缺测跳过，不把缺测当成 z=0。

    ``row_dates`` 与整表 ``x`` 对齐。截面模型只在被打分的这些行里、按当天做 z-score。
    """
    idx = np.asarray(list(row_idx), dtype=np.int64)
    n = int(idx.size)
    if n == 0 or model is None or not getattr(model, "coefficients", None):
        return [None] * n
    name_j = {str(name): i for i, name in enumerate(names)}
    total = np.full(n, float(model.intercept), dtype=np.float64)
    used = np.zeros(n, dtype=bool)
    feature_zscore = bool(getattr(model, "feature_zscore", True))
    scope = str(getattr(model, "zscore_scope", "") or "")
    x_rows = x
    row_at = idx
    if (
        scope == "cross_section"
        and row_dates is not None
        and len(row_dates) == int(np.asarray(x).shape[0])
    ):
        from core.research.materialize.cube_z import cs_z_kept_rows

        picked = np.asarray(x, dtype=np.float64)[idx]
        dates_sub = [str(row_dates[int(i)])[:10] for i in idx.tolist()]
        name_list = [str(n) for n in names]
        # 缺几天立方只让这几行没有分。整段都没有立方仍抛 MaterializeRequired。
        z, keep = cs_z_kept_rows(picked, name_list, dates_sub)
        if int(np.asarray(keep).size) == n:
            x_rows = z
        else:
            x_rows = np.full(picked.shape, np.nan, dtype=np.float64)
            if int(np.asarray(keep).size):
                x_rows[np.asarray(keep, dtype=np.int64)] = np.asarray(z, dtype=np.float64)
        row_at = np.arange(n, dtype=np.int64)
        feature_zscore = False
    for name, beta in model.coefficients.items():
        j = name_j.get(str(name))
        if j is None:
            continue
        col = x_rows[row_at, j]
        ok = np.isfinite(col)
        if not bool(ok.any()):
            continue
        vals = col
        if feature_zscore:
            mu = float(model.z_means.get(name) or 0.0)
            sd = float(model.z_stds.get(name) or 1.0)
            if sd < 1e-12:
                sd = 1.0
            vals = (col - mu) / sd
        total[ok] += float(beta) * vals[ok]
        used |= ok
    out: List[Optional[float]] = []
    for i in range(n):
        out.append(round(float(total[i]), 6) if used[i] else None)
    return out
