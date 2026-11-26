"""Horizon·T：日序列 Transformer + BCE → P(窗收益>0)；研究轨落盘 ``live/yhat_ht/``。

一期不写套槽 / 不抢 ``t{N}_ridge_model*.json``。特征与 L 同窗 alpha_τh 紧凑面板，
按 ``(stock_code, τ)`` 拼日序窗后训分类头；Holdout AUC / Brier 对照。
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.paths import LIVE_DIR

logger = logging.getLogger(__name__)

YHAT_HT_DIR = os.path.join(LIVE_DIR, "yhat_ht")
HT_HEADS = ("t30", "t45", "t60", "t75", "t90")


def ht_root() -> str:
    os.makedirs(YHAT_HT_DIR, exist_ok=True)
    return YHAT_HT_DIR


def ht_head_dir(head: str) -> str:
    h = _norm_head(head)
    path = os.path.join(ht_root(), h)
    os.makedirs(path, exist_ok=True)
    return path


def ht_last_path(head: str) -> str:
    return os.path.join(ht_head_dir(head), "last.json")


def _norm_head(head: str) -> str:
    h = str(head or "").strip().lower()
    if h.startswith("ŷ") or h.startswith("y_"):
        h = h.replace("ŷ_", "").replace("y_", "")
    if not h.startswith("t"):
        h = f"t{h}" if h.isdigit() else h
    if h not in HT_HEADS:
        raise ValueError(f"unknown horizon head: {head!r}")
    return h


def load_ht_last(head: str) -> Optional[Dict[str, Any]]:
    path = ht_last_path(head)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, json.JSONDecodeError):
        logger.warning("yhat_ht last read failed %s", path, exc_info=True)
        return None
    return doc if isinstance(doc, dict) else None


def save_ht_last(head: str, report: Dict[str, Any]) -> str:
    path = ht_last_path(head)
    payload = dict(report or {})
    payload.setdefault("role", "yhat_ht_last")
    payload.setdefault("structure", "T")
    payload.setdefault("persisted", {"success": False, "skipped": True, "reason": "horizon_t_phase1"})
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)
    return path


def clear_ht_last(head: str) -> Dict[str, Any]:
    """删 Horizon·T 研究草稿 ``live/yhat_ht/{head}/last.json``。"""
    h = _norm_head(head)
    path = ht_last_path(h)
    removed = False
    if os.path.isfile(path):
        try:
            os.remove(path)
            removed = True
        except OSError as exc:
            return {
                "success": False,
                "ok": False,
                "error": f"删除失败: {exc}",
                "head": h,
                "path": path,
                "structure": "T",
            }
    return {
        "success": True,
        "ok": True,
        "head": h,
        "removed": removed,
        "path": path,
        "structure": "T",
        "note": "已清除验证草稿" if removed else "无验证草稿",
    }


def _row_code_tau(meta: Any) -> Tuple[str, str]:
    m = meta if isinstance(meta, dict) else {}
    code = str(m.get("stock_code") or m.get("code") or "").strip()
    tau = str(m.get("tau") or m.get("tau_hm") or "").strip()[:5]
    return code, tau


def build_day_sequences(
    compact: Dict[str, Any],
    *,
    seq_len: int = 20,
) -> Dict[str, Any]:
    """从 HorizonCompact 建日序窗：``X_seq[N,T,F]``、``y``、``dates``、``metas``、``src_idx``。"""
    X = np.asarray(compact.get("X"), dtype=np.float32)
    ys = list(compact.get("ys") or [])
    dates = list(compact.get("dates") or [])
    metas = list(compact.get("metas") or [])
    n = min(int(X.shape[0]) if X.ndim == 2 else 0, len(ys), len(dates), len(metas))
    seq_len = max(2, int(seq_len or 20))
    if n < seq_len + 2 or X.ndim != 2:
        return {
            "X_seq": np.zeros((0, seq_len, int(X.shape[1]) if X.ndim == 2 else 0), dtype=np.float32),
            "y": np.zeros((0,), dtype=np.float32),
            "dates": [],
            "metas": [],
            "src_idx": [],
            "feat_dim": int(X.shape[1]) if X.ndim == 2 else 0,
            "seq_len": seq_len,
        }

    groups: Dict[Tuple[str, str], List[int]] = {}
    for i in range(n):
        key = _row_code_tau(metas[i])
        if not key[0]:
            key = (f"__row_{i}", key[1])
        groups.setdefault(key, []).append(i)

    windows: List[np.ndarray] = []
    y_out: List[float] = []
    d_out: List[str] = []
    m_out: List[dict] = []
    src_out: List[int] = []

    for idxs in groups.values():
        idxs = sorted(idxs, key=lambda i: (str(dates[i] or ""), i))
        if len(idxs) < seq_len:
            continue
        for t in range(seq_len - 1, len(idxs)):
            win_ids = idxs[t - seq_len + 1 : t + 1]
            end = idxs[t]
            yv = ys[end]
            try:
                yf = float(yv)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(yf):
                continue
            block = X[win_ids]
            if not np.isfinite(block).any():
                continue
            windows.append(np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0))
            y_out.append(1.0 if yf > 0.0 else 0.0)
            d_out.append(str(dates[end] or "")[:10])
            meta = metas[end] if isinstance(metas[end], dict) else {}
            m_out.append(dict(meta))
            src_out.append(int(end))

    if not windows:
        return {
            "X_seq": np.zeros((0, seq_len, int(X.shape[1])), dtype=np.float32),
            "y": np.zeros((0,), dtype=np.float32),
            "dates": [],
            "metas": [],
            "src_idx": [],
            "feat_dim": int(X.shape[1]),
            "seq_len": seq_len,
        }

    return {
        "X_seq": np.stack(windows, axis=0).astype(np.float32, copy=False),
        "y": np.asarray(y_out, dtype=np.float32),
        "dates": d_out,
        "metas": m_out,
        "src_idx": src_out,
        "feat_dim": int(X.shape[1]),
        "seq_len": seq_len,
    }


def _fmt_log_metric(v: Any) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "nan"
    if not math.isfinite(x):
        return "nan"
    return f"{x:.4f}"


def _emit_train(log_cb: Optional[Callable[[str], None]], line: str) -> None:
    text = str(line or "").strip()
    if not text or not callable(log_cb):
        return
    try:
        log_cb(text)
    except Exception:  # noqa: BLE001 — 日志失败不打断训练
        logger.debug("horizon ht log_cb failed", exc_info=True)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, -40.0, 40.0)
    return 1.0 / (1.0 + np.exp(-x))


def _train_bce_transformer(
    X_tr: np.ndarray,
    y_tr: np.ndarray,
    X_te: np.ndarray,
    *,
    d_model: int = 64,
    nlayers: int = 2,
    epochs: int = 10,
    batch_size: int = 256,
    lr: float = 1e-3,
    seed: int = 42,
    log_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """返回 ``{logits_te, n_params, device, epochs_ran, history}``。缺 torch 则抛 ImportError。"""
    from core.research.yhat_transformer.model import (
        ArmTModel,
        count_parameters,
        pick_device,
    )

    try:
        import torch
        import torch.nn as nn
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "需要 PyTorch：.venv/bin/python -m pip install torch"
        ) from exc

    torch.manual_seed(int(seed))
    np.random.seed(int(seed))
    device = pick_device()
    d_in = int(X_tr.shape[-1])
    model = ArmTModel(
        d_seq_in=d_in,
        d_model=max(16, int(d_model)),
        nhead=4 if int(d_model) % 4 == 0 else 2,
        nlayers=max(1, int(nlayers)),
        dropout=0.1,
    ).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=float(lr), weight_decay=1e-4)
    loss_fn = nn.BCEWithLogitsLoss()

    xt = torch.from_numpy(np.asarray(X_tr, dtype=np.float32))
    yt = torch.from_numpy(np.asarray(y_tr, dtype=np.float32))
    n = int(xt.shape[0])
    bs = max(16, min(int(batch_size), max(16, n)))
    history: List[Dict[str, float]] = []
    epochs_ran = 0

    n_ep = max(1, int(epochs))
    _emit_train(
        log_cb,
        (
            f"HorizonT train device={device} d_model={max(16, int(d_model))} "
            f"layers={max(1, int(nlayers))} epochs={n_ep} batch={bs} N={n} F={d_in}"
        ),
    )
    model.train()
    for ep in range(n_ep):
        perm = np.random.permutation(n)
        total_loss = 0.0
        steps = 0
        for start in range(0, n, bs):
            idx = perm[start : start + bs]
            xb = xt[idx].to(device)
            yb = yt[idx].to(device)
            opt.zero_grad(set_to_none=True)
            logits = model(xb, None)
            loss = loss_fn(logits, yb)
            loss.backward()
            opt.step()
            total_loss += float(loss.detach().cpu())
            steps += 1
        epochs_ran = ep + 1
        loss_v = total_loss / max(1, steps)
        history.append({"epoch": float(epochs_ran), "loss": loss_v})
        _emit_train(log_cb, f"epoch {epochs_ran}/{n_ep} loss={loss_v:.6f}")

    model.eval()
    with torch.no_grad():
        logits_te = (
            model(torch.from_numpy(np.asarray(X_te, dtype=np.float32)).to(device), None)
            .detach()
            .cpu()
            .numpy()
            .astype(np.float64)
        )
    return {
        "logits_te": logits_te,
        "n_params": count_parameters(model),
        "device": str(device),
        "epochs_ran": epochs_ran,
        "history": history,
    }


def fit_horizon_ht_report(
    head: str,
    stock_bars: Sequence[Dict[str, Any]],
    *,
    compact_panel: Optional[Dict[str, Any]] = None,
    calendar_dates: Optional[Sequence[str]] = None,
    holdout_trading_days: int = 20,
    seq_len: int = 20,
    d_model: int = 64,
    nlayers: int = 2,
    epochs: int = 10,
    batch_size: int = 256,
    t_sample_pct: float = 100.0,
    tau_hm: str = "11:00",
    tau_grid: Optional[Sequence[str]] = None,
    gap_trigger_pct: float = 2.0,
    min_history: int = 12,
    cross_section_zscore: bool = True,
    log_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """同窗紧凑面板 → 日序列 Transformer · BCE · Holdout AUC。

    ``t_sample_pct``：Holdout 切分后对训练段采样 %（100=不截断）。
    入模列固定为 α_τh 紧凑面板。
    """
    from core.research.holdout import (
        DEFAULT_HOLDOUT_TRADING_DAYS,
        attach_holdout_meta,
        calendar_dates_from_stock_bars,
        refuse_insufficient_holdout,
        resolve_ridge_split,
    )
    from core.research.horizon_prob import (
        acc_at_50,
        brier_score,
        horizon_promote_gate,
        roc_auc,
    )
    from core.research.horizon_ridge import (
        T30_FEATURE_PACK_FORMULA,
        prepare_horizon_compact,
    )

    h = _norm_head(head)
    task = f"yhat-ht-{h}"
    t0 = time.perf_counter()
    lines: List[str] = []

    def _emit(line: str) -> None:
        text = str(line or "").strip()
        if not text or (lines and lines[-1] == text):
            return
        lines.append(text)
        if len(lines) > 200:
            del lines[:-200]
        _emit_train(log_cb, text)

    def _with_log(payload: Dict[str, Any]) -> Dict[str, Any]:
        if lines:
            payload["log_tail"] = "\n".join(lines)
        return payload

    prepared = prepare_horizon_compact(
        h,
        stock_bars,
        compact_panel=compact_panel,
        min_history=min_history,
        gap_trigger_pct=gap_trigger_pct,
        tau_hm=tau_hm,
        tau_grid=tau_grid,
    )
    compact = prepared["compact"]
    live_hm = str(prepared["live_hm"])
    grid = list(prepared["tau_grid"] or [])

    seq = build_day_sequences(compact, seq_len=seq_len)
    X_seq = seq["X_seq"]
    y = seq["y"]
    dates = list(seq["dates"])
    _emit(
        f"HorizonT seq head={h} n={int(X_seq.shape[0])} seq_len={int(seq['seq_len'])} F={int(seq['feat_dim'])}"
    )
    if int(X_seq.shape[0]) < 40:
        err = f"{h} 序列样本不足 n={int(X_seq.shape[0])}（需≥40，seq_len={seq['seq_len']}）"
        _emit(err)
        return _with_log({
            "success": False,
            "ok": False,
            "error": err,
            "task": task,
            "sample_count": int(X_seq.shape[0]),
            "structure": "T",
            "backend": "transformer",
            "recommended_backend": "transformer",
        })

    try:
        hold_n = max(0, int(holdout_trading_days))
    except (TypeError, ValueError):
        hold_n = int(DEFAULT_HOLDOUT_TRADING_DAYS)
    cal = (
        list(calendar_dates)
        if calendar_dates is not None
        else calendar_dates_from_stock_bars(stock_bars)
    )
    train_idx, test_idx, split_meta = resolve_ridge_split(
        dates,
        holdout_trading_days=hold_n,
        calendar_dates=cal,
    )
    blocked = refuse_insufficient_holdout(split_meta)
    if blocked:
        blocked["task"] = task
        blocked["structure"] = "T"
        _emit(str(blocked.get("error") or "Holdout 不足"))
        return _with_log(blocked)
    if len(train_idx) < 20 or len(test_idx) < 5:
        err = f"Holdout 切分后样本不足 train={len(train_idx)} test={len(test_idx)}"
        _emit(err)
        return _with_log({
            "success": False,
            "ok": False,
            "error": err,
            "task": task,
            "structure": "T",
        })

    train_idx_arr = np.asarray(train_idx, dtype=np.int64)
    n_train_full = int(train_idx_arr.shape[0])
    try:
        sample_pct = float(t_sample_pct)
    except (TypeError, ValueError):
        sample_pct = 100.0
    if sample_pct != sample_pct or sample_pct <= 0:
        sample_pct = 100.0
    sample_pct = max(0.1, min(100.0, sample_pct))
    if sample_pct < 100.0 - 1e-9 and n_train_full > 1:
        keep_n = max(1, int(round(n_train_full * (sample_pct / 100.0))))
        keep_n = min(keep_n, n_train_full)
        rng = np.random.RandomState(42)
        pick = rng.choice(n_train_full, size=keep_n, replace=False)
        train_idx_arr = train_idx_arr[np.asarray(pick, dtype=np.int64)]
    X_tr = X_seq[train_idx_arr]
    y_tr = y[train_idx_arr]
    X_te = X_seq[np.asarray(test_idx, dtype=np.int64)]
    y_te = y[np.asarray(test_idx, dtype=np.int64)]

    try:
        bs = max(16, int(batch_size))
    except (TypeError, ValueError):
        bs = 256

    try:
        trained = _train_bce_transformer(
            X_tr,
            y_tr,
            X_te,
            d_model=d_model,
            nlayers=nlayers,
            epochs=epochs,
            batch_size=bs,
            log_cb=_emit,
        )
    except ImportError as exc:
        _emit(str(exc))
        return _with_log({
            "success": False,
            "ok": False,
            "error": str(exc),
            "error_code": "torch_required",
            "task": task,
            "structure": "T",
            "backend": "transformer",
        })
    except Exception as exc:  # noqa: BLE001
        logger.exception("horizon ht fit failed %s", h)
        err = f"Transformer 训练失败: {exc}"
        _emit(err)
        return _with_log({
            "success": False,
            "ok": False,
            "error": err,
            "task": task,
            "structure": "T",
            "backend": "transformer",
        })

    logits = np.asarray(trained["logits_te"], dtype=np.float64).reshape(-1)
    probs = _sigmoid(logits)
    ys_bin = [float(v) for v in y_te.tolist()]
    preds = [float(p) for p in probs.tolist()]
    oos_tf = {
        "auc": roc_auc(preds, ys_bin),
        "brier": brier_score(preds, ys_bin),
        "acc_at_50": acc_at_50(preds, ys_bin),
        "hit_rate": acc_at_50(preds, ys_bin),
        "n_test": int(len(preds)),
        "n_valid": int(len(preds)),
        "head_kind": "prob",
        "backend": "transformer",
    }
    oos = {
        "transformer": oos_tf,
        "auc": oos_tf.get("auc"),
        "brier": oos_tf.get("brier"),
        "acc_at_50": oos_tf.get("acc_at_50"),
        "hit_rate": oos_tf.get("hit_rate"),
        "n_test": oos_tf.get("n_test"),
        "n_valid": oos_tf.get("n_valid"),
        "recommended_backend": "transformer",
    }
    report: Dict[str, Any] = {
        "success": True,
        "ok": True,
        "task": task,
        "head": h,
        "structure": "T",
        "backend": "transformer",
        "recommended_backend": "transformer",
        "oos": oos,
        "transformer_oos": oos_tf,
        "seq_len": int(seq["seq_len"]),
        "feature_pack": "alpha_τh",
        "feature_pack_formula": T30_FEATURE_PACK_FORMULA,
        "d_model": int(d_model),
        "nlayers": int(nlayers),
        "epochs": int(epochs),
        "batch_size": int(bs),
        "t_sample_pct": float(f"{sample_pct:.6g}"),
        "n_train_full": int(n_train_full),
        "epochs_ran": trained.get("epochs_ran"),
        "n_params": trained.get("n_params"),
        "device": trained.get("device"),
        "fit_curve": trained.get("history") or [],
        "sample_count": int(X_seq.shape[0]),
        "n_train": int(train_idx_arr.shape[0]),
        "n_test": int(len(test_idx)),
        "feat_dim": int(seq["feat_dim"]),
        "tau_grid": grid,
        "minute_tau_hm": live_hm,
        "tau_end_hm": live_hm,
        "holdout_trading_days": hold_n,
        "cross_section_zscore": bool(cross_section_zscore),
        "fitted_at": datetime.now(timezone.utc).isoformat(),
        "timing": {"fit_s": round(float(time.perf_counter() - t0), 3)},
        "persisted": {
            "success": False,
            "skipped": True,
            "reason": "horizon_t_phase1_no_live",
        },
        "role": "yhat_ht_last",
    }
    attach_holdout_meta(report, split_meta)
    report["promote_gate"] = horizon_promote_gate(report)
    fit_s = float((report.get("timing") or {}).get("fit_s") or 0.0)
    _emit(
        f"Holdout AUC={_fmt_log_metric(oos_tf.get('auc'))} "
        f"Brier={_fmt_log_metric(oos_tf.get('brier'))} "
        f"Acc={_fmt_log_metric(oos_tf.get('acc_at_50'))} "
        f"n_test={int(len(preds))} device={trained.get('device')} fit_s={fit_s:.1f}"
    )
    return _with_log(report)


__all__ = [
    "YHAT_HT_DIR",
    "HT_HEADS",
    "ht_root",
    "ht_head_dir",
    "ht_last_path",
    "load_ht_last",
    "save_ht_last",
    "clear_ht_last",
    "build_day_sequences",
    "fit_horizon_ht_report",
]
