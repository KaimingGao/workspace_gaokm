"""Arm·R 回归头共用基础设施。

- ``_ridge_solve_np``：Ridge QR 求解器（截距列不惩罚），oo/tc 两条矩阵链路与
  ``yhat_ridge.fit_ridge`` 共用。
- ``cs_z_fit_matrix``：把 oo/tc 两条拟合链路里重复的「L2 对齐 → 截面 z(X) →
  可选截面 z(y)」流程收敛到单一入口，保证两侧口径一致。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np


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


def cs_z_fit_matrix(
    x_c: np.ndarray,
    y_c: np.ndarray,
    active: Sequence[str],
    dates_c: Sequence[str],
    *,
    clock: str = "open",
    cs_zscore_y: bool = False,
) -> Tuple[np.ndarray, np.ndarray, List[str], Optional[np.ndarray], bool]:
    """共用拟合前截面 z 流程：L2 对齐 → 截面 z(X) → 可选截面 z(y)。

    返回 ``(x_z, y_c, dates_c, keep_mask, y_zscore_applied)``。``keep_mask``
    供调用方对齐 ``sample_weights``（√w 需在 L2 对齐后的行上重切）。
    ``y_zscore_applied`` 仅在日期与 y 对齐且真正跑过 label CS-z 时为 True。
    """
    from core.research.materialize.cube_z import (
        align_fit_rows_to_l2,
        cs_z_matrix_prefer_cube,
    )

    x_c, y_c, dates_c, keep_mask = align_fit_rows_to_l2(
        x_c, y_c, dates_c, clock=clock
    )
    x_z = cs_z_matrix_prefer_cube(x_c, active, dates_c)
    y_applied = False
    if cs_zscore_y:
        from core.research.feature_standardize import cross_section_zscore_y as _cszy

        dates_list = list(dates_c)
        if len(dates_list) == int(np.asarray(y_c).shape[0]):
            y_c, _ = _cszy(y_c, dates_list)
            y_applied = True
    return x_z, y_c, list(dates_c), keep_mask, y_applied


__all__ = [
    "_ridge_solve_np",
    "cs_z_fit_matrix",
]
