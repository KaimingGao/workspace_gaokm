"""把因子行折成 float64 面板，再在矩阵上做 keep-all Ridge。

截面广度仍要读缺口和路径收益，所以每只股票先写入矩阵，只把广度用到的十几列
留在瘦 dict 里。alpha_oo 原始列不再在全池 dict 里停留。
单票任务内折矩阵、在途≤4、批大小 24、算完 pop bars（8GB）。
Ridge 口径与 ``fit_factor_ols_from_panel`` 对齐：√w + keep_all；拟合用完整行。
入模前丢掉 SUMP/SUMN（及 V 对）恒等冗余，只留 SUMD/VSUMD（L1 算子仍算全，供树模型）。
产品拟合固定日截面 Z；矩阵 API 的 ``cross_section_zscore=False`` 仅表示
调用方已预 z（勿二次截面），不是训练窗全局 μ/σ 产品路径。截面模型预测缺测填 z=0。
"""

from __future__ import annotations

import logging
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

_BREADTH_BASE_KEYS = (
    "gap_pct",
    "ret_open_to_tau",
    "sector_gap_breadth",
    "theme_day",
    "gap_vs_sector",
    "sector_ret_to_tau",
    "ret_vs_sector",
)


def _breadth_keys() -> Tuple[str, ...]:
    from core.research.tau_panel import HORIZON_SEQ_CS_SPECS

    keys = list(_BREADTH_BASE_KEYS)
    seen = set(keys)
    for ret_key, sector_key, vs_key in HORIZON_SEQ_CS_SPECS:
        for k in (ret_key, sector_key, vs_key):
            if k not in seen:
                seen.add(k)
                keys.append(k)
    return tuple(keys)


class PanelMatrix:
    """按列名累积行。``widen_prefix``（如 ``raw_atc_`` / ``raw_aoo_``）可在见到数值时加列。

    默认 float64（Ridge / 窗头）。ŷ_τc 拟合传 float32，避免多钟面板把整表留在 float64。
    """

    def __init__(
        self,
        names: Sequence[str],
        *,
        widen_prefix: str = "",
        dtype: Any = np.float64,
    ):
        self.names: List[str] = [str(n) for n in names]
        self._index: Dict[str, int] = {n: i for i, n in enumerate(self.names)}
        self._widen_prefix = str(widen_prefix or "")
        self.dtype = np.dtype(dtype)
        self._chunks: List[np.ndarray] = []

    def _cast_block(self, arr: np.ndarray) -> np.ndarray:
        src = np.asarray(arr)
        if (
            src.dtype == self.dtype
            and src.ndim == 2
            and src.flags.c_contiguous
            and src.flags.writeable
        ):
            return src
        with np.errstate(over="ignore"):
            out = np.array(src, dtype=self.dtype, copy=True)
        if self.dtype == np.float32 and out.size and np.isinf(out).any():
            out[np.isinf(out)] = np.nan
        return out

    def _widen(self, name: str) -> int:
        have = self._index.get(name)
        if have is not None:
            return have
        j = len(self.names)
        self.names.append(name)
        self._index[name] = j
        pad_chunks: List[np.ndarray] = []
        for chunk in self._chunks:
            pad = np.full((chunk.shape[0], 1), np.nan, dtype=self.dtype)
            pad_chunks.append(np.concatenate([chunk, pad], axis=1))
        self._chunks = pad_chunks
        return j

    def add_rows(self, rows: Sequence[dict]) -> None:
        extra: List[str] = []
        prefix = self._widen_prefix
        if prefix:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                for k, v in row.items():
                    ks = str(k)
                    if ks in self._index or not ks.startswith(prefix):
                        continue
                    if v is None or v == "":
                        continue
                    try:
                        float(v)
                    except (TypeError, ValueError):
                        continue
                    if ks not in extra:
                        extra.append(ks)
        for name in extra:
            self._widen(name)
        n = len(rows)
        if n <= 0:
            return
        p = len(self.names)
        block = np.full((n, p), np.nan, dtype=self.dtype)
        index = self._index
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            for k, v in row.items():
                j = index.get(str(k))
                if j is None or v is None or v == "":
                    continue
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    block[i, j] = fv
        self._chunks.append(block)

    def append_block(self, arr: np.ndarray) -> None:
        """追加已按 ``self.names`` 对齐的块，收成 ``self.dtype``。"""
        a = np.asarray(arr)
        if a.ndim != 2 or a.shape[0] <= 0:
            return
        p = len(self.names)
        if a.shape[1] == p:
            self._chunks.append(self._cast_block(a))
            return
        aligned = np.full((a.shape[0], p), np.nan, dtype=self.dtype)
        ncopy = min(p, int(a.shape[1]))
        if ncopy:
            aligned[:, :ncopy] = self._cast_block(a[:, :ncopy])
        self._chunks.append(aligned)

    def finalize(self) -> np.ndarray:
        if not self._chunks:
            return np.zeros((0, len(self.names)), dtype=self.dtype)
        if len(self._chunks) == 1:
            out = self._chunks[0]
        else:
            out = np.vstack(self._chunks)
        self._chunks.clear()
        return out


# 父进程只留这些 meta。price_tau* 已进 L1 的 M，截面输入在矩阵列里。
_FIT_META_KEYS = (
    "date",
    "stock_code",
    "tau",
    "gap_pct",
    "ret_open_to_tau",
    "ret_last_30m",
    "ret_last_45m",
    "ret_last_60m",
    "ret_last_75m",
    "ret_last_90m",
)


def _fit_meta(meta: Any, *, code: str, date: str) -> dict:
    src = meta if isinstance(meta, dict) else {}
    out = {
        "date": str(src.get("date") or date or "")[:10],
        "stock_code": str(src.get("stock_code") or code or "").strip(),
    }
    tau = str(src.get("tau") or "").strip()
    if tau:
        out["tau"] = tau
    for key in _FIT_META_KEYS:
        if key in ("date", "stock_code", "tau"):
            continue
        val = src.get(key)
        if val is None or val == "":
            continue
        out[key] = val
    return out


def _as_fit_panel(block: np.ndarray) -> np.ndarray:
    """单票矩阵交给父进程前收成 float32。L1 仍用调用方手里的 float64。"""
    src = np.asarray(block)
    if (
        isinstance(src, np.ndarray)
        and src.dtype == np.float32
        and src.ndim == 2
        and src.flags.c_contiguous
        and src.flags.writeable
    ):
        return src
    with np.errstate(over="ignore"):
        out = np.array(src, dtype=np.float32, copy=True)
    if out.size and np.isinf(out).any():
        out[np.isinf(out)] = np.nan
    return out


def _pack_tau_job(
    code: str,
    block: np.ndarray,
    ys: Sequence[float],
    dates: Sequence[str],
    metas: Sequence[dict],
) -> Tuple[str, np.ndarray, List[float], List[str], List[dict], List[dict]]:
    """返回父进程用的包。不再附带逐行 slim dict（广度从矩阵列读）。"""
    dates_l = [str(d)[:10] for d in dates]
    metas_l = [
        _fit_meta(
            metas[i] if i < len(metas) else {},
            code=code,
            date=dates_l[i] if i < len(dates_l) else "",
        )
        for i in range(len(dates_l))
    ]
    return (
        code,
        _as_fit_panel(block),
        [float(y) for y in ys],
        dates_l,
        metas_l,
        [],
    )


def _take_l1_matrix(
    family: str,
    code: str,
    fingerprint: str,
    names: Sequence[str],
) -> Optional[Tuple[np.ndarray, np.ndarray, List[str], List[dict]]]:
    """L1 命中：``(X, y, dates, metas)``。有 ``M`` 时 metas 带 tau，避免多钟混成 open。"""
    try:
        from core.research import feature_lake as lake
        from core.research.horizon_l1 import metas_from_price_matrix
    except Exception:  # noqa: BLE001
        return None
    if not lake.enabled() or not code:
        return None
    pack = lake.load_stock_panel(family, code, fingerprint=str(fingerprint))
    if not pack:
        return None
    X = np.asarray(pack.get("X"))
    dates = [str(d)[:10] for d in (pack.get("dates") or [])]
    got = [str(n) for n in (pack.get("names") or [])]
    want = [str(n) for n in names]
    if got and got != want:
        return None
    y = pack.get("y")
    if y is None:
        return None
    y_arr = np.asarray(y)
    if X.ndim != 2 or X.shape[0] != len(dates) or int(y_arr.shape[0]) != len(dates):
        return None
    if got and int(X.shape[1]) != len(got):
        return None
    m_names = [str(n) for n in ((pack.get("_meta") or {}).get("m_names") or [])]
    metas = metas_from_price_matrix(
        pack.get("M"),
        m_names,
        dates=dates,
        code=code,
        default_tau="",
    )
    return X, y_arr, dates, metas


def _panel_xs_count(panels: Sequence[Dict[str, Any]]) -> int:
    return sum(len(p.get("xs") or []) for p in panels)


def _write_breadth_columns(
    X: np.ndarray,
    names: Sequence[str],
    panels: Sequence[Dict[str, Any]],
    keys: Sequence[str],
) -> None:
    n_xs = _panel_xs_count(panels)
    if n_xs != int(X.shape[0]):
        raise RuntimeError(
            f"截面广度行数不一致 matrix={int(X.shape[0])} xs={n_xs}"
        )
    index = {str(n): i for i, n in enumerate(names)}
    cols = [(k, index[k]) for k in keys if k in index]
    row_i = 0
    for panel in panels:
        for src in panel.get("xs") or []:
            row = src if isinstance(src, dict) else {}
            for key, j in cols:
                v = row.get(key)
                if v is None or v == "":
                    X[row_i, j] = np.nan
                    continue
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    X[row_i, j] = np.nan
                    continue
                X[row_i, j] = fv if math.isfinite(fv) else np.nan
            row_i += 1


