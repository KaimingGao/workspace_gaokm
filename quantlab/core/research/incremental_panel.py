"""面板尾窗 / 历史前缀增量：末根变化修尾；更长 lookback 只补更早日期。

典型路径：日线 topup 只追加 1 日 → stem_fp 不变 → 只重算尾部决策日。
短窗湖 + 更长 bars 且旧窗是新 bars 的后缀 → 只重算更早决策日并 merge。
中间复权改写会使 stem miss → 全量重算（与 invalidate_l1 一致）。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# 尾窗决策日重算上界（α_oo/α_τc 窗 + 余量）
DEFAULT_TAIL_PAD = 80
# 本地仓比 L1 多出来的尾部交易日。再多就当成日线已改写，不再当成「只追加了几天」。
_LAKE_STORE_AHEAD_MAX = 16

# 进程内短窗切长窗：同 code×limit 的离线日线只拉一次
_offline_bars_local = threading.local()


def stem_bars_fingerprint(bars: Sequence[dict]) -> str:
    """去掉最后一根后的 bars 指纹；长度 ≤1 时为 empty stem。"""
    from core.research.panel_fingerprint import bars_fingerprint

    seq = [b for b in (bars or []) if isinstance(b, dict)]
    if len(seq) <= 1:
        return bars_fingerprint([])
    return bars_fingerprint(seq[:-1])


def _bars_on_or_before(bars: Sequence[dict], end: str) -> List[dict]:
    """只留日期不晚于 ``end`` 的 K 线（保序）。``end`` 空则原样返回。"""
    day = str(end or "")[:10]
    if len(day) < 10:
        return [b for b in (bars or []) if isinstance(b, dict)]
    out: List[dict] = []
    for b in bars or []:
        if not isinstance(b, dict):
            continue
        d = str(b.get("date") or b.get("trade_date") or "")[:10]
        if len(d) >= 10 and d <= day:
            out.append(b)
    return out


def bar_end_date(bars: Sequence[dict]) -> str:
    seq = [b for b in (bars or []) if isinstance(b, dict)]
    if not seq:
        return ""
    return str(seq[-1].get("date") or seq[-1].get("trade_date") or "")[:10]


def load_l1_any(family: str, code: str) -> Optional[Dict[str, Any]]:
    """忽略 fingerprint，读 L1 整票（含 ``_meta`` 的 stem_fp / bars_fp）。"""
    try:
        from core.research.feature_lake import enabled, load_stock_panel

        if not enabled() or not code or not family:
            return None
        pack = load_stock_panel(family, code, fingerprint=None)
        if pack is None or pack.get("X") is None:
            return None
        return pack
    except Exception:  # noqa: BLE001
        logger.debug("load_l1_any failed code=%s family=%s", code, family, exc_info=True)
        return None


def tail_append_days(
    bars: Sequence[dict],
    meta: Optional[Dict[str, Any]],
    *,
    max_new: int = 16,
) -> Optional[int]:
    """若新 bars 相对旧全量只是尾部追加（或仅改末根），返回新增根数（改末根=0）。

    多日 topup：``bars_fingerprint(bars[:-k]) == meta.bars_fp`` 时返回 k。
    找不到则 None（需全量重算）。
    """
    if not isinstance(meta, dict):
        return None
    from core.research.panel_fingerprint import bars_fingerprint

    old_full = str(meta.get("bars_fp") or "")
    old_stem = str(meta.get("stem_fp") or "")
    seq = [b for b in (bars or []) if isinstance(b, dict)]
    if not seq:
        return None
    # 同长度：只改末根
    if old_stem and stem_bars_fingerprint(seq) == old_stem:
        return 0
    if not old_full:
        return None
    # 追加 k 根：prefix = bars[:-k] 等于旧全量
    limit = min(max(1, int(max_new)), max(0, len(seq) - 1))
    for k in range(1, limit + 1):
        prefix = seq[:-k]
        if not prefix:
            break
        if bars_fingerprint(prefix) == old_full:
            return k
    return None


def tail_keep_dates(
    old_dates: Sequence[str],
    bars: Sequence[dict],
    *,
    pad: int = DEFAULT_TAIL_PAD,
    overlap: Optional[int] = None,
) -> List[str]:
    """增量重算的决策日集合。

    ``overlap`` 给定时只含旧面板末尾 ``overlap`` 个决策日和更新的 bar。
    标签要用下一根开盘时，overlap 取 horizon。未给时沿用 pad：从旧末日往前 pad 根。
    """
    old_last = str(old_dates[-1])[:10] if old_dates else ""
    bar_dates = [
        str(b.get("date") or b.get("trade_date") or "")[:10]
        for b in (bars or [])
        if isinstance(b, dict)
    ]
    bar_dates = [d for d in bar_dates if len(d) >= 10]
    if not bar_dates:
        return []
    if old_last and old_last in bar_dates:
        idx = bar_dates.index(old_last)
    else:
        idx = None
    if overlap is not None:
        back = max(0, int(overlap))
        if idx is None:
            start = max(0, len(bar_dates) - max(back, 1))
        elif back <= 0:
            start = idx + 1
        else:
            start = max(0, idx - (back - 1))
        return list(dict.fromkeys(bar_dates[start:]))
    # 从旧末日往前数 pad 个交易日作为起点（没有旧末日则整段）
    if idx is not None:
        start = max(0, idx - max(1, int(pad)))
    else:
        start = max(0, len(bar_dates) - max(1, int(pad)))
    return list(dict.fromkeys(bar_dates[start:]))


_JOB_TOUCH: Dict[str, Any] = {"dates": [], "full": 0, "tail": 0}


def note_tail_dates(dates: Sequence[str]) -> None:
    """本票只重算了这些决策日。后写的全量记录会盖掉它。"""
    days = [str(d)[:10] for d in (dates or []) if len(str(d or "")[:10]) >= 10]
    _JOB_TOUCH["dates"] = list(dict.fromkeys(days))
    _JOB_TOUCH["full"] = 0
    _JOB_TOUCH["tail"] = len(_JOB_TOUCH["dates"])


def note_full_dates(dates: Sequence[str]) -> None:
    """本票整段重写。立方要跟着这些决策日重建。"""
    days = [str(d)[:10] for d in (dates or []) if len(str(d or "")[:10]) >= 10]
    _JOB_TOUCH["dates"] = list(dict.fromkeys(days))
    _JOB_TOUCH["full"] = 1
    _JOB_TOUCH["tail"] = 0


def drain_job_touch() -> Dict[str, Any]:
    """取出本进程这一票的重算范围，并清空。"""
    out = {
        "touched_dates": list(_JOB_TOUCH.get("dates") or []),
        "full_recompute": int(_JOB_TOUCH.get("full") or 0),
        "tail_days": int(_JOB_TOUCH.get("tail") or 0),
    }
    _JOB_TOUCH["dates"] = []
    _JOB_TOUCH["full"] = 0
    _JOB_TOUCH["tail"] = 0
    return out


def peel_job_touch(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """从工人带回的字典里拆出重算范围，留下给 stale 的键。"""
    if not isinstance(payload, dict):
        return {"touched_dates": [], "full_recompute": 0, "tail_days": 0}
    return {
        "touched_dates": list(payload.pop("touched_dates", []) or []),
        "full_recompute": int(payload.pop("full_recompute", 0) or 0),
        "tail_days": int(payload.pop("tail_days", 0) or 0),
    }


def absorb_job_touch(bucket: Dict[str, Any], info: Optional[Dict[str, Any]]) -> None:
    """把一票的重算日并进族统计。"""
    if not isinstance(bucket, dict) or not isinstance(info, dict):
        return
    found = bucket.setdefault("touched_dates", [])
    if not isinstance(found, list):
        found = []
        bucket["touched_dates"] = found
    seen = bucket.get("_touch_seen")
    if not isinstance(seen, set):
        seen = {str(d)[:10] for d in found if len(str(d or "")[:10]) >= 10}
        bucket["_touch_seen"] = seen
    for raw in info.get("touched_dates") or []:
        day = str(raw or "")[:10]
        if len(day) >= 10 and day not in seen:
            seen.add(day)
            found.append(day)
    if int(info.get("full_recompute") or 0):
        bucket["n_full_recompute"] = int(bucket.get("n_full_recompute") or 0) + 1
    tail = int(info.get("tail_days") or 0)
    if tail > int(bucket.get("tail_days") or 0):
        bucket["tail_days"] = tail


def merge_matrix_rows(
    old_X: np.ndarray,
    old_y: np.ndarray,
    old_dates: Sequence[str],
    old_names: Sequence[str],
    new_X: np.ndarray,
    new_y: np.ndarray,
    new_dates: Sequence[str],
    new_names: Sequence[str],
    *,
    keep_from: str = "",
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]]:
    """按日 merge：新块覆盖旧行。

    ``keep_from`` 非空时只保留 ``date < keep_from`` 的旧行（尾窗追加）；
    为空则旧行全留，再被新块按日覆盖（历史前缀扩展）。
    """
    cut = str(keep_from or "")[:10]
    name_list = [str(n) for n in new_names] if new_names else [str(n) for n in old_names]
    old_name_list = [str(n) for n in old_names]

    def _align(X: np.ndarray, names_src: Sequence[str]) -> np.ndarray:
        x = np.asarray(X, dtype=np.float64)
        if list(names_src) == name_list:
            return x
        out = np.full((x.shape[0], len(name_list)), np.nan, dtype=np.float64)
        idx = {n: i for i, n in enumerate(names_src)}
        for j, n in enumerate(name_list):
            i = idx.get(n)
            if i is not None and i < x.shape[1]:
                out[:, j] = x[:, i]
        return out

    by_x: Dict[str, np.ndarray] = {}
    by_y: Dict[str, float] = {}
    ox = _align(old_X, old_name_list)
    for i, d in enumerate(old_dates):
        ds = str(d)[:10]
        if cut and ds >= cut:
            continue
        if i < ox.shape[0]:
            by_x[ds] = ox[i]
            by_y[ds] = float(np.asarray(old_y)[i])
    nx = _align(new_X, new_names)
    for i, d in enumerate(new_dates):
        ds = str(d)[:10]
        if i < nx.shape[0]:
            by_x[ds] = nx[i]
            by_y[ds] = float(np.asarray(new_y)[i])
    ordered = sorted(by_x.keys())
    if not ordered:
        return (
            np.zeros((0, len(name_list)), dtype=np.float64),
            np.zeros((0,), dtype=np.float64),
            name_list,
            [],
        )
    X_m = np.vstack([by_x[d] for d in ordered])
    y_m = np.asarray([by_y[d] for d in ordered], dtype=np.float64)
    return X_m, y_m, name_list, ordered


def history_extend_prefix_bars(
    bars: Sequence[dict],
    meta: Optional[Dict[str, Any]],
) -> Optional[int]:
    """旧 ``bars_fp`` 是新 bars 的真后缀时，返回前面多出的根数；否则 None。"""
    if not isinstance(meta, dict):
        return None
    old_full = str(meta.get("bars_fp") or "")
    if not old_full:
        return None
    end = str(meta.get("end_date") or "")[:10]
    if end and bar_end_date(bars) != end:
        return None
    hints: List[int] = []
    try:
        n_bars = int(meta.get("n_bars") or 0)
    except (TypeError, ValueError):
        n_bars = 0
    if n_bars > 0:
        hints.append(n_bars)
        for pad in (1, 2, 5, 10, 20, 40, 61, 80, 100, 120):
            hints.append(n_bars + pad)
    from core.research.panel_fingerprint import find_bars_suffix_start

    return find_bars_suffix_start(bars, old_full, hint_lens=hints)


def history_keep_dates(
    old_dates: Sequence[str],
    bars: Sequence[dict],
    *,
    pad: int = DEFAULT_TAIL_PAD,
) -> List[str]:
    """历史扩展要重算的决策日：新前缀 + 切入旧窗的 pad 根。"""
    old_first = str(old_dates[0])[:10] if old_dates else ""
    bar_dates = [
        str(b.get("date") or b.get("trade_date") or "")[:10]
        for b in (bars or [])
        if isinstance(b, dict)
    ]
    bar_dates = [d for d in bar_dates if len(d) >= 10]
    if not bar_dates:
        return []
    if old_first and old_first in bar_dates:
        idx = bar_dates.index(old_first)
        end = min(len(bar_dates), idx + max(1, int(pad)) + 1)
        return list(dict.fromkeys(bar_dates[:end]))
    return list(dict.fromkeys(bar_dates))


def lake_row_covers_bar_end(
    dates: Sequence[str],
    bars: Sequence[dict],
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """末根决策日已在面板里，或本次写穿已对这批 bars 打过分。

    ``stem_extra_meta(..., panel_dates=)`` 才会写入 ``panel_end`` + ``scored_through``。
    仅有 ``end_date``/旧 ``scored_through``、无 ``panel_end`` 的 meta 不命中，
    避免「没跑 collect 却标已覆盖」。
    """
    end = bar_end_date(bars)
    if len(end) < 10:
        return True
    for raw in dates or []:
        if str(raw)[:10] == end:
            return True
    meta_d = meta if isinstance(meta, dict) else {}
    if "panel_end" not in meta_d:
        return False
    return str(meta_d.get("scored_through") or "")[:10] == end


def meta_covers_bars(
    family: str,
    code: str,
    fingerprint: str,
    bars: Sequence[dict],
) -> Optional[Dict[str, int]]:
    """meta 里的指纹和价量指纹都盖住这批日线时，返回行数和列数。

    不打开 npz。对不上、npz 不在、或缺 ``scored_through`` 时返回 None，调用方再进子进程。
    读 meta 失败也返回 None，不让一只股票的坏文件打断整池。
    """
    try:
        from core.research.feature_lake import panel_npz_exists, read_stock_meta

        if not panel_npz_exists(family, code):
            return None
        meta = read_stock_meta(family, code)
        if not isinstance(meta, dict):
            return None
        if str(meta.get("fingerprint") or "") != str(fingerprint or ""):
            return None
        want_bars = str(stem_extra_meta(bars).get("bars_fp") or "")
        if not want_bars or str(meta.get("bars_fp") or "") != want_bars:
            return None
        if not lake_row_covers_bar_end([], bars, meta):
            return None
        rows = int(meta.get("n_rows") or 0)
        cols = int(meta.get("n_cols") or 0)
    except Exception:  # noqa: BLE001
        logger.debug(
            "meta cover check failed family=%s code=%s",
            family,
            code,
            exc_info=True,
        )
        return None
    if rows <= 0 or cols <= 0:
        return None
    return {"n_rows": rows, "n_cols": cols}


def stem_extra_meta(
    bars: Sequence[dict],
    panel_dates: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """写入 bars_fp / stem_fp / end_date / n_bars；有面板时再写 scored_through。

    传 ``panel_dates``（含空列表）表示已对这批 bars 跑过 collect/写穿：
    ``panel_end``=面板最大决策日，``scored_through``=bar 末日（末根无行也不再空转）。
    未传时不写这两项，读侧不得把 bar 末日当成已覆盖。
    """
    from core.research.panel_fingerprint import bars_fingerprint

    seq = [b for b in (bars or []) if isinstance(b, dict)]
    end = bar_end_date(seq)
    out: Dict[str, Any] = {
        "bars_fp": bars_fingerprint(seq),
        "stem_fp": stem_bars_fingerprint(seq),
        "end_date": end,
        "n_bars": int(len(seq)),
    }
    if panel_dates is not None:
        panel_end = ""
        for raw in panel_dates or []:
            day = str(raw or "")[:10]
            if len(day) >= 10 and day >= panel_end:
                panel_end = day
        # 零行面板不写 scored_through，避免只靠 n_rows 兜底
        if panel_end:
            out["panel_end"] = panel_end
            out["scored_through"] = end
        else:
            out["panel_end"] = ""
    return out


def _offline_daily_bars(code: str, limit: int) -> List[dict]:
    """只读本地日线，供短窗相对长窗 L1 的后缀校验。同线程按 code×limit 缓存。"""
    need = max(2, int(limit or 2))
    key = (str(code or "").strip(), need)
    if not key[0]:
        return []
    cache = getattr(_offline_bars_local, "by_key", None)
    if cache is None:
        cache = {}
        _offline_bars_local.by_key = cache
    hit = cache.get(key)
    if hit is not None:
        return list(hit)
    try:
        from core.data.service import get_research_service

        bars, _ = get_research_service().bars_and_source(
            key[0],
            limit=need,
            offline_ok=True,
            offline_only=True,
        )
    except Exception:  # noqa: BLE001
        logger.debug("offline daily bars failed code=%s", code, exc_info=True)
        cache[key] = []
        return []
    out = [dict(b) for b in (bars or []) if isinstance(b, dict)]
    cache[key] = out
    return list(out)


def _align_matrix_names(
    x: np.ndarray,
    got_names: Sequence[str],
    want_names: Sequence[str],
) -> Optional[np.ndarray]:
    """把湖矩阵列对齐到当前面板列名；缺列则失败。"""
    got = [str(n) for n in got_names]
    want = [str(n) for n in want_names]
    if not want:
        return np.asarray(x, dtype=np.float64)
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != len(got):
        return None
    if got == want:
        return arr
    idx = {n: i for i, n in enumerate(got)}
    if any(n not in idx for n in want):
        return None
    return arr[:, [idx[n] for n in want]]


def _series_matching_bars_fp(
    seq: Sequence[dict],
    target: str,
    *,
    n_hint: int,
    min_len: int,
) -> List[dict]:
    """``seq`` 本身、其长度为 ``n_hint`` 的后缀、或更早的真后缀，命中 ``target`` 则返回那段。"""
    from core.research.panel_fingerprint import bars_fingerprint, find_bars_suffix_start

    if len(seq) < min_len:
        return []
    if bars_fingerprint(seq) == target:
        return list(seq)
    if n_hint >= min_len and len(seq) >= n_hint:
        tail = list(seq[-n_hint:])
        if bars_fingerprint(tail) == target:
            return tail
    start = find_bars_suffix_start(
        seq,
        target,
        hint_lens=[n_hint] if n_hint >= min_len else None,
    )
    if start is not None and start > 0:
        got = list(seq[start:])
        if len(got) >= min_len and bars_fingerprint(got) == target:
            return got
    return []


def _resolve_lake_bar_series(
    code: str,
    stored_bars_fp: str,
    *,
    n_hint: int,
    min_len: int,
) -> List[dict]:
    """从本地仓还原写入 L1 时的日线序列。

    仓可以比湖更长：前面多出来的历史，或湖末日之后新刷进来的交易日
    （最多 ``_LAKE_STORE_AHEAD_MAX`` 根）。中间被改写则对不上。
    """
    target = str(stored_bars_fp or "").strip()
    if not target or min_len < 2:
        return []
    try:
        from core.data.policy import BARS_DAILY_LOOKBACK
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        floor = int(BARS_DAILY_LOOKBACK) + int(ALPHA_OO_PANEL_WINDOW)
    except Exception:  # noqa: BLE001
        floor = max(1062, min_len + 62)
    limits: List[int] = []
    ahead = int(n_hint) + int(_LAKE_STORE_AHEAD_MAX) if int(n_hint) > 0 else 0
    for raw in (n_hint, ahead, floor, min_len + 62, min_len + 400, min_len * 2):
        try:
            n = int(raw or 0)
        except (TypeError, ValueError):
            continue
        if n >= min_len:
            limits.append(n)
    seen = set()
    ordered: List[int] = []
    for n in limits:
        if n not in seen:
            seen.add(n)
            ordered.append(n)
    for lim in ordered:
        full = _offline_daily_bars(code, lim)
        if len(full) < min_len:
            continue
        hit = _series_matching_bars_fp(
            full, target, n_hint=n_hint, min_len=min_len
        )
        if hit:
            return hit
        # 只去掉尾部新日再对整段和 n_hint 后缀。这里不做全后缀扫描，
        # 避免每只票把 O(n²) 的查找乘上十几次。
        from core.research.panel_fingerprint import bars_fingerprint

        for extra in range(1, int(_LAKE_STORE_AHEAD_MAX) + 1):
            if len(full) - extra < min_len:
                break
            stem = full[:-extra]
            if bars_fingerprint(stem) == target:
                return list(stem)
            if n_hint >= min_len and len(stem) >= n_hint:
                tail = list(stem[-n_hint:])
                if bars_fingerprint(tail) == target:
                    return tail
    return []


def _fixed_window_tail_append_days(
    code: str,
    bars: Sequence[dict],
    meta: Optional[Dict[str, Any]],
    *,
    max_new: int = 16,
) -> Optional[int]:
    """固定长度滚动窗头部丢 k 根、尾部新增 k 根时返回 ``k``。

    本地仓还原文物化时的旧窗口；只有重叠区逐根价量一致才允许尾窗 merge。
    """
    if not code or not isinstance(meta, dict):
        return None
    try:
        n_bars = int(meta.get("n_bars") or 0)
        max_new_i = max(1, int(max_new))
    except (TypeError, ValueError):
        return None
    seq = [b for b in (bars or []) if isinstance(b, dict)]
    old_end = str(meta.get("end_date") or "")[:10]
    if n_bars < 3 or len(seq) != n_bars or len(old_end) < 10:
        return None
    if bar_end_date(seq) <= old_end:
        return None
    new_days = [bar_end_date([b]) for b in seq]
    if any(len(day) < 10 for day in new_days):
        return None
    k = sum(day > old_end for day in new_days)
    if k < 1 or k > max_new_i or n_bars - k < 2:
        return None
    if new_days[-k - 1] > old_end or any(day <= old_end for day in new_days[-k:]):
        return None
    old = _resolve_lake_bar_series(
        code,
        str(meta.get("bars_fp") or ""),
        n_hint=n_bars,
        min_len=n_bars,
    )
    if len(old) != n_bars or bar_end_date(old) != old_end:
        return None
    from core.research.panel_fingerprint import bars_fingerprint

    if bars_fingerprint(old[k:]) != bars_fingerprint(seq[:-k]):
        return None
    return k


def try_slice_shorter_lookback(
    code: str,
    bars: Sequence[dict],
    *,
    family: str,
    spec_fp: Callable[[str], str],
    names: Optional[Sequence[str]] = None,
    min_rows: int = 4,
    with_m: bool = False,
    allow_end_lag: bool = False,
) -> Optional[Tuple]:
    """物化长窗、拟合短窗：当前 bars 是湖序列真后缀时，切 L1 重叠决策日。

    只读切片，不重算。口径（horizon / 钟等）须与湖一致。
    ``names`` 给定时按列名对齐；``min_rows`` 为最少决策日。
    ``with_m=True`` 时多返回按同一行切开的 ``M`` 与 ``m_names``
    （无价矩阵则为 ``None, []``）。
    ``allow_end_lag=True``：拟合末日早于或晚于湖时，只留双方都有的日期，
    且这段 K 线必须是湖序列在该末日上的真后缀。默认仍要求末日相同。
    物化写入请用 ``allow_l1_end_lag()``（写入上下文为假）：bars 新于湖时
    必须重算写穿，不能只切交集。
    """
    if not family or not code:
        return None
    # 口径不符时先看 meta，避免为了拒绝去读整份 npz
    try:
        from core.research.feature_lake import read_stock_meta

        preview = read_stock_meta(family, code) or {}
    except Exception:  # noqa: BLE001
        preview = {}
    if isinstance(preview, dict):
        pre_fp = str(preview.get("fingerprint") or "")
        pre_bars = str(preview.get("bars_fp") or "")
        if pre_fp and pre_bars:
            try:
                if spec_fp(pre_bars) != pre_fp:
                    return None
            except Exception:  # noqa: BLE001
                logger.debug(
                    "slice lookback spec_fp failed code=%s", code, exc_info=True
                )
                return None
    prev = load_l1_any(family, code)
    if prev is None or prev.get("X") is None or prev.get("y") is None:
        return None
    old_x = np.asarray(prev["X"], dtype=np.float64)
    old_y = np.asarray(prev["y"], dtype=np.float64)
    old_dates = [str(d)[:10] for d in (prev.get("dates") or [])]
    if (
        old_x.ndim != 2
        or old_y.ndim != 1
        or old_x.shape[0] != old_y.shape[0]
        or len(old_dates) != old_x.shape[0]
    ):
        return None
    meta = prev.get("_meta") or {}
    if not isinstance(meta, dict):
        meta = {}
    stored_fp = str(meta.get("fingerprint") or "")
    stored_bars = str(meta.get("bars_fp") or "")
    if not stored_fp or not stored_bars:
        return None
    try:
        fresh = spec_fp(stored_bars)
    except Exception:  # noqa: BLE001
        logger.debug("slice lookback spec_fp failed code=%s", code, exc_info=True)
        return None
    if fresh != stored_fp:
        return None
    seq = [b for b in (bars or []) if isinstance(b, dict)]
    need_rows = max(1, int(min_rows or 4))
    if len(seq) < need_rows:
        return None
    try:
        n_hint = int(meta.get("n_bars") or 0)
    except (TypeError, ValueError):
        n_hint = 0
    meta_end = str(meta.get("end_date") or "")[:10]
    seq_end = bar_end_date(seq)
    ends_differ = bool(meta_end and seq_end and meta_end != seq_end)
    if ends_differ and not allow_end_lag:
        return None
    from core.research.panel_fingerprint import bars_fingerprint

    # 短窗：湖序列必须比当前窗更长。末日错开时拟合窗可能已经含上新日，
    # 湖序列本身不比这窗更长，不能再用 len(seq)+1 把刚对上的前缀丢掉。
    resolve_min = len(seq) + 1
    if ends_differ and allow_end_lag:
        resolve_min = max(need_rows, len(seq) - int(_LAKE_STORE_AHEAD_MAX))
    lake_bars = _resolve_lake_bar_series(
        code,
        stored_bars,
        n_hint=n_hint,
        min_len=resolve_min,
    )
    seq_use = seq
    lake_use = lake_bars
    common_end = ""
    if ends_differ and allow_end_lag:
        common_end = min(meta_end, seq_end)
        seq_use = _bars_on_or_before(seq, common_end)
        lake_use = _bars_on_or_before(lake_bars, common_end)
        if len(seq_use) < need_rows:
            return None
    if len(lake_use) < len(seq_use):
        return None
    if len(lake_use) == len(seq_use) and not (ends_differ and allow_end_lag):
        return None
    if bars_fingerprint(lake_use[-len(seq_use) :]) != bars_fingerprint(seq_use):
        return None
    bar_days = {
        str(b.get("date") or b.get("trade_date") or "")[:10]
        for b in seq_use
        if len(str(b.get("date") or b.get("trade_date") or "")[:10]) >= 10
    }
    # 先丢掉晚于共同末日的行，再取落在短窗里的连续后缀（避免中间抽日）
    end_i = len(old_dates)
    if common_end:
        while end_i > 0 and old_dates[end_i - 1] > common_end:
            end_i -= 1
    k = end_i
    while k > 0 and old_dates[k - 1] in bar_days:
        k -= 1
    idxs = list(range(k, end_i))
    if len(idxs) < need_rows:
        return None
    if any(old_dates[i] not in bar_days for i in idxs):
        return None
    keep_dates = [old_dates[i] for i in idxs]
    if not lake_row_covers_bar_end(keep_dates, seq_use, meta):
        return None
    got_names = [str(n) for n in (prev.get("names") or [])]
    want = [str(n) for n in names] if names is not None else got_names
    aligned = _align_matrix_names(old_x[np.asarray(idxs, dtype=np.int64)], got_names, want)
    if aligned is None:
        return None
    logger.debug(
        "l1 lookback slice family=%s code=%s lake_rows=%s keep=%s",
        family,
        code,
        len(old_dates),
        len(idxs),
    )
    row_idx = np.asarray(idxs, dtype=np.int64)
    packed: Tuple = (
        aligned,
        old_y[row_idx],
        want,
        keep_dates,
    )
    if not with_m:
        return packed
    m_names = [str(n) for n in (meta.get("m_names") or [])]
    M_out = None
    raw_m = prev.get("M")
    if raw_m is not None:
        Marr = np.asarray(raw_m, dtype=np.float64)
        if Marr.ndim == 2 and int(Marr.shape[0]) == len(old_dates):
            sliced_m = Marr[row_idx]
            if not m_names or int(sliced_m.shape[1]) == len(m_names):
                M_out = sliced_m
            else:
                m_names = []
    return packed + (M_out, m_names)


def try_incremental_merge(
    code: str,
    bars: Sequence[dict],
    *,
    pad: int,
    collect_tail,  # Callable[..., Tuple[X,y,names,dates]]
    family: str,
    max_new: int = 16,
    spec_fp: Callable[[str], str],
    overlap: Optional[int] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray, List[str], List[str]]]:
    """尾部追加或历史前缀扩展时 ``collect_tail(keep_dates)`` 并与 L1 旧矩阵 merge；否则 None。

    ``spec_fp`` 接收湖里的旧 ``bars_fp``，按本次口径重算指纹。
    口径变了（换钟 / schema 等）则整票重算。更长 lookback 且旧窗是新 bars
    后缀时走历史扩展，不再整票推倒。
    ``overlap``：尾部追加时只重算旧末日往前这几个决策日（含旧末日）以及新 bar。
    特征窗仍从完整日线里截。历史扩展继续用 ``pad`` 做接合。
    """
    if not family:
        return None
    prev = load_l1_any(family, code)
    if prev is None or prev.get("X") is None:
        return None
    if prev.get("y") is None:
        return None
    from core.research.materialize.consumer import MaterializeRequired

    old_x = np.asarray(prev["X"], dtype=np.float64)
    old_y = np.asarray(prev["y"], dtype=np.float64)
    old_dates = [str(d)[:10] for d in (prev.get("dates") or [])]
    if (
        old_x.ndim != 2
        or old_y.ndim != 1
        or old_x.shape[0] != old_y.shape[0]
        or len(old_dates) != old_x.shape[0]
    ):
        logger.debug("incremental lake shape mismatch code=%s", code)
        return None
    meta = prev.get("_meta") or {}
    if not isinstance(meta, dict):
        meta = {}
    stored_fp = str(meta.get("fingerprint") or "")
    stored_bars = str(meta.get("bars_fp") or "")
    try:
        fresh = spec_fp(stored_bars) if stored_bars else ""
    except MaterializeRequired:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("incremental spec_fp failed code=%s", code, exc_info=True)
        return None
    if not stored_bars or fresh != stored_fp:
        return None
    rolling_n: Optional[int] = None
    n_new = tail_append_days(bars, meta, max_new=max_new)
    if n_new is None:
        rolling_n = _fixed_window_tail_append_days(code, bars, meta, max_new=max_new)
        n_new = rolling_n
    mode = "tail"
    keep: List[str] = []
    keep_from = ""
    if n_new is not None:
        if overlap is None:
            eff_pad = int(pad) + max(0, int(n_new) - 1) * 2
            keep = tail_keep_dates(old_dates, bars, pad=eff_pad)
        else:
            back = max(1, int(overlap)) if int(n_new) == 0 else max(0, int(overlap))
            keep = tail_keep_dates(old_dates, bars, overlap=back)
        if keep:
            keep_from = min(keep)
            note_tail_dates(keep)
    else:
        prefix_n = history_extend_prefix_bars(bars, meta)
        if prefix_n is None or int(prefix_n) <= 0:
            return None
        mode = "history"
        keep = history_keep_dates(old_dates, bars, pad=int(pad))
        # 历史扩展：旧行全留，新块按日覆盖（前缀 + 接合 pad）；不砍掉未重算的旧日
    if not keep:
        return None
    try:
        nx, ny, nnames, ndates = collect_tail(keep)
    except MaterializeRequired:
        raise
    except Exception:  # noqa: BLE001
        logger.debug(
            "incremental collect_tail failed code=%s mode=%s",
            code,
            mode,
            exc_info=True,
        )
        return None
    if nx is None or int(getattr(nx, "shape", (0,))[0] or 0) <= 0:
        if mode == "tail":
            # 物化写入：空尾窗不得假装刷新成功（否则 panel_end 停旧日、Job 仍绿）
            try:
                from core.research.materialize.consumer import writer_active

                if writer_active():
                    return None
            except Exception:  # noqa: BLE001
                logger.debug(
                    "incremental writer_active check failed code=%s",
                    code,
                    exc_info=True,
                )
            return old_x, old_y, list(prev.get("names") or []), old_dates
        return None
    nx = np.asarray(nx, dtype=np.float64)
    ny = np.asarray(ny, dtype=np.float64)
    ndates = [str(d)[:10] for d in (ndates or [])]
    if nx.ndim != 2 or ny.ndim != 1 or nx.shape[0] != ny.shape[0] or len(ndates) != nx.shape[0]:
        logger.debug("incremental tail shape mismatch code=%s mode=%s", code, mode)
        return None
    merge_x, merge_y, merge_dates = old_x, old_y, old_dates
    if rolling_n is not None:
        # 固定长度 bars 窗每向前滚一根，全量 collect 的头部决策行也过期一根。
        drop = int(rolling_n)
        if drop <= 0 or drop >= len(old_dates):
            return None
        merge_x = old_x[drop:]
        merge_y = old_y[drop:]
        merge_dates = old_dates[drop:]
    merged = merge_matrix_rows(
        merge_x,
        merge_y,
        merge_dates,
        list(prev.get("names") or []),
        nx,
        ny,
        ndates,
        nnames,
        keep_from=keep_from,
    )
    return merged
