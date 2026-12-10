"""τ 主题日口径：与 ``attach_cross_section_breadth`` 训练侧对齐。"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import numpy as np

THEME_FEATURE = "z_τc_theme_day"
DEFAULT_THEME_BOOST = 1.5


def median_abs_gap(gaps: Optional[Sequence[float]]) -> Optional[float]:
    vals = sorted(abs(float(g)) for g in (gaps or []) if g is not None)
    if not vals:
        return None
    return float(vals[len(vals) // 2])


def resolve_theme_day(
    *,
    gap_pct: Optional[float] = None,
    sector_breadth: Optional[float] = None,
    pool_gaps: Optional[Sequence[float]] = None,
    gap_trigger_pct: float = 2.0,
    breadth_theme_min: float = 0.5,
) -> float:
    """主题日 =1：广度≥门槛，或截面 |gap| 中位≥trigger，或本票 |gap|≥trigger。

    本票大缺口在有截面时也记主题（开盘可得、无泄漏）；避免「池静、个股跳空」永远 theme=0。
    """
    trigger = float(gap_trigger_pct)
    bmin = float(breadth_theme_min)
    try:
        b = float(sector_breadth) if sector_breadth is not None else None
    except (TypeError, ValueError):
        b = None
    med = median_abs_gap(pool_gaps)
    if b is not None and b >= bmin:
        return 1.0
    if med is not None and med >= trigger:
        return 1.0
    if gap_pct is not None:
        try:
            if abs(float(gap_pct)) >= trigger:
                return 1.0
        except (TypeError, ValueError):
            pass
    return 0.0


def theme_row_weights_from_matrix(
    X: Any,
    names: Sequence[str],
    *,
    boost: float = DEFAULT_THEME_BOOST,
) -> Optional[np.ndarray]:
    """按行主题权重（开盘可知）。供 τc **回归** ``sample_weights``。

    无 ``z_τc_theme_day`` 列或无主题行则等权 ``None``。
    排序头不要用：theme 已是特征列，再抬权会拧歪窗内 NDCG 早停。
    """
    arr = np.asarray(X)
    name_list = [str(n) for n in names]
    index = {n: i for i, n in enumerate(name_list)}
    col_j = index.get(THEME_FEATURE)
    if (
        col_j is None
        or arr.ndim != 2
        or int(arr.shape[0]) == 0
        or int(arr.shape[1]) != len(name_list)
    ):
        return None
    col = np.asarray(arr[:, col_j], dtype=np.float64)
    theme = np.isfinite(col) & (np.rint(col) == 1.0)
    if not bool(theme.any()):
        return None
    boost_f = float(boost) if float(boost) > 0 else float(DEFAULT_THEME_BOOST)
    return np.where(theme, boost_f, 1.0).astype(np.float64, copy=False)