def _finish_breadth(
    block: PanelMatrix,
    slim_panels: List[Dict[str, Any]],
    *,
    gap_trigger_pct: float,
    slim_keys: Sequence[str],
    head: str,
    n_stocks: int,
) -> Tuple[np.ndarray, List[str], List[float], List[str], List[dict]]:
    from core.research.tau_panel import attach_cross_section_breadth

    # 拟合包不再带逐行 xs。广度写进已有列，避免再复制一份 float64 和百万 dict。
    if not any(p.get("xs") for p in slim_panels):
        X = block.finalize()
        ys_out: List[float] = []
        dates_out: List[str] = []
        metas_out: List[dict] = []
        for panel in slim_panels:
            ys_out.extend(float(y) for y in (panel.get("ys") or []))
            dates_out.extend(str(d)[:10] for d in (panel.get("dates") or []))
            metas_out.extend(panel.get("metas") or [])
        names = list(block.names)
        n_rows = int(X.shape[0])
        if not (len(ys_out) == len(dates_out) == len(metas_out) == n_rows):
            raise RuntimeError(
                f"{head} 面板行数不一致 matrix={n_rows} y={len(ys_out)} "
                f"dates={len(dates_out)} metas={len(metas_out)}"
            )
        if n_rows:
            enriched_m = attach_cross_section_breadth(
                [
                    {
                        "code": "",
                        "xs": [],
                        "X": X,
                        "x_names": names,
                        "ys": ys_out,
                        "dates": dates_out,
                        "metas": metas_out,
                    }
                ],
                gap_trigger_pct=gap_trigger_pct,
            )
            if enriched_m:
                got = enriched_m[0]
                X = got.get("X", X)
                names = [str(n) for n in (got.get("x_names") or names)]
                metas_out = list(got.get("metas") or metas_out)
        logger.info(
            "compact panel head=%s rows=%s cols=%s stocks=%s dtype=%s",
            head,
            int(X.shape[0]),
            int(X.shape[1]) if X.ndim == 2 else 0,
            int(n_stocks),
            getattr(X, "dtype", ""),
        )
        return X, names, ys_out, dates_out, metas_out

    enriched = attach_cross_section_breadth(
        slim_panels, gap_trigger_pct=gap_trigger_pct
    )
    # 截面写回裸名后再镜像 canon，矩阵列与拟合键对齐
    from core.signal.factors.z_tc import (
        Z_TC_LEGACY_SET,
        stamp_z_tc_rows,
        to_z_tc_key,
    )

    for panel in enriched:
        stamp_z_tc_rows(panel.get("xs") or [])
    legacy_set = Z_TC_LEGACY_SET
    to_canon = to_z_tc_key
    write_keys = list(slim_keys)
    seen = set(write_keys)
    for k in slim_keys:
        if k in legacy_set:
            canon = to_canon(k)
            if canon not in seen:
                seen.add(canon)
                write_keys.append(canon)
    X = block.finalize()
    _write_breadth_columns(X, block.names, enriched, write_keys)
    ys: List[float] = []
    dates: List[str] = []
    metas: List[dict] = []
    for panel in enriched:
        ys.extend(float(y) for y in (panel.get("ys") or []))
        dates.extend(str(d)[:10] for d in (panel.get("dates") or []))
        metas.extend(panel.get("metas") or [])
        # 广度已写回矩阵；丢掉 slim dict 行，8GB 上满池 xs 很贵
        panel["xs"] = []
    n_rows = int(X.shape[0])
    if not (len(ys) == len(dates) == len(metas) == n_rows):
        raise RuntimeError(
            f"{head} 面板行数不一致 matrix={n_rows} y={len(ys)} "
            f"dates={len(dates)} metas={len(metas)}"
        )
    logger.info(
        "compact panel head=%s rows=%s cols=%s stocks=%s",
        head,
        int(X.shape[0]),
        int(X.shape[1]),
        int(n_stocks),
    )
    return X, list(block.names), ys, dates, metas


# 每批结束后丢掉该批 bars，把峰值压在 8GB 内。
_TAU_POOL_BATCH = 24


def attach_minute_bars_slice(
    items: Sequence[Dict[str, Any]],
    start: int = 0,
    end: Optional[int] = None,
    *,
    period: str = "5",
) -> int:
    """给 ``items[start:end]`` 按需挂本地分钟线；已有 ``minute_bars`` 的跳过。

    返回本切片新挂上的票数。用于把峰值压在一批（``_TAU_POOL_BATCH``）而非整池。
    """
    if not items:
        return 0
    lo = max(0, int(start))
    hi = len(items) if end is None else min(len(items), int(end))
    if hi <= lo:
        return 0
    try:
        from core.ports.market import resolve_market_code
        from core.store import load_minute_cache
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for i in range(lo, hi):
        row = items[i]
        if not isinstance(row, dict):
            continue
        existing = row.get("minute_bars")
        if isinstance(existing, list) and existing:
            continue
        code = str(row.get("stock_code") or row.get("code") or "").strip()
        if not code:
            continue
        try:
            mkt, pure = resolve_market_code(code)
            packed = load_minute_cache(
                mkt or "CN",
                pure or code,
                period,
                min_bars=1,
                ignore_age=True,
            )
        except Exception:  # noqa: BLE001
            packed = None
        mb = None
        if isinstance(packed, tuple) and packed:
            mb = packed[0]
        elif isinstance(packed, dict):
            mb = packed.get("bars") or packed.get("minute_bars")
        elif isinstance(packed, list):
            mb = packed
        if isinstance(mb, list) and mb:
            row["minute_bars"] = mb
            n += 1
    return n


def _tc_matrix_seed_names(
    names: Sequence[str],
    *,
    include_alpha_tc: bool,
    include_alpha_th: bool = False,
) -> List[str]:
    """预注册 raw_atc_* / 窗头列。"""
    out = [str(n) for n in names]
    seen = set(out)
    if include_alpha_tc:
        from core.signal.factors.alpha_tc import ALPHA_TC_FIELD_NAMES, ALPHA_TC_RAW_PREFIX

        for key in ALPHA_TC_FIELD_NAMES:
            col = f"{ALPHA_TC_RAW_PREFIX}{key}"
            if col not in seen:
                seen.add(col)
                out.append(col)
    if include_alpha_th:
        try:
            from core.research.materialize.horizon_names import horizon_l1_feature_names

            for col in horizon_l1_feature_names():
                if col not in seen:
                    seen.add(col)
                    out.append(col)
        except Exception:  # noqa: BLE001
            pass
    return out


def _split_pool_job_result(
    raw: Any,
) -> Tuple[Any, Dict[str, Any]]:
    """解析工人返回值 ``(pack, stale_payload)``；畸形时当无 stale。"""
    if isinstance(raw, tuple) and len(raw) == 2:
        pack, stale = raw
        return pack, stale if isinstance(stale, dict) else {}
    return raw, {}


def _tau_stock_job_pooled(
    payload: Tuple[Any, ...],
) -> Tuple[
    Optional[Tuple[str, np.ndarray, List[float], List[str], List[dict], List[dict]]],
    Dict[str, Any],
]:
    """ProcessPool 入口：算完 drain L2 stale，交给父进程 note。"""
    from core.research.day_cube_gc import attach_deferred_to_exc, drain_deferred_stale
    from core.research.incremental_panel import drain_job_touch
    from core.research.materialize.consumer import MaterializeRequired

    if not isinstance(payload, (tuple, list)) or len(payload) < 4:
        drain_job_touch()
        return None, drain_deferred_stale()
    item, col_names, slim_keys, kw = payload[0], payload[1], payload[2], payload[3]
    pack = None
    try:
        pack = _tau_stock_job(
            item,
            col_names,
            slim_keys,
            **dict(kw or {}),
        )
    except MaterializeRequired as exc:
        drain_job_touch()
        attach_deferred_to_exc(exc, drain_deferred_stale())
        raise
    except Exception:  # noqa: BLE001
        code = ""
        if isinstance(item, dict):
            code = str(item.get("code") or item.get("stock_code") or "")
        logger.debug("ŷ_τc 单票失败，已跳过 code=%s", code or "?", exc_info=True)
        pack = None
    payload = drain_deferred_stale()
    payload.update(drain_job_touch())
    return pack, payload


def _tau_bar_floor(
    min_history: int,
    *,
    include_alpha_tc: bool = False,
    include_alpha_th: bool = False,
) -> int:
    """凑不满这么多根日线的票，开了 alpha 后也形不成 4 个决策日。

    次新没有 L1 时直接跳过，不要 ``raise_if_consumer_rebuild`` 打断整池。
    """
    floor = int(min_history) + 2
    if not (include_alpha_tc or include_alpha_th):
        return floor
    need_hist = int(min_history)
    if include_alpha_tc:
        from core.signal.factors.alpha_tc import ALPHA_TC_PANEL_WINDOW

        need_hist = max(need_hist, int(ALPHA_TC_PANEL_WINDOW))
    if include_alpha_th:
        from core.signal.factors.alpha_th import ALPHA_TH_PANEL_WINDOW

        need_hist = max(need_hist, int(ALPHA_TH_PANEL_WINDOW))
    return max(floor, need_hist + 4)


def tau_l1_min_history(
    min_history: int,
    *,
    include_alpha_tc: bool,
    use_minute: bool,
) -> int:
    """开盘 α_τc 的 L1 指纹用抬窗后的起点。

    ``collect_tau_open_panel`` 会把窗口抬到 ``ALPHA_TC_PANEL_WINDOW`` 再出行。
    指纹记调用方的 12 时，命中和增量合并会对不上这批行。
    分钟路径与 stitch 共用调用方窗口，这里不改。
    """
    try:
        mh = int(min_history)
    except (TypeError, ValueError):
        mh = 12
    if mh < 1:
        mh = 12
    if use_minute or not include_alpha_tc:
        return mh
    from core.signal.factors.alpha_tc import ALPHA_TC_PANEL_WINDOW

    return max(mh, int(ALPHA_TC_PANEL_WINDOW))


