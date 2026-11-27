"""Horizon·T 启用版本打分：读工厂权重 + α_τh 序列推理。

枢纽 ``arms.json`` 里 τ* = T 时走这里；缺启用版本或权重则不打分（不回退套槽）。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)


def scoring_suite() -> str:
    try:
        from core.research.holdout import current_scoring_model_role

        role = str(current_scoring_model_role() or "research").strip().lower()
    except Exception:  # noqa: BLE001
        role = "research"
    return "live" if role == "live" else "research"


def load_enabled_ht(
    head: str,
    *,
    suite: Optional[str] = None,
) -> Dict[str, Any]:
    """加载当前套启用的 Horizon·T 权重；失败返回 ``success=False``。"""
    from core.research.yhat_factory_versions import list_factory_versions
    from core.research.yhat_factory_weights import load_factory_weights

    h = str(head or "").strip().lower()
    role = str(suite or scoring_suite()).strip().lower()
    if role not in ("research", "live"):
        role = "research"
    listed = list_factory_versions(h, factory="HT", suite=role)
    vid = str(listed.get("enabled_id") or "").strip()
    if not vid:
        return {
            "success": False,
            "ok": False,
            "error": "未启用 Horizon·T 版本",
            "head": h,
            "suite": role,
        }
    loaded = load_factory_weights(h, vid, factory="HT")
    if not loaded.get("success"):
        loaded = dict(loaded)
        loaded["head"] = h
        loaded["suite"] = role
        return loaded
    loaded["suite"] = role
    return loaded


def predict_ht_logits(
    X_seq: np.ndarray,
    state_dict: Dict[str, Any],
    meta: Dict[str, Any],
) -> np.ndarray:
    """``X_seq`` shape ``(n, L, F)`` → logits ``(n,)``。"""
    import torch

    from core.research.yhat_transformer.model import ArmTModel

    x = np.asarray(X_seq, dtype=np.float32)
    if x.ndim != 3 or x.shape[0] <= 0:
        return np.zeros((0,), dtype=np.float64)
    d_in = int(meta.get("d_seq_in") or x.shape[-1])
    d_model = int(meta.get("d_model") or 64)
    nlayers = int(meta.get("nlayers") or 2)
    nhead = int(meta.get("nhead") or (4 if d_model % 4 == 0 else 2))
    model = ArmTModel(
        d_seq_in=d_in,
        d_model=max(16, d_model),
        nhead=max(1, nhead),
        nlayers=max(1, nlayers),
        dropout=0.0,
    )
    model.load_state_dict(state_dict, strict=False)
    model.eval()
    with torch.no_grad():
        logits = model(torch.from_numpy(x), None).detach().cpu().numpy()
    return np.asarray(logits, dtype=np.float64).reshape(-1)


def try_score_horizon_ht_items(
    items: List[dict],
    head: str,
    *,
    score_codes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """arm=T 且启用权重可读时打分；行上须带 ``ht_seq``（L×F）。

    无序列输入：清套槽分、写 ``horizon_t_pending_seq`` note，不回退 Ridge。
    """
    from core.research.horizon_ht_desk import _sigmoid
    from core.research.horizon_ridge import write_y_hat
    from core.research.yhat_hub_arms import horizon_arm

    h = str(head or "").strip().lower()
    if horizon_arm(h) != "T":
        return {"used": False, "reason": "arm_L"}
    loaded = load_enabled_ht(h)
    if not loaded.get("success"):
        note = str(loaded.get("error") or "Horizon·T 权重不可用")
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("stock_code") or "").strip()
            if score_codes is not None and code and code not in set(score_codes):
                continue
            # 清掉旧套槽分，避免误用
            for k in (f"y_{h}", f"y_τ{h[1:]}", f"y_{h}_source", f"y_τ{h[1:]}_source"):
                it.pop(k, None)
            it[f"y_{h}_source"] = "horizon_t_skip"
            it[f"y_τ{h[1:]}_source"] = "horizon_t_skip"
            it[f"horizon_t_note_{h}"] = note
        return {"used": True, "scored": 0, "error": note, "run_id": loaded.get("run_id")}
    # 权重在：行上有 ht_seq 则推理写入；否则只标 note
    state = loaded.get("state_dict")
    meta = loaded.get("meta") if isinstance(loaded.get("meta"), dict) else {}
    scored = 0
    if isinstance(state, dict) and state:
        seqs: List[np.ndarray] = []
        slots: List[int] = []
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            code = str(it.get("stock_code") or "").strip()
            if score_codes is not None and code and code not in set(score_codes):
                continue
            raw = it.get("ht_seq")
            if raw is None:
                continue
            arr = np.asarray(raw, dtype=np.float32)
            if arr.ndim == 2 and arr.shape[0] > 0:
                seqs.append(arr)
                slots.append(i)
        if seqs:
            L = max(s.shape[0] for s in seqs)
            F = max(s.shape[1] for s in seqs)
            X = np.zeros((len(seqs), L, F), dtype=np.float32)
            for j, s in enumerate(seqs):
                X[j, : s.shape[0], : s.shape[1]] = s
            try:
                logits = predict_ht_logits(X, state, meta)
                probs = _sigmoid(logits)
                for j, idx in enumerate(slots):
                    p = float(probs[j]) if j < len(probs) else float("nan")
                    if not math.isfinite(p):
                        continue
                    write_y_hat(h, items[idx], p)
                    items[idx][f"y_{h}_source"] = "horizon_t"
                    items[idx][f"y_τ{h[1:]}_source"] = "horizon_t"
                    scored += 1
            except Exception:  # noqa: BLE001
                logger.exception("horizon ht predict failed head=%s", h)
                return {
                    "used": True,
                    "scored": 0,
                    "error": "推理失败",
                    "run_id": loaded.get("run_id"),
                }
    if scored == 0:
        note = "已启用 Horizon·T，待序列输入（ht_seq）"
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("stock_code") or "").strip()
            if score_codes is not None and code and code not in set(score_codes):
                continue
            for k in (f"y_{h}", f"y_τ{h[1:]}"):
                it.pop(k, None)
            it[f"y_{h}_source"] = "horizon_t_pending_seq"
            it[f"y_τ{h[1:]}_source"] = "horizon_t_pending_seq"
            it[f"horizon_t_note_{h}"] = note
        return {
            "used": True,
            "scored": 0,
            "pending_seq": True,
            "run_id": loaded.get("run_id"),
            "note": note,
        }
    return {"used": True, "scored": scored, "run_id": loaded.get("run_id")}


__all__ = [
    "scoring_suite",
    "load_enabled_ht",
    "predict_ht_logits",
    "try_score_horizon_ht_items",
]
