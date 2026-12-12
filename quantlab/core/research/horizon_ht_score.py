"""Horizon·T 启用版本打分：读工厂权重 + α_τh 序列推理。

枢纽 ``arms.json`` 里 τ* = T 时走这里；缺启用版本或权重则不打分（不回退套槽）。
"""

from __future__ import annotations

import copy
import logging
import math
import os
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

_HT_WEIGHT_CACHE: Dict[tuple, Dict[str, Any]] = {}
_HT_MODEL_CACHE: Dict[tuple, Tuple[tuple, Any, threading.Lock]] = {}
_HT_CACHE_LOCK = threading.Lock()
_HT_MODEL_CACHE_MAX = 16


def scoring_suite() -> str:
    try:
        from core.research.holdout import current_scoring_model_role

        role = str(current_scoring_model_role() or "research").strip().lower()
    except Exception:  # noqa: BLE001
        role = "research"
    return "live" if role == "live" else "research"


def _weight_stamp(head: str, version_id: str) -> int:
    """``state.pt`` 的修改时间。同一版本号被原地覆盖时缓存失效。"""
    from core.research.yhat_factory_weights import version_weights_dir
    from core.research.yhat_tf_desk import factory_scope

    with factory_scope("HT"):
        path = os.path.join(version_weights_dir(head, version_id), "state.pt")
    try:
        return int(os.stat(path).st_mtime_ns)
    except OSError:
        return 0


def _drop_stale_weights(key: tuple) -> None:
    prefix = key[:3]
    for old in list(_HT_WEIGHT_CACHE):
        if old[:3] == prefix and old != key:
            _HT_WEIGHT_CACHE.pop(old, None)
            _HT_MODEL_CACHE.pop(old, None)


def _view_loaded(loaded: Dict[str, Any], key: tuple) -> Dict[str, Any]:
    """外层、meta、state_dict 映射都是副本。张量仍与缓存共享。"""
    out = dict(loaded)
    raw_meta = out.get("meta")
    meta = copy.deepcopy(raw_meta) if isinstance(raw_meta, dict) else {}
    meta["_ht_model_key"] = key
    out["meta"] = meta
    state = out.get("state_dict")
    if isinstance(state, dict):
        out["state_dict"] = dict(state)
    return out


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
    stamp = _weight_stamp(h, vid)
    key = (h, role, vid, stamp)
    with _HT_CACHE_LOCK:
        cached = _HT_WEIGHT_CACHE.get(key)
        if isinstance(cached, dict) and cached.get("success"):
            return _view_loaded(cached, key)
    loaded = load_factory_weights(h, vid, factory="HT")
    if not loaded.get("success"):
        loaded = dict(loaded)
        loaded["head"] = h
        loaded["suite"] = role
        return loaded
    loaded = dict(loaded)
    loaded["suite"] = role
    with _HT_CACHE_LOCK:
        _drop_stale_weights(key)
        _HT_WEIGHT_CACHE[key] = loaded
    return _view_loaded(loaded, key)


def _model_cache_key(state_dict: Dict[str, Any], meta: Dict[str, Any]) -> tuple:
    token = meta.get("_ht_model_key") if isinstance(meta, dict) else None
    if isinstance(token, tuple):
        return token
    return ("state", id(state_dict))


def _eval_model(
    state_dict: Dict[str, Any],
    meta: Dict[str, Any],
    feat_dim: int,
):
    """同一版本、同一文件时间复用 eval 模型。架构变了再重建。"""
    from core.research.yhat_transformer.model import ArmTModel

    raw_d = meta.get("d_seq_in") if isinstance(meta, dict) else None
    if raw_d is not None and int(raw_d) != int(feat_dim):
        raise ValueError(
            f"特征宽度 {int(feat_dim)} 与 d_seq_in {int(raw_d)} 不一致"
        )
    d_in = int(raw_d if raw_d is not None else feat_dim)
    d_model = max(16, int(meta.get("d_model") or 64))
    nlayers = max(1, int(meta.get("nlayers") or 2))
    nhead = max(1, int(meta.get("nhead") or (4 if d_model % 4 == 0 else 2)))
    arch = (d_in, d_model, nhead, nlayers)
    key = _model_cache_key(state_dict, meta)
    with _HT_CACHE_LOCK:
        found = _HT_MODEL_CACHE.get(key)
        if found is not None and found[0] == arch:
            return found[1], found[2]
        model = ArmTModel(
            d_seq_in=d_in,
            d_model=d_model,
            nhead=nhead,
            nlayers=nlayers,
            dropout=0.0,
        )
        model.load_state_dict(state_dict, strict=True)
        model.eval()
        lock = threading.Lock()
        _HT_MODEL_CACHE[key] = (arch, model, lock)
        while len(_HT_MODEL_CACHE) > _HT_MODEL_CACHE_MAX:
            oldest = next(iter(_HT_MODEL_CACHE))
            if oldest == key:
                break
            _HT_MODEL_CACHE.pop(oldest, None)
        return model, lock


