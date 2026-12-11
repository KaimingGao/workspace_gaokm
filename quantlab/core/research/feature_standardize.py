"""特征 z-score。

``feature_zscore`` 仍表示入模前做了标准化。``zscore_scope=cross_section`` 时
按决策日截面算 μ/σ（当天各股票），不把整段训练窗的均值和标准差套到每一天。

产品拟合固定日截面 Z；训练窗全局 μ/σ 已下线（旧落盘包推理仍可读）。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_FEATURE_ZSCORE = True
ZSCORE_SCOPE_CROSS_SECTION = "cross_section"
# 排序头截面 z 恒用整观察池（与主头一致）。
ZSCORE_UNIVERSE_POOL = "pool"
# 排序头训练/损失宇宙固定整观察池。旧 ``tier_a`` / ``tier`` 读入后归并成 pool。
TRAIN_UNIVERSE_POOL = "pool"
TRAIN_TIER_LABELS = ("A", "B", "C")
# 打分端把日截面 z 还原成收益单位时，使用最近 20 个已实现历史截面。
ROLLING_Y_STATS_WINDOW = 20
# 回归标签在日截面 z 之前先按分位 winsorize，压制单票极端收益对 μ/σ 的污染。
DEFAULT_LABEL_WINSOR_Q = 0.01
# 单日样本太少时不做 winsorize，避免小池把有效极值直接裁掉。
LABEL_WINSOR_MIN_NAMES = 20
# 标签截面去中心化的最小截面宽度；不足则该组不做中心化（小池中位数无意义）。
DEFAULT_LABEL_CENTER_MIN_NAMES = 5


def resolve_feature_zscore(
    *sources: Any,
    feature_zscore: Optional[bool] = None,
    default: bool = DEFAULT_FEATURE_ZSCORE,
) -> bool:
    """是否启用特征 z-score。显式参数优先于落盘字段。"""
    if feature_zscore is not None:
        return bool(feature_zscore)
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        if "feature_zscore" in src and src["feature_zscore"] is not None:
            return bool(src["feature_zscore"])
        hp = src.get("hyperparams")
        if (
            isinstance(hp, Mapping)
            and "feature_zscore" in hp
            and hp["feature_zscore"] is not None
        ):
            return bool(hp["feature_zscore"])
    return bool(default)


def annotate_feature_zscore(dest: dict, enabled: bool) -> dict:
    """在报告 / hyperparams / 模型 dict 上写入 ``feature_zscore``。"""
    dest["feature_zscore"] = bool(enabled)
    return dest


def normalize_score_codes(score_codes: Optional[Sequence[str]]) -> Optional[set]:
    """None 表示全员打分。名单非空时只给这些代码出 ŷ 和名次。

    主头与排序头：截面 z 都用调用方传入的整批原始特征，不随这份名单缩小。
    """
    if score_codes is None:
        return None
    return {str(c).strip() for c in score_codes if str(c or "").strip()}


def normalize_zscore_universe(raw: Any) -> str:
    """截面 z 宇宙。现行恒为 ``pool``；读到旧 ``tier_a`` 仍归并成 pool（打分不再缩 z）。"""
    _ = raw
    return ZSCORE_UNIVERSE_POOL


def normalize_train_tiers(raw: Any) -> List[str]:
    """规范训练档列表 → 去重排序的 ``A``/``B``/``C``；空=整池。"""
    if raw is None:
        return []
    items: List[Any]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        # "A,B" / "A+B" / "ABC" / "tier_a"
        low = s.lower().replace("-", "_")
        if low in ("tier_a", "tiera", "a"):
            return ["A"]
        if low in ("pool", "none", "all", "watching"):
            return []
        parts = (
            s.replace("+", ",")
            .replace("|", ",")
            .replace("/", ",")
            .replace(" ", ",")
            .split(",")
        )
        items = []
        for p in parts:
            t = str(p or "").strip().upper()
            if not t:
                continue
            if t in TRAIN_TIER_LABELS:
                items.append(t)
            elif len(t) > 1 and all(ch in TRAIN_TIER_LABELS for ch in t):
                items.extend(list(t))
        raw_items = items
    elif isinstance(raw, (list, tuple, set)):
        raw_items = list(raw)
    else:
        raw_items = [raw]
    seen = {
        str(x or "").strip().upper()
        for x in raw_items
        if str(x or "").strip().upper() in TRAIN_TIER_LABELS
    }
    return [t for t in TRAIN_TIER_LABELS if t in seen]


def train_universe_token_for_tiers(tiers: Sequence[str]) -> str:
    """训练宇宙恒 ``pool``。旧档位列表不再改 token。"""
    _ = tiers
    return TRAIN_UNIVERSE_POOL


def normalize_train_universe(raw: Any, *, tiers: Any = None) -> str:
    """训练/损失宇宙。现行恒为 ``pool``；旧 ``tier_a`` / ``tier`` 归并成 pool。"""
    _ = raw, tiers
    return TRAIN_UNIVERSE_POOL


def stamp_zscore_universe(
    dest: dict,
    universe: Any = ZSCORE_UNIVERSE_POOL,
    *,
    tier_codes: Optional[Sequence[str]] = None,
    tier_meta: Optional[Mapping[str, Any]] = None,
) -> dict:
    """写入排序头截面 z 宇宙（恒 ``pool``）。``tier_*`` 留给 train 戳。"""
    _ = universe
    dest["zscore_universe"] = ZSCORE_UNIVERSE_POOL
    dest.pop("zscore_universe_tiers", None)
    return dest


def stamp_train_universe(
    dest: dict,
    universe: Any,
    *,
    tier_codes: Optional[Sequence[str]] = None,
    tier_meta: Optional[Mapping[str, Any]] = None,
    tiers: Optional[Sequence[str]] = None,
) -> dict:
    """写入排序头训练宇宙（恒 ``pool``）。旧档位字段从这份报告上摘掉。"""
    _ = universe, tier_codes, tier_meta, tiers
    dest["train_universe"] = TRAIN_UNIVERSE_POOL
    dest["zscore_universe"] = ZSCORE_UNIVERSE_POOL
    for key in (
        "train_universe_tiers",
        "zscore_universe_tiers",
        "tier_codes",
        "n_tier_codes",
        "tier_as_of",
        "tier_as_of_last",
        "tier_n",
        "tier_fingerprint",
    ):
        dest.pop(key, None)
    return dest


def is_cross_section_zscore(doc: Any) -> bool:
    """模型是否按当天截面标准化（推理不再套冻住的训练窗 μ/σ）。"""
    if doc is None:
        return False
    if not isinstance(doc, Mapping):
        return str(getattr(doc, "zscore_scope", "") or "") == ZSCORE_SCOPE_CROSS_SECTION
    if str(doc.get("zscore_scope") or "") == ZSCORE_SCOPE_CROSS_SECTION:
        return True
    hp = doc.get("hyperparams")
    if isinstance(hp, Mapping) and str(hp.get("zscore_scope") or "") == ZSCORE_SCOPE_CROSS_SECTION:
        return True
    inner = doc.get("return_model")
    if isinstance(inner, Mapping) and inner is not doc:
        return is_cross_section_zscore(inner)
    return False


GLOBAL_ZSCORE_RETIRED_MSG = "已下线训练窗全局 μ/σ；请用日截面 Z（cross_section_zscore=true）"


def reject_global_zscore(flag: Any) -> Optional[str]:
    """拟合请求若关闭日截面 Z，返回错误文案；None=通过（缺省/True）。"""
    if flag is None:
        return None
    if bool(flag):
        return None
    return GLOBAL_ZSCORE_RETIRED_MSG


def stamp_cross_section_zscore(dest: dict) -> dict:
    """标记截面标准化，并清掉训练窗 μ/σ，避免推理再套一层。"""
    dest["feature_zscore"] = True
    dest["zscore_scope"] = ZSCORE_SCOPE_CROSS_SECTION
    dest["zscore_means"] = {}
    dest["zscore_stds"] = {}
    return dest


def normalize_cs_group_key(group: Any) -> str:
    """截面分组键：纯日期 → ``YYYY-MM-DD``；``date|τ`` 保留钟（PIT，禁止截成仅日期）。"""
    s = str(group or "").strip()
    if not s:
        return ""
    if "|" in s:
        left, _, right = s.partition("|")
        d = str(left or "")[:10]
        clock = str(right or "").strip()
        if len(d) >= 10 and clock:
            if clock.lower() in ("open", "09:30", "0930"):
                return d
            return f"{d}|{clock[:5] if ':' in clock else clock}"
        return d
    return s[:10]


def cs_group_key(date: Any, tau: Any = None) -> str:
    """``(date, τ)`` → 分组键；无钟或开盘钟 → 仅日期。"""
    d = str(date or "")[:10]
    t = str(tau or "").strip()
    if not t or t.lower() in ("open", "09:30", "0930"):
        return d
    if ":" in t:
        t = t[:5]
    return normalize_cs_group_key(f"{d}|{t}")


def dates_for_complete_rows(
    row_dates: Optional[Sequence[Any]],
    complete_idx: Sequence[Any],
) -> Optional[List[str]]:
    """完整行在原矩阵中的下标 → 决策日。对不齐则放弃截面标准化。"""
    if not row_dates or not complete_idx:
        return None
    try:
        idxs = [int(i) for i in complete_idx]
    except (TypeError, ValueError):
        return None
    if not idxs or max(idxs) >= len(row_dates) or min(idxs) < 0:
        return None
    return [normalize_cs_group_key(row_dates[i]) for i in idxs]


def cross_section_zscore_matrix(
    x: Any,
    groups: Sequence[Any],
    *,
    min_names: int = 2,
    eps: float = 1e-12,
) -> Any:
    """按组对每列做总体 z-score。组可为交易日或 ``date|τ``（PIT）。

    组内有效样本少于 ``min_names``，或标准差接近 0 时，有效值记 0（落在当天均值上）。
    """
    import numpy as np

    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim != 2:
        return arr
    out = np.array(arr, copy=True)
    n, p = out.shape
    if n == 0 or p == 0 or len(groups) != n:
        return out
    buckets: Dict[str, List[int]] = {}
    for i, g in enumerate(groups):
        buckets.setdefault(normalize_cs_group_key(g), []).append(i)
    need = max(1, int(min_names))
    for idxs in buckets.values():
        ix = np.asarray(idxs, dtype=np.int64)
        for j in range(p):
            col = out[ix, j]
            finite = np.isfinite(col)
            m = int(finite.sum())
            if m < need:
                if m:
                    out[ix[finite], j] = 0.0
                continue
            vals = col[finite]
            mu = float(vals.mean())
            var = float(np.mean((vals - mu) ** 2))
            if (not math.isfinite(var)) or var <= eps:
                out[ix[finite], j] = 0.0
                continue
            sd = math.sqrt(var)
            if sd < 1e-12:
                out[ix[finite], j] = 0.0
            else:
                out[ix[finite], j] = (vals - mu) / sd
    return out


# 截面 z 后把值同步到裸名/canon，避免后续 stamp_*（裸名优先）冲掉 z-score。
_Z_ALIAS_PREFIXES = ("z_τh_", "z_τc_", "z_oo_")


def mirror_z_alias_value(row: Dict[str, Any], name: str, val: Any) -> None:
    """把截面 z 写到 ``name``，并同步裸名 / 已有 canon，防后续 stamp 冲掉。"""
    row[name] = val
    for p in _Z_ALIAS_PREFIXES:
        if name.startswith(p):
            bare = name[len(p) :]
            if bare:
                row[bare] = val
            return
    # 裸名入模：若行里已有任一 canon，一并写上
    for p in _Z_ALIAS_PREFIXES:
        canon = f"{p}{name}"
        if canon in row:
            row[canon] = val


def cross_section_zscore_y(
    y: Any,
    groups: Optional[Sequence[Any]] = None,
    *,
    eps: float = 1e-12,
    winsor_q: float = DEFAULT_LABEL_WINSOR_Q,
    winsor_min_names: int = LABEL_WINSOR_MIN_NAMES,
) -> Any:
    """按日截面对 1D ``y`` 做总体 z-score；单日内样本太少或 σ≈0 时记 0（落在当天均值上）。

    截面内先按 ``winsor_q`` 分位裁剪（默认 1%/99%），再算 μ/σ 与 z。裁剪只在
    单日有效样本数 ≥ ``winsor_min_names`` 时生效，避免小池误伤有效极值。

    返回 ``(z, stats)``，其中 ``stats`` 是 ``{group_key: {"mu": float, "sd": float}}``。
    选股/排序只消费相对分，一般不必反变换；``stats`` 供审计或研究反标准化。
    ``groups`` 缺省视为全截面同一组（训练窗全局归一），拟合回归头时应显式传入
    ``dates_c``。分组键与特征截面一致：走 ``normalize_cs_group_key``（保留
    ``date|τ``）。长度不对齐时告警并原样返回（``stats`` 为空，调用方勿标已应用）。
    """
    import numpy as np

    arr = np.asarray(y, dtype=np.float64).reshape(-1)
    n = int(arr.shape[0])
    out = np.array(arr, copy=True)
    if n == 0:
        return out, {}
    if groups is None:
        groups = ["_"] * n
    if len(groups) != n:
        logger.warning(
            "cross_section_zscore_y skipped: len(groups)=%s != n=%s",
            len(groups),
            n,
        )
        return out, {}
    try:
        q = float(winsor_q)
    except (TypeError, ValueError):
        q = DEFAULT_LABEL_WINSOR_Q
    if not math.isfinite(q) or q <= 0.0 or q >= 0.5:
        q = 0.0
    min_names = max(2, int(winsor_min_names or LABEL_WINSOR_MIN_NAMES))
    stats: Dict[str, Dict[str, float]] = {}
    buckets: Dict[str, List[int]] = {}
    for i, g in enumerate(groups):
        buckets.setdefault(normalize_cs_group_key(g), []).append(i)
    for key, idxs in buckets.items():
        ix = np.asarray(idxs, dtype=np.int64)
        col = out[ix]
        finite = np.isfinite(col)
        m = int(finite.sum())
        if m < 2:
            if m:
                out[ix[finite]] = 0.0
            continue
        vals = col[finite]
        if q > 0.0 and m >= min_names:
            lo = float(np.quantile(vals, q))
            hi = float(np.quantile(vals, 1.0 - q))
            if math.isfinite(lo) and math.isfinite(hi) and hi > lo:
                vals = np.clip(vals, lo, hi)
        mu = float(vals.mean())
        var = float(np.mean((vals - mu) ** 2))
        if (not math.isfinite(var)) or var <= eps:
            out[ix[finite]] = 0.0
            stats[key] = {"mu": mu, "sd": 0.0}
            continue
        sd = math.sqrt(var)
        if sd < 1e-12:
            out[ix[finite]] = 0.0
            stats[key] = {"mu": mu, "sd": sd}
        else:
            out[ix[finite]] = (vals - mu) / sd
            stats[key] = {"mu": mu, "sd": sd}
    return out, stats


def cross_section_demean_y(
    y: Any,
    groups: Optional[Sequence[Any]] = None,
    *,
    center: str = "median",
    min_names: int = DEFAULT_LABEL_CENTER_MIN_NAMES,
) -> Tuple[Any, Dict[str, Any]]:
    """按组（交易日或 ``date|τ``）对连续标签去中心化：``y - median(y)``。

    只平移、不缩放：二值标签先二值再中心化是恒等变换（组内常数平移不改变 0
    阈值两侧的成员），因此本函数只用于「连续收益 → 去中心 → 取符号」的目标
    相对化，让标签与截面 z 的特征处于同一坐标系。

    组内有效样本少于 ``min_names`` 时该组原样保留（小池中位数没有意义）。
    非有限值原样透传，交给下游按缺标签处理。返回 ``(y_rel, stats)``。
    """
    import numpy as np

    arr = np.asarray(y, dtype=np.float64).reshape(-1)
    n = int(arr.shape[0])
    mode = str(center or "median").strip().lower()
    if mode not in ("median", "mean"):
        mode = "median"
    stats: Dict[str, Any] = {
        "center": mode,
        "n": n,
        "n_groups": 0,
        "n_centered_groups": 0,
        "n_small_groups": 0,
        "min_names": max(2, int(min_names or DEFAULT_LABEL_CENTER_MIN_NAMES)),
    }
    if n == 0:
        return arr, stats
    if groups is None:
        groups = ["_"] * n
    if len(groups) != n:
        logger.warning(
            "cross_section_demean_y skipped: len(groups)=%s != n=%s",
            len(groups),
            n,
        )
        stats["skipped"] = "len(groups)!=n"
        return np.array(arr, copy=True), stats

    need = int(stats["min_names"])
    out = np.array(arr, copy=True)
    buckets: Dict[str, List[int]] = {}
    for i, g in enumerate(groups):
        buckets.setdefault(normalize_cs_group_key(g), []).append(i)
    stats["n_groups"] = len(buckets)
    for idxs in buckets.values():
        ix = np.asarray(idxs, dtype=np.int64)
        col = out[ix]
        finite = np.isfinite(col)
        m = int(finite.sum())
        if m < need:
            stats["n_small_groups"] = int(stats["n_small_groups"]) + 1
            continue
        vals = col[finite]
        c = float(np.median(vals)) if mode == "median" else float(vals.mean())
        if not math.isfinite(c):
            stats["n_small_groups"] = int(stats["n_small_groups"]) + 1
            continue
        out[ix[finite]] = vals - c
        stats["n_centered_groups"] = int(stats["n_centered_groups"]) + 1
    return out, stats


def cross_section_zscore_y_panel(
    y: Any,
    dates: Sequence[Any],
    *,
    keep_mask: Optional[Sequence[Any]] = None,
    l2_clock: Optional[str] = "open",
    winsor_q: float = DEFAULT_LABEL_WINSOR_Q,
) -> Any:
    """面板标签日截面 z（可选 L2 宇宙）。

    供 Arm·R/L/T 回归训练、ŷ_oo/ŷ_τc 产品 OOS、Holdout 评估共用。返回
    ``(z, applied)``。``applied`` 在成功按日 z 后为 True。默认只用有 L2
    立方的行进 μ/σ（与特征 CS-z / ``align_fit_rows_to_l2`` 同宇宙）；无 L2
    行对应输出为 nan。``keep_mask`` 显式传入时优先；立方全不可用时回退整段。
    """
    import numpy as np

    ys_arr = np.asarray(y, dtype=np.float64).reshape(-1)
    n = int(ys_arr.shape[0])
    if n == 0:
        return ys_arr, False
    if len(dates) != n:
        logger.warning(
            "cross_section_zscore_y_panel skipped: len(dates)=%s != n=%s",
            len(dates),
            n,
        )
        return np.array(ys_arr, copy=True), False
    mask: Optional[Any] = None
    if keep_mask is not None:
        m = np.asarray(keep_mask, dtype=bool).reshape(-1)
        if int(m.shape[0]) == n and int(m.sum()) > 0:
            mask = m
    elif l2_clock is not None:
        try:
            from core.research.materialize.cube_z import groups_with_day_cube

            m, _miss = groups_with_day_cube(
                dates, clock=str(l2_clock or "open")
            )
            m = np.asarray(m, dtype=bool).reshape(-1)
            if int(m.shape[0]) == n and int(m.sum()) > 0:
                mask = m
        except Exception:  # noqa: BLE001
            mask = None
    if mask is None or bool(np.asarray(mask).all()):
        z, stats = cross_section_zscore_y(ys_arr, dates, winsor_q=winsor_q)
    else:
        work = np.full(n, np.nan, dtype=np.float64)
        work[mask] = ys_arr[mask]
        z, stats = cross_section_zscore_y(work, dates, winsor_q=winsor_q)
    # 长度不齐时 cross_section_zscore_y 返回空 stats 且未改写；其余情况视为已应用。
    applied = bool(stats) or (
        mask is not None and not bool(np.asarray(mask).all())
    )
    if not applied and len(dates) == n:
        # 全日 m<2 时 stats 也可能空，但仍把单点收成 0 —— 视为已跑过路径。
        applied = True
    return np.asarray(z, dtype=np.float64).reshape(-1), bool(applied)


def cross_section_zscore_y_list(
    y: Any,
    dates: Sequence[Any],
    *,
    keep_mask: Optional[Sequence[Any]] = None,
    l2_clock: Optional[str] = "open",
    winsor_q: float = DEFAULT_LABEL_WINSOR_Q,
) -> Any:
    """``cross_section_zscore_y_panel`` 的 list 形式；非有限值写 ``nan``。

    返回 ``(ys_z, applied)``，供 OOS / Holdout 评估直接消费。
    """
    import numpy as np

    z, applied = cross_section_zscore_y_panel(
        y, dates, keep_mask=keep_mask, l2_clock=l2_clock, winsor_q=winsor_q
    )
    out: List[float] = []
    for v in np.asarray(z, dtype=np.float64).reshape(-1).tolist():
        fv = float(v)
        out.append(fv if math.isfinite(fv) else float("nan"))
    return out, bool(applied)


def rolling_cross_section_y_stats(
    y: Any,
    dates: Sequence[Any],
    *,
    label_lag_days: int = 0,
    window: int = ROLLING_Y_STATS_WINDOW,
    keep_mask: Optional[Sequence[Any]] = None,
    l2_clock: Optional[str] = "open",
) -> Dict[str, Dict[str, Any]]:
    """按目标日估计收益单位的 μ/σ，只使用截至 T−1 已实现的日截面标签。

    先逐日计算与训练 z 化一致的截面总体 μ/σ，再对最近 ``window`` 个可用日
    等权平均。``label_lag_days`` 表示标签从决策日到实现日的交易日间隔：oo 为
    1（open[d+1] 才实现），开盘 τc 为 0（close[d] 已实现）。因此 oo 在 T 日
    打分时，d=T−1 的标签仍不得使用。

    返回 ``{目标日: {mu, sd, n_days, last_label_date}}``；没有可用历史或历史
    σ 为 0 的目标日缺键，调用方不得把原始 z 当收益直接写出。
    """
    import numpy as np

    arr = np.asarray(y, dtype=np.float64).reshape(-1)
    n = int(arr.shape[0])
    if n == 0 or len(dates) != n:
        return {}
    days = [str(d or "")[:10] for d in dates]
    calendar = sorted({d for d in days if d})
    if not calendar:
        return {}
    work = np.array(arr, dtype=np.float64, copy=True)
    mask: Optional[Any] = None
    if keep_mask is not None:
        m = np.asarray(keep_mask, dtype=bool).reshape(-1)
        if int(m.shape[0]) == n and int(m.sum()) > 0:
            mask = m
    elif l2_clock is not None:
        try:
            from core.research.materialize.cube_z import groups_with_day_cube

            m, _miss = groups_with_day_cube(days, clock=str(l2_clock or "open"))
            m = np.asarray(m, dtype=bool).reshape(-1)
            if int(m.shape[0]) == n and int(m.sum()) > 0:
                mask = m
        except Exception:  # noqa: BLE001 — 与训练标签 z 化一致：立方不可用时回退整段
            mask = None
    if mask is not None:
        work[~mask] = np.nan

    buckets: Dict[str, List[int]] = {}
    for i, day in enumerate(days):
        if day:
            buckets.setdefault(day, []).append(i)
    daily: Dict[str, Dict[str, float]] = {}
    for day in calendar:
        idx = np.asarray(buckets.get(day) or [], dtype=np.int64)
        if idx.size == 0:
            continue
        vals = work[idx]
        vals = vals[np.isfinite(vals)]
        if vals.size < 2:
            continue
        mu = float(vals.mean())
        sd = float(np.sqrt(np.mean((vals - mu) ** 2)))
        if math.isfinite(mu) and math.isfinite(sd):
            daily[day] = {"mu": mu, "sd": sd}

    lag = max(0, int(label_lag_days or 0))
    width = max(1, int(window or ROLLING_Y_STATS_WINDOW))
    out: Dict[str, Dict[str, Any]] = {}
    for target_i, target in enumerate(calendar):
        # 标签实现日须 <= T−1；oo 的 lag=1 会再排除 T−1 决策日。
        hist_days = calendar[: max(0, target_i - lag)]
        usable = [d for d in hist_days if d in daily][-width:]
        if not usable:
            continue
        mu = float(np.mean([daily[d]["mu"] for d in usable]))
        sd = float(np.mean([daily[d]["sd"] for d in usable]))
        if not math.isfinite(mu) or not math.isfinite(sd) or sd <= 1e-12:
            continue
        out[target] = {
            "mu": mu,
            "sd": sd,
            "n_days": len(usable),
            "last_label_date": usable[-1],
        }
    return out


def cross_section_zscore_dicts(
    rows: Sequence[Mapping[str, Any]],
    names: Sequence[str],
    groups: Optional[Sequence[Any]] = None,
) -> List[dict]:
    """对一组特征 dict 做截面 z-score。缺测键保持缺测。``groups`` 缺省时视为同一天。"""
    import numpy as np

    keys = [str(n) for n in names]
    n = len(rows)
    if groups is None:
        groups = ["_"] * n
    mat = np.full((n, len(keys)), np.nan, dtype=np.float64)
    for i, row in enumerate(rows):
        src = row if isinstance(row, Mapping) else {}
        for j, name in enumerate(keys):
            v = src.get(name)
            if v is None or v == "":
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                mat[i, j] = fv
    z = cross_section_zscore_matrix(mat, groups)
    out: List[dict] = []
    for i, row in enumerate(rows):
        src = dict(row) if isinstance(row, Mapping) else {}
        for j, name in enumerate(keys):
            val = float(z[i, j])
            if math.isfinite(val):
                mirror_z_alias_value(src, name, val)
        out.append(src)
    return out