def _tau_stock_job(
    item: Dict[str, Any],
    col_names: Sequence[str],
    slim_keys: Sequence[str],
    *,
    use_minute: bool,
    tau_hm: str,
    grid: Optional[Sequence[str]],
    min_history: int,
    include_alpha_tc: bool,
    include_alpha_th: bool = False,
    cache_head: str = "tc",
) -> Optional[Tuple[str, np.ndarray, List[float], List[str], List[dict], List[dict]]]:
    """单票 ŷ_τc：任务内折 float64 并写穿 L1；返回父进程的是 float32，不带逐行 slim。

    ``cache_head="tc_rank"`` → L1 family ``tc_rank`` / ``tc_rank_HHMM``。
    ``include_alpha_th``：按钟附加窗头 ``raw_ath_*`` / ``z_τh_*``（H 轨）。
    ``slim_keys`` 仍留在进程池载荷里，父进程改从矩阵列做截面广度。
    """
    from core.research.panel_fingerprint import bars_fingerprint, make_fingerprint
    from core.research.tau_panel import (
        collect_tau_intraday_panel,
        collect_tau_open_panel,
    )
    from core.signal.factors.z_tc import stamp_z_tc_rows

    if not isinstance(item, dict):
        return None
    code = str(item.get("code") or item.get("stock_code") or "").strip()
    bars = list(item.get("bars") or [])
    if len(bars) < _tau_bar_floor(
        min_history,
        include_alpha_tc=include_alpha_tc,
        include_alpha_th=include_alpha_th,
    ):
        item.pop("minute_bars", None)
        return None
    mh = tau_l1_min_history(
        min_history,
        include_alpha_tc=include_alpha_tc,
        use_minute=use_minute,
    )
    atc = bool(include_alpha_tc)
    ath = bool(include_alpha_th)
    minute = list(item.get("minute_bars") or []) if use_minute else None
    rank_cache = str(cache_head or "tc") == "tc_rank"
    if use_minute:
        # 与 τ 网格 / ŷ_τ* stitch 对齐：日线 bars_fp（不吃 5m）
        from core.research.horizon_l1 import horizon_tau_clock_fingerprint

        fp = horizon_tau_clock_fingerprint(
            bars,
            str(tau_hm),
            min_history=mh,
            include_alpha_tc=atc,
            include_alpha_th=ath,
        )
    else:
        fp = make_fingerprint(
            bars_fp=bars_fingerprint(bars),
            tau_hm=str(tau_hm),
            min_history=mh,
            include_alpha_tc=int(atc),
            include_alpha_th=int(ath),
            use_minute=0,
            atc_cols="drop_minute",
        )
    from core.research.lake_bridge import family_for_tc
    from core.research.materialize.consumer import MaterializeRequired

    l1_family = family_for_tc(tau_hm=str(tau_hm), rank=rank_cache)
    # L1 命中（含 tc_HHMM / tc_rank_*）。矩阵在返回前收成 float32。
    if code:
        try:
            hit = _take_l1_matrix(l1_family, code, fp, col_names)
            if hit is not None:
                block, y_arr, dates_l, metas_l = hit
                if block.shape[1] == len(col_names) and len(dates_l) >= 4:
                    item.pop("minute_bars", None)
                    return _pack_tau_job(code, block, y_arr, dates_l, metas_l)
            # 开盘 tc_rank 与 tc 同指纹：直接拷贝，不再把 raw_atc 重算一遍。
            if rank_cache and not use_minute:
                from core.research.incremental_panel import stem_extra_meta
                from core.research.lake_bridge import FAMILY_TC, sync_panel_to_lake

                adopted = _take_l1_matrix(FAMILY_TC, code, fp, col_names)
                if adopted is not None:
                    block, y_arr, dates_l, metas_l = adopted
                    if block.shape[1] == len(col_names) and len(dates_l) >= 4:
                        try:
                            sync_panel_to_lake(
                                l1_family,
                                code,
                                X=block,
                                dates=dates_l,
                                names=list(col_names),
                                fingerprint=fp,
                                y=np.asarray(y_arr, dtype=np.float64),
                                extra_meta=stem_extra_meta(
                                    bars, panel_dates=dates_l
                                ),
                            )
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "tc_rank adopt sync failed code=%s",
                                code,
                                exc_info=True,
                            )
                        item.pop("minute_bars", None)
                        return _pack_tau_job(code, block, y_arr, dates_l, metas_l)
        except MaterializeRequired:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("tau training cache load failed code=%s", code, exc_info=True)

    def _tau_open_spec(bars_fp: str) -> str:
        return make_fingerprint(
            bars_fp=bars_fp,
            tau_hm=str(tau_hm),
            min_history=mh,
            include_alpha_tc=int(atc),
            include_alpha_th=int(ath),
            use_minute=0,
            atc_cols="drop_minute",
        )

    if code and not use_minute:
        try:
            from core.research.incremental_panel import try_slice_shorter_lookback
            from core.research.lake_bridge import FAMILY_TC

            from core.research.materialize.consumer import allow_l1_end_lag

            slice_families = [l1_family]
            if rank_cache and l1_family != FAMILY_TC:
                slice_families.append(FAMILY_TC)
            end_lag = allow_l1_end_lag()

            for fam in slice_families:
                sliced = try_slice_shorter_lookback(
                    code,
                    bars,
                    family=fam,
                    spec_fp=_tau_open_spec,
                    names=col_names,
                    allow_end_lag=end_lag,
                )
                if sliced is None:
                    continue
                block, y_arr, _names, dates_l = sliced
                if list(_names) == list(col_names) and len(dates_l) >= 4:
                    metas_l = [{"date": d, "stock_code": code} for d in dates_l]
                    item.pop("minute_bars", None)
                    return _pack_tau_job(code, block, y_arr, dates_l, metas_l)
        except Exception:  # noqa: BLE001
            logger.debug("tau lookback slice failed code=%s", code, exc_info=True)

    from core.research.materialize.consumer import raise_if_consumer_rebuild

    raise_if_consumer_rebuild(l1_family, code)
    # 开盘 τ：尾窗追加或历史前缀扩展（分钟路径仍全量）
    inc_hit = None
    if code and not use_minute:
        try:
            from core.research.incremental_panel import try_incremental_merge
            from core.signal.factors.alpha_tc import ALPHA_TC_PANEL_WINDOW

            def _tail(keep_dates):
                atc_out: Dict[str, Any] = {}
                xs_t, ys_t, dates_t, _metas_t = collect_tau_open_panel(
                    bars,
                    min_history=mh,
                    index_bars=item.get("index_bars"),
                    fundamentals=item.get("fundamentals"),
                    stock_code=code,
                    include_alpha_tc=include_alpha_tc,
                    keep_dates=keep_dates,
                    atc_out=atc_out,
                )
                if len(ys_t) < 1:
                    return (
                        np.zeros((0, len(col_names)), dtype=np.float64),
                        np.zeros((0,), dtype=np.float64),
                        list(col_names),
                        [],
                    )
                return (
                    _assemble_tau_open_block(xs_t, col_names, atc_out),
                    np.asarray([float(y) for y in ys_t], dtype=np.float64),
                    list(col_names),
                    [str(d)[:10] for d in dates_t],
                )

            inc_hit = try_incremental_merge(
                code,
                bars,
                pad=int(ALPHA_TC_PANEL_WINDOW) + 8,
                overlap=1,
                collect_tail=_tail,
                family=l1_family,
                spec_fp=_tau_open_spec,
            )
        except MaterializeRequired:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("tau incremental failed code=%s", code, exc_info=True)
            inc_hit = None
    if inc_hit is not None:
        item.pop("minute_bars", None)
        block, y_arr, _names, dates_l = inc_hit
        ys_l = [float(y) for y in y_arr.tolist()]
        metas_l = [{"date": d, "stock_code": code} for d in dates_l]
        if code:
            try:
                from core.research.incremental_panel import stem_extra_meta
                from core.research.lake_bridge import sync_panel_to_lake

                sync_panel_to_lake(
                    l1_family,
                    code,
                    X=block,
                    dates=dates_l,
                    names=list(col_names),
                    fingerprint=fp,
                    y=np.asarray(ys_l, dtype=np.float64),
                    extra_meta=stem_extra_meta(bars, panel_dates=dates_l),
                )
            except Exception:  # noqa: BLE001
                logger.debug("tau L1 sync (incremental) failed code=%s", code, exc_info=True)
        return _pack_tau_job(code, block, ys_l, dates_l, metas_l)
    atc_out: Dict[str, Any] = {}
    if use_minute:
        xs, ys, dates, metas = collect_tau_intraday_panel(
            bars,
            item.get("minute_bars"),
            tau_hm=str(tau_hm),
            tau_grid=grid,
            min_history=min_history,
            index_bars=item.get("index_bars"),
            fundamentals=item.get("fundamentals"),
            stock_code=code,
            include_alpha_tc=include_alpha_tc,
            include_alpha_th=include_alpha_th,
        )
        item.pop("minute_bars", None)
    else:
        xs, ys, dates, metas = collect_tau_open_panel(
            bars,
            min_history=mh,
            index_bars=item.get("index_bars"),
            fundamentals=item.get("fundamentals"),
            stock_code=code,
            include_alpha_tc=include_alpha_tc,
            atc_out=atc_out,
        )
    if len(ys) < 4:
        from core.research.incremental_panel import drain_job_touch

        drain_job_touch()
        return None
    if not use_minute:
        block = _assemble_tau_open_block(xs, col_names, atc_out)
    else:
        stamp_z_tc_rows(xs)
        if include_alpha_th:
            try:
                from core.signal.factors.z_th import stamp_z_th_aliases

                for row in xs:
                    if isinstance(row, dict):
                        stamp_z_th_aliases(row)
            except Exception:  # noqa: BLE001
                logger.debug("stamp_z_th_aliases failed", exc_info=True)
        block = _dict_rows_to_matrix(xs, col_names)
    del xs
    ys_l = [float(y) for y in ys]
    dates_l = [str(d)[:10] for d in dates]
    metas_l = list(metas)
    if code:
        try:
            from core.research.incremental_panel import stem_extra_meta
            from core.research.lake_bridge import sync_panel_to_lake

            extra = stem_extra_meta(bars, panel_dates=dates_l)
            M = None
            m_names = None
            if use_minute and metas_l:
                try:
                    from core.research.horizon_l1 import meta_price_matrix_from_rows

                    M, m_names = meta_price_matrix_from_rows(
                        metas_l, clocks_hint=[str(tau_hm)]
                    )
                    if m_names:
                        extra["m_names"] = list(m_names)
                except Exception:  # noqa: BLE001
                    logger.debug("tau meta M build failed code=%s", code, exc_info=True)
                    M, m_names = None, None
            sync_panel_to_lake(
                l1_family,
                code,
                X=block,
                dates=dates_l,
                names=list(col_names),
                fingerprint=fp,
                y=np.asarray(ys_l, dtype=np.float64),
                extra_meta=extra,
                M=M,
                m_names=m_names,
            )
        except Exception:  # noqa: BLE001
            logger.debug("tau L1 sync failed code=%s", code, exc_info=True)
    from core.research.incremental_panel import note_full_dates

    note_full_dates(dates_l)
    return _pack_tau_job(code, block, ys_l, dates_l, metas_l)


def _tau_grid_clock_fp(
    bars: Sequence[dict],
    clock: str,
    *,
    min_history: int,
    include_alpha_tc: bool,
    include_alpha_th: bool,
    bars_fp: Optional[str] = None,
) -> str:
    """τ 网格 L1 指纹：日线 bars_fp，与拟合 stitch 对齐。"""
    from core.research.horizon_l1 import horizon_tau_clock_fingerprint

    return horizon_tau_clock_fingerprint(
        bars,
        clock,
        min_history=min_history,
        include_alpha_tc=include_alpha_tc,
        include_alpha_th=include_alpha_th,
        bars_fp=bars_fp,
    )