def predict_ht_logits(
    X_seq: np.ndarray,
    state_dict: Dict[str, Any],
    meta: Dict[str, Any],
    *,
    valid_len: Optional[Sequence[int]] = None,
) -> np.ndarray:
    """``X_seq`` shape ``(n, L, F)`` → logits ``(n,)``。

    ``valid_len`` 为每行真实步数（左补零）。只有训练时开了 ``seq_pad_mask``
    的权重才屏蔽填充位置，旧归档按原样（不屏蔽）推理。
    """
    import torch

    x = np.asarray(X_seq, dtype=np.float32)
    if x.ndim != 3 or x.shape[0] <= 0:
        return np.zeros((0,), dtype=np.float64)
    model, lock = _eval_model(state_dict, meta or {}, int(x.shape[-1]))
    use_mask = bool((meta or {}).get("seq_pad_mask"))
    v = None
    if use_mask and valid_len is not None:
        v = torch.as_tensor(
            np.asarray(valid_len, dtype=np.int64).reshape(-1), dtype=torch.long
        )
        if int(v.numel()) != int(x.shape[0]):
            v = None
    with lock, torch.no_grad():
        t = torch.from_numpy(x)
        logits = (
            model(t, None, valid_len=v) if v is not None else model(t, None)
        ).detach().cpu().numpy()
    return np.asarray(logits, dtype=np.float64).reshape(-1)


def assemble_ht_seq(
    steps: Sequence[Any],
    *,
    seq_len: int,
    min_bars: int,
    with_valid_len: bool = False,
):
    """决策钟及之前的 α_τh 步 → ``(seq_len, F)``。

    与 ``build_intraday_sequences`` 相同：最短步数不超过序列长度；
    不够长不成样本。够长则取近端 ``seq_len`` 步，左侧用 0 补齐。末步必须是决策钟。
    ``with_valid_len=True`` 时返回 ``(seq, valid_len)``，真实步数供注意力 mask。
    """
    rows = [np.asarray(s, dtype=np.float32).reshape(-1) for s in (steps or [])]
    rows = [r for r in rows if r.size > 0]
    try:
        need = max(1, int(min_bars))
    except (TypeError, ValueError):
        need = 1
    try:
        length = max(2, int(seq_len))
    except (TypeError, ValueError):
        length = 2
    need = min(need, length)
    if len(rows) < need:
        return (None, 0) if with_valid_len else None
    feat_dim = int(rows[-1].shape[0])
    if feat_dim <= 0 or any(int(r.shape[0]) != feat_dim for r in rows):
        return (None, 0) if with_valid_len else None
    tail = rows[-length:]
    block = np.zeros((length, feat_dim), dtype=np.float32)
    block[-len(tail) :] = np.stack(tail, axis=0)
    seq = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
    return (seq, int(len(tail))) if with_valid_len else seq


