"""Arm·T 训练 / 推理。train 尾切 val 选权/早停；Holdout 每 epoch 只测、不选权。"""

from __future__ import annotations

import logging
import math
import os
import random
import time as _time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.research.oo_rank_lambdarank import LAMBDARANK_TRUNCATION_LEVEL
from core.research.yhat_transformer.fit_curve import (
    RANK_VAL_NDCG_TIE,
    append_fit_curve,
    finite_num,
    val_score_mark,
)
from core.research.yhat_transformer.heads import (
    ARM_T_BATCH,
    ARM_T_BATCH_MAX,
    ARM_T_BATCH_MIN,
    ARM_T_D_MODEL,
    ARM_T_EPOCHS,
    ARM_T_NLAYERS,
    ARM_T_PATIENCE,
    ARM_T_VAL_FRAC,
    ARM_T_VAL_FRAC_MAX,
    ARM_T_VAL_FRAC_MIN,
)

logger = logging.getLogger(__name__)


def _require_torch():
    try:
        import torch
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "需要 PyTorch：.venv/bin/python -m pip install torch"
        ) from exc
    return torch


def _seed_all(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch = _require_torch()
    torch.manual_seed(seed)


def _cosine_warmup_lr_mult(
    step: int,
    *,
    warmup: int = 0,
    total: int,
    min_ratio: float = 0.01,
) -> float:
    """线性 warmup → cosine 衰减到 ``min_ratio * base_lr``。``step`` 为已完成步数（≥1）。

    训练入口默认传入 ``total_steps // 10``；此处 ``warmup`` 缺省 0 仅作函数默认。
    """
    s = max(0, int(step))
    w = max(0, int(warmup))
    t = max(1, int(total))
    lo = max(0.0, min(1.0, float(min_ratio)))
    if w > 0 and s <= w:
        return float(s) / float(w)
    denom = max(1, t - w)
    progress = min(1.0, max(0.0, float(s - w) / float(denom)))
    cos = 0.5 * (1.0 + math.cos(math.pi * progress))
    return float(lo + (1.0 - lo) * cos)


def _owned_f32(arr: np.ndarray) -> np.ndarray:
    """可写 float32 拷贝（避免与面板共享存储后 clip 再翻倍）。"""
    out = np.array(arr, dtype=np.float32, copy=True)
    if not out.flags.writeable:
        out = np.array(out, dtype=np.float32, copy=True)
    return out


def _impute_seq_median(
    X: np.ndarray,
    row_ids: Sequence[int],
    *,
    seed: int,
) -> Optional[List[float]]:
    """用训练行的逐列中位数填非有限值。中位数看最多 2 万行，再写回整张序列。"""
    from core.research.yhat_transformer.seq_dataset import (
        FactorWindowView,
        fill_nonfinite_inplace,
        sample_train_rows,
    )

    if isinstance(X, FactorWindowView):
        return X.impute_median(row_ids, seed=int(seed))
    if not row_ids or X.size <= 0:
        return None
    tr_np = sample_train_rows(row_ids, int(seed))
    sample = np.asarray(X[tr_np], dtype=np.float64)
    flat = sample.reshape(-1, sample.shape[-1])
    med = np.nanmedian(flat, axis=0).astype(np.float32)
    med = np.where(np.isfinite(med), med, np.float32(0.0)).astype(np.float32)
    fill_nonfinite_inplace(X, med)
    return [float(v) for v in med.tolist()]


def _clip_inplace_rows(
    X: np.ndarray,
    gap: np.ndarray,
    row_ids: Sequence[int],
    *,
    seed: int,
) -> Optional[Dict[str, Any]]:
    """按 train 行估计分位，原地 clip X/gap（勿再分配全量副本）。

    返回每维 1%/99% 上下界，供版本权重在新日期上按同一分位裁切。
    """
    from core.research.yhat_transformer.seq_dataset import (
        FactorWindowView,
        sample_train_rows,
    )

    if isinstance(X, FactorWindowView):
        return X.clip_train(gap, row_ids, seed=int(seed))
    if not row_ids:
        return None
    tr_np = sample_train_rows(row_ids, int(seed))
    sample = X[tr_np]
    flat = sample.reshape(-1, sample.shape[-1])
    lo = np.nanpercentile(flat, 1.0, axis=0).astype(np.float32)
    hi = np.nanpercentile(flat, 99.0, axis=0).astype(np.float32)
    np.clip(X, lo, hi, out=X)
    g_s = gap[tr_np]
    gap_lo = float(np.nanpercentile(g_s, 1.0))
    gap_hi = float(np.nanpercentile(g_s, 99.0))
    np.clip(gap, gap_lo, gap_hi, out=gap)
    return {
        "x_lo": [float(v) for v in lo.tolist()],
        "x_hi": [float(v) for v in hi.tolist()],
        "gap_lo": gap_lo,
        "gap_hi": gap_hi,
    }


def _group_row_lists(
    dates: Sequence[str],
    indices: Sequence[int],
    *,
    min_group: int = 2,
) -> List[List[int]]:
    """按决策日把行索引收成整日组（不足 ``min_group`` 丢弃）。"""
    by: Dict[str, List[int]] = {}
    for i in indices:
        d = str(dates[int(i)])[:10]
        if not d:
            continue
        by.setdefault(d, []).append(int(i))
    out = [rows for rows in by.values() if len(rows) >= int(min_group)]
    out.sort(key=lambda rows: str(dates[rows[0]])[:10])
    return out


def _iter_group_batches(
    groups: Sequence[Sequence[int]],
    *,
    max_rows: int,
    shuffle: bool,
    rng: np.random.RandomState,
):
    """把日组打包成不超过 ``max_rows`` 的 batch（整组不拆）。"""
    order = list(range(len(groups)))
    if shuffle:
        rng.shuffle(order)
    cap = max(8, int(max_rows or 128))
    bucket: List[int] = []
    bucket_n = 0
    for gi in order:
        g = list(groups[int(gi)])
        if not g:
            continue
        if bucket and bucket_n + len(g) > cap:
            yield bucket
            bucket = []
            bucket_n = 0
        if len(g) > cap and not bucket:
            # 超大截面：仍整组交出（排序损失按日计算，不可拆）
            yield g
            continue
        bucket.extend(g)
        bucket_n += len(g)
    if bucket:
        yield bucket


# Holdout / val 的 NDCG@K；与卡片第三格同口径。训练截断与 Arm·L 同一常量。
_NDCG_AT_K = 30
_LAMBDARANK_TRUNCATION = LAMBDARANK_TRUNCATION_LEVEL


def _uniq_days(dates_batch: Sequence[str]) -> List[str]:
    uniq: List[str] = []
    seen = set()
    for d in dates_batch:
        ds = str(d)[:10]
        if not ds or ds in seen:
            continue
        seen.add(ds)
        uniq.append(ds)
    return uniq


def _day_row_index(dates_batch: Sequence[str], day: str):
    torch = _require_torch()
    mask = [i for i, x in enumerate(dates_batch) if str(x)[:10] == day]
    return torch.as_tensor(mask, dtype=torch.long)


def _regression_batch_loss(pred, yb):
    """回归头损失：逐点 MSE。预测和标签都是百分点。"""
    torch = _require_torch()
    if pred.numel() <= 0:
        return pred.sum() * 0.0
    return torch.nn.functional.mse_loss(pred, yb, reduction="mean")


def _lambdarank_group_loss(pred, yb, *, truncation: int = _LAMBDARANK_TRUNCATION):
    """一天一组的 LambdaRank 成对损失（返回整天归一化后的和）。

    标签按收益排成稠密名次 ``0..n-1``（收益高 = 名次高）。``w_ij`` 用当前分数的名次断开梯度，
    只沿 ``ŷ_i - ŷ_j`` 反传。一对里至少有一个落在当前前 ``truncation`` 名才计入；
    外层从高到低扫这些位置，只和更靠后的位置配对，每对只算一次。

    鲁棒性对齐 LightGBM ``lambdarank_norm``（默认开）：整天 λ 质量乘
    ``log2(1+S)/S``。IDCG 只用前 ``truncation`` 名，尾部不稀释头部。
    反方向且分差已经很大时，softplus 的梯度停在满强度附近，不再用
    ``|分数差|`` 把大错压没。

    不再除以 pair 数。``S`` 已经随截面宽度涨，``log2(1+S)/S`` 把整天梯度压到
    ``O(log S)``。A 股一日约 1500 只、截断 30 时 pair 约 4.4e4，再取平均会把
    loss 和参数梯度压没。
    """
    torch = _require_torch()
    finite = torch.isfinite(pred) & torch.isfinite(yb)
    if int(finite.sum().item()) < 2:
        return pred.sum() * 0.0
    if not bool(finite.all().item()):
        pred = pred[finite]
        yb = yb[finite]
    n = int(pred.shape[0])
    k = max(1, min(int(truncation), n))
    # 稠密名次：argsort 升序，收益最高的名次是 n-1。平局按原序相邻排开，与 Arm·L 一致。
    order_y = torch.argsort(yb.detach(), stable=True)
    ranks = torch.empty(n, dtype=pred.dtype, device=pred.device)
    ranks[order_y] = torch.arange(n, dtype=pred.dtype, device=pred.device)
    order = torch.argsort(pred.detach(), descending=True, stable=True)
    pos = torch.arange(n, dtype=pred.dtype, device=pred.device)
    discount = 1.0 / torch.log2(pos + 2.0)
    # LightGBM CalMaxDCGAtK(truncation)：理想名次只累加前 k 个位置。
    ideal_gain = torch.arange(n - 1, n - 1 - k, -1, dtype=pred.dtype, device=pred.device)
    idcg = (ideal_gain * discount[:k]).sum().clamp_min(1e-6)
    s_i = pred[order[:k]].unsqueeze(1)
    s_j = pred[order].unsqueeze(0)
    r_i = ranks[order[:k]].unsqueeze(1)
    r_j = ranks[order].unsqueeze(0)
    d_i = discount[:k].unsqueeze(1)
    d_j = discount.unsqueeze(0)
    sign = torch.sign(r_i - r_j)
    oriented = sign * (s_i - s_j)
    weight = ((r_i - r_j).abs() * (d_i - d_j).abs() / idcg).detach()
    pair = torch.nn.functional.softplus(-oriented) * weight
    j_pos = pos.unsqueeze(0)
    i_pos = pos[:k].unsqueeze(1)
    keep = j_pos > i_pos
    pair = pair.masked_fill(~keep, 0.0)
    # sum |λ| 的对数压缩。分母断开，不把归一化本身再求导。
    sig = torch.sigmoid(-oriented.detach())
    mass = (weight * sig).masked_fill(~keep, 0.0).sum() * 2.0
    if float(mass.detach()) > 0.0:
        pair = pair * (torch.log2(1.0 + mass) / mass).detach()
    return pair.sum()


def _listnet_group_loss(
    pred,
    yb,
    *,
    tau_y: float = 1.0,
    tau_s: float = 1.0,
):
    """一天一组的 ListNet：标签日内 z → P，分数 → Q，交叉熵。

    ``P=softmax(z(y)/τ_y)``，``Q=softmax(s/τ_s)``，``L=-Σ P log Q``。
    不对 n 取平均，便于和 MSE 用 λ 加权。
    """
    torch = _require_torch()
    finite = torch.isfinite(pred) & torch.isfinite(yb)
    if int(finite.sum().item()) < 2:
        return pred.sum() * 0.0
    if not bool(finite.all().item()):
        pred = pred[finite]
        yb = yb[finite]
    y_det = yb.detach()
    y_z = (y_det - y_det.mean()) / (y_det.std(unbiased=False) + 1e-6)
    ty = max(float(tau_y), 1e-6)
    ts = max(float(tau_s), 1e-6)
    p = torch.softmax(y_z / ty, dim=0)
    log_q = torch.log_softmax(pred / ts, dim=0)
    return -(p * log_q).sum()


def _listnet_batch_loss(
    pred,
    yb,
    dates_batch: Sequence[str],
    *,
    tau_y: float = 1.0,
    tau_s: float = 1.0,
):
    """多日 ListNet：各日损失取均值。"""
    torch = _require_torch()
    if pred.numel() <= 1:
        return pred.sum() * 0.0
    uniq = _uniq_days(dates_batch)
    if len(uniq) <= 1:
        return _listnet_group_loss(pred, yb, tau_y=tau_y, tau_s=tau_s)
    losses = []
    for d in uniq:
        idx = _day_row_index(dates_batch, d).to(device=pred.device)
        if int(idx.numel()) < 2:
            continue
        losses.append(
            _listnet_group_loss(
                pred.index_select(0, idx),
                yb.index_select(0, idx),
                tau_y=tau_y,
                tau_s=tau_s,
            )
        )
    if not losses:
        return pred.sum() * 0.0
    return torch.stack(losses).mean()


def _regression_fused_batch_loss(
    pred,
    yb,
    dates_batch: Sequence[str],
    *,
    listnet_weight: float,
    tau_y: float = 1.0,
    tau_s: float = 1.0,
):
    """回归融合：逐点 MSE + λ·ListNet（按日）。"""
    mse = _regression_batch_loss(pred, yb)
    w = float(listnet_weight)
    if w <= 0.0:
        return mse
    ln = _listnet_batch_loss(
        pred, yb, dates_batch, tau_y=tau_y, tau_s=tau_s
    )
    return mse + w * ln


def _rank_batch_loss(pred, yb, dates_batch: Sequence[str]):
    """排序头的 LambdaRank 项。只比较名次，不拟合分数数值，也不减日内均值。"""
    torch = _require_torch()
    if pred.numel() <= 1:
        return pred.sum() * 0.0
    uniq = _uniq_days(dates_batch)
    if len(uniq) <= 1:
        return _lambdarank_group_loss(pred, yb)
    losses = []
    for d in uniq:
        idx = _day_row_index(dates_batch, d).to(device=pred.device)
        if int(idx.numel()) < 2:
            continue
        losses.append(
            _lambdarank_group_loss(
                pred.index_select(0, idx), yb.index_select(0, idx)
            )
        )
    if not losses:
        return pred.sum() * 0.0
    return torch.stack(losses).mean()


def _rank_fused_batch_loss(
    pred,
    yb,
    dates_batch: Sequence[str],
    *,
    listnet_weight: float,
    tau_y: float = 1.5,
    tau_s: float = 1.5,
):
    """排序融合：``LambdaRank + α·ListNet``（按日）。

    默认 α=0，只留 LambdaRank。α>0 才加 ListNet（τ 默认 1.5）。
    """
    lr = _rank_batch_loss(pred, yb, dates_batch)
    w = float(listnet_weight)
    if w != w or w <= 0.0:
        return lr
    ln = _listnet_batch_loss(
        pred, yb, dates_batch, tau_y=tau_y, tau_s=tau_s
    )
    return lr + w * ln


def _resolve_loss(
    loss: Optional[str], *, task_type: Optional[str] = None
) -> str:
    """Arm·T：回归锁 ``mse``；排序锁 ``lambdarank``。"""
    name = str(loss or "mse").strip().lower()
    if str(task_type or "").strip().lower() == "rank" or name == "lambdarank":
        return "lambdarank"
    return "mse"


def _is_rank_task(
    *, task_type: Optional[str] = None, loss: Optional[str] = None
) -> bool:
    """排序语义：``task_type=rank`` 或 ``loss=lambdarank``。"""
    if str(task_type or "").strip().lower() == "rank":
        return True
    return str(loss or "").strip().lower() == "lambdarank"


def _parse_nonneg_float(raw: Any, default: float = 0.0) -> float:
    try:
        w = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if w != w:
        return float(default)
    return max(0.0, w)


# 回归：纯 MSE。排序：纯 LambdaRank（截断 30）。显式权重大于 0 才加 ListNet。
_DEFAULT_LISTNET_WEIGHT = 0.0
_DEFAULT_RANK_LISTNET_WEIGHT = 0.0
_DEFAULT_RANK_LISTNET_TAU = 1.5


def _resolve_listnet_weight(
    _loss_name: str = "mse", listnet_weight: Optional[float] = None
) -> float:
    """回归头 ListNet 辅助权重 λ≥0。

    优先函数入参；否则 ``TRANSFORMER_LISTNET_WEIGHT``；
    再否则默认 ``0``（纯 MSE）。显式大于 0 才加 ListNet。
    """
    if listnet_weight is not None:
        return _parse_nonneg_float(listnet_weight, _DEFAULT_LISTNET_WEIGHT)
    raw = os.environ.get("TRANSFORMER_LISTNET_WEIGHT")
    if raw is None or str(raw).strip() == "":
        return float(_DEFAULT_LISTNET_WEIGHT)
    return _parse_nonneg_float(raw, _DEFAULT_LISTNET_WEIGHT)


def _resolve_rank_listnet_weight(
    rank_listnet_weight: Optional[float] = None,
) -> float:
    """排序融合里 ListNet 辅助权重 α≥0；默认 0（纯 LambdaRank）。

    ``L = LambdaRank + α·ListNet``。``TRANSFORMER_RANK_LISTNET_WEIGHT`` 可覆盖。
    """
    if rank_listnet_weight is not None:
        return _parse_nonneg_float(
            rank_listnet_weight, _DEFAULT_RANK_LISTNET_WEIGHT
        )
    raw = os.environ.get("TRANSFORMER_RANK_LISTNET_WEIGHT")
    if raw is None or str(raw).strip() == "":
        return float(_DEFAULT_RANK_LISTNET_WEIGHT)
    return _parse_nonneg_float(raw, _DEFAULT_RANK_LISTNET_WEIGHT)


def _resolve_rank_listnet_tau(tau: Optional[float] = None) -> float:
    """排序 ListNet 温度 τ>0；默认 1.5（标签平滑）。

    ``TRANSFORMER_RANK_LISTNET_TAU`` 可覆盖。
    """
    if tau is not None:
        v = _parse_nonneg_float(tau, _DEFAULT_RANK_LISTNET_TAU)
        return max(1e-6, v if v > 0.0 else float(_DEFAULT_RANK_LISTNET_TAU))
    raw = os.environ.get("TRANSFORMER_RANK_LISTNET_TAU")
    if raw is None or str(raw).strip() == "":
        return float(_DEFAULT_RANK_LISTNET_TAU)
    v = _parse_nonneg_float(raw, _DEFAULT_RANK_LISTNET_TAU)
    return max(1e-6, v if v > 0.0 else float(_DEFAULT_RANK_LISTNET_TAU))


_WEIGHT_DECAY = 1e-3


def _adamw(model, lr: float):
    """AdamW。``bias`` 与 LayerNorm 的 ``weight`` 不衰减，其余 ``1e-3``。"""
    torch = _require_torch()
    owners = {}
    for mod_name, mod in model.named_modules():
        for pname, param in mod.named_parameters(recurse=False):
            full = f"{mod_name}.{pname}" if mod_name else pname
            owners[full] = mod
    decay = []
    free = []
    for name, param in model.named_parameters():
        if not param.requires_grad:
            continue
        leaf = name.rsplit(".", 1)[-1]
        owner = owners.get(name)
        if leaf == "bias" or (
            leaf == "weight" and isinstance(owner, torch.nn.LayerNorm)
        ):
            free.append(param)
        else:
            decay.append(param)
    groups = []
    if decay:
        groups.append({"params": decay, "weight_decay": _WEIGHT_DECAY})
    if free:
        groups.append({"params": free, "weight_decay": 0.0})
    return torch.optim.AdamW(groups, lr=float(lr), weight_decay=0.0)


def _configure_torch_threads() -> int:
    """Arm·T 的 intra-op 线程。默认 4。

    BLAS / OpenMP 仍由启动环境保持 1，LightGBM 不跟着放大。
    全局面板的 PyTorch 高级索引已改成小 batch 的 NumPy 切片。
    """
    torch = _require_torch()
    try:
        n = int(os.environ.get("TORCH_NUM_THREADS") or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        n = 4
    n = max(1, n)
    try:
        torch.set_num_threads(n)
        try:
            torch.set_num_interop_threads(1)
        except Exception:
            pass
    except Exception:
        return 1
    return n


def _batch_to_device(*arrays: np.ndarray, rows: np.ndarray, device) -> tuple:
    """按行从 numpy 取小 batch 再 as_tensor，避免 X_t[idx] OpenMP 高级索引崩溃。"""
    torch = _require_torch()
    out = []
    for arr in arrays:
        sl = np.ascontiguousarray(arr[rows])
        t = torch.as_tensor(sl, device=device)
        out.append(t)
    return tuple(out)


def _maybe_subsample(
    train_idx: Sequence[int],
    *,
    max_train_rows: Optional[int],
    seed: int,
) -> List[int]:
    tr = list(train_idx)
    cap = int(max_train_rows or 0)
    if cap <= 0 or len(tr) <= cap:
        return tr
    rng = np.random.RandomState(int(seed))
    pick = rng.choice(len(tr), size=cap, replace=False)
    return [tr[int(i)] for i in sorted(pick.tolist())]


def _subsample_whole_groups(
    dates: Sequence[str],
    indices: Sequence[int],
    *,
    max_rows: Optional[int],
    seed: int,
    latest: bool = False,
    min_group: int = 2,
) -> List[int]:
    """按决策日整组抽样。一组放不进剩余名额就停，不再改收更小的日期。"""
    groups = _group_row_lists(dates, indices, min_group=min_group)
    if not groups:
        return []
    cap = int(max_rows or 0)
    total = sum(len(g) for g in groups)
    if cap <= 0 or total <= cap:
        return [int(i) for i in indices]
    order = list(range(len(groups)))
    if latest:
        order.reverse()
    else:
        rng = np.random.RandomState(int(seed))
        rng.shuffle(order)
    kept: List[int] = []
    n = 0
    for gi in order:
        g = groups[int(gi)]
        if n + len(g) > cap:
            if n == 0:
                return list(g)
            # 放不进就停。再往后挑更小的日期会偏向股票少的截面。
            break
        kept.extend(g)
        n += len(g)
    return kept



def split_train_val_indices(
    dates: Sequence[str],
    train_idx: Sequence[int],
    *,
    val_frac: float = ARM_T_VAL_FRAC,
) -> Tuple[List[int], List[int]]:
    """按日历从训练集末尾切 val（不动 Holdout）。

    ``val_frac`` 钳在 ``ARM_T_VAL_FRAC_MIN``–``ARM_T_VAL_FRAC_MAX``（默认 5%–10%）。
    至少 2 个验证日，训练日至少留 3 天；日历太短则整段训练、无 val。
    """
    row_days = [str(dates[i])[:10] for i in train_idx]
    uniq = sorted({d for d in row_days if d})
    if len(uniq) < 8:
        return list(train_idx), []
    frac = min(
        float(ARM_T_VAL_FRAC_MAX),
        max(float(ARM_T_VAL_FRAC_MIN), float(val_frac if val_frac else ARM_T_VAL_FRAC)),
    )
    n_val = max(2, int(round(len(uniq) * frac)))
    n_val = min(n_val, len(uniq) - 3)
    if n_val < 2:
        return list(train_idx), []
    val_days = set(uniq[-n_val:])
    tr: List[int] = []
    va: List[int] = []
    for i in train_idx:
        d = str(dates[i])[:10]
        (va if d in val_days else tr).append(int(i))
    if len(tr) < 8:
        return list(train_idx), []
    return tr, va


def train_arm_t(
    seq_panel: Any,
    train_idx: Sequence[int],
    *,
    d_model: int = ARM_T_D_MODEL,
    nhead: int = 4,
    nlayers: int = ARM_T_NLAYERS,
    dropout: float = 0.1,
    epochs: int = ARM_T_EPOCHS,
    batch_size: int = ARM_T_BATCH,
    lr: float = 1e-3,
    seed: int = 42,
    device: Optional[str] = None,
    max_train_rows: Optional[int] = None,
    loss: str = "mse",
    listnet_weight: Optional[float] = None,
    rank_listnet_weight: Optional[float] = None,
    rank_listnet_tau: Optional[float] = None,
    task_type: Optional[str] = None,
    holdout_idx: Optional[Sequence[int]] = None,
    val_idx: Optional[Sequence[int]] = None,
    val_frac: float = ARM_T_VAL_FRAC,
    patience: int = ARM_T_PATIENCE,
    init_state: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, Dict[str, Any]]:
    """Arm·T 训练（固定调用方 seed，默认 42）。

    默认从训练日历末尾切 val（``val_frac`` 钳 5%–10%）。选权：回归头看 val
    ``mse``（越小越好），排序头看 val ``NDCG@30``（越大越好）。排序回撤小于
    ``RANK_VAL_NDCG_TIE`` 仍留下较新一轮，历史最高不往下调；差过该值才计入
    ``patience``。``patience>0`` 时早停。``holdout_idx`` 每个 epoch
    ``no_grad`` 打指标，不反传、不选权重。无 val 时退回 ``save=last``。
    回归：纯 MSE。``listnet_weight`` / ``TRANSFORMER_LISTNET_WEIGHT`` >0
    时才加 ListNet。排序：纯 LambdaRank（截断前 30，
    ``|ΔNDCG|`` 加权，不采样）。``rank_listnet_weight`` /
    ``TRANSFORMER_RANK_LISTNET_WEIGHT`` >0 时才加 ListNet（τ 默认 1.5）。
    带 ListNet 或排序都按整日组 batch。``bias`` 与 LayerNorm 的 weight
    不进权重衰减。
    """
    torch = _require_torch()
    from core.research.yhat_transformer.model import (
        ArmTModel,
        count_parameters,
        pick_device,
    )

    import gc

    _seed_all(int(seed))
    n_threads = _configure_torch_threads()
    dev = pick_device(device)
    rank_task = _is_rank_task(task_type=task_type, loss=loss)
    loss_name = _resolve_loss(loss, task_type=task_type)
    listnet_w = 0.0
    rank_listnet_w = 0.0
    listnet_tau = 1.0
    if rank_task:
        rank_listnet_w = _resolve_rank_listnet_weight(rank_listnet_weight)
        listnet_tau = _resolve_rank_listnet_tau(rank_listnet_tau)
    else:
        listnet_w = _resolve_listnet_weight(loss_name, listnet_weight)
    # 排序，或回归融合 ListNet：都按整日组取 batch。
    day_batched = rank_task or listnet_w > 0.0
    # Holdout 卡片：排序头打 NDCG；回归（含融合）仍打 MSE。
    grouped = rank_task
    # 先切 val（不动 Holdout），再只 subsample 拟合日。
    if val_idx is None:
        tr_full, va = split_train_val_indices(
            seq_panel.dates, list(train_idx), val_frac=float(val_frac)
        )
    else:
        va = list(val_idx)
        va_set = {int(i) for i in va}
        tr_full = [int(i) for i in train_idx if int(i) not in va_set]
        if len(tr_full) < 8:
            tr_full, va = list(train_idx), []
    if day_batched:
        tr = _subsample_whole_groups(
            seq_panel.dates,
            tr_full,
            max_rows=max_train_rows,
            seed=seed,
        )
    else:
        tr = _maybe_subsample(
            tr_full, max_train_rows=max_train_rows, seed=seed
        )

    # 因子序列是窗口视图，因子行只存一份，按 batch 再取。价量序列仍拷成可写缓冲。
    from core.research.yhat_transformer.seq_dataset import FactorWindowView

    windowed = isinstance(seq_panel.X, FactorWindowView)
    Xseq = seq_panel.X if windowed else _owned_f32(seq_panel.X)
    gap = _owned_f32(seq_panel.gap)
    y = _owned_f32(seq_panel.y)
    day_s = [str(d)[:10] for d in seq_panel.dates]
    code_s = [str(c) for c in list(getattr(seq_panel, "codes", []) or [])]
    if not windowed:
        try:
            seq_panel.X = np.empty((0, 0, 0), dtype=np.float32)
            seq_panel.gap = np.empty((0,), dtype=np.float32)
            seq_panel.y = np.empty((0,), dtype=np.float32)
        except Exception:
            pass
    gc.collect()
    if int(d_model) % max(1, int(nhead)) != 0:
        raise ValueError(
            f"d_model={int(d_model)} 须能被 nhead={int(nhead)} 整除"
        )
    seq_clip = None
    if tr:
        # 勿对 train×L 全量 reshape 再 percentile（80 万×20 会爆内存/换页假死）
        x_median = _impute_seq_median(Xseq, tr, seed=int(seed))
        seq_clip = _clip_inplace_rows(Xseq, gap, tr, seed=int(seed))
        if seq_clip is not None and x_median is not None:
            seq_clip["x_median"] = x_median
    gc.collect()

    def _count_days(rows: Sequence[int]) -> int:
        seen = set()
        n_days = len(day_s)
        for i in rows:
            ii = int(i)
            if 0 <= ii < n_days and day_s[ii]:
                seen.add(day_s[ii])
        return len(seen)

    n_tr_days = _count_days(tr)
    n_va_days = _count_days(va)
    xseq_mb = Xseq.nbytes / 1e6
    bs = max(ARM_T_BATCH_MIN, min(ARM_T_BATCH_MAX, int(batch_size or ARM_T_BATCH)))
    print(
        f"    transformer build d_model={d_model} layers={nlayers} "
        f"n_train={len(tr)} train_days={n_tr_days} "
        f"n_val={len(va)} val_days={n_va_days} "
        f"batch={bs} device={dev} "
        f"Xseq={xseq_mb:.0f}MB{'' if not windowed else ' window'}",
        flush=True,
    )
    model = ArmTModel(
        d_seq_in=int(Xseq.shape[-1]),
        d_model=int(d_model),
        nhead=int(nhead),
        nlayers=int(nlayers),
        dropout=float(dropout),
    ).to(dev)
    if init_state:
        try:
            model.load_state_dict(init_state, strict=True)
        except RuntimeError as exc:
            raise ValueError(f"预训练权重与当前结构不一致：{exc}") from exc
        print("    transformer init=pretrain", flush=True)
    print(
        f"    transformer model ready n_params={count_parameters(model)}",
        flush=True,
    )
    # 保持 numpy 面板；按 batch as_tensor，勿对全量 X_t[idx]（libtorch OpenMP 曾 SIGSEGV）
    if not Xseq.flags["C_CONTIGUOUS"]:
        Xseq = np.ascontiguousarray(Xseq)
    if not gap.flags["C_CONTIGUOUS"]:
        gap = np.ascontiguousarray(gap)
    if not y.flags["C_CONTIGUOUS"]:
        y = np.ascontiguousarray(y)
    print(
        f"    transformer buffers ready n_params={count_parameters(model)} "
        f"Xseq={Xseq.nbytes/1e6:.0f}MB{'' if not windowed else ' window'} "
        f"(batch via numpy, no full torch index)",
        flush=True,
    )

    base_lr = float(lr)
    opt = _adamw(model, base_lr)
    rng = np.random.RandomState(int(seed))
    global_step = 0
    tr_arr = np.asarray(tr, dtype=np.int64)
    va_arr = np.asarray(va, dtype=np.int64) if va else np.zeros((0,), dtype=np.int64)
    if va_arr.size:
        va_arr = va_arr[(va_arr >= 0) & (va_arr < int(y.shape[0]))]
    # Holdout 可能是 ndarray，不能写 `if x` / `x or []`
    holdout_src = [] if holdout_idx is None else holdout_idx
    holdout_arr = np.asarray(holdout_src, dtype=np.int64)
    if holdout_arr.size:
        holdout_arr = holdout_arr[
            (holdout_arr >= 0) & (holdout_arr < int(y.shape[0]))
        ]
    select_on_val = bool(va_arr.size)
    patience_n = max(0, int(patience))
    save_mode = "best_val" if select_on_val else "last"
    tr_groups = (
        _group_row_lists(day_s, tr_arr.tolist(), min_group=2) if day_batched else []
    )
    if day_batched and tr_groups:
        steps_per_ep = max(
            1,
            sum(
                1
                for _ in _iter_group_batches(
                    tr_groups, max_rows=bs, shuffle=False, rng=np.random.RandomState(0)
                )
            ),
        )
    else:
        steps_per_ep = max(1, int(math.ceil(tr_arr.size / float(bs))))
    total_steps = max(1, int(steps_per_ep) * max(1, int(epochs)))
    # 默认暖机 = 总步数的 1/10；TRANSFORMER_WARMUP_STEPS 可覆盖。
    raw_warmup = os.environ.get("TRANSFORMER_WARMUP_STEPS")
    if raw_warmup is None or str(raw_warmup).strip() == "":
        warmup_steps = max(0, total_steps // 10)
    else:
        try:
            warmup_steps = int(raw_warmup)
        except ValueError:
            warmup_steps = max(0, total_steps // 10)
    warmup_steps = max(0, min(int(warmup_steps), int(total_steps)))
    # 步日志：默认每 10 步；TRANSFORMER_LOG_EVERY=N 可覆盖
    try:
        log_every = int(os.environ.get("TRANSFORMER_LOG_EVERY") or 0)
    except ValueError:
        log_every = 0
    if log_every <= 0:
        log_every = 10
    if rank_task:
        if rank_listnet_w > 0.0:
            loss_note = (
                f"lambdarank+listnetλ={rank_listnet_w:g} τ={listnet_tau:g} "
                f"trunc={_LAMBDARANK_TRUNCATION}"
            )
        else:
            loss_note = f"lambdarank trunc={_LAMBDARANK_TRUNCATION}"
    elif listnet_w > 0.0:
        loss_note = f"mse+listnetλ={listnet_w:g}"
    else:
        loss_note = "mse"
    print(
        f"    transformer fit start loss={loss_note} lr={base_lr:.2e} "
        f"wd={_WEIGHT_DECAY:g} sched=cosine warmup={warmup_steps} "
        f"total_steps={total_steps} "
        f"threads={n_threads} batch={bs} steps/ep={steps_per_ep} log_every={log_every} "
        f"epochs={epochs} patience={patience_n} save={save_mode} "
        f"monitor={'mse' if not rank_task else 'ndcg30'} "
        f"n_tr={tr_arr.size} train_days={n_tr_days} "
        f"n_va={va_arr.size} val_days={n_va_days} n_ho={holdout_arr.size}"
        + (
            f" n_groups={len(tr_groups)} "
            f"group_med={sorted(len(g) for g in tr_groups)[len(tr_groups) // 2]}"
            if day_batched and tr_groups
            else ""
        ),
        flush=True,
    )

    def _set_lr(step: int) -> float:
        mult = _cosine_warmup_lr_mult(
            step, warmup=warmup_steps, total=total_steps, min_ratio=0.01
        )
        cur = base_lr * mult
        for pg in opt.param_groups:
            pg["lr"] = cur
        return cur

    def _lr_now() -> float:
        try:
            return float(opt.param_groups[0].get("lr") or base_lr)
        except Exception:
            return base_lr

    # warmup 约定 step≥1；若从 0 起则首步 lr=0，等于白跑一步
    _set_lr(1)

    def _epoch(row_ids: np.ndarray, *, ep: int) -> Tuple[float, float]:
        """训练一个 epoch，返回 (mean_loss, last_grad_norm)。"""
        nonlocal global_step
        if row_ids.size <= 0:
            return float("nan"), float("nan")
        model.train(True)
        total = 0.0
        n_seen = 0
        last_gn = float("nan")
        if day_batched:
            groups = _group_row_lists(day_s, row_ids.tolist(), min_group=2)
            if not groups:
                return float("nan"), float("nan")
            batches = list(
                _iter_group_batches(groups, max_rows=bs, shuffle=True, rng=rng)
            )
        else:
            order = row_ids.copy()
            rng.shuffle(order)
            batches = [
                order[start : start + bs].tolist()
                for start in range(0, int(order.size), bs)
            ]
        n_steps = max(1, len(batches))
        t0 = _time.time()
        with torch.enable_grad():
            for si, rows in enumerate(batches):
                rows_np = np.asarray(rows, dtype=np.int64)
                xs, gg, yb = _batch_to_device(Xseq, gap, y, rows=rows_np, device=dev)
                opt.zero_grad(set_to_none=True)
                pred = model(xs, gg)
                day_batch = [day_s[int(r)] for r in rows]
                if rank_task:
                    loss = _rank_fused_batch_loss(
                        pred,
                        yb,
                        day_batch,
                        listnet_weight=rank_listnet_w,
                        tau_y=listnet_tau,
                        tau_s=listnet_tau,
                    )
                elif listnet_w > 0.0:
                    loss = _regression_fused_batch_loss(
                        pred, yb, day_batch, listnet_weight=listnet_w
                    )
                else:
                    loss = _regression_batch_loss(pred, yb)
                loss_v = float(loss.detach().item())
                nbs = int(yb.shape[0])
                total += loss_v * nbs
                n_seen += nbs
                loss.backward()
                gn = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                try:
                    last_gn = float(
                        gn.detach().item() if hasattr(gn, "detach") else gn
                    )
                except Exception:
                    last_gn = float(gn) if gn == gn else float("nan")
                opt.step()
                global_step += 1
                _set_lr(global_step + 1)  # 下一步（仍按「即将执行的步号」）
                if (si + 1) % log_every == 0 or (si + 1) == n_steps:
                    done = si + 1
                    elapsed = _time.time() - t0
                    speed = done / max(elapsed, 1e-6)
                    eta = (n_steps - done) / max(speed, 1e-6)
                    print(
                        f"    transformer step={global_step} "
                        f"ep={ep}/{epochs} [{done}/{n_steps}] "
                        f"loss={loss_v:.4f} avg={total / max(n_seen, 1):.4f} "
                        f"lr={_lr_now():.2e} grad={last_gn:.3f} "
                        f"{speed:.1f}it/s eta={eta:.0f}s",
                        flush=True,
                    )
                    _curve(
                        {
                            "k": "s",
                            "step": int(global_step),
                            "avg": total / max(n_seen, 1),
                        }
                    )
                del xs, gg, yb, loss
        return total / float(max(1, n_seen)), last_gn

    def _fmt4(v: Any) -> str:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return "nan"
        if x != x:
            return "nan"
        return f"{x:.4f}"

    def _score_rows(row_ids: np.ndarray) -> Optional[Dict[str, Any]]:
        """当前权重在给定行上的截面指标。不反传，不改权重。"""
        if row_ids.size <= 0:
            return None
        from core.research.yhat_transformer.metrics import (
            daily_cs_ic_report,
            holdout_mse,
            sign_hit,
        )

        was_training = bool(model.training)
        model.eval()
        outs: List[np.ndarray] = []
        try:
            with torch.no_grad():
                for start in range(0, int(row_ids.size), bs):
                    rows = row_ids[start : start + bs]
                    xs, gg = _batch_to_device(Xseq, gap, rows=rows, device=dev)
                    pred = model(xs, gg)
                    outs.append(pred.detach().cpu().numpy().astype(np.float64))
                    del xs, gg, pred
        finally:
            if was_training:
                model.train(True)
        preds = (
            np.concatenate(outs, axis=0)
            if outs
            else np.zeros((0,), dtype=np.float64)
        )
        ys = np.asarray(y[row_ids], dtype=np.float64)
        metas = [
            {
                "code": code_s[int(i)] if int(i) < len(code_s) else "",
                "date": day_s[int(i)] if int(i) < len(day_s) else "",
                "decision_date": day_s[int(i)] if int(i) < len(day_s) else "",
            }
            for i in row_ids.tolist()
        ]
        pack = daily_cs_ic_report(preds.tolist(), ys.tolist(), metas)
        pack["sign_hit"] = sign_hit(preds.tolist(), ys.tolist())
        if not grouped:
            pack["mse"] = holdout_mse(preds.tolist(), ys.tolist())
        pack["n"] = int(ys.shape[0])
        if grouped:
            from core.research.yhat_transformer.metrics import mean_daily_ndcg

            pack["cs_ndcg_30"] = mean_daily_ndcg(
                preds.tolist(), ys.tolist(), metas, k=_NDCG_AT_K
            )
        return pack

    def _eval_loss(row_ids: np.ndarray) -> float:
        """val 上的训练目标均值（只记日志；选权看 MSE / NDCG@30）。"""
        if row_ids.size <= 0:
            return float("nan")
        was_training = bool(model.training)
        model.eval()
        total = 0.0
        n_seen = 0
        try:
            with torch.no_grad():
                if day_batched:
                    groups = _group_row_lists(day_s, row_ids.tolist(), min_group=2)
                    batches = list(
                        _iter_group_batches(
                            groups,
                            max_rows=bs,
                            shuffle=False,
                            rng=np.random.RandomState(0),
                        )
                    )
                else:
                    batches = [
                        row_ids[start : start + bs].tolist()
                        for start in range(0, int(row_ids.size), bs)
                    ]
                for rows in batches:
                    rows_np = np.asarray(rows, dtype=np.int64)
                    xs, gg, yb = _batch_to_device(
                        Xseq, gap, y, rows=rows_np, device=dev
                    )
                    pred = model(xs, gg)
                    day_batch = [day_s[int(r)] for r in rows]
                    if rank_task:
                        loss = _rank_fused_batch_loss(
                            pred,
                            yb,
                            day_batch,
                            listnet_weight=rank_listnet_w,
                            tau_y=listnet_tau,
                            tau_s=listnet_tau,
                        )
                    elif listnet_w > 0.0:
                        loss = _regression_fused_batch_loss(
                            pred, yb, day_batch, listnet_weight=listnet_w
                        )
                    else:
                        loss = _regression_batch_loss(pred, yb)
                    nbs = int(yb.shape[0])
                    total += float(loss.detach().item()) * nbs
                    n_seen += nbs
                    del xs, gg, yb, loss, pred
        finally:
            if was_training:
                model.train(True)
        if n_seen <= 0:
            return float("nan")
        return total / float(n_seen)

    def _pack_epoch_row(ep: int, pack: Dict[str, Any]) -> Dict[str, Any]:
        row: Dict[str, Any] = {"epoch": int(ep)}
        keys = [
            "cs_rank_ic",
            "cs_icir",
            "cs_rank_icir",
            "sign_hit",
            "cs_top_mean_y",
        ]
        if grouped:
            keys.append("cs_ndcg_30")
        else:
            keys.append("mse")
        for key in keys:
            raw = pack.get(key)
            try:
                num = float(raw)
            except (TypeError, ValueError):
                num = float("nan")
            row[key] = num if num == num else None
        row["n"] = int(pack.get("n") or 0)
        return row

    def _curve(row: Dict[str, Any]) -> None:
        clean: Dict[str, Any] = {}
        for key, value in row.items():
            if key in ("k", "ep", "step"):
                clean[key] = value
                continue
            num = finite_num(value)
            if num is not None:
                clean[key] = num
        if not any(
            key in clean for key in ("avg", "rank_ic", "ndcg30", "mse", "val_rank_ic")
        ):
            return
        append_fit_curve(clean)

    holdout_by_epoch: List[Dict[str, Any]] = []
    val_by_epoch: List[Dict[str, Any]] = []
    best_state: Optional[Dict[str, Any]] = None
    best_epoch = 0
    best_score = float("-inf")
    best_rank_ic: Optional[float] = None
    best_mse: Optional[float] = None
    best_ndcg30: Optional[float] = None
    monitor_name = "mse" if not rank_task else "ndcg30"
    bad = 0
    stopped_epoch = 0
    t_fit0 = _time.time()
    for ep in range(1, max(1, int(epochs)) + 1):
        t_ep = _time.time()
        tr_loss, grad_n = _epoch(tr_arr, ep=ep)
        va_loss = _eval_loss(va_arr) if va_arr.size else float("nan")
        val_pack = None
        if va_arr.size:
            try:
                val_pack = _score_rows(va_arr)
            except Exception as exc:  # noqa: BLE001
                val_pack = None
                print(
                    f"    transformer ep={ep}/{epochs} val 失败："
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
        rank_ic_score = float("nan")
        mse_score = float("nan")
        ndcg_score = float("nan")
        if val_pack is not None:
            try:
                rank_ic_score = float(val_pack.get("cs_rank_ic"))
            except (TypeError, ValueError):
                rank_ic_score = float("nan")
            if not rank_task:
                try:
                    mse_score = float(val_pack.get("mse"))
                except (TypeError, ValueError):
                    mse_score = float("nan")
            else:
                try:
                    ndcg_score = float(val_pack.get("cs_ndcg_30"))
                except (TypeError, ValueError):
                    ndcg_score = float("nan")
            row_v = _pack_epoch_row(ep, val_pack)
            row_v["val_loss"] = (
                float(va_loss) if math.isfinite(va_loss) else None
            )
            val_by_epoch.append(row_v)
        # 回归：−mse；排序：NDCG@30。算不出时回退 −val_loss（越大越好）。
        if not rank_task and math.isfinite(mse_score):
            score = float(-mse_score)
            score_src = "mse"
        elif rank_task and math.isfinite(ndcg_score):
            score = float(ndcg_score)
            score_src = "ndcg30"
        elif math.isfinite(va_loss):
            score = float(-va_loss)
            score_src = "neg_val_loss"
        else:
            score = float("nan")
            score_src = "none"
        tag = "save=last"
        if select_on_val:
            tie = float(RANK_VAL_NDCG_TIE) if score_src == "ndcg30" else 0.0
            mark = val_score_mark(score, best_score, tie=tie)
            if mark in ("best", "tie"):
                if mark == "best":
                    best_score = float(score)
                    best_mse = float(mse_score) if math.isfinite(mse_score) else None
                    best_ndcg30 = (
                        float(ndcg_score) if math.isfinite(ndcg_score) else None
                    )
                best_epoch = int(ep)
                best_rank_ic = (
                    float(rank_ic_score) if math.isfinite(rank_ic_score) else None
                )
                bad = 0
                best_state = {
                    k: v.detach().cpu().clone() for k, v in model.state_dict().items()
                }
                tag = f"*best({score_src})" if mark == "best" else f"tie({score_src})"
            else:
                bad += 1
                tag = (
                    f"patience={bad}/{patience_n}"
                    if patience_n > 0
                    else "no-improve"
                )
        ep_sec = _time.time() - t_ep
        # 日志打真实主指标，勿把内部 maximize 分数（如 −MSE）打成 best=
        if not rank_task:
            mon_bit = f"valMSE={_fmt4(mse_score)} bestMSE={_fmt4(best_mse)} "
        else:
            mon_bit = (
                f"valNDCG30={_fmt4(ndcg_score)} "
                f"bestNDCG30={_fmt4(best_ndcg30)} "
            )
        print(
            f"    transformer ep={ep}/{epochs} done "
            f"train_loss={tr_loss:.4f} "
            f"val_loss={_fmt4(va_loss)} "
            f"{mon_bit}"
            f"lr={_lr_now():.2e} grad={grad_n:.3f} step={global_step} "
            f"n_tr={tr_arr.size} n_va={va_arr.size} "
            f"{ep_sec:.1f}s {tag}",
            flush=True,
        )
        if val_pack is not None:
            _curve(
                {
                    "k": "v",
                    "ep": int(ep),
                    "val_rank_ic": val_pack.get("cs_rank_ic"),
                    "rank_ic": val_pack.get("cs_rank_ic"),
                    "mse": None if grouped else val_pack.get("mse"),
                    "ndcg30": val_pack.get("cs_ndcg_30") if grouped else None,
                }
            )
        holdout_pack = None
        if holdout_arr.size:
            try:
                holdout_pack = _score_rows(holdout_arr)
            except Exception as exc:  # noqa: BLE001
                holdout_pack = None
                print(
                    f"    transformer ep={ep}/{epochs} holdout 失败："
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
            if holdout_pack is not None:
                holdout_by_epoch.append(_pack_epoch_row(ep, holdout_pack))
                ndcg_bit = ""
                level_bit = ""
                if grouped:
                    ndcg_bit = f" ndcg30={_fmt4(holdout_pack.get('cs_ndcg_30'))}"
                else:
                    level_bit = f" mse={_fmt4(holdout_pack.get('mse'))}"
                print(
                    f"    transformer ep={ep}/{epochs} holdout "
                    f"rankIC={_fmt4(holdout_pack.get('cs_rank_ic'))} "
                    f"ICIR={_fmt4(holdout_pack.get('cs_icir'))} "
                    f"rankICIR={_fmt4(holdout_pack.get('cs_rank_icir'))} "
                    f"sign_hit={_fmt4(holdout_pack.get('sign_hit'))} "
                    f"topY={_fmt4(holdout_pack.get('cs_top_mean_y'))}"
                    f"{level_bit}"
                    f"{ndcg_bit} "
                    f"n={holdout_pack.get('n')}",
                    flush=True,
                )
        if holdout_pack:
            epoch_row: Dict[str, Any] = {
                "k": "e",
                "ep": int(ep),
                "rank_ic": holdout_pack.get("cs_rank_ic"),
            }
            if grouped:
                epoch_row["ndcg30"] = holdout_pack.get("cs_ndcg_30")
            else:
                epoch_row["mse"] = holdout_pack.get("mse")
            _curve(epoch_row)
        stopped_epoch = int(ep)
        if select_on_val and patience_n > 0 and bad >= patience_n:
            best_bit = (
                f"best_valMSE={_fmt4(best_mse)}"
                if not rank_task
                else f"best_valNDCG30={_fmt4(best_ndcg30)}"
            )
            print(
                f"    transformer early stop at ep={ep} step={global_step} "
                f"best_epoch={best_epoch} "
                f"{best_bit} "
                f"elapsed={_time.time()-t_fit0:.0f}s",
                flush=True,
            )
            break
    if best_state is None:
        best_state = {
            k: v.detach().cpu().clone() for k, v in model.state_dict().items()
        }
        best_epoch = int(stopped_epoch)
    print(
        f"    transformer fit done epochs_ran={stopped_epoch}/{epochs} "
        f"step={global_step} elapsed={_time.time()-t_fit0:.0f}s "
        f"save={save_mode} best_epoch={best_epoch}",
        flush=True,
    )
    return best_state, {
        "success": True,
        "n_train": len(tr),
        "n_val": int(va_arr.size),
        "n_val_days": int(n_va_days),
        "n_params": count_parameters(model),
        "seed": int(seed),
        "device": str(dev),
        "batch_size": int(bs),
        "lr": float(base_lr),
        "lr_sched": "cosine",
        "warmup_steps": int(warmup_steps),
        "weight_decay": float(_WEIGHT_DECAY),
        "loss": loss_note,
        "listnet_weight": float(listnet_w) if not rank_task else None,
        "rank_listnet_weight": float(rank_listnet_w) if rank_task else None,
        "rank_listnet_tau": float(listnet_tau) if rank_task else None,
        "lambdarank_truncation": int(_LAMBDARANK_TRUNCATION) if rank_task else None,
        "ndcg_k": int(_NDCG_AT_K) if rank_task else None,
        "global_step": int(global_step),
        "save": save_mode,
        "monitor": monitor_name if select_on_val else None,
        "patience": int(patience_n),
        "val_frac": float(
            min(
                float(ARM_T_VAL_FRAC_MAX),
                max(
                    float(ARM_T_VAL_FRAC_MIN),
                    float(val_frac if val_frac else ARM_T_VAL_FRAC),
                ),
            )
        )
        if select_on_val
        else None,
        "best_epoch": int(best_epoch) if best_epoch else None,
        "stopped_epoch": int(stopped_epoch),
        "best_val_rank_ic": best_rank_ic,
        "best_val_mse": best_mse,
        "best_val_ndcg30": best_ndcg30,
        # 与日志一致：回归=MSE、排序=NDCG@30（不是内部 −mse 分数）
        "best_monitor_score": (
            float(best_mse)
            if (not rank_task and best_mse is not None)
            else (
                float(best_ndcg30)
                if (rank_task and best_ndcg30 is not None)
                else (
                    float(best_score) if math.isfinite(best_score) else None
                )
            )
        ),
        "holdout_by_epoch": holdout_by_epoch,
        "val_by_epoch": val_by_epoch,
        "seq_clip": seq_clip,
        "Xseq": Xseq,
        "gap": gap,
        "y": y,
        "dates": day_s,
    }


def predict_arm_t(
    state_dict: Dict[str, Any],
    Xseq: np.ndarray,
    gap: np.ndarray,
    row_idx: Sequence[int],
    *,
    d_model: int = ARM_T_D_MODEL,
    nhead: int = 4,
    nlayers: int = ARM_T_NLAYERS,
    device: Optional[str] = None,
    batch_size: int = 256,
) -> np.ndarray:
    """按块前向。``batch_size`` 是推理分块，默认 256，不超过训练 batch 上限。"""
    torch = _require_torch()
    from core.research.yhat_transformer.model import (
        ArmTModel,
        pick_device,
    )

    idx = [int(i) for i in row_idx]
    if not idx:
        return np.zeros((0,), dtype=np.float64)
    dev = pick_device(device)
    model = ArmTModel(
        d_seq_in=int(Xseq.shape[-1]),
        d_model=int(d_model),
        nhead=int(nhead),
        nlayers=int(nlayers),
        dropout=0.0,
    )
    model.load_state_dict(state_dict)
    model.to(dev)
    model.eval()
    from core.research.yhat_transformer.seq_dataset import FactorWindowView

    if isinstance(Xseq, FactorWindowView):
        Xseq_np = Xseq
    else:
        Xseq_np = np.ascontiguousarray(np.asarray(Xseq, dtype=np.float32))
    gap_np = np.ascontiguousarray(np.asarray(gap, dtype=np.float32))
    outs: List[np.ndarray] = []
    bs = max(32, min(ARM_T_BATCH_MAX, int(batch_size)))
    order = np.asarray(idx, dtype=np.int64)
    with torch.no_grad():
        for start in range(0, int(order.size), bs):
            rows = order[start : start + bs]
            xs, gg = _batch_to_device(Xseq_np, gap_np, rows=rows, device=dev)
            pred = model(xs, gg)
            outs.append(pred.detach().cpu().numpy().astype(np.float64))
    return np.concatenate(outs, axis=0) if outs else np.zeros((0,), dtype=np.float64)


__all__ = [
    "split_train_val_indices",
    "train_arm_t",
    "predict_arm_t",
]