def _write_tau_clock_block(
    code: str,
    clock: str,
    rows: Sequence[dict],
    ys: Sequence[float],
    dates: Sequence[str],
    col_names: Sequence[str],
    bars: Sequence[dict],
    *,
    fingerprint: str,
    include_alpha_th: bool,
    metas: Optional[Sequence[dict]] = None,
) -> Optional[Tuple[int, List[str]]]:
    """一钟写穿 L1。不足 4 行不写。返回 (行数, 日期)。

    ``metas`` 可选：写入 ``M``（price_tau*），供 ŷ_τ* 拟合 stitch 后 relabel 免读 5m。
    """
    from core.research.lake_bridge import family_for_tc, sync_panel_to_lake
    from core.signal.factors.z_tc import stamp_z_tc_rows

    if len(ys) < 4:
        return None
    xs = [dict(r) if isinstance(r, dict) else {} for r in rows]
    stamp_z_tc_rows(xs)
    if include_alpha_th:
        try:
            from core.signal.factors.z_th import stamp_z_th_aliases

            for row in xs:
                stamp_z_th_aliases(row)
        except Exception:  # noqa: BLE001
            logger.debug("stamp_z_th_aliases failed clock=%s", clock, exc_info=True)
    block = _dict_rows_to_matrix(xs, col_names)
    dates_l = [str(d)[:10] for d in dates]
    ys_l = [float(y) for y in ys]
    del xs
    M = None
    m_names: List[str] = []
    if metas is not None:
        try:
            from core.research.horizon_l1 import meta_price_matrix_from_rows

            meta_rows = []
            for i, day in enumerate(dates_l):
                m = metas[i] if i < len(metas) and isinstance(metas[i], dict) else {}
                mm = dict(m)
                mm.setdefault("tau", clock)
                mm.setdefault("date", day)
                meta_rows.append(mm)
            M, m_names = meta_price_matrix_from_rows(meta_rows, clocks_hint=[clock])
        except Exception:  # noqa: BLE001
            logger.debug("tau grid meta M build failed clock=%s", clock, exc_info=True)
            M, m_names = None, []
    if code:
        try:
            from core.research.incremental_panel import stem_extra_meta

            extra = stem_extra_meta(bars, panel_dates=dates_l)
            if m_names:
                extra["m_names"] = list(m_names)
            sync_panel_to_lake(
                family_for_tc(tau_hm=str(clock)),
                code,
                X=block,
                dates=dates_l,
                names=list(col_names),
                fingerprint=fingerprint,
                y=np.asarray(ys_l, dtype=np.float64),
                extra_meta=extra,
                M=M,
                m_names=m_names or None,
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "tau grid L1 sync failed code=%s clock=%s",
                code,
                clock,
                exc_info=True,
            )
    del block
    return len(ys_l), dates_l


def _tau_grid_stock_job_pooled(
    payload: Tuple[Any, ...],
) -> Tuple[Dict[str, Tuple[int, List[str]]], Dict[str, Any]]:
    """ProcessPool 入口：网格单票 + drain L2 stale。"""
    from core.research.day_cube_gc import attach_deferred_to_exc, drain_deferred_stale
    from core.research.materialize.consumer import MaterializeRequired

    if not isinstance(payload, (tuple, list)) or len(payload) < 4:
        return {}, drain_deferred_stale()
    item, col_names, clocks, kw = payload[0], payload[1], payload[2], payload[3]
    out: Dict[str, Tuple[int, List[str]]] = {}
    try:
        out = _tau_grid_stock_job(item, col_names, clocks, **dict(kw or {}))
    except MaterializeRequired as exc:
        attach_deferred_to_exc(exc, drain_deferred_stale())
        raise
    except Exception:  # noqa: BLE001
        code = ""
        if isinstance(item, dict):
            code = str(item.get("code") or item.get("stock_code") or "")
        logger.debug("ŷ_τc 网格单票失败 code=%s", code or "?", exc_info=True)
        out = {}
    return out, drain_deferred_stale()


def _tau_grid_stock_job(
    item: Dict[str, Any],
    col_names: Sequence[str],
    clocks: Sequence[str],
    *,
    min_history: int,
    include_alpha_tc: bool,
    include_alpha_th: bool,
) -> Dict[str, Tuple[int, List[str]]]:
    """一只股票扫缺失的钟，按钟写 L1。返回 clock -> (行数, 日期)。"""
    from core.research.lake_bridge import family_for_tc, load_training_matrix
    from core.research.materialize.consumer import raise_if_consumer_rebuild
    from core.research.tau_panel import collect_tau_intraday_panel

    out: Dict[str, Tuple[int, List[str]]] = {}
    if not isinstance(item, dict):
        return out
    code = str(item.get("code") or item.get("stock_code") or "").strip()
    bars = list(item.get("bars") or [])
    minute = list(item.get("minute_bars") or [])
    item.pop("minute_bars", None)
    if len(bars) < _tau_bar_floor(
        min_history,
        include_alpha_tc=include_alpha_tc,
        include_alpha_th=include_alpha_th,
    ):
        return out
    missing: List[str] = []
    fps: Dict[str, str] = {}
    from core.research.horizon_l1 import horizon_tau_bars_fp

    # 日线指纹：拟合 stitch 可不读 5m；旧含分钟的 L1 会 miss 直至重物化
    shared_fp = horizon_tau_bars_fp(bars)
    for clock in clocks:
        fp = _tau_grid_clock_fp(
            bars,
            clock,
            min_history=min_history,
            include_alpha_tc=include_alpha_tc,
            include_alpha_th=include_alpha_th,
            bars_fp=shared_fp,
        )
        fps[clock] = fp
        hit = None
        if code:
            try:
                hit = load_training_matrix(
                    family_for_tc(tau_hm=str(clock)),
                    code,
                    fp,
                    names=col_names,
                )
            except Exception:  # noqa: BLE001
                logger.debug(
                    "tau grid cache load failed code=%s clock=%s",
                    code,
                    clock,
                    exc_info=True,
                )
                hit = None
        if hit is not None:
            block, _y, _names, dates_l, _src = hit
            try:
                wide = int(block.shape[1]) == len(col_names) and len(dates_l) >= 4
            except (AttributeError, IndexError, TypeError):
                wide = False
            if wide:
                out[clock] = (len(dates_l), [str(d)[:10] for d in dates_l])
                continue
        missing.append(str(clock))
    if not missing:
        return out
    if code:
        raise_if_consumer_rebuild(family_for_tc(tau_hm=missing[0]), code)
    try:
        xs, ys, dates, metas = collect_tau_intraday_panel(
            bars,
            minute,
            tau_hm=missing[0],
            tau_grid=missing,
            min_history=min_history,
            index_bars=item.get("index_bars"),
            fundamentals=item.get("fundamentals"),
            stock_code=code or None,
            include_alpha_tc=include_alpha_tc,
            include_alpha_th=include_alpha_th,
        )
    finally:
        del minute
    grouped: Dict[str, List[Tuple[dict, float, str, dict]]] = {}
    for row, y, day, meta in zip(xs, ys, dates, metas):
        clock = str((meta or {}).get("tau") or "")
        if clock not in fps:
            continue
        grouped.setdefault(clock, []).append(
            (
                row if isinstance(row, dict) else {},
                float(y),
                str(day),
                meta if isinstance(meta, dict) else {},
            )
        )
    del xs, ys, dates, metas
    for clock, packed in grouped.items():
        if clock not in missing:
            continue
        try:
            wrote = _write_tau_clock_block(
                code,
                clock,
                [p[0] for p in packed],
                [p[1] for p in packed],
                [p[2] for p in packed],
                col_names,
                bars,
                fingerprint=fps[clock],
                include_alpha_th=include_alpha_th,
                metas=[p[3] for p in packed],
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "ŷ_τc 网格单钟失败，已跳过 code=%s clock=%s",
                code or "?",
                clock,
                exc_info=True,
            )
            continue
        if wrote is not None:
            out[clock] = wrote
    return out