def try_score_horizon_ht_items(
    items: List[dict],
    head: str,
    *,
    score_codes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """arm=T 且启用权重可读时打分；行上须带 ``ht_seq``（L×F）。

    做 T 逐根算分会先按分钟前缀补上该序列。无序列输入：清套槽分、写
    ``horizon_t_pending_seq`` note，不回退套槽 LightGBM。
    """
    from core.research.horizon_ht_desk import _sigmoid
    from core.research.horizon_lgb_desk import clear_y_hat, write_y_hat
    from core.research.yhat_hub_arms import horizon_arm

    h = str(head or "").strip().lower()
    codes = set(score_codes) if score_codes is not None else None

    def _in_scope(it: dict) -> bool:
        if not isinstance(it, dict):
            return False
        code = str(it.get("stock_code") or "").strip()
        return not (codes is not None and code and code not in codes)

    def _stamp_unscored(it: dict, note: str, source: str) -> None:
        clear_y_hat(h, it)
        it[f"y_{h}_source"] = source
        it[f"y_τ{h[1:]}_source"] = source
        it[f"horizon_t_note_{h}"] = note

    abstain_key = f"_ht_decision_abstain_{h}"

    def _drop_abstain(it: dict) -> None:
        if isinstance(it, dict):
            it.pop(abstain_key, None)

    if horizon_arm(h) != "T":
        for it in items:
            _drop_abstain(it)
        return {"used": False, "reason": "arm_L"}
    loaded = load_enabled_ht(h)
    if not loaded.get("success"):
        note = str(loaded.get("error") or "Horizon·T 权重不可用")
        for it in items:
            _drop_abstain(it)
            if _in_scope(it):
                _stamp_unscored(it, note, "horizon_t_skip")
        return {"used": True, "scored": 0, "error": note, "run_id": loaded.get("run_id")}
    # 权重在：行上有 ht_seq 则推理写入；没打上的行清掉旧 ŷ
    state = loaded.get("state_dict")
    meta = loaded.get("meta") if isinstance(loaded.get("meta"), dict) else {}
    scored_idx: set = set()
    pending_note = "已启用 Horizon·T，待序列输入（ht_seq）"
    abstain_note = "截面 z 弃权"

    def _take_abstain(it: dict) -> bool:
        return bool(it.pop(abstain_key, None)) if isinstance(it, dict) else False

    if not isinstance(state, dict) or not state:
        for it in items:
            _drop_abstain(it)
            if _in_scope(it):
                _stamp_unscored(it, "推理失败", "horizon_t_predict_fail")
        return {
            "used": True,
            "scored": 0,
            "error": "推理失败",
            "run_id": loaded.get("run_id"),
        }
    if state:
        seqs: List[np.ndarray] = []
        slots: List[int] = []
        valids: List[int] = []
        for i, it in enumerate(items):
            if not _in_scope(it):
                continue
            raw = it.get("ht_seq")
            if raw is None:
                continue
            arr = np.asarray(raw, dtype=np.float32)
            if arr.ndim == 2 and arr.shape[0] > 0:
                seqs.append(arr)
                slots.append(i)
                try:
                    v = int(it.get("ht_valid_len") or arr.shape[0])
                except (TypeError, ValueError):
                    v = int(arr.shape[0])
                valids.append(max(1, min(v, int(arr.shape[0]))))
        if seqs:
            L = max(s.shape[0] for s in seqs)
            F = max(s.shape[1] for s in seqs)
            X = np.zeros((len(seqs), L, F), dtype=np.float32)
            # 时间轴右对齐：末步是决策钟，较短序列左侧补 0。特征列仍从 0 起。
            for j, s in enumerate(seqs):
                X[j, L - s.shape[0] :, : s.shape[1]] = s
            try:
                raw_d = meta.get("d_seq_in") if isinstance(meta, dict) else None
                if raw_d is not None and any(int(s.shape[1]) != int(raw_d) for s in seqs):
                    raise ValueError(
                        f"特征宽度与 d_seq_in {int(raw_d)} 不一致"
                    )
                logits = predict_ht_logits(X, state, meta, valid_len=valids)
                probs = _sigmoid(logits)
                for j, idx in enumerate(slots):
                    p = float(probs[j]) if j < len(probs) else float("nan")
                    if not math.isfinite(p):
                        continue
                    write_y_hat(h, items[idx], p)
                    items[idx][f"y_{h}_source"] = "horizon_t"
                    items[idx][f"y_τ{h[1:]}_source"] = "horizon_t"
                    items[idx].pop(f"horizon_t_note_{h}", None)
                    scored_idx.add(idx)
            except Exception:  # noqa: BLE001
                logger.exception("horizon ht predict failed head=%s", h)
                sent = set(slots)
                for i, it in enumerate(items):
                    if not isinstance(it, dict):
                        continue
                    if not _in_scope(it):
                        _drop_abstain(it)
                        continue
                    if i in sent:
                        _take_abstain(it)
                        _stamp_unscored(it, "推理失败", "horizon_t_predict_fail")
                    elif _take_abstain(it):
                        _stamp_unscored(it, abstain_note, "horizon_t_cs_z_abstain")
                    else:
                        _stamp_unscored(it, pending_note, "horizon_t_pending_seq")
                return {
                    "used": True,
                    "scored": 0,
                    "error": "推理失败",
                    "run_id": loaded.get("run_id"),
                }
    abstained = False
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        if not _in_scope(it) or i in scored_idx:
            it.pop(abstain_key, None)
            continue
        if _take_abstain(it):
            abstained = True
            _stamp_unscored(it, abstain_note, "horizon_t_cs_z_abstain")
        else:
            _stamp_unscored(it, pending_note, "horizon_t_pending_seq")
    out: Dict[str, Any] = {
        "used": True,
        "scored": len(scored_idx),
        "run_id": loaded.get("run_id"),
    }
    if not scored_idx:
        if abstained:
            out["note"] = abstain_note
        else:
            out["pending_seq"] = True
            out["note"] = pending_note
    return out


__all__ = [
    "scoring_suite",
    "load_enabled_ht",
    "predict_ht_logits",
    "assemble_ht_seq",
    "try_score_horizon_ht_items",
]
