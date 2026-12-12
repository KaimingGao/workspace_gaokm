"""Horizon·T：盘中 α_τh 钟点序列 Transformer + BCE → P(窗收益−同池中位>0)。

落盘 ``live/yhat_ht/``：``{head}/last.json`` 工作态 + ``versions/{head}/`` 工厂归档
（研究/执行双套、启用指针、``.weights``）。标签与特征包同 Horizon·L：
序列是决策日 open→τ 的近端钟点 α_τh 步（非跨日滑窗、非裸 5m OHLCV）。
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.paths import YHAT_HT_DIR

logger = logging.getLogger(__name__)

HT_HEADS = ("t30", "t45", "t60", "t75", "t90")
HT_SEQ_KIND = "intraday_alpha_τh"
HT_DEFAULT_SEQ_LEN = 10
# 决策钟自身这一根就算一个真实步：09:35 起每档都能出样本，
# 不足 seq_len 的走左补零 + key padding mask。
HT_MIN_INTRADAY_BARS = 1


def normalize_ht_train_stage(
    feature_set: Any = "",
    train_stage: Any = "",
) -> Tuple[str, str]:
    """对齐 Arm·T：hs300 清 stage；pretrain/chain 强制 pool；单独 finetune→hs300 从头。"""
    stage = str(train_stage or "").strip().lower()
    if stage not in ("pretrain", "finetune", "chain"):
        stage = ""
    fs = str(feature_set or "").strip().lower()
    if fs not in ("pool", "hs300", "pool1600"):
        fs = "hs300" if not stage else "pool"
    if fs == "pool1600":
        fs = "pool"
    if fs == "hs300":
        stage = ""
    elif stage == "finetune":
        stage = ""
        fs = "hs300"
    elif stage in ("pretrain", "chain"):
        fs = "pool"
    return fs, stage


def resolve_ht_lr(
    *,
    feature_set: str = "",
    train_stage: str = "",
    lr: Any = None,
) -> float:
    """大池 / 预训练 1e-3；沪深300 与微调 1e-4（不依赖 factory_scope）。"""
    from core.research.yhat_tf_desk import ARM_T_HS300_LR, ARM_T_POOL_LR

    stage = str(train_stage or "").strip().lower()
    fs = str(feature_set or "").strip().lower()
    want_hs = stage == "finetune" or fs == "hs300"
    target = float(ARM_T_HS300_LR if want_hs else ARM_T_POOL_LR)
    if lr is None:
        return target
    try:
        cur = float(lr)
    except (TypeError, ValueError):
        return target
    if cur != cur:
        return target
    # 草稿默认值随截面换；其它显式 LR 保留
    other = float(ARM_T_POOL_LR if want_hs else ARM_T_HS300_LR)
    if abs(cur - other) <= 1e-12:
        return target
    return cur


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


def ht_fit_curve_path(head: str) -> str:
    """与 Arm·T 同：训练中增量写 jsonl，运行台轮询读。"""
    from core.research import yhat_tf_desk as desk

    h = _norm_head(head)
    with desk.factory_scope("HT"):
        return desk._fit_curve_path(h)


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
    payload.setdefault("factory", "HT")
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)
    return path


def clear_ht_last(head: str) -> Dict[str, Any]:
    """删 Horizon·T 工作态 ``live/yhat_ht/{head}/last.json``（不动 versions 归档）。"""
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
        "note": "已清除工作态草稿" if removed else "无工作态草稿",
    }


def write_ht_fit_artifacts(head: str, report: Dict[str, Any]) -> None:
    """把 log_tail 写到工厂 desk 路径，供 archive 拷贝；曲线随 snap 里的 fit_curve。"""
    from core.research import yhat_tf_desk as desk

    h = _norm_head(head)
    with desk.factory_scope("HT"):
        log_path = desk._log_path(h)
        text = str((report or {}).get("log_tail") or "")
        try:
            os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(text)
                if text and not text.endswith("\n"):
                    f.write("\n")
        except OSError:
            logger.debug("ht fit log write failed %s", log_path, exc_info=True)


def archive_ht_run(
    head: str,
    report: Dict[str, Any],
    *,
    job: Optional[Dict[str, Any]] = None,
    status: str = "done",
) -> Optional[str]:
    """归档一次 Horizon·T 终态到 ``versions/{head}/``（含权重发布）。"""
    from core.research.yhat_factory_versions import archive_factory_run
    from core.research import yhat_tf_desk as desk

    h = _norm_head(head)
    write_ht_fit_artifacts(h, report)
    with desk.factory_scope("HT"):
        return archive_factory_run(h, job=job, last=report, status=status)


def migrate_ht_last_to_versions(head: str) -> Optional[str]:
    """研究套空且仍有 pending 权重时，把 last 收成一条可启用归档。

    无 pending 不迁：避免造 ``weights_ref=null`` 的空版本占列表。
    工作态 ``last.json`` 仍供概览 / ``/model`` 读。
    """
    import os

    from core.research.yhat_factory_versions import list_factory_versions
    from core.research.yhat_factory_weights import pending_weights_dir

    h = _norm_head(head)
    listed = list_factory_versions(h, factory="HT", suite="research")
    if listed.get("items"):
        return None
    if not os.path.isdir(pending_weights_dir(h)):
        return None
    last = load_ht_last(h)
    if not isinstance(last, dict) or not last.get("success"):
        return None
    suite = str(last.get("suite") or "research").strip().lower()
    if suite == "live":
        return None
    fitted = str(last.get("fitted_at") or "").strip()
    run_id = str(last.get("run_id") or last.get("version_id") or "").strip()
    if not run_id:
        stamp = fitted.replace(":", "").replace("-", "").replace("+", "")[:15] or "legacy"
        run_id = f"{h}-{stamp}"
    job = {
        "run_id": run_id,
        "pid": 0,
        "started_at": fitted or None,
        "finished_at": fitted or None,
        "suite": "research",
        "params": {
            k: last.get(k)
            for k in (
                "holdout_trading_days",
                "seq_len",
                "d_model",
                "nlayers",
                "epochs",
                "batch_size",
                "t_sample_pct",
                "tau_end_hm",
                "feature_set",
                "train_stage",
                "lookback",
            )
            if last.get(k) is not None
        },
    }
    return archive_ht_run(h, last, job=job, status="done")

def _row_code_tau(meta: Any) -> Tuple[str, str]:
    m = meta if isinstance(meta, dict) else {}
    code = str(m.get("stock_code") or m.get("code") or "").strip()
    tau = str(m.get("tau") or m.get("tau_hm") or "").strip()[:5]
    return code, tau


def _empty_intraday_seq(
    seq_len: int,
    feat_dim: int = 0,
    *,
    feat_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    f = max(0, int(feat_dim))
    return {
        "X_seq": np.zeros((0, seq_len, f), dtype=np.float32),
        "y": np.zeros((0,), dtype=np.float32),
        "valid_len": np.zeros((0,), dtype=np.int32),
        "dates": [],
        "metas": [],
        "src_idx": [],
        "feat_dim": f,
        "seq_len": seq_len,
        "seq_kind": HT_SEQ_KIND,
        "feat_names": list(feat_names or []),
        "n_skipped_short_path": 0,
        "n_skipped_bad_y": 0,
        "n_skipped_bad_x": 0,
    }


def build_intraday_sequences(
    compact: Dict[str, Any],
    *,
    seq_len: int = HT_DEFAULT_SEQ_LEN,
    min_bars: int = HT_MIN_INTRADAY_BARS,
) -> Dict[str, Any]:
    """决策日 open→τ 钟点路径上取近端 ``seq_len`` 步 **α_τh** → ``X_seq[N,L,F]``。

    样本键 ``(code, date, τ)`` 一行一条；每步是同日 ``tau_k ≤ τ`` 的紧凑面板行
    （与 Horizon·L 同特征包）。PIT：不含未来钟。
    """
    X = np.asarray(compact.get("X"), dtype=np.float32)
    ys = list(compact.get("ys") or [])
    dates = list(compact.get("dates") or [])
    metas = list(compact.get("metas") or [])
    feat_names = [str(n) for n in (compact.get("names") or [])]
    n = min(
        int(X.shape[0]) if getattr(X, "ndim", 0) == 2 else 0,
        len(ys),
        len(dates),
        len(metas),
    )
    try:
        seq_len = max(2, int(seq_len or HT_DEFAULT_SEQ_LEN))
    except (TypeError, ValueError):
        seq_len = HT_DEFAULT_SEQ_LEN
    try:
        min_bars = max(1, min(int(min_bars or HT_MIN_INTRADAY_BARS), seq_len))
    except (TypeError, ValueError):
        min_bars = min(HT_MIN_INTRADAY_BARS, seq_len)
    feat_dim = int(X.shape[1]) if getattr(X, "ndim", 0) == 2 else 0
    if n <= 0 or feat_dim <= 0 or X.ndim != 2:
        return _empty_intraday_seq(seq_len, feat_dim, feat_names=feat_names)

    # (code, day) → [(tau, row_i), ...] 按钟升序
    groups: Dict[Tuple[str, str], List[Tuple[str, int]]] = {}
    for i in range(n):
        meta = metas[i] if isinstance(metas[i], dict) else {}
        code, tau = _row_code_tau(meta)
        day = str(dates[i] or "")[:10]
        if not code or len(day) != 10 or len(tau) != 5:
            continue
        groups.setdefault((code, day), []).append((tau, i))
    for key in list(groups.keys()):
        groups[key] = sorted(groups[key], key=lambda t: (t[0], t[1]))

    windows: List[np.ndarray] = []
    valid_out: List[int] = []
    y_out: List[float] = []
    d_out: List[str] = []
    m_out: List[dict] = []
    src_out: List[int] = []
    n_skip_short = 0
    n_skip_y = 0
    n_skip_x = 0

    for i in range(n):
        meta = metas[i] if isinstance(metas[i], dict) else {}
        code, tau = _row_code_tau(meta)
        day = str(dates[i] or "")[:10]
        if not code or len(day) != 10 or len(tau) != 5:
            n_skip_short += 1
            continue
        series = groups.get((code, day)) or []
        # PIT：只用决策钟及之前的 α_τh 行
        eligible = [(t, j) for t, j in series if t <= tau]
        if len(eligible) < min_bars:
            n_skip_short += 1
            continue
        tail = eligible[-seq_len:]
        idxs = [j for _, j in tail]
        block = np.asarray(X[idxs], dtype=np.float32)
        if block.ndim != 2 or block.shape[0] == 0:
            n_skip_x += 1
            continue
        if not np.isfinite(block).any():
            n_skip_x += 1
            continue
        if block.shape[0] < seq_len:
            pad = np.zeros(
                (seq_len - block.shape[0], feat_dim), dtype=np.float32
            )
            block = np.concatenate([pad, block], axis=0)
        block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)

        yv = ys[i]
        try:
            yf = float(yv)
        except (TypeError, ValueError):
            n_skip_y += 1
            continue
        if not math.isfinite(yf):
            n_skip_y += 1
            continue
        windows.append(block)
        valid_out.append(int(len(tail)))
        y_out.append(1.0 if yf > 0.0 else 0.0)
        d_out.append(day)
        m_out.append(dict(meta))
        src_out.append(int(i))

    if not windows:
        empty = _empty_intraday_seq(seq_len, feat_dim, feat_names=feat_names)
        empty["n_skipped_short_path"] = int(n_skip_short)
        empty["n_skipped_bad_y"] = int(n_skip_y)
        empty["n_skipped_bad_x"] = int(n_skip_x)
        return empty

    return {
        "X_seq": np.stack(windows, axis=0).astype(np.float32, copy=False),
        "y": np.asarray(y_out, dtype=np.float32),
        "valid_len": np.asarray(valid_out, dtype=np.int32),
        "dates": d_out,
        "metas": m_out,
        "src_idx": src_out,
        "feat_dim": feat_dim,
        "seq_len": seq_len,
        "seq_kind": HT_SEQ_KIND,
        "feat_names": feat_names if feat_names else [f"f{i}" for i in range(feat_dim)],
        "n_skipped_short_path": int(n_skip_short),
        "n_skipped_bad_y": int(n_skip_y),
        "n_skipped_bad_x": int(n_skip_x),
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


def _holdout_prob_metrics(
    logits: np.ndarray,
    y_te: np.ndarray,
) -> Dict[str, Any]:
    """Holdout logits → AUC / Brier / Acc@0.5（供 epoch 日志与曲线）。"""
    from core.research.horizon_prob import acc_at_50, brier_score, roc_auc

    probs = _sigmoid(np.asarray(logits, dtype=np.float64).reshape(-1))
    ys_bin = [float(v) for v in np.asarray(y_te, dtype=np.float64).reshape(-1).tolist()]
    preds = [float(p) for p in probs.tolist()]
    return {
        "auc": roc_auc(preds, ys_bin),
        "brier": brier_score(preds, ys_bin),
        "acc_at_50": acc_at_50(preds, ys_bin),
        "n": int(len(preds)),
    }


def _train_bce_transformer(
    X_tr: np.ndarray,
    y_tr: np.ndarray,
    X_te: np.ndarray,
    y_te: Optional[np.ndarray] = None,
    *,
    d_model: int = 128,
    nlayers: int = 2,
    epochs: int = 10,
    batch_size: int = 1024,
    lr: float = 1e-3,
    seed: int = 42,
    log_cb: Optional[Callable[[str], None]] = None,
    curve_path: Optional[str] = None,
    init_state: Optional[Dict[str, Any]] = None,
    valid_len_tr: Optional[np.ndarray] = None,
    valid_len_te: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """返回 ``{logits_te, n_params, device, epochs_ran, history, fit_curve}``。

    控制台对齐 Arm·T：step 进度 + 每 epoch Holdout AUC/Brier/Acc（只测不选权）；
    ``curve_path`` 有则边训边写 jsonl，供运行台轮询画板。
    ``init_state``：大池预训练权重（微调段）。
    ``valid_len_tr`` / ``valid_len_te``：左补零序列的真实步数，交给注意力 mask。
    """
    from core.research.yhat_transformer.fit_curve import (
        append_fit_curve,
        finite_num,
        reset_fit_curve,
    )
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

    curve_file = str(curve_path or "").strip()
    if curve_file:
        reset_fit_curve(curve_file)

    def _curve_row(row: Dict[str, Any]) -> None:
        if not curve_file or not isinstance(row, dict):
            return
        clean: Dict[str, Any] = {}
        for key, value in row.items():
            if key in ("k", "ep", "step"):
                clean[key] = value
                continue
            num = finite_num(value)
            if num is not None:
                clean[key] = num
        if "k" not in clean:
            return
        if clean["k"] == "s" and "avg" not in clean:
            return
        if clean["k"] in ("e", "v") and "ep" not in clean:
            return
        append_fit_curve(clean, path=curve_file)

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
    if isinstance(init_state, dict) and init_state:
        try:
            model.load_state_dict(init_state, strict=True)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"预训练权重与当前结构不一致：{exc}") from exc
        _emit_train(log_cb, "transformer init=pretrain")
    opt = torch.optim.AdamW(model.parameters(), lr=float(lr), weight_decay=1e-4)
    loss_fn = nn.BCEWithLogitsLoss()

    xt = torch.from_numpy(np.asarray(X_tr, dtype=np.float32))
    yt = torch.from_numpy(np.asarray(y_tr, dtype=np.float32))
    x_te_t = torch.from_numpy(np.asarray(X_te, dtype=np.float32))
    v_tr_t = (
        torch.from_numpy(np.asarray(valid_len_tr, dtype=np.int64))
        if valid_len_tr is not None
        else None
    )
    v_te_t = (
        torch.from_numpy(np.asarray(valid_len_te, dtype=np.int64))
        if valid_len_te is not None
        else None
    )
    y_te_arr = (
        np.asarray(y_te, dtype=np.float32).reshape(-1)
        if y_te is not None
        else np.zeros((0,), dtype=np.float32)
    )
    n = int(xt.shape[0])
    n_te = int(x_te_t.shape[0])
    bs = max(16, min(int(batch_size), max(16, n)))
    history: List[Dict[str, float]] = []
    curve_steps: List[Dict[str, Any]] = []
    curve_epochs: List[Dict[str, Any]] = []
    epochs_ran = 0
    global_step = 0
    best_auc = float("-inf")
    best_ep: Optional[int] = None
    best_state: Optional[Dict[str, Any]] = None

    n_ep = max(1, int(epochs))
    steps_per_ep = max(1, int(math.ceil(n / float(bs))))
    total_steps = max(1, steps_per_ep * n_ep)
    # 对齐 Arm·T：cosine + warmup（默认暖机 = 总步 1/10）
    from core.research.yhat_transformer.train import _cosine_warmup_lr_mult

    raw_warmup = os.environ.get("TRANSFORMER_WARMUP_STEPS")
    if raw_warmup is None or str(raw_warmup).strip() == "":
        warmup_steps = max(0, total_steps // 10)
    else:
        try:
            warmup_steps = int(raw_warmup)
        except ValueError:
            warmup_steps = max(0, total_steps // 10)
    warmup_steps = max(0, min(int(warmup_steps), int(total_steps)))

    def _set_lr(step: int) -> float:
        mult = _cosine_warmup_lr_mult(
            step, warmup=warmup_steps, total=total_steps, min_ratio=0.01
        )
        cur = float(lr) * float(mult)
        for pg in opt.param_groups:
            pg["lr"] = cur
        return cur

    # 与 Arm·T 同：每 epoch 大约打 5 条 step（末步必打）
    log_every = max(1, steps_per_ep // 5)
    base_lr = float(lr)
    _set_lr(1)
    _emit_train(
        log_cb,
        (
            f"transformer fit start device={device} d_model={max(16, int(d_model))} "
            f"layers={max(1, int(nlayers))} epochs={n_ep} batch={bs} "
            f"lr={base_lr:.2e} sched=cosine warmup={warmup_steps} "
            f"total_steps={total_steps} n_tr={n} n_te={n_te} F={d_in} "
            f"steps/ep={steps_per_ep}"
        ),
    )
    t_fit0 = time.perf_counter()
    last_gn = float("nan")
    for ep in range(1, n_ep + 1):
        model.train()
        perm = np.random.permutation(n)
        total_loss = 0.0
        n_seen = 0
        ep_steps = 0
        t_ep = time.perf_counter()
        t0 = t_ep
        for start in range(0, n, bs):
            idx = perm[start : start + bs]
            xb = xt[idx].to(device)
            yb = yt[idx].to(device)
            vb = v_tr_t[idx].to(device) if v_tr_t is not None else None
            opt.zero_grad(set_to_none=True)
            logits = model(xb, None, valid_len=vb)
            loss = loss_fn(logits, yb)
            loss.backward()
            try:
                gn = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                last_gn = float(
                    gn.detach().item() if hasattr(gn, "detach") else gn
                )
            except Exception:  # noqa: BLE001
                last_gn = float("nan")
            opt.step()
            loss_v = float(loss.detach().cpu())
            nbs = int(yb.shape[0])
            total_loss += loss_v * nbs
            n_seen += nbs
            ep_steps += 1
            global_step += 1
            _set_lr(global_step + 1)  # 下一步（与 Arm·T 同：按即将执行的步号）
            if ep_steps % log_every == 0 or ep_steps == steps_per_ep:
                avg = total_loss / max(1, n_seen)
                elapsed = time.perf_counter() - t0
                speed = ep_steps / max(elapsed, 1e-6)
                eta = (steps_per_ep - ep_steps) / max(speed, 1e-6)
                lr_now = float(opt.param_groups[0].get("lr") or base_lr)
                _emit_train(
                    log_cb,
                    (
                        f"transformer step={global_step} ep={ep}/{n_ep} "
                        f"[{ep_steps}/{steps_per_ep}] "
                        f"loss={loss_v:.4f} avg={avg:.4f} "
                        f"lr={lr_now:.2e} grad={last_gn:.3f} "
                        f"{speed:.1f}it/s eta={eta:.0f}s"
                    ),
                )
                curve_steps.append({"step": int(global_step), "avg": float(avg)})
                _curve_row(
                    {"k": "s", "step": int(global_step), "avg": float(avg)}
                )
        epochs_ran = int(ep)
        loss_avg = total_loss / max(1, n_seen)
        row_hist: Dict[str, float] = {
            "epoch": float(epochs_ran),
            "loss": float(loss_avg),
        }
        lr_now = float(opt.param_groups[0].get("lr") or base_lr)
        ep_sec = time.perf_counter() - t_ep
        _emit_train(
            log_cb,
            (
                f"transformer ep={epochs_ran}/{n_ep} done "
                f"train_loss={loss_avg:.4f} "
                f"lr={lr_now:.2e} grad={_fmt_log_metric(last_gn)} "
                f"step={global_step} n_tr={n} n_te={n_te} "
                f"{ep_sec:.1f}s"
            ),
        )

        if n_te > 0 and y_te_arr.size == n_te:
            model.eval()
            with torch.no_grad():
                logits_ep = (
                    model(
                        x_te_t.to(device),
                        None,
                        valid_len=v_te_t.to(device) if v_te_t is not None else None,
                    )
                    .detach()
                    .cpu()
                    .numpy()
                    .astype(np.float64)
                )
            metrics = _holdout_prob_metrics(logits_ep, y_te_arr)
            auc_v = metrics.get("auc")
            brier_v = metrics.get("brier")
            acc_v = metrics.get("acc_at_50")
            for key, val in (("auc", auc_v), ("brier", brier_v), ("acc_at_50", acc_v)):
                try:
                    fv = float(val) if val is not None else float("nan")
                except (TypeError, ValueError):
                    fv = float("nan")
                if math.isfinite(fv):
                    row_hist[key] = fv
            _emit_train(
                log_cb,
                (
                    f"transformer ep={epochs_ran}/{n_ep} holdout "
                    f"AUC={_fmt_log_metric(auc_v)} "
                    f"Brier={_fmt_log_metric(brier_v)} "
                    f"Acc={_fmt_log_metric(acc_v)} "
                    f"n={int(metrics.get('n') or 0)}"
                ),
            )
            ep_point: Dict[str, Any] = {"ep": int(epochs_ran)}
            if auc_v is not None and math.isfinite(float(auc_v)):
                ep_point["auc"] = float(auc_v)
            if brier_v is not None and math.isfinite(float(brier_v)):
                ep_point["brier"] = float(brier_v)
            if acc_v is not None and math.isfinite(float(acc_v)):
                ep_point["acc"] = float(acc_v)
            curve_epochs.append(ep_point)
            _curve_row({"k": "e", **ep_point})
            try:
                auc_f = float(auc_v) if auc_v is not None else float("nan")
            except (TypeError, ValueError):
                auc_f = float("nan")
            if math.isfinite(auc_f):
                _curve_row({"k": "v", "ep": int(epochs_ran), "auc": float(auc_f)})
            if math.isfinite(auc_f) and auc_f > best_auc + 1e-5:
                best_auc = auc_f
                best_ep = int(epochs_ran)
                best_state = {
                    k: v.detach().cpu().clone()
                    for k, v in model.state_dict().items()
                }

        history.append(row_hist)

    if best_state is not None:
        model.load_state_dict(best_state)
    if n_te > 0:
        model.eval()
        with torch.no_grad():
            logits_te = (
                model(
                    x_te_t.to(device),
                    None,
                    valid_len=v_te_t.to(device) if v_te_t is not None else None,
                )
                .detach()
                .cpu()
                .numpy()
                .astype(np.float64)
            )
    else:
        # Holdout=0：全样本训练，没有评测窗
        logits_te = np.zeros((0,), dtype=np.float64)
    fit_curve: Dict[str, Any] = {
        "steps": curve_steps,
        "epochs": curve_epochs,
    }
    if best_ep is not None:
        fit_curve["best_ep"] = int(best_ep)
        fit_curve["best_auc"] = float(best_auc) if math.isfinite(best_auc) else None
    _emit_train(
        log_cb,
        (
            f"transformer fit done epochs={epochs_ran} step={global_step} "
            f"elapsed={time.perf_counter() - t_fit0:.1f}s"
            + (
                f" best_ep={best_ep} best_AUC={_fmt_log_metric(best_auc)}"
                if best_ep is not None
                else ""
            )
        ),
    )
    state_cpu = {
        k: v.detach().cpu().clone() for k, v in model.state_dict().items()
    }

    return {
        "logits_te": logits_te,
        "n_params": count_parameters(model),
        "device": str(device),
        "epochs_ran": epochs_ran,
        "history": history,
        "fit_curve": fit_curve,
        "global_step": int(global_step),
        "state_dict": state_cpu,
        "d_seq_in": int(d_in),
        "d_model": max(16, int(d_model)),
        "nlayers": max(1, int(nlayers)),
        "nhead": 4 if int(d_model) % 4 == 0 else 2,
    }


def apply_ht_cross_section_z(compact: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """按 ``日期|钟`` 把紧凑矩阵做成截面 z，再交给序列。

    与推理同一套立方 μ/σ。同一钟上 ``SESSION_REMAIN`` 这类常数 σ 为空，记 0。
    立方缺失时用矩阵内同组 μ/σ，常数列仍然是 0，不把原始分钟数送进网络。
    """
    from core.research.feature_standardize import (
        cross_section_zscore_matrix,
        cs_group_key,
    )

    out = dict(compact or {})
    X = np.asarray(out.get("X"), dtype=np.float64)
    names = [str(n) for n in (out.get("names") or [])]
    dates = list(out.get("dates") or [])
    metas = list(out.get("metas") or [])
    n = int(X.shape[0]) if getattr(X, "ndim", 0) == 2 else 0
    if n <= 0 or X.ndim != 2 or int(X.shape[1]) != len(names) or len(dates) < n:
        return out, "skip"
    groups: List[str] = []
    for i in range(n):
        meta = metas[i] if i < len(metas) and isinstance(metas[i], dict) else {}
        tau = str(meta.get("tau") or meta.get("tau_hm") or "").strip()[:5]
        groups.append(cs_group_key(dates[i], tau))
    from core.research.materialize.consumer import MaterializeRequired

    source = "panel"
    z = None
    try:
        from core.research.materialize.cube_z import cs_z_matrix_prefer_cube

        z = cs_z_matrix_prefer_cube(np.array(X, copy=True), names, groups)
        source = "cube"
    except MaterializeRequired:
        logger.info("horizon ht cube z miss, using in-panel date|tau z")
        z = None
    except Exception:  # noqa: BLE001
        logger.warning("horizon ht cube z failed, using in-panel date|tau z", exc_info=True)
        z = None
    if z is None:
        z = cross_section_zscore_matrix(X, groups)
        source = "panel"
    out["X"] = np.ascontiguousarray(z, dtype=np.float64)
    return out, source


def fit_horizon_ht_report(
    head: str,
    stock_bars: Sequence[Dict[str, Any]],
    *,
    compact_panel: Optional[Dict[str, Any]] = None,
    calendar_dates: Optional[Sequence[str]] = None,
    holdout_trading_days: int = 10,
    seq_len: int = HT_DEFAULT_SEQ_LEN,
    d_model: int = 128,
    nlayers: int = 2,
    epochs: int = 10,
    batch_size: int = 1024,
    t_sample_pct: float = 100.0,
    tau_hm: str = "11:00",
    tau_grid: Optional[Sequence[str]] = None,
    gap_trigger_pct: float = 2.0,
    min_history: int = 12,
    cross_section_zscore: bool = True,
    log_cb: Optional[Callable[[str], None]] = None,
    run_id: str = "",
    feature_set: str = "hs300",
    train_stage: str = "",
    lr: Optional[float] = None,
    init_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """同窗 α_τh 标签 + 盘中钟点近端序列 → Transformer · BCE · Holdout AUC。

    ``seq_len``：决策日 open→τ 路径上保留的近端钟点数（每步 α_τh，默认 10）。
    ``t_sample_pct``：Holdout 切分后对训练段采样 %（100=不截断）。
    ``init_state``：微调段加载的大池预训练权重。
    """
    from core.research.holdout import (
        DEFAULT_HOLDOUT_TRADING_DAYS,
        attach_holdout_meta,
        calendar_dates_from_stock_bars,
        refuse_insufficient_holdout,
        resolve_holdout_split,
    )
    from core.research.horizon_prob import (
        acc_at_50,
        brier_score,
        horizon_promote_gate,
        roc_auc,
    )
    from core.research.horizon_lgb_desk import (
        T30_FEATURE_PACK_FORMULA,
        prepare_horizon_compact,
    )

    h = _norm_head(head)
    task = f"yhat-ht-{h}"
    from core.research.feature_standardize import reject_global_zscore

    err_cs = reject_global_zscore(cross_section_zscore)
    if err_cs:
        return {
            "success": False,
            "ok": False,
            "error": err_cs,
            "task": task,
            "structure": "T",
            "backend": "transformer",
        }
    cross_section_zscore = True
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
    # 标签相对化：同日同钟池截面去中心化（中位数）后再取符号，
    # 与序列特征的 date|τ 截面 z 同坐标系；train/test 共用全面板中心。
    from core.research.feature_standardize import cross_section_demean_y
    from core.research.horizon_compact import cs_groups_from_dates_metas

    ys_raw = compact.get("ys")
    ys_rel, label_center = cross_section_demean_y(
        [] if ys_raw is None else ys_raw,
        cs_groups_from_dates_metas(
            list(compact.get("dates") or []),
            list(compact.get("metas") or []),
        ),
    )
    compact = {
        **compact,
        "ys": np.asarray(ys_rel, dtype=np.float64).tolist(),
    }
    # 全部截面都太窄（未做中心化）时如实记成 raw，避免口径标签与事实不符。
    label_mode = (
        "relative_median"
        if int(label_center.get("n_centered_groups") or 0) > 0
        else "raw"
    )
    _emit(
        f"label {label_mode} center={label_center.get('center')} "
        f"groups={label_center.get('n_groups')} "
        f"centered={label_center.get('n_centered_groups')} "
        f"small={label_center.get('n_small_groups')}"
    )
    compact, z_src = apply_ht_cross_section_z(compact)
    _emit(f"transformer cs-z head={h} by=date|tau source={z_src}")

    seq = build_intraday_sequences(compact, seq_len=seq_len)
    X_seq = seq["X_seq"]
    y = seq["y"]
    valid_len = np.asarray(seq.get("valid_len"), dtype=np.int64)
    if valid_len.size != int(X_seq.shape[0]):
        valid_len = np.full((int(X_seq.shape[0]),), int(seq["seq_len"]), dtype=np.int64)
    dates = list(seq["dates"])
    _emit(
        f"transformer seq head={h} seq_kind={seq.get('seq_kind')} "
        f"n={int(X_seq.shape[0])} seq_len={int(seq['seq_len'])} "
        f"F={int(seq['feat_dim'])} "
        f"skip_short={int(seq.get('n_skipped_short_path') or 0)} "
        f"skip_x={int(seq.get('n_skipped_bad_x') or 0)}"
        + (
            f" valid_min={int(valid_len.min())} "
            f"valid_p50={int(np.median(valid_len))} "
            f"valid_max={int(valid_len.max())} "
            f"pad_mask=on"
            if valid_len.size
            else ""
        )
    )
    if int(X_seq.shape[0]) < 40:
        err = (
            f"{h} 序列样本不足 n={int(X_seq.shape[0])}（需≥40，"
            f"seq_kind={seq.get('seq_kind')} seq_len={seq['seq_len']}；"
            f"路径短={int(seq.get('n_skipped_short_path') or 0)} "
            f"坏X={int(seq.get('n_skipped_bad_x') or 0)}）"
        )
        _emit(err)
        return _with_log({
            "success": False,
            "ok": False,
            "error": err,
            "task": task,
            "sample_count": int(X_seq.shape[0]),
            "seq_kind": seq.get("seq_kind"),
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
    train_idx, test_idx, split_meta = resolve_holdout_split(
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
    # Holdout=0 是执行套全样本训练，test 为空是预期，不能当成切分失败
    if len(train_idx) < 20 or (hold_n > 0 and len(test_idx) < 5):
        data_last = max((str(d)[:10] for d in dates), default="?")
        err = (
            f"Holdout 切分后样本不足 train={len(train_idx)} test={len(test_idx)}"
            f"（数据末日 {data_last} · 评估窗 {split_meta.get('eval_start')} 起"
            f" · holdout={hold_n}；若评估窗晚于数据末日，先刷新日线/池数据）"
        )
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
    v_tr = valid_len[train_idx_arr]
    te_arr = np.asarray(test_idx, dtype=np.int64)
    X_te = X_seq[te_arr]
    y_te = y[te_arr]
    v_te = valid_len[te_arr]

    try:
        bs = max(16, int(batch_size))
    except (TypeError, ValueError):
        bs = 256

    fs_fit = str(feature_set or "hs300").strip().lower() or "hs300"
    stage_fit = str(train_stage or "").strip().lower()
    if stage_fit not in ("pretrain", "finetune", "chain"):
        stage_fit = ""
    peak_lr = resolve_ht_lr(
        feature_set=fs_fit, train_stage=stage_fit, lr=lr
    )
    if isinstance(init_state, dict) and init_state:
        _emit(f"HorizonT finetune from pretrain d_model={d_model}")

    try:
        trained = _train_bce_transformer(
            X_tr,
            y_tr,
            X_te,
            y_te,
            d_model=d_model,
            nlayers=nlayers,
            epochs=epochs,
            batch_size=bs,
            lr=peak_lr,
            log_cb=_emit,
            curve_path=ht_fit_curve_path(h),
            init_state=init_state if isinstance(init_state, dict) else None,
            valid_len_tr=v_tr,
            valid_len_te=v_te,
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
        "label_mode": label_mode,
        "label_center": label_center,
        "oos": oos,
        "transformer_oos": oos_tf,
        "seq_len": int(seq["seq_len"]),
        "seq_kind": seq.get("seq_kind") or HT_SEQ_KIND,
        "seq_pad_mask": True,
        "min_intraday_bars": int(HT_MIN_INTRADAY_BARS),
        "feature_pack": "alpha_τh",
        "feature_pack_formula": T30_FEATURE_PACK_FORMULA,
        "feat_names": list(seq.get("feat_names") or compact.get("names") or []),
        "d_model": int(d_model),
        "nlayers": int(nlayers),
        "epochs": int(epochs),
        "batch_size": int(bs),
        "lr": float(peak_lr),
        "t_sample_pct": float(f"{sample_pct:.6g}"),
        "n_train_full": int(n_train_full),
        "epochs_ran": trained.get("epochs_ran"),
        "n_params": trained.get("n_params"),
        "device": trained.get("device"),
        "fit_curve": trained.get("fit_curve")
        or {"steps": [], "epochs": [], "history": trained.get("history") or []},
        "fit_history": trained.get("history") or [],
        "global_step": trained.get("global_step"),
        "sample_count": int(X_seq.shape[0]),
        "n_train": int(train_idx_arr.shape[0]),
        "n_test": int(len(test_idx)),
        "feat_dim": int(seq["feat_dim"]),
        "n_skipped_short_path": int(seq.get("n_skipped_short_path") or 0),
        "n_skipped_bad_x": int(seq.get("n_skipped_bad_x") or 0),
        "tau_grid": grid,
        "minute_tau_hm": live_hm,
        "tau_end_hm": live_hm,
        "holdout_trading_days": hold_n,
        "cross_section_zscore": bool(cross_section_zscore),
        "feature_set": fs_fit,
        "train_stage": stage_fit or None,
        # 与 Arm·T 同：本地墙钟（版本列表短戳直接 slice，勿写 UTC）
        "fitted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "timing": {"fit_s": round(float(time.perf_counter() - t0), 3)},
        "factory": "HT",
        "role": "yhat_ht_last",
        "run_id": str(run_id or os.environ.get("YHAT_FACTORY_RUN_ID") or "").strip()
        or None,
    }
    attach_holdout_meta(report, split_meta)
    report["promote_gate"] = horizon_promote_gate(report)
    # 权重：有 YHAT_FACTORY_RUN_ID 时写 pending，归档时改名
    state = trained.get("state_dict")
    weights_ok = False
    if isinstance(state, dict) and state:
        try:
            from core.research.yhat_factory_weights import (
                ENV_RUN_ID,
                save_transformer_pending,
            )

            rid = str(run_id or os.environ.get(ENV_RUN_ID) or "").strip()
            if rid and not os.environ.get(ENV_RUN_ID):
                os.environ[ENV_RUN_ID] = rid
            weight_meta = {
                "head": h,
                "factory": "HT",
                "backend": "transformer",
                "d_seq_in": int(trained.get("d_seq_in") or seq["feat_dim"]),
                "d_model": int(trained.get("d_model") or d_model),
                "nlayers": int(trained.get("nlayers") or nlayers),
                "nhead": int(trained.get("nhead") or 2),
                "seq_len": int(seq["seq_len"]),
                "seq_kind": seq.get("seq_kind") or HT_SEQ_KIND,
                "seq_pad_mask": True,
                "min_intraday_bars": int(HT_MIN_INTRADAY_BARS),
                "feature_names": list(seq.get("feat_names") or compact.get("names") or []),
                "dropout": 0.0,
                "tau_end_hm": live_hm,
                "cross_section_zscore": True,
                "zscore_scope": "cross_section",
                "label_mode": label_mode,
            }
            from core.research import yhat_tf_desk as desk

            with desk.factory_scope("HT"):
                weights_ok = bool(save_transformer_pending(state, weight_meta))
        except Exception:  # noqa: BLE001
            logger.exception("horizon ht pending weights failed %s", h)
            weights_ok = False
    report["persisted"] = {
        "success": bool(weights_ok),
        "skipped": not bool(weights_ok),
        "weights_pending": bool(weights_ok),
        "reason": None if weights_ok else "no_run_id_or_save_failed",
    }
    fit_s = float((report.get("timing") or {}).get("fit_s") or 0.0)
    if hold_n > 0:
        _emit(
            f"transformer holdout final "
            f"AUC={_fmt_log_metric(oos_tf.get('auc'))} "
            f"Brier={_fmt_log_metric(oos_tf.get('brier'))} "
            f"Acc={_fmt_log_metric(oos_tf.get('acc_at_50'))} "
            f"n={int(len(preds))} device={trained.get('device')} "
            f"elapsed={fit_s:.1f}s"
            + (" weights=pending" if weights_ok else "")
        )
    else:
        # 执行套全样本：没有 Holdout，日志不写 AUC / Brier / Acc
        _emit(
            f"transformer full-sample done "
            f"n_train={int(train_idx_arr.shape[0])} "
            f"device={trained.get('device')} "
            f"elapsed={fit_s:.1f}s"
            + (" weights=pending" if weights_ok else "")
        )
    return _with_log(report)


__all__ = [
    "YHAT_HT_DIR",
    "HT_HEADS",
    "HT_SEQ_KIND",
    "HT_DEFAULT_SEQ_LEN",
    "HT_MIN_INTRADAY_BARS",
    "normalize_ht_train_stage",
    "resolve_ht_lr",
    "ht_root",
    "ht_head_dir",
    "ht_last_path",
    "ht_fit_curve_path",
    "load_ht_last",
    "save_ht_last",
    "clear_ht_last",
    "write_ht_fit_artifacts",
    "archive_ht_run",
    "migrate_ht_last_to_versions",
    "build_intraday_sequences",
    "apply_ht_cross_section_z",
    "fit_horizon_ht_report",
]