def collect_tau_grid_panels(
    stock_bars: Sequence[Dict[str, Any]],
    names: Sequence[str],
    clocks: Sequence[str],
    *,
    min_history: int = 12,
    include_alpha_tc: bool = True,
    include_alpha_th: bool = False,
    workers: Optional[int] = None,
    progress_cb: Optional[Any] = None,
    cancel_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    """分钟网格：每只股票只扫一遍缺失的钟，按钟写 ``tc_HHMM``。

    返回 ``by_clock`` 计数与 ``minute_attached``。不把 18 个钟的矩阵留在父进程。
    工人是进程池（绕过 GIL）；不足 4 只或 ``workers<=1`` 仍串行。
    每批前按需挂 5m、算完 pop（峰值≈一批而非整池）。
    """
    from concurrent.futures import FIRST_COMPLETED, wait

    from core.research.lake_bridge import family_for_tc
    from core.research.materialize.consumer import MaterializeRequired
    from core.research.materialize.coverage import enforce_consumer_coverage

    clock_list = [str(c).strip() for c in (clocks or []) if str(c or "").strip()]
    items = [dict(it) for it in (stock_bars or []) if isinstance(it, dict)]
    if clock_list and items:
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        enforce_consumer_coverage(
            items,
            families=[family_for_tc(tau_hm=clock) for clock in clock_list],
            clocks=clock_list,
            min_history=int(ALPHA_OO_PANEL_WINDOW),
        )
    col_names = _tc_matrix_seed_names(
        names,
        include_alpha_tc=include_alpha_tc,
        include_alpha_th=include_alpha_th,
    )
    n_jobs = len(items)
    n_workers = _resolve_tau_workers(n_jobs, workers)
    by_clock: Dict[str, Dict[str, Any]] = {
        clock: {
            "ok": False,
            "n_stocks": 0,
            "n_rows": 0,
            "n_features": len(col_names),
            "n_dates": 0,
            "dates": set(),
            "x_shape": [0, len(col_names)],
        }
        for clock in clock_list
    }
    processed = 0
    cancelled = False
    minute_attached = 0

    def _tick() -> None:
        nonlocal processed
        processed += 1
        if not callable(progress_cb):
            return
        if (
            processed == 1
            or processed >= n_jobs
            or processed % 2 == 0
            or processed % _TAU_POOL_BATCH == 0
        ):
            try:
                progress_cb(
                    processed,
                    max(1, n_jobs),
                    f"ŷ_τc 网格 {processed}/{max(1, n_jobs)} · {len(clock_list)} 钟",
                )
            except Exception:  # noqa: BLE001
                logger.debug("tau grid progress_cb failed", exc_info=True)

    def _apply_stale(stale: Any) -> None:
        try:
            from core.research.day_cube_gc import apply_deferred_stale

            apply_deferred_stale(stale if isinstance(stale, dict) else None)
        except Exception:  # noqa: BLE001
            logger.debug("tau grid apply stale failed", exc_info=True)

    def _fold(summary: Optional[Dict[str, Tuple[int, List[str]]]]) -> None:
        if not summary:
            _tick()
            return
        for clock, wrote in summary.items():
            bucket = by_clock.get(clock)
            if bucket is None or not wrote:
                continue
            n_rows, dates = wrote
            bucket["n_stocks"] += 1
            bucket["n_rows"] += int(n_rows)
            bucket["dates"].update(dates)
        _tick()

    def _safe(i: int):
        try:
            return _tau_grid_stock_job(
                items[i],
                col_names,
                clock_list,
                min_history=min_history,
                include_alpha_tc=include_alpha_tc,
                include_alpha_th=include_alpha_th,
            )
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, MaterializeRequired):
                raise
            it = items[i] if i < len(items) else None
            code = ""
            if isinstance(it, dict):
                code = str(it.get("code") or it.get("stock_code") or "")
            logger.debug("ŷ_τc 网格单票失败，已跳过 code=%s", code or i, exc_info=True)
            return None

    def _stop() -> bool:
        if not cancel_cb:
            return False
        try:
            return bool(cancel_cb())
        except Exception:  # noqa: BLE001
            return False

    def _release_minutes(i: int) -> None:
        item = items[i] if i < len(items) else None
        if isinstance(item, dict):
            item.pop("minute_bars", None)

    def _run_serial(start: int, end: int) -> None:
        nonlocal cancelled
        for i in range(start, end):
            if _stop():
                cancelled = True
                return
            _fold(_safe(i))
            _release_minutes(i)

    def _run_batch(start: int, end: int) -> None:
        nonlocal cancelled
        if end <= start or cancelled:
            return
        if n_workers <= 1 or (end - start) < 4:
            _run_serial(start, end)
            return
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool

        try:
            from core.research.materialize.consumer import (
                context_initargs,
                research_pool_init,
            )

            init = research_pool_init
            initargs = context_initargs()
        except Exception:  # noqa: BLE001
            init = None
            initargs = ()
        try:
            pool = ProcessPoolExecutor(
                max_workers=n_workers,
                initializer=init,
                initargs=initargs,
            )
        except Exception:  # noqa: BLE001
            logger.exception("tau grid process pool unavailable; serial")
            _run_serial(start, end)
            return
        inflight: Dict[Any, int] = {}
        done_idx: set = set()
        next_i = start
        job_kw = dict(
            min_history=min_history,
            include_alpha_tc=include_alpha_tc,
            include_alpha_th=include_alpha_th,
        )

        def _submit(i: int) -> None:
            fut = pool.submit(
                _tau_grid_stock_job_pooled,
                (items[i], list(col_names), list(clock_list), job_kw),
            )
            inflight[fut] = i

        def _take(
            i: int,
            pack: Optional[Dict[str, Tuple[int, List[str]]]],
            stale: Optional[Dict[str, Any]] = None,
        ) -> None:
            if i in done_idx:
                return
            done_idx.add(i)
            _release_minutes(i)
            _apply_stale(stale)
            _fold(pack)

        def _serial_rest() -> None:
            for i in range(start, end):
                if i in done_idx:
                    continue
                if _stop():
                    cancelled = True
                    return
                _take(i, _safe(i), None)

        try:
            while next_i < end and len(inflight) < n_workers and not _stop():
                _submit(next_i)
                next_i += 1
            while inflight:
                done, _pending = wait(set(inflight), return_when=FIRST_COMPLETED)
                broken = False
                for fut in done:
                    i = inflight.pop(fut)
                    stale: Optional[Dict[str, Any]] = None
                    try:
                        pack, stale = _split_pool_job_result(fut.result())
                    except MaterializeRequired as exc:
                        try:
                            from core.research.day_cube_gc import apply_stale_from_exc

                            apply_stale_from_exc(exc)
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "tau grid apply stale from exc failed",
                                exc_info=True,
                            )
                        raise
                    except BrokenProcessPool:
                        broken = True
                        continue
                    except Exception:  # noqa: BLE001
                        code = ""
                        item = items[i] if i < len(items) else None
                        if isinstance(item, dict):
                            code = str(item.get("code") or item.get("stock_code") or "")
                        logger.exception(
                            "tau grid worker failed code=%s; serial retry",
                            code or i,
                        )
                        pack = _safe(i)
                        stale = None
                    _take(i, pack, stale)
                if broken:
                    logger.exception("tau grid process pool broken; finishing serial")
                    for fut in list(inflight):
                        i = inflight.pop(fut)
                        pack = None
                        stale = None
                        if fut.done() and not fut.cancelled():
                            try:
                                pack, stale = _split_pool_job_result(fut.result())
                            except MaterializeRequired as exc:
                                try:
                                    from core.research.day_cube_gc import (
                                        apply_stale_from_exc,
                                    )

                                    apply_stale_from_exc(exc)
                                except Exception:  # noqa: BLE001
                                    logger.debug(
                                        "tau grid apply stale from exc failed",
                                        exc_info=True,
                                    )
                                raise
                            except Exception:  # noqa: BLE001
                                pack = _safe(i)
                        else:
                            pack = _safe(i)
                        _take(i, pack, stale)
                    _serial_rest()
                    break
                if _stop():
                    cancelled = True
                while (
                    next_i < end
                    and len(inflight) < n_workers
                    and not cancelled
                    and not _stop()
                ):
                    _submit(next_i)
                    next_i += 1
            if _stop():
                cancelled = True
        finally:
            try:
                pool.shutdown(wait=True, cancel_futures=False)
            except TypeError:
                pool.shutdown(wait=True)

    if n_jobs and clock_list:
        logger.info(
            "tau grid workers=%s stocks=%s clocks=%s",
            n_workers,
            n_jobs,
            len(clock_list),
        )
        start = 0
        while start < n_jobs and not cancelled:
            end = min(n_jobs, start + _TAU_POOL_BATCH)
            minute_attached += attach_minute_bars_slice(items, start, end)
            _run_batch(start, end)
            start = end
    report_clocks: Dict[str, Dict[str, Any]] = {}
    for clock, bucket in by_clock.items():
        n_dates = len(bucket.pop("dates"))
        n_rows = int(bucket["n_rows"])
        n_stocks = int(bucket["n_stocks"])
        row = {
            "ok": n_stocks >= 2 and n_rows >= 4,
            "n_stocks": n_stocks,
            "n_rows": n_rows,
            "n_features": int(bucket["n_features"]),
            "n_dates": n_dates,
            "x_shape": [n_rows, int(bucket["n_features"])],
        }
        if not row["ok"]:
            row["error"] = "sparse"
        report_clocks[clock] = row
    return {
        "cancelled": cancelled,
        "by_clock": report_clocks,
        "minute_attached": int(minute_attached),
    }


def _release_pack(bucket: Dict[str, Any], pack: Any) -> None:
    """物化计数。不把矩阵留在 bucket 里。"""
    if not pack or not isinstance(pack, tuple) or len(pack) < 4:
        return
    arr = pack[1]
    dates = pack[3]
    try:
        rows = int(getattr(arr, "shape", (0,))[0])
        cols = int(arr.shape[1]) if getattr(arr, "ndim", 0) == 2 else 0
    except (AttributeError, IndexError, TypeError):
        return
    bucket["n_rows"] = int(bucket.get("n_rows") or 0) + rows
    bucket["n_cols"] = max(int(bucket.get("n_cols") or 0), cols)
    if rows > 0:
        bucket["n_stocks"] = int(bucket.get("n_stocks") or 0) + 1
    found = bucket.setdefault("dates", set())
    for raw in dates or []:
        day = str(raw)[:10]
        if len(day) >= 10:
            found.add(day)


def _meta_hit_for_width(
    family: str,
    code: str,
    fingerprint: str,
    bars: Sequence[dict],
    *,
    n_cols: int,
) -> Optional[Dict[str, int]]:
    """列宽和行数都够，才在父进程跳过。否则交给工人重算。"""
    from core.research.incremental_panel import meta_covers_bars

    hit = meta_covers_bars(family, code, fingerprint, bars)
    if hit is None:
        return None
    if int(hit["n_cols"]) != int(n_cols) or int(hit["n_rows"]) < 4:
        return None
    return hit


