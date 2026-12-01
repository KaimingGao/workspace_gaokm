"""Arm·T 拟合曲线：步损失、val / Holdout epoch 点。

选权看 val（回归 MSE / 排序 NDCG@30）；Holdout 只显示。
``best_ep`` 跟训练同一条规则：回归须比当前最好再好过 1e-5 才换。
排序 NDCG 回撤小于 0.01 仍留下较新一轮，历史最高不往下调。
预训练和微调写在同一条曲线里、epoch 从 1 重数时，两段各算一个 best。
"""

from __future__ import annotations

import json
import logging
import math
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CURVE_ENV = "YHAT_FIT_CURVE"
_MAX_STEPS = 800
# 与 train.py 选权同一门槛：score > best_score + 1e-5 才算创新高。
_BEST_EPS = 1e-5
# 排序 val NDCG：相对历史最高的回撤小于此值仍留下较新一轮。
RANK_VAL_NDCG_TIE = 0.01
# 只留图上的轴。步损失、学习率和梯度在 fit.log 里。
_STEP_FIELDS = ("step", "avg")
# Arm·T：ndcg30 / mse / sign_hit；Horizon·T：auc / brier / acc
_EPOCH_FIELDS = ("ep", "ndcg30", "mse", "sign_hit", "auc", "brier", "acc")


def finite_num(value: Any, *, ndigits: int = 6) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, int(ndigits))


def append_fit_curve(row: Dict[str, Any], path: Optional[str] = None) -> None:
    """追加一行。未设置路径时不写。坏行不影响训练。"""
    dest = path if path is not None else os.environ.get(CURVE_ENV, "").strip()
    if not dest or not isinstance(row, dict) or not row.get("k"):
        return
    try:
        with open(dest, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        logger.debug("fit curve append failed path=%s", dest, exc_info=True)


def reset_fit_curve(path: str) -> None:
    """新一轮拟合开始时清空，避免上一轮的点留在运行台上。"""
    if not path:
        return
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError:
        logger.exception("fit curve reset failed path=%s", path)


def load_fit_curve(path: str) -> Optional[Dict[str, Any]]:
    """读曲线。没有点时返回 None。步点过多时均匀抽稀，并保留最后一点。"""
    if not path or not os.path.isfile(path):
        return None
    steps: List[Dict[str, Any]] = []
    epochs: List[Dict[str, Any]] = []
    vals: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                row = _parse_line(line)
                if not row:
                    continue
                kind = row.get("k")
                if kind == "s":
                    point = _point(row, _STEP_FIELDS)
                    if point and "step" in point:
                        steps.append(point)
                elif kind == "e":
                    point = _point(row, _EPOCH_FIELDS)
                    if point and "ep" in point:
                        epochs.append(point)
                elif kind == "v":
                    point = _point(row, _EPOCH_FIELDS)
                    if point and "ep" in point:
                        vals.append(point)
    except OSError:
        logger.debug("fit curve load failed path=%s", path, exc_info=True)
        return None
    if not steps and not epochs:
        return None
    out: Dict[str, Any] = {"steps": _thin(steps, _MAX_STEPS), "epochs": epochs}
    marks = _best_marks(epochs, vals)
    if marks:
        out["bests"] = marks
        out["best_ep"] = int(marks[-1]["ep"])
    return out


def _parse_line(line: str) -> Optional[Dict[str, Any]]:
    text = str(line or "").strip()
    if not text:
        return None
    try:
        row = json.loads(text)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _point(row: Dict[str, Any], fields: tuple) -> Optional[Dict[str, Any]]:
    out: Dict[str, Any] = {}
    for key in fields:
        if key not in row:
            continue
        if key in ("step", "ep"):
            try:
                out[key] = int(row[key])
            except (TypeError, ValueError):
                continue
            continue
        num = finite_num(row[key])
        if num is not None:
            out[key] = num
    return out or None


def val_score_mark(score: float, best_score: float, *, tie: float = 0.0) -> str:
    """``best`` 创新高；``tie`` 回撤小于 ``tie``；``worse`` 差过 ``tie`` 或分数无效。

    ``tie=0`` 时只有严格变好算 ``best``，其余都是 ``worse``。排序 NDCG 传入
    ``RANK_VAL_NDCG_TIE``。历史最高不因 ``tie`` 下调。
    """
    if not math.isfinite(score):
        return "worse"
    if not math.isfinite(best_score) or score > best_score + _BEST_EPS:
        return "best"
    if tie > 0.0 and best_score - score < float(tie):
        return "tie"
    return "worse"


def _stages(rows: List[Dict[str, Any]]) -> List[List[tuple]]:
    """epoch 从 1 重数时切开。预训练在前，微调在后。"""
    stages: List[List[tuple]] = []
    current: List[tuple] = []
    prev: Optional[int] = None
    for index, row in enumerate(rows):
        ep = int(row["ep"])
        if prev is not None and ep < prev and current:
            stages.append(current)
            current = []
        current.append((index, row))
        prev = ep
    if current:
        stages.append(current)
    return stages


def _best_marks(
    epochs: List[Dict[str, Any]], vals: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """每段 val 一个 best，下标指到 Holdout epoch 点。"""
    val_stages = _stages(vals)
    epoch_stages = _stages(epochs)
    many = len(val_stages) > 1
    marks: List[Dict[str, Any]] = []
    for i, stage in enumerate(val_stages):
        ep = _best_epoch([row for _, row in stage])
        if ep is None:
            continue
        pairs = epoch_stages[i] if i < len(epoch_stages) else []
        index = next((idx for idx, row in pairs if int(row["ep"]) == ep), None)
        if index is None:
            continue
        stage_name = ""
        if many:
            stage_name = "pre" if i == 0 else "ft" if i == 1 else f"s{i + 1}"
        marks.append({"ep": int(ep), "index": int(index), "stage": stage_name})
    return marks


def _best_epoch(vals: List[Dict[str, Any]]) -> Optional[int]:
    """val 选出的 epoch。排序 NDCG@30 · 回归 MSE · Horizon·T AUC；算不出则不标。"""
    if not vals:
        return None
    use_ndcg = any("ndcg30" in row for row in vals)
    use_mse = any("mse" in row for row in vals)
    use_auc = any("auc" in row for row in vals)
    if not use_ndcg and not use_mse and not use_auc:
        return None
    best_ep: Optional[int] = None
    best_score = float("-inf")
    tie = float(RANK_VAL_NDCG_TIE) if use_ndcg else 0.0
    for row in vals:
        if use_ndcg:
            raw = row.get("ndcg30")
            if raw is None:
                continue
            score = float(raw)
        elif use_auc:
            raw = row.get("auc")
            if raw is None:
                continue
            score = float(raw)
        else:
            raw = row.get("mse")
            if raw is None:
                continue
            score = -float(raw)
        mark = val_score_mark(score, best_score, tie=tie)
        if mark == "best":
            best_score = score
            best_ep = int(row["ep"])
        elif mark == "tie":
            best_ep = int(row["ep"])
    return best_ep


def _thin(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    count = len(rows)
    keep = int(limit)
    if count <= keep or keep < 2:
        return rows if keep >= count else rows[-1:]
    picked: List[Dict[str, Any]] = []
    last_idx = -1
    for slot in range(keep):
        idx = int(round(slot * (count - 1) / float(keep - 1)))
        if idx == last_idx:
            continue
        picked.append(rows[idx])
        last_idx = idx
    if picked[-1] is not rows[-1]:
        picked.append(rows[-1])
    return picked
