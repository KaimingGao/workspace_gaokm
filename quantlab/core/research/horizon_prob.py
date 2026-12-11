"""τ 后窗口概率头：P(窗口收益 − 同日同钟池中位 > 0 | X≤τ)。

ŷ_τ30/45/60/75/90 只出 p_up∈(0,1)；不做幅度 Ridge。
正T p_agree=p_up，反T p_agree=1−p_up。票 f=sign(p_up−mid)；
mid 默认 50%（ŷ_τ* 共用中位点）；|p_up−mid|≤y_tw_vote_margin（默认 5pp）不投票。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

from core.research.tc_model import (
    _ic,
    _oos_by_tau,
    _oos_by_theme,
    _oos_sign_buckets,
    _sign_hit,
)

HORIZON_PROMOTE_MIN_N_TEST = 80
HORIZON_PROMOTE_MIN_AUC = 0.52
HORIZON_PROMOTE_MIN_ACC = 0.52
HORIZON_P_CLIP = 1e-6
HORIZON_VOTE_MARGIN_PP = 5.0  # 默认弃权带宽（百分点）
HORIZON_VOTE_MARGIN_PP_MAX = 20.0
HORIZON_VOTE_MARGIN = 0.05  # = PP/100；|p_up−mid|≤此值不投票
HORIZON_VOTE_MIDPOINT_PP = 50.0  # ŷ_τ* 共用中位点（百分点）
HORIZON_VOTE_MIDPOINT = 0.50  # = PP/100
LOGIT_CLIP = 30.0


def _f(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x:
        return None
    return x


def sigmoid(z: Any) -> Optional[float]:
    x = _f(z)
    if x is None:
        return None
    x = max(-LOGIT_CLIP, min(float(x), LOGIT_CLIP))
    if x >= 0:
        ez = math.exp(-x)
        p = 1.0 / (1.0 + ez)
    else:
        ez = math.exp(x)
        p = ez / (1.0 + ez)
    return max(HORIZON_P_CLIP, min(p, 1.0 - HORIZON_P_CLIP))


def binary_labels(ys: Sequence[Any], *, eps: float = 0.0) -> List[float]:
    out: List[float] = []
    for y in ys:
        v = _f(y)
        out.append(1.0 if v is not None and float(v) > float(eps) else 0.0)
    return out


def p_agree(direction: Optional[str], p_up: Any) -> Optional[float]:
    """正T=p_up，反T=1−p_up。缺方向/缺分 → None。"""
    d = str(direction or "").strip()
    p = _f(p_up)
    if d not in ("sell_then_buy", "buy_then_sell") or p is None:
        return None
    if d == "buy_then_sell":
        return float(p)
    return 1.0 - float(p)


def horizon_vote_band(margin_pp: Any = None) -> float:
    """``y_tw_vote_margin`` 为百分点（5=5pp）。返回 |p−mid| 的概率带宽。"""
    m = _f(margin_pp)
    if m is None:
        return HORIZON_VOTE_MARGIN
    return max(0.0, min(float(m), HORIZON_VOTE_MARGIN_PP_MAX)) / 100.0


def horizon_vote_midpoint(midpoint: Any = None) -> float:
    """ŷ_τ* 共用中位点。缺省 50%；>1 视为百分点。"""
    m = _f(midpoint)
    if m is None:
        return HORIZON_VOTE_MIDPOINT
    if abs(float(m)) > 1.0 + 1e-12:
        m = float(m) / 100.0
    return max(HORIZON_P_CLIP, min(float(m), 1.0 - HORIZON_P_CLIP))


def p_up_vote(
    p_up: Any,
    *,
    margin_pp: Any = None,
    midpoint: Any = None,
) -> Optional[int]:
    """sign(p_up−mid)；|p−mid|≤margin_pp（默认 5pp）或缺分不投票。mid 默认 50%。"""
    p = _f(p_up)
    if p is None:
        return None
    mid = horizon_vote_midpoint(midpoint)
    if abs(float(p) - mid) <= horizon_vote_band(margin_pp) + 1e-12:
        return None
    return 1 if float(p) > mid else -1


def horizon_band_agree(
    direction: Optional[str],
    p_up: Any,
    *,
    floor: float = 0.5,
) -> Optional[bool]:
    pa = p_agree(direction, p_up)
    if pa is None:
        return None
    return float(pa) + 1e-12 >= float(floor)


def _model_role(doc: Optional[dict]) -> Optional[str]:
    if not isinstance(doc, dict):
        return None
    role = doc.get("model_role")
    if role:
        return str(role)
    rm = doc.get("return_model") if isinstance(doc.get("return_model"), dict) else {}
    nested = rm.get("model_role") if isinstance(rm, dict) else None
    return str(nested) if nested else None


def stamp_horizon_explain(
    expl: Optional[Dict[str, Any]],
    *,
    head: str,
    model_doc: Optional[dict] = None,
) -> Optional[Dict[str, Any]]:
    """拆解表补 head_kind/p_up：合计仍是 logit，p_up=sigmoid(logit)。"""
    if not expl:
        return None
    out = dict(expl)
    out["head"] = str(head)
    out["head_kind"] = "prob"
    role = _model_role(model_doc) or out.get("model_role")
    if role:
        out["model_role"] = str(role)
    total = _f(out.get("total"))
    if total is not None:
        out["logit"] = round(float(total), 6)
        p = sigmoid(total)
        if p is not None:
            out["p_up"] = round(float(p), 6)
    return out


def _signed_margin(preds_p: Sequence[Optional[float]]) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for p in preds_p:
        v = _f(p)
        out.append((float(v) - 0.5) if v is not None else None)
    return out


def roc_auc(preds: Sequence[Optional[float]], ys_bin: Sequence[float]) -> Optional[float]:
    pairs = [
        (float(p), 1 if float(y) > 0.5 else 0)
        for p, y in zip(preds, ys_bin)
        if p is not None
    ]
    if len(pairs) < 5:
        return None
    pos = [p for p, y in pairs if y == 1]
    neg = [p for p, y in pairs if y == 0]
    if not pos or not neg:
        return None
    # Mann–Whitney：对每个正样本，负样本中严格更小的比例 + 平局一半
    neg_s = sorted(neg)
    auc_sum = 0.0
    for p in pos:
        lo = 0
        hi = len(neg_s)
        while lo < hi:
            mid = (lo + hi) // 2
            if neg_s[mid] < p:
                lo = mid + 1
            else:
                hi = mid
        n_lt = lo
        lo2 = 0
        hi2 = len(neg_s)
        while lo2 < hi2:
            mid = (lo2 + hi2) // 2
            if neg_s[mid] <= p:
                lo2 = mid + 1
            else:
                hi2 = mid
        n_le = lo2
        n_eq = n_le - n_lt
        auc_sum += n_lt + 0.5 * n_eq
    return round(auc_sum / (float(len(pos)) * float(len(neg))), 4)


def brier_score(preds: Sequence[Optional[float]], ys_bin: Sequence[float]) -> Optional[float]:
    errs: List[float] = []
    for p, y in zip(preds, ys_bin):
        if p is None:
            continue
        errs.append((float(p) - float(y)) ** 2)
    if len(errs) < 5:
        return None
    return round(sum(errs) / float(len(errs)), 6)


def log_loss(preds: Sequence[Optional[float]], ys_bin: Sequence[float]) -> Optional[float]:
    acc = 0.0
    n = 0
    for p, y in zip(preds, ys_bin):
        if p is None:
            continue
        q = max(HORIZON_P_CLIP, min(float(p), 1.0 - HORIZON_P_CLIP))
        yy = 1.0 if float(y) > 0.5 else 0.0
        acc += -(yy * math.log(q) + (1.0 - yy) * math.log(1.0 - q))
        n += 1
    if n < 5:
        return None
    return round(acc / float(n), 6)


def acc_at_50(preds: Sequence[Optional[float]], ys_bin: Sequence[float]) -> Optional[float]:
    """Acc@0.5：``I(p_up≥0.5)`` 与二值标签 ``I(y>0)`` 同号比例。

    与做 T ŷ_τw 投票中点（mid=50%）同口径；AUC 高但本项≈基率时说明概率未校准。
    """
    n = 0
    hit = 0
    for p, y in zip(preds, ys_bin):
        if p is None:
            continue
        n += 1
        pred_up = float(p) >= 0.5
        y_up = float(y) > 0.5
        if pred_up == y_up:
            hit += 1
    if n < 5:
        return None
    return round(hit / float(n), 4)


def precision_recall_at_50(
    preds: Sequence[Optional[float]], ys_bin: Sequence[float]
) -> Dict[str, Optional[float]]:
    """阈值 0.5 的 Precision / Recall（正类=I(窗相对收益>0)）。

    - Precision@0.5：报涨（p≥0.5）里真涨占比；报涨极少时为 None
    - Recall@0.5：真涨里被报涨占比；几乎从不报涨时 → 接近 0
    - pred_up_rate：p≥0.5 占比（看概率是否压在 0.5 下）
    """
    tp = fp = fn = 0
    n = 0
    for p, y in zip(preds, ys_bin):
        if p is None:
            continue
        n += 1
        pred_up = float(p) >= 0.5
        y_up = float(y) > 0.5
        if pred_up and y_up:
            tp += 1
        elif pred_up and not y_up:
            fp += 1
        elif (not pred_up) and y_up:
            fn += 1
    if n < 5:
        return {
            "precision_at_50": None,
            "recall_at_50": None,
            "pred_up_rate": None,
            "n_pred_up": 0,
        }
    n_pred_up = tp + fp
    n_pos = tp + fn
    prec = round(tp / float(n_pred_up), 4) if n_pred_up >= 5 else None
    rec = round(tp / float(n_pos), 4) if n_pos >= 5 else None
    return {
        "precision_at_50": prec,
        "recall_at_50": rec,
        "pred_up_rate": round(n_pred_up / float(n), 4),
        "n_pred_up": int(n_pred_up),
    }

def _prob_auc_by(
    preds_p: Sequence[Optional[float]],
    ys_bin: Sequence[float],
    metas: Sequence[Any],
    key_fn: Any,
    *,
    min_n: int = 20,
) -> Dict[str, Dict[str, Any]]:
    """按截面键（决策日 / 钟点）分桶算 AUC。

    池化 AUC 会把不同日、不同钟混在一起；相对标签下更需要看分桶后的
    「日截面 / 日×钟截面」是否真有排序能力。单桶不足 ``min_n`` 或只有
    单一类别时跳过，不编造 0.5。
    """
    buckets: Dict[str, Any] = {}
    for p, y, m in zip(preds_p, ys_bin, metas):
        if p is None:
            continue
        key = key_fn(m if isinstance(m, dict) else {})
        if not key:
            continue
        slot = buckets.setdefault(key, ([], []))
        slot[0].append(p)
        slot[1].append(y)
    out: Dict[str, Dict[str, Any]] = {}
    for key in sorted(buckets):
        ps, zs = buckets[key]
        if len(zs) < min_n:
            continue
        auc = roc_auc(ps, zs)
        if auc is None:
            continue
        out[key] = {
            "n": len(zs),
            "n_pos": sum(1 for z in zs if float(z) > 0.5),
            "auc": auc,
        }
    return out


def _auc_weighted_summary(
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """分桶 AUC → 加权均值 / 最低 / 最高；无有效桶时全 None。"""
    vals = [
        (float(r["auc"]), int(r.get("n") or 0))
        for r in rows
        if isinstance(r, dict) and r.get("auc") is not None
    ]
    if not vals:
        return {"mean": None, "min": None, "max": None, "n": 0}
    tot = sum(n for _, n in vals)
    mean = (
        round(sum(a * n for a, n in vals) / float(tot), 4) if tot > 0 else None
    )
    return {
        "mean": mean,
        "min": round(min(a for a, _ in vals), 4),
        "max": round(max(a for a, _ in vals), 4),
        "n": len(vals),
    }


def oos_prob_pack(
    preds_p: Sequence[Optional[float]],
    ys_pct: Sequence[float],
    metas: Optional[Sequence[dict]] = None,
    *,
    use_minute: bool = True,
) -> Dict[str, Any]:
    ys_bin = binary_labels(ys_pct)
    margin = _signed_margin(preds_p)
    y_list = [float(y) for y in ys_pct]
    meta_list = list(metas or [])
    buckets = _oos_sign_buckets(margin, y_list) if y_list else {}
    by_theme = _oos_by_theme(margin, y_list, meta_list) if y_list and meta_list else {}
    by_tau = (
        _oos_by_tau(margin, y_list, meta_list)
        if y_list and meta_list and use_minute
        else {}
    )
    # 分桶 AUC：按决策日、按钟点；by_tau 顺带补每档 AUC
    by_day: Dict[str, Dict[str, Any]] = {}
    by_tau_auc: Dict[str, Dict[str, Any]] = {}
    if y_list and meta_list:
        by_day = _prob_auc_by(
            preds_p,
            ys_bin,
            meta_list,
            lambda m: str(m.get("date") or m.get("trade_date") or "")[:10],
        )
        by_tau_auc = _prob_auc_by(
            preds_p,
            ys_bin,
            meta_list,
            lambda m: str(m.get("tau") or m.get("tau_hm") or "").strip()[:5],
        )
    for tau, row in (by_tau or {}).items():
        hit = by_tau_auc.get(str(tau)[:5]) if isinstance(row, dict) else None
        if hit:
            row["auc"] = hit.get("auc")
    day_sum = _auc_weighted_summary(list(by_day.values()))
    tau_sum = _auc_weighted_summary(list(by_tau_auc.values()))
    auc = roc_auc(preds_p, ys_bin)
    brier = brier_score(preds_p, ys_bin)
    acc = acc_at_50(preds_p, ys_bin)
    pr50 = precision_recall_at_50(preds_p, ys_bin)
    out: Dict[str, Any] = {
        "n_valid": buckets.get("n_valid") if isinstance(buckets, dict) else None,
        "ic": _ic(preds_p, y_list) if y_list else None,
        "sign_hit": _sign_hit(margin, y_list) if y_list else None,
        "acc_at_50": acc,
        # 对照表别名：与 Acc@0.5 / acc_at_50 同值
        "hit_rate": acc,
        "precision_at_50": pr50.get("precision_at_50"),
        "recall_at_50": pr50.get("recall_at_50"),
        "pred_up_rate": pr50.get("pred_up_rate"),
        "n_pred_up": pr50.get("n_pred_up"),
        "auc": auc,
        # 池化 AUC 只作总览；相对标签请看按日 / 按钟与日频截面 IC
        "by_day": by_day,
        "n_auc_days": day_sum["n"],
        "auc_day_mean": day_sum["mean"],
        "auc_day_min": day_sum["min"],
        "auc_day_max": day_sum["max"],
        "n_auc_taus": tau_sum["n"],
        "auc_tau_mean": tau_sum["mean"],
        "auc_tau_min": tau_sum["min"],
        "auc_tau_max": tau_sum["max"],
        "brier": brier,
        "logloss": log_loss(preds_p, ys_bin),
        "residual_var": brier,
        "by_theme": by_theme,
        "by_tau": by_tau,
        "buckets": (buckets.get("buckets") or {}) if isinstance(buckets, dict) else {},
        "pos_recall": buckets.get("pos_recall") if isinstance(buckets, dict) else None,
        "neg_recall": buckets.get("neg_recall") if isinstance(buckets, dict) else None,
        "n_pos": buckets.get("n_pos") if isinstance(buckets, dict) else None,
        "n_neg": buckets.get("n_neg") if isinstance(buckets, dict) else None,
        "head_kind": "prob",
        "y_up_rate": round(sum(ys_bin) / float(len(ys_bin)), 4) if ys_bin else None,
    }
    # 日频截面 IC / Rank IC（按 date|τ 池）；metas 缺 date 时函数自行跳过
    try:
        from core.research.daily_cs_ic import attach_daily_cs_ic

        attach_daily_cs_ic(out, preds_p, y_list, meta_list)
    except Exception:  # noqa: BLE001
        logger.debug("attach_daily_cs_ic(prob) failed", exc_info=True)
    return out

def _horizon_oos_side_usable(side: Any) -> bool:
    """嵌套 oos.ridge / oos.tree 是否含可用晋级指标（空 dict 不算）。"""
    if not isinstance(side, dict) or not side:
        return False
    return (
        side.get("auc") is not None
        or side.get("acc_at_50") is not None
        or side.get("sign_hit") is not None
        or side.get("n_test") is not None
        or side.get("n_valid") is not None
    )


def resolve_horizon_oos_for_gate(report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """取晋级闸用的 OOS：有可用 tree 侧用 tree，否则用扁平 ``oos``。"""
    rep = report if isinstance(report, dict) else {}
    oos = rep.get("oos") if isinstance(rep.get("oos"), dict) else {}
    if not oos:
        return {}
    rec = str(
        rep.get("recommended_backend")
        or rep.get("backend")
        or oos.get("recommended_backend")
        or ""
    ).strip().lower()
    if rec == "tree" and _horizon_oos_side_usable(oos.get("tree")):
        return dict(oos["tree"])
    # 扁平指标叠在 oos 顶层（含 auc）。不再回落到 oos.ridge。
    if oos.get("auc") is not None or oos.get("acc_at_50") is not None:
        return dict(oos)
    if _horizon_oos_side_usable(oos.get("tree")):
        return dict(oos["tree"])
    return dict(oos)


def horizon_promote_gate(report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """promote：OOS AUC / Acc@0.5（acc_at_50）/ n_test。不再用 |ŷ|≥0.6。"""
    oos = resolve_horizon_oos_for_gate(report)
    n = oos.get("n_valid")
    if n is None:
        n = oos.get("n_test")
    try:
        n_i = int(n or 0)
    except (TypeError, ValueError):
        n_i = 0
    auc = oos.get("auc")
    acc = oos.get("acc_at_50")
    if acc is None:
        acc = oos.get("hit_rate")
    if acc is None:
        acc = oos.get("sign_hit")
    try:
        auc_f = float(auc) if auc is not None else None
    except (TypeError, ValueError):
        auc_f = None
    try:
        acc_f = float(acc) if acc is not None else None
    except (TypeError, ValueError):
        acc_f = None
    blockers: List[str] = []
    if n_i < HORIZON_PROMOTE_MIN_N_TEST:
        blockers.append(f"n_test={n_i}<{HORIZON_PROMOTE_MIN_N_TEST}")
    if auc_f is None and acc_f is None:
        blockers.append("缺 OOS AUC/acc")
    else:
        auc_ok = auc_f is not None and auc_f + 1e-12 >= HORIZON_PROMOTE_MIN_AUC
        acc_ok = acc_f is not None and acc_f + 1e-12 >= HORIZON_PROMOTE_MIN_ACC
        if not auc_ok and not acc_ok:
            parts = []
            if auc_f is not None:
                parts.append(f"auc={auc_f:.3f}<{HORIZON_PROMOTE_MIN_AUC}")
            if acc_f is not None:
                parts.append(f"acc={acc_f:.3f}<{HORIZON_PROMOTE_MIN_ACC}")
            blockers.append("；".join(parts) or "OOS 未过概率闸")
    backend = None
    if isinstance(report, dict):
        backend = report.get("recommended_backend") or report.get("backend")
    return {
        "ok": not blockers,
        "blockers": blockers,
        "min_auc": HORIZON_PROMOTE_MIN_AUC,
        "min_acc": HORIZON_PROMOTE_MIN_ACC,
        "min_n_test": HORIZON_PROMOTE_MIN_N_TEST,
        "n_test": n_i,
        "auc": auc_f,
        "acc_at_50": acc_f,
        "head_kind": "prob",
        "backend": backend,
    }