def collect_tau_compact(
    stock_bars: Sequence[Dict[str, Any]],
    names: Sequence[str],
    *,
    min_history: int = 12,
    gap_trigger_pct: float = 2.0,
    tau_hm: str = "open",
    tau_grid: Optional[Sequence[str]] = None,
    include_alpha_tc: bool = True,
    include_alpha_th: bool = False,
    head: str = "y_tc",
    workers: Optional[int] = None,
    cache_head: str = "tc",
    progress_cb: Optional[Any] = None,
    stats_out: Optional[Dict[str, Any]] = None,
    release_rows: bool = False,
) -> Tuple[np.ndarray, List[str], List[float], List[str], List[dict], int]:
    """逐股折成矩阵后再做截面广度。返回 (X, names, ys, dates, metas, n_stocks)。

    现网默认 ``include_alpha_tc=True``（raw_atc_*）。
    ``include_alpha_th``：写穿窗头列（H 轨 ``tc_HHMM``）。
    单票任务内折 float64 + slim，写穿 L1。
    并行：默认/硬顶 4 **进程**（``TAU_RIDGE_WORKERS``），批大小 ``_TAU_POOL_BATCH``。
    一批全部算完后按下标折行，不按完成序，避免同一股票池两次拟合行序不同。
    分钟路径：每批前按需 ``attach_minute_bars_slice``，折完 pop（峰值≈一批）。
    L2 stale 由工人 defer 回传，父进程写入 ``l2_invalidation_batch``。
    ``stats_out``：可选，写入 ``minute_attached``（本轮新挂载票数）。
    ``progress_cb(done, total, message)``：可选，供 job 槽刷新进度。
    """
    from concurrent.futures import ProcessPoolExecutor

    from core.research.tau_panel import normalize_minute_tau_grid

    use_minute = str(tau_hm or "open").strip().lower() not in ("", "open")
    grid = (
        normalize_minute_tau_grid(tau_hm=tau_hm, tau_grid=tau_grid)
        if use_minute
        else None
    )
    # 浅拷贝外层 dict：release_rows 命中分支会 pop bars，不得改调用方入参。
    items = [dict(it) for it in (stock_bars or []) if isinstance(it, dict)]
    from core.research.lake_bridge import family_for_tc
    from core.research.materialize.consumer import MaterializeRequired
    from core.research.materialize.coverage import enforce_consumer_coverage

    tau_family = family_for_tc(
        tau_hm=str(tau_hm),
        rank=str(cache_head or "tc") == "tc_rank",
    )
    tau_clock = "open" if str(tau_hm or "open").strip().lower() in ("", "open", "09:30", "0930") else str(tau_hm)
    from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

    enforce_consumer_coverage(
        items,
        families=[tau_family],
        clocks=[tau_clock],
        min_history=int(ALPHA_OO_PANEL_WINDOW),
    )
    n_jobs = len(items)
    n_workers = _resolve_tau_workers(n_jobs, workers)
    col_names = _tc_matrix_seed_names(
        names,
        include_alpha_tc=include_alpha_tc,
        include_alpha_th=include_alpha_th,
    )
    # 开盘不取分钟常数。盘中钟仍用完整 Z_TC_FIT_FEATURES + 前缀 raw。
    if not use_minute:
        from core.signal.factors.alpha_tc import filter_open_tau_names

        col_names = filter_open_tau_names(col_names)
    # 父进程常驻面板用 float32。单票任务里仍用 float64 写 L1，返回前再收窄。
    block = PanelMatrix(col_names, widen_prefix="", dtype=np.float32)
    slim_keys = _breadth_keys()
    slim_panels: List[Dict[str, Any]] = []
    n_stocks = 0
    processed = 0
    minute_attached = 0
    n_all = len(items)
    released: Dict[str, Any] = {
        "n_rows": 0,
        "n_cols": 0,
        "n_stocks": 0,
        "dates": set(),
        "hits": 0,
        "n_written": 0,
        "n_eligible": 0,
        "n_failed": 0,
        "n_skipped": 0,
        "failed_codes": [],
    }
    drop_rows = bool(release_rows) and not use_minute
    if drop_rows:
        from core.research.panel_fingerprint import bars_fingerprint, make_fingerprint

        kept_items: List[dict] = []
        for it in items:
            code = str(it.get("code") or it.get("stock_code") or "").strip()
            bars = list(it.get("bars") or [])
            mh_fp = tau_l1_min_history(
                int(min_history),
                include_alpha_tc=bool(include_alpha_tc),
                use_minute=False,
            )
            fp = make_fingerprint(
                bars_fp=bars_fingerprint(bars),
                tau_hm=str(tau_hm),
                min_history=int(mh_fp),
                include_alpha_tc=int(bool(include_alpha_tc)),
                include_alpha_th=int(bool(include_alpha_th)),
                use_minute=0,
                atc_cols="drop_minute",
            )
            hit = _meta_hit_for_width(
                tau_family, code, fp, bars, n_cols=len(col_names)
            )
            if (
                hit is None
                and str(cache_head or "tc") == "tc_rank"
                and code
            ):
                from core.research.incremental_panel import stem_extra_meta
                from core.research.lake_bridge import FAMILY_TC, sync_panel_to_lake

                adopted = _take_l1_matrix(FAMILY_TC, code, fp, col_names)
                if adopted is not None:
                    block, y_arr, dates_l, _metas_l = adopted
                    if int(getattr(block, "shape", (0, 0))[0] or 0) >= 4:
                        synced = False
                        try:
                            synced = bool(
                                sync_panel_to_lake(
                                    tau_family,
                                    code,
                                    X=block,
                                    dates=dates_l,
                                    names=list(col_names),
                                    fingerprint=fp,
                                    y=np.asarray(y_arr, dtype=np.float64),
                                    extra_meta=stem_extra_meta(
                                        bars, panel_dates=dates_l
                                    ),
                                )
                            )
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "tc_rank parent adopt failed code=%s",
                                code,
                                exc_info=True,
                            )
                        if synced:
                            hit = {
                                "n_rows": int(block.shape[0]),
                                "n_cols": int(block.shape[1]),
                            }
            if hit is None:
                kept_items.append(it)
                continue
            released["n_rows"] += int(hit["n_rows"])
            released["n_cols"] = max(int(released["n_cols"]), int(hit["n_cols"]))
            released["n_stocks"] += 1
            released["hits"] += 1
            released["n_eligible"] += 1
            # 与 oo 一致：日期取湖面板，禁止用整段 bars 虚增 n_dates
            try:
                from core.research.feature_lake import load_stock_dates

                for day in load_stock_dates(tau_family, code) or []:
                    d = str(day or "")[:10]
                    if len(d) >= 10:
                        released["dates"].add(d)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "tc meta-hit load_stock_dates failed code=%s",
                    code,
                    exc_info=True,
                )
            it.pop("bars", None)
            it.pop("minute_bars", None)
        items = kept_items
        n_jobs = len(items)
        processed = int(released["hits"])

    def _tick() -> None:
        nonlocal processed
        processed += 1
        if not callable(progress_cb):
            return
        shown_total = n_all if drop_rows else n_jobs
        if (
            processed == 1
            or processed >= shown_total
            or processed % 2 == 0
            or processed % _TAU_POOL_BATCH == 0
        ):
            try:
                progress_cb(
                    processed,
                    max(1, shown_total),
                    f"ŷ_τc 面板 {processed}/{shown_total}",
                )
            except Exception:  # noqa: BLE001
                logger.debug("tau compact progress_cb failed", exc_info=True)

    def _account_release(item: Any, pack: Any) -> None:
        if not isinstance(item, dict):
            return
        code = str(item.get("code") or item.get("stock_code") or "").strip()
        n_bars = len(list(item.get("bars") or []))
        floor = _tau_bar_floor(
            min_history,
            include_alpha_tc=include_alpha_tc,
            include_alpha_th=include_alpha_th,
        )
        if n_bars < floor:
            released["n_skipped"] = int(released.get("n_skipped") or 0) + 1
            return
        rows = 0
        if isinstance(pack, tuple) and len(pack) >= 2:
            try:
                rows = int(getattr(pack[1], "shape", (0,))[0])
            except (AttributeError, IndexError, TypeError):
                rows = 0
        released["n_eligible"] = int(released.get("n_eligible") or 0) + 1
        if rows > 0:
            released["n_written"] = int(released.get("n_written") or 0) + 1
            return
        released["n_failed"] = int(released.get("n_failed") or 0) + 1
        failed = released.get("failed_codes")
        if isinstance(failed, list) and code and len(failed) < 8:
            failed.append(code)

    def _fold(
        pack: Optional[
            Tuple[str, np.ndarray, List[float], List[str], List[dict], List[dict]]
        ],
        item: Any = None,
    ) -> None:
        nonlocal n_stocks
        if drop_rows:
            _account_release(item, pack)
            if pack:
                _release_pack(released, pack)
            _tick()
            return
        if not pack:
            _tick()
            return
        code, arr, ys, dates, metas, slim = pack
        block.append_block(arr)
        slim_panels.append(
            {
                "code": code,
                "xs": slim,
                "ys": ys,
                "dates": dates,
                "metas": metas,
            }
        )
        n_stocks += 1
        _tick()

    def _job_kw() -> Dict[str, Any]:
        return {
            "use_minute": use_minute,
            "tau_hm": str(tau_hm),
            "grid": grid,
            "min_history": min_history,
            "include_alpha_tc": include_alpha_tc,
            "include_alpha_th": include_alpha_th,
            "cache_head": cache_head,
        }

    def _safe_tau_job(i: int):
        from core.research.incremental_panel import absorb_job_touch, drain_job_touch

        try:
            return _tau_stock_job(items[i], col_names, slim_keys, **_job_kw())
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, MaterializeRequired):
                raise
            it = items[i] if i < len(items) else None
            code = ""
            if isinstance(it, dict):
                code = str(it.get("code") or it.get("stock_code") or "")
            logger.debug("ŷ_τc 单票失败，已跳过 code=%s", code or i, exc_info=True)
            return None
        finally:
            absorb_job_touch(released, drain_job_touch())

    def _fold_one(pack, item: Any = None) -> None:
        try:
            _fold(pack, item)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, MaterializeRequired):
                raise
            logger.debug("ŷ_τc 单票折叠失败，已跳过", exc_info=True)

    def _apply_stale(stale: Any) -> None:
        try:
            from core.research.day_cube_gc import apply_deferred_stale

            apply_deferred_stale(stale if isinstance(stale, dict) else None)
        except Exception:  # noqa: BLE001
            logger.debug("tau compact apply stale failed", exc_info=True)

    def _run_serial(start: int, end: int) -> None:
        for i in range(start, end):
            _fold_one(_safe_tau_job(i), items[i])
            it = items[i]
            if isinstance(it, dict):
                it.pop("bars", None)
                it.pop("minute_bars", None)

    def _run_batch(start: int, end: int) -> None:
        if end <= start:
            return
        if n_workers <= 1 or (end - start) < 4:
            _run_serial(start, end)
            return
        from core.research.materialize.consumer import context_initargs, research_pool_init
        from core.research.materialize.pool import consume_process_batch

        results: List[Any] = [None] * (end - start)
        kw = _job_kw()
        col_l = list(col_names)
        slim_l = list(slim_keys)

        def _submit(j: int):
            i = start + j
            return pool.submit(
                _tau_stock_job_pooled,
                (items[i], col_l, slim_l, kw),
            )

        def _run_one(j: int):
            i = start + j
            pack = _safe_tau_job(i)
            return pack, {}

        def _on_done(j: int) -> None:
            # 完成序只记 stale。折行放到整批按下标，行序才跟股票列表一致。
            # 物化 release 立刻计数并丢掉矩阵，避免整池结果同时留在父进程。
            from core.research.incremental_panel import absorb_job_touch, peel_job_touch

            pack, stale = _split_pool_job_result(results[j])
            absorb_job_touch(released, peel_job_touch(stale))
            _apply_stale(stale)
            if not drop_rows:
                return
            it = items[start + j] if start + j < len(items) else None
            _fold_one(pack, it)
            results[j] = None
            if isinstance(it, dict):
                it.pop("bars", None)
                it.pop("minute_bars", None)

        def _label(j: int) -> str:
            it = items[start + j] if start + j < len(items) else None
            if isinstance(it, dict):
                return str(it.get("code") or it.get("stock_code") or (start + j))
            return str(start + j)

        from core.research.materialize.pool import current_shared_pool

        pool = current_shared_pool()
        own_pool = pool is None
        try:
            if own_pool:
                pool = ProcessPoolExecutor(
                    max_workers=n_workers,
                    initializer=research_pool_init,
                    initargs=context_initargs(),
                )
        except Exception:  # noqa: BLE001
            logger.exception("tau compact process pool unavailable; serial")
            _run_serial(start, end)
            return
        try:
            consume_process_batch(
                start=0,
                end=end - start,
                n_workers=n_workers,
                results=results,
                submit=_submit,
                run_one=_run_one,
                label=_label,
                on_done=_on_done,
            )
        finally:
            if own_pool and pool is not None:
                try:
                    pool.shutdown(wait=True, cancel_futures=True)
                except Exception:  # noqa: BLE001
                    logger.exception("tau compact pool shutdown failed")
        if not drop_rows:
            for j in range(end - start):
                pack, _stale = _split_pool_job_result(results[j])
                _fold_one(pack)
                it = items[start + j]
                if isinstance(it, dict):
                    it.pop("bars", None)
                    it.pop("minute_bars", None)

    if n_jobs:
        logger.info(
            "tau compact workers=%s stocks=%s batch=%s cache_head=%s",
            n_workers,
            n_jobs,
            _TAU_POOL_BATCH,
            str(cache_head or "tc"),
        )
        if callable(progress_cb):
            try:
                progress_cb(0, max(1, n_jobs), f"ŷ_τc 面板 0/{n_jobs}")
            except Exception:  # noqa: BLE001
                logger.debug("tau compact progress_cb failed", exc_info=True)
        start = 0
        # 物化开盘：一族一个进程池。分钟仍按批挂 5m，避免整池分钟线同时进内存。
        step = n_jobs if drop_rows else _TAU_POOL_BATCH
        while start < n_jobs:
            end = min(n_jobs, start + max(1, step))
            if use_minute:
                minute_attached += attach_minute_bars_slice(items, start, end)
            _run_batch(start, end)
            start = end

    if callable(progress_cb) and n_jobs:
        try:
            progress_cb(n_jobs, max(1, n_jobs), "ŷ_τc 截面广度…")
        except Exception:  # noqa: BLE001
            logger.debug("tau compact progress_cb failed", exc_info=True)

    if drop_rows:
        date_list = sorted(released.get("dates") or [])
        cols = int(released.get("n_cols") or 0) or len(col_names) or 1
        if isinstance(stats_out, dict):
            stats_out["release_rows"] = True
            stats_out["n_rows"] = int(released.get("n_rows") or 0)
            stats_out["n_cols"] = int(cols)
            stats_out["n_dates"] = len(date_list)
            stats_out["n_stocks"] = int(released.get("n_stocks") or 0)
            stats_out["hits"] = int(released.get("hits") or 0)
            stats_out["n_written"] = int(released.get("n_written") or 0)
            stats_out["n_eligible"] = int(released.get("n_eligible") or 0)
            stats_out["n_failed"] = int(released.get("n_failed") or 0)
            stats_out["n_skipped"] = int(released.get("n_skipped") or 0)
            stats_out["failed_codes"] = list(released.get("failed_codes") or [])
            stats_out["touched_dates"] = list(released.get("touched_dates") or [])
            stats_out["n_full_recompute"] = int(released.get("n_full_recompute") or 0)
            stats_out["tail_days"] = int(released.get("tail_days") or 0)
            stats_out["minute_attached"] = int(minute_attached)
        return (
            np.zeros((0, int(cols)), dtype=np.float64),
            list(col_names),
            [],
            date_list,
            [],
            int(released.get("n_stocks") or 0),
        )

    X, out_names, ys_out, dates_out, metas_out = _finish_breadth(
        block,
        slim_panels,
        gap_trigger_pct=gap_trigger_pct,
        slim_keys=slim_keys,
        head=head,
        n_stocks=n_stocks,
    )
    if isinstance(stats_out, dict):
        stats_out["minute_attached"] = int(minute_attached)
    return X, out_names, ys_out, dates_out, metas_out, n_stocks


