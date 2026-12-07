"""Arm·R · ŷ_oo：oo 回归头的矩阵拟合与打分。

本模块从 ``oo_model_compact`` 拆出，集中 oo Ridge 的全部逻辑：
  - ``fit_oo_ridge_matrix`` / ``predict_oo_matrix``：对外入口（roll_gate / 生产回放 / 研究脚本调用）
  - ``_fit_design`` / ``_ols_matrix``：仅本模块使用的内部求解链

依赖的矩阵准备函数（``_prepare_matrix`` / ``_zscore_matrix`` / ``_align_row_weights``）
仍在 ``oo_model_compact``（oo/tc LightGBM 也共用），这里函数内懒加载避免循环导入。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.research.factor_ols_fit import _qr_solve_np, clamp_ridge_lambda
from core.research.ridge_common import cs_z_fit_matrix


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
    cross_section_zscore_y: bool = False,
) -> Tuple[Any, Dict[str, Any]]:
    """在矩阵上拟合 ŷ_oo，返回 ``(ReturnScoreModel | None, report)``。

    ``sample_weights`` 与全表 ``y`` 等长（或与 ``row_idx`` 等长）；√w 加权最小二乘。
    ``cross_section_zscore=False``：调用方已预 z（或单测矩阵），不再二次截面 z。
    产品拟合入口固定日截面；勿用本参开关「训练窗全局 μ/σ」。
    日截面 z 与损失用同一批行。真常数仍剔除。
    """
    from core.signal.return_score import ReturnScoreModel

    from core.research.oo_model_compact import (
        _align_row_weights,
        _prepare_matrix,
        _zscore_matrix,
    )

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
    y_zscore_applied = False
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
                from core.research.feature_standardize import normalize_cs_group_key

                date_src = [
                    normalize_cs_group_key(row_dates[int(i)])
                    for i in row_pos.tolist()
                ]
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
                # 单票 L1 可能早于池立方；先丢掉无 L2 日再打 z（禁止现算）。
                x_z, y_c, dates_c, keep_mask, y_zscore_applied = cs_z_fit_matrix(
                    x_c,
                    y_c,
                    active,
                    dates_c,
                    clock="open",
                    cs_zscore_y=cross_section_zscore_y,
                )
                if (
                    row_w is not None
                    and keep_mask is not None
                    and not bool(keep_mask.all())
                ):
                    row_w = np.asarray(row_w, dtype=np.float64)[keep_mask]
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
        "y_cross_section_zscore": bool(y_zscore_applied),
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
        from core.research.feature_standardize import normalize_cs_group_key
        from core.research.materialize.cube_z import cs_z_kept_rows

        picked = np.asarray(x, dtype=np.float64)[idx]
        dates_sub = [
            normalize_cs_group_key(row_dates[int(i)]) for i in idx.tolist()
        ]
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


__all__ = [
    "fit_oo_ridge_matrix",
    "predict_oo_matrix",
    "_fit_design",
    "_ols_matrix",
]
