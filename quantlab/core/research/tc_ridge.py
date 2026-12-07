"""Arm·R · ŷ_τc：τc 回归头的矩阵拟合与打分。

本模块从 ``panel_matrix`` 拆出，集中 τc Ridge（共线 keep-all）的全部逻辑：
  - ``fit_tc_ridge_matrix`` / ``predict_tc_ridge_matrix``：对外入口
  - ``_prepare_complete_matrix``：仅本模块使用的内部面板准备

底层求解器 ``_ridge_solve_np`` 与截面 z 流程 ``cs_z_fit_matrix`` 见
``core.research.ridge_common``（oo Ridge 也共用）。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.research.ridge_common import _ridge_solve_np, cs_z_fit_matrix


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


def fit_tc_ridge_matrix(
    X: np.ndarray,
    y: Sequence[float],
    names: Sequence[str],
    *,
    ridge_lambda: float = 1.0,
    sample_weights: Optional[Sequence[float]] = None,
    feature_zscore: bool = True,
    row_dates: Optional[Sequence[str]] = None,
    cross_section_zscore: bool = True,
    cross_section_zscore_y: bool = False,
) -> Dict[str, Any]:
    """ŷ_τc Ridge：共线 keep-all、标准化、可选 √w。系数四舍五入口径与 dict OLS 相同。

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
    y_zscore_applied = False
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
            x_fit, y_c, dates_c, _mask = cs_z_fit_matrix(
                x_fit,
                y_c,
                active,
                dates_c,
                clock="open",
                cs_zscore_y=cross_section_zscore_y,
            )
            if row_weights is not None and _mask is not None and not bool(_mask.all()):
                row_weights = np.asarray(row_weights, dtype=np.float64)[_mask]
            zscore_scope = "cross_section"
            y_zscore_applied = bool(cross_section_zscore_y)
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
                if y_zscore_applied:
                    note_bits.append(" label 按日截面 z-score。")
                out = {
                    "success": True,
                    "intercept": round(float(beta[0]), 6),
                    "coefficients": omit_redundant_from_coef_map(coef_map, excluded),
                    "active_features": list(active),
                    "excluded_features": list(excluded),
                    "zscore_means": {k: round(v, 4) for k, v in z_means.items()},
                    "zscore_stds": {k: round(v, 4) for k, v in z_stds.items()},
                    "zscore_scope": zscore_scope,
                    "y_cross_section_zscore": bool(y_zscore_applied),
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


def predict_tc_ridge_matrix(
    fit: Dict[str, Any],
    X: np.ndarray,
    names: Sequence[str],
    row_dates: Optional[Sequence[str]] = None,
) -> List[Optional[float]]:
    """ŷ_τc Ridge 打分：缺测按训练均值填成 z=0；截面模型按 ``row_dates`` 当天标准化。"""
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


__all__ = [
    "fit_tc_ridge_matrix",
    "predict_tc_ridge_matrix",
    "_prepare_complete_matrix",
]