def _dict_rows_to_matrix(
    rows: Sequence[dict], names: Sequence[str]
) -> np.ndarray:
    """把因子 dict 行折成 float64；调用方随后应丢弃 ``rows``。"""
    n = len(rows)
    p = len(names)
    out = np.full((n, p), np.nan, dtype=np.float64)
    if n <= 0 or p <= 0:
        return out
    index = {str(name): j for j, name in enumerate(names)}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        for key, val in row.items():
            j = index.get(str(key))
            if j is None or val is None or val == "":
                continue
            try:
                fv = float(val)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                out[i, j] = fv
    return out


def _assemble_tau_open_block(
    xs: Sequence[dict],
    col_names: Sequence[str],
    atc_out: Optional[Dict[str, Any]] = None,
) -> np.ndarray:
    """开盘 ŷ_τc：别名 stamp 后折矩阵。``atc_out`` 里的列直接写入，不再逐格抄 dict。"""
    from core.signal.factors.z_tc import stamp_z_tc_rows

    stamp_z_tc_rows(xs)
    block = _dict_rows_to_matrix(xs, col_names)
    packed = atc_out or {}
    cols = packed.get("cols")
    index = packed.get("index")
    if not cols or index is None:
        return block
    if len(index) != int(block.shape[0]):
        logger.warning(
            "tau open column index mismatch rows=%s index=%s",
            int(block.shape[0]),
            len(index),
        )
        return block
    idx = np.asarray(index, dtype=np.int64)
    use = idx >= 0
    if not np.any(use):
        return block
    name_at = {str(name): j for j, name in enumerate(col_names)}
    picked = idx[use]
    for key, col in cols:
        j = name_at.get(str(key))
        if j is None:
            continue
        values = np.asarray(col, dtype=np.float64)[picked]
        good = np.isfinite(values)
        if not np.any(good):
            continue
        rows = np.flatnonzero(use)[good]
        block[rows, j] = values[good]
    return block


def _resolve_tau_workers(n_jobs: int, workers: Optional[int]) -> int:
    """默认按核数，硬顶 8（``TAU_RIDGE_WORKERS`` 可降到 2）。

    ``collect_tau_compact`` / ``collect_tau_grid_panels`` 均走 ProcessPool。
    """
    from core.research.oo_model_compact import _WORKER_CAP, _default_worker_count

    if n_jobs <= 1:
        return 1
    if workers is None:
        if n_jobs < 4:
            return 1
        raw = os.environ.get("TAU_RIDGE_WORKERS", "").strip()
        if not raw:
            raw = os.environ.get("OO_RIDGE_WORKERS", "").strip()
        if raw:
            try:
                workers = int(raw)
            except (TypeError, ValueError):
                workers = _default_worker_count()
        else:
            workers = _default_worker_count()
    return min(max(1, int(workers)), n_jobs, _WORKER_CAP)


def named_columns(
    X: np.ndarray, names: Sequence[str], wanted: Sequence[str]
) -> Tuple[np.ndarray, List[str]]:
    """按名字取出列，得到一块连续 float64。缺列跳过。"""
    index = {str(n): i for i, n in enumerate(names)}
    cols: List[int] = []
    kept: List[str] = []
    for name in wanted:
        key = str(name)
        j = index.get(key)
        if j is None:
            continue
        cols.append(j)
        kept.append(key)
    if not cols:
        return np.zeros((int(X.shape[0]), 0), dtype=np.float64), []
    return np.ascontiguousarray(X[:, cols]), kept


def _finite_row_index(
    X: np.ndarray, row_idx: Optional[Sequence[int]]
) -> Optional[np.ndarray]:
    """训练行下标。``None`` 表示整表，调用方按列读，不再 ``X[idx]`` 复制全表。"""
    if row_idx is None:
        return None
    if isinstance(row_idx, np.ndarray) and row_idx.dtype == np.int64 and row_idx.ndim == 1:
        idx = row_idx
    else:
        idx = np.asarray(row_idx, dtype=np.int64).reshape(-1)
    if idx.size == 0:
        return idx
    n = int(X.shape[0])
    if (
        idx.size == n
        and int(idx[0]) == 0
        and int(idx[-1]) == n - 1
        and (n <= 1 or bool(np.all(np.diff(idx) == 1)))
    ):
        return None
    return idx


def _raw_keys_with_finite(
    X: np.ndarray,
    names: Sequence[str],
    row_idx: Optional[Sequence[int]],
    pred,
) -> List[str]:
    """按列看训练行里有没有有限值。一次只取一列，避免把整张训练矩阵再拷一份。"""
    if X.size == 0 or X.shape[0] == 0:
        return []
    idx = _finite_row_index(X, row_idx)
    if idx is not None and idx.size == 0:
        return []
    out: List[str] = []
    for j, name in enumerate(names):
        key = str(name)
        if not pred(key):
            continue
        col = X[:, j] if idx is None else X[idx, j]
        if np.isfinite(col).any():
            out.append(key)
    return out


def raw_aoo_finite(
    X: np.ndarray,
    names: Sequence[str],
    row_idx: Optional[Sequence[int]] = None,
) -> List[str]:
    """训练行（或全表）上至少有一个有限值的 ``raw_aoo_*``，按列序。"""
    from core.signal.factors.alpha_oo import is_alpha_oo_raw_key

    return _raw_keys_with_finite(X, names, row_idx, is_alpha_oo_raw_key)


def raw_atc_finite(
    X: np.ndarray,
    names: Sequence[str],
    row_idx: Optional[Sequence[int]] = None,
) -> List[str]:
    """训练行（或全表）上至少有一个有限值的 ``raw_atc_*``，按列序。"""
    from core.signal.factors.alpha_tc import is_alpha_tc_raw_key

    return _raw_keys_with_finite(X, names, row_idx, is_alpha_tc_raw_key)


def finite_name_set(X: np.ndarray, names: Sequence[str]) -> set:
    present = set()
    if X.size == 0 or X.shape[0] == 0:
        return present
    finite = np.isfinite(X)
    for j, name in enumerate(names):
        if bool(finite[:, j].any()):
            present.add(str(name))
    return present


def fill_rates_from_matrix(
    X: np.ndarray, names: Sequence[str], keys: Sequence[str]
) -> Dict[str, Any]:
    """与 ``feature_fill_rates`` 相同结构：有限值视为已填。"""
    n = int(X.shape[0]) if X.ndim == 2 else 0
    index = {str(name): i for i, name in enumerate(names)}
    finite = np.isfinite(X) if n and X.ndim == 2 else None
    out: Dict[str, Any] = {"n": n, "keys": {}}
    for key in keys:
        j = index.get(str(key))
        filled = int(finite[:, j].sum()) if finite is not None and j is not None else 0
        out["keys"][str(key)] = {
            "filled": filled,
            "rate": round(filled / float(n), 4) if n else None,
        }
    return out


def _ridge_solve_np(
    design: np.ndarray,
    y: np.ndarray,
    ridge_lambda: float,
) -> Optional[np.ndarray]:
    """Ridge QR（截距列不惩罚）。"""
    from core.research.factor_ols_fit import _qr_solve_np, clamp_ridge_lambda

    lam = clamp_ridge_lambda(ridge_lambda, 0.0)
    m = int(design.shape[1])
    xs: List[np.ndarray] = [design]
    ys: List[np.ndarray] = [np.asarray(y, dtype=np.float64)]
    if lam > 0 and m > 1:
        extra = np.zeros((m - 1, m), dtype=np.float64)
        extra[:, 1:] = np.eye(m - 1, dtype=np.float64) * math.sqrt(lam)
        xs.append(extra)
        ys.append(np.zeros(m - 1, dtype=np.float64))
    if len(xs) == 1:
        return _qr_solve_np(xs[0], ys[0])
    return _qr_solve_np(np.vstack(xs), np.concatenate(ys))



def _prepare_complete_matrix(
    X: np.ndarray,
    y: np.ndarray,
    names: Sequence[str],
    *,
    min_samples_over_p: int = 3,
    eps: float = 1e-6,
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], List[str], List[str], Dict[str, Any]]:
    """与 ``_prepare_complete_panel`` 同一套剔除：稀疏、常数、覆盖。

    一列至少盖住训练行的 1/4；交集仍不到 1/4 时，继续丢掉最空的列。
    """
    n_raw = int(y.shape[0])
    meta: Dict[str, Any] = {
        "raw_sample_count": n_raw,
        "dropped_sparse": [],
        "dropped_constant": [],
        "dropped_for_coverage": [],
        "dropped_sum_identity": [],
    }
    if n_raw < 4 or X.shape[1] == 0:
        return None, None, [], list(names), meta

    finite = np.isfinite(X)
    y_finite = np.isfinite(np.asarray(y, dtype=np.float64))
    from core.research.factor_ols_fit import complete_panel_min_obs, complete_panel_min_rows

    min_obs = complete_panel_min_obs(n_raw)
    from core.signal.factors.sum_identity import (
        drop_redundant_sum_share_names,
        prep_meta_excluded,
    )

    name_list = [str(n) for n in names]
    kept_names, dropped_id = drop_redundant_sum_share_names(name_list)
    meta["dropped_sum_identity"] = list(dropped_id)
    index = {n: i for i, n in enumerate(name_list)}
    candidates: List[str] = []
    for name in kept_names:
        j = index[name]
        n_obs = int(finite[:, j].sum())
        if n_obs < min_obs:
            meta["dropped_sparse"].append(name)
            continue
        col = X[finite[:, j], j]
        if float(col.max() - col.min()) <= eps:
            meta["dropped_constant"].append(name)
            continue
        candidates.append(name)

    if not candidates:
        return None, None, [], list(names), meta

    active = list(candidates)
    while active:
        cols = [index[n] for n in active]
        mask = finite[:, cols].all(axis=1) & y_finite
        rows_idx = np.flatnonzero(mask)
        n = int(rows_idx.size)
        p = len(active)
        if n < complete_panel_min_rows(n_raw, p, min_samples_over_p):
            miss = sorted(
                (int((~finite[:, index[name]]).sum()), name) for name in active
            )
            drop = miss[-1][1]
            active.remove(drop)
            meta["dropped_for_coverage"].append(drop)
            continue

        kept: List[str] = []
        for name in active:
            vals = X[rows_idx, index[name]]
            if float(vals.max() - vals.min()) <= eps:
                meta["dropped_constant"].append(name)
                continue
            kept.append(name)
        if len(kept) < len(active):
            active = kept
            if not active:
                break
            continue

        excluded = prep_meta_excluded(meta)
        meta["complete_row_indices"] = [int(i) for i in rows_idx]
        meta["complete_sample_count"] = n
        meta["active_feature_count"] = len(active)
        x_c = np.ascontiguousarray(X[rows_idx][:, [index[n] for n in active]])
        y_c = np.ascontiguousarray(y[rows_idx])
        return x_c, y_c, active, excluded, meta

    return None, None, [], prep_meta_excluded(meta), meta


def fit_keepall_ridge_matrix(
    X: np.ndarray,
    y: Sequence[float],
    names: Sequence[str],
    *,
    ridge_lambda: float = 1.0,
    sample_weights: Optional[Sequence[float]] = None,
    feature_zscore: bool = True,
    row_dates: Optional[Sequence[str]] = None,
    cross_section_zscore: bool = True,
) -> Dict[str, Any]:
    """keep-all、标准化、可选 √w。系数四舍五入口径与 dict OLS 相同。

    ``cross_section_zscore=True``（且提供 ``row_dates``）：按日截面 z。
    ``False``：调用方已预 z（或单测矩阵），不再二次截面；非产品全局 μ/σ 路径。
    """
    from core.signal.factors.alpha_oo import (
        ALPHA_OO_FACTOR_KEY,
        is_alpha_oo_raw_key,
    )

    y_arr = np.asarray(y, dtype=np.float64)
    x_arr = np.asarray(X, dtype=np.float64)
    feat_names = [str(n) for n in names]
    if any(is_alpha_oo_raw_key(n) for n in feat_names):
        feat_names = [n for n in feat_names if n != ALPHA_OO_FACTOR_KEY]
        if x_arr.ndim == 2 and x_arr.shape[1] != len(feat_names):
            src_index = {str(n): i for i, n in enumerate(names)}
            cols = [src_index[n] for n in feat_names if n in src_index]
            x_arr = x_arr[:, cols] if cols else np.zeros((x_arr.shape[0], 0))
            feat_names = [n for n in feat_names if n in src_index]
    if x_arr.ndim != 2 or y_arr.ndim != 1 or x_arr.shape[0] != y_arr.shape[0]:
        return {"success": False, "error": "面板形状与标签不一致"}
    if x_arr.shape[1] != len(feat_names):
        return {"success": False, "error": "列名与矩阵宽度不一致"}

    x_c, y_c, active, excluded, prep_meta = _prepare_complete_matrix(
        x_arr,
        y_arr,
        feat_names,
    )
    row_weights = None
    idxs = prep_meta.get("complete_row_indices") or []
    if (
        sample_weights is not None
        and x_c is not None
        and len(sample_weights) == int(y_arr.shape[0])
        and len(idxs) == int(x_c.shape[0])
    ):
        row_weights = []
        for i in idxs:
            try:
                w = float(sample_weights[int(i)])
            except (TypeError, ValueError, IndexError):
                w = 1.0
            if not math.isfinite(w) or w <= 0:
                w = 1e-6
            row_weights.append(float(w))
        row_weights = np.asarray(row_weights, dtype=np.float64)

    z_means: Dict[str, float] = {}
    z_stds: Dict[str, float] = {}
    zscore_scope = ""
    beta = None
    if x_c is not None and y_c is not None and active:
        x_fit = x_c
        from core.research.feature_standardize import dates_for_complete_rows

        dates_c = (
            dates_for_complete_rows(row_dates, idxs if isinstance(idxs, list) else [])
            if cross_section_zscore
            else None
        )
        if (
            feature_zscore
            and cross_section_zscore
            and dates_c is not None
            and len(dates_c) == int(x_fit.shape[0])
        ):
            from core.research.materialize.cube_z import (
                align_fit_rows_to_l2,
                cs_z_matrix_prefer_cube,
            )

            x_fit, y_c, dates_c, _mask = align_fit_rows_to_l2(
                x_fit, y_c, dates_c, clock="open"
            )
            if row_weights is not None and _mask is not None and not bool(_mask.all()):
                row_weights = np.asarray(row_weights, dtype=np.float64)[_mask]
            x_fit = cs_z_matrix_prefer_cube(x_fit, active, dates_c)
            zscore_scope = "cross_section"
        elif feature_zscore:
            eps2 = 1e-12
            means = x_fit.mean(axis=0)
            var = np.mean((x_fit - means) ** 2, axis=0)
            stds = np.sqrt(np.maximum(var, 0.0))
            stds = np.where(var > eps2, stds, 1.0)
            x_fit = (x_fit - means) / stds
            for i, name in enumerate(active):
                z_means[name] = float(means[i])
                z_stds[name] = float(stds[i])
        n = int(x_fit.shape[0])
        p = len(active)
        if n >= max(4, p + 3):
            design = np.column_stack(
                [np.ones(n, dtype=np.float64), np.asarray(x_fit, dtype=np.float64)]
            )
            y_fit = np.asarray(y_c, dtype=np.float64)
            if row_weights is not None:
                sw = np.sqrt(row_weights)
                design_w = design * sw[:, None]
                y_w = y_fit * sw
                beta = _ridge_solve_np(design_w, y_w, ridge_lambda)
            else:
                beta = _ridge_solve_np(design, y_fit, ridge_lambda)
            if beta is not None:
                y_mean = float(y_fit.mean())
                ss_tot = float(np.sum((y_fit - y_mean) ** 2))
                pred = design @ beta
                ss_res = float(np.sum((y_fit - pred) ** 2))
                r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else None
                coef_map: Dict[str, Optional[float]] = {
                    name: round(float(beta[i + 1]), 6) for i, name in enumerate(active)
                }
                from core.signal.factors.sum_identity import omit_redundant_from_coef_map
                from core.research.factor_ols_fit import clamp_ridge_lambda

                lam = clamp_ridge_lambda(ridge_lambda, 0.0)
                note_bits = [
                    (
                        "float64 面板 Ridge；系数基于当天截面 z-score。"
                        if zscore_scope == "cross_section"
                        else "float64 面板 Ridge；系数基于样本内 z-score。"
                    )
                ]
                if row_weights is not None:
                    note_bits.append(" 已按 sample_weights 做加权 OLS（√w 变换）。")
                out = {
                    "success": True,
                    "intercept": round(float(beta[0]), 6),
                    "coefficients": omit_redundant_from_coef_map(coef_map, excluded),
                    "active_features": list(active),
                    "excluded_features": list(excluded),
                    "zscore_means": {k: round(v, 4) for k, v in z_means.items()},
                    "zscore_stds": {k: round(v, 4) for k, v in z_stds.items()},
                    "zscore_scope": zscore_scope,
                    "feature_zscore": bool(feature_zscore),
                    "sample_count": n,
                    "n_obs": n,
                    "r_squared": round(r2, 4) if r2 is not None else None,
                    "ridge_lambda": lam,
                    "solver": "ridge" if lam > 0 else "qr",
                    "collinearity_policy": "keep_all",
                    "weighted_ols": bool(row_weights is not None),
                    "prep_meta": prep_meta,
                    "note": "".join(note_bits),
                }
                return out
    return {
        "success": False,
        "error": "样本不足或矩阵奇异，无法拟合 OLS",
        "sample_count": int(prep_meta.get("raw_sample_count") or y_arr.shape[0]),
        "excluded_features": excluded,
        "prep_meta": prep_meta,
        "feature_zscore": bool(feature_zscore),
    }


def predict_ridge_matrix(
    fit: Dict[str, Any],
    X: np.ndarray,
    names: Sequence[str],
    row_dates: Optional[Sequence[str]] = None,
) -> List[Optional[float]]:
    """缺测按训练均值填成 z=0。截面模型改为按 ``row_dates`` 当天标准化后再打分。"""
    coefs = fit.get("coefficients") or {}
    intercept = float(fit.get("intercept") or 0.0)
    means = fit.get("zscore_means") or fit.get("z_means") or {}
    stds = fit.get("zscore_stds") or fit.get("z_stds") or {}
    from core.research.feature_standardize import is_cross_section_zscore

    x_arr = np.asarray(X, dtype=np.float64)
    if (
        row_dates is not None
        and is_cross_section_zscore(fit)
        and x_arr.ndim == 2
        and len(row_dates) == int(x_arr.shape[0])
    ):
        name_list = [str(n) for n in names]
        from core.research.materialize.cube_z import cs_z_kept_rows

        # 缺日的行保持非有限，后面记成 None。整段都没有立方才 MaterializeRequired。
        z, keep = cs_z_kept_rows(x_arr, name_list, row_dates)
        if int(np.asarray(keep).size) == int(x_arr.shape[0]):
            x_arr = z
        else:
            scored = np.full(x_arr.shape, np.nan, dtype=np.float64)
            if int(np.asarray(keep).size):
                scored[np.asarray(keep, dtype=np.int64)] = np.asarray(z, dtype=np.float64)
            x_arr = scored
        means = {}
        stds = {}
    from core.signal.factors.sum_identity import filter_predict_active_names

    active = filter_predict_active_names(
        fit.get("active_features") or list(coefs.keys()),
        coefs,
    )
    if x_arr.ndim != 2 or x_arr.shape[0] == 0 or not active:
        return []
    index = {str(n): i for i, n in enumerate(names)}
    impute = bool(means)
    out: List[Optional[float]] = []
    for i in range(int(x_arr.shape[0])):
        pred = intercept
        ok = True
        for name in active:
            j = index.get(str(name))
            raw = float(x_arr[i, j]) if j is not None else float("nan")
            if j is None or not math.isfinite(raw):
                if not impute:
                    ok = False
                    break
                z = 0.0
            else:
                mu = float(means.get(name, 0.0)) if means else 0.0
                sd = float(stds.get(name, 1.0)) if stds else 1.0
                if sd < 1e-9:
                    sd = 1.0
                z = (raw - mu) / sd if means else raw
            pred += float(coefs.get(name) or 0.0) * z
        out.append(round(pred, 6) if ok else None)
    return out
