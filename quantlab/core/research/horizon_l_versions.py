"""Horizon·L 研究草稿版本库。

每次拟合成功落一份**指标快照**到 ``live/yhat_hl/versions/{head}/``（不含
``return_model`` / ``backends`` 等大块权重文本），并维护 ``index.json``。
供 /yhat-hl 的版本下拉做列表、回看和单条删除；每头保留最近 ``KEEP`` 份。

与 Horizon·T 的工厂版本库（``yhat_factory_versions``）是两套目录：
L 只有研究轨、没有权重与启用槽，所以单独存，避免把 t* 头塞进 Arm 工厂。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from core.io_atomic import atomic_write_json
from core.paths import LIVE_DIR
from core.research.holdout import model_fit_id

logger = logging.getLogger(__name__)

KEEP = 20
LOG_TAIL_MAX = 65536
_HL_HEADS = ("t30", "t45", "t60", "t75", "t90")
_SAFE_VID = re.compile(r"[^0-9A-Za-z._+-]+")
_VID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,159}$")
# 只有这几块是兆级模型文本；快照里去掉，回看仍保留 oos/超参/日志
_HEAVY_KEYS = (
    "backends",
    "return_model",
    "return_model_research",
    "tree_return_model",
    "feature_importance",
    "feature_names",
)

HL_VERSIONS_DIR = os.path.join(LIVE_DIR, "yhat_hl", "versions")


def _norm_head(head: Any) -> str:
    h = str(head or "").strip().lower()
    if h not in _HL_HEADS:
        raise ValueError(f"unknown horizon head: {head!r}")
    return h


def _versions_root(head: str) -> str:
    return os.path.join(HL_VERSIONS_DIR, _norm_head(head))


def _index_path(head: str) -> str:
    return os.path.join(_versions_root(head), "index.json")


def _snap_path(head: str, version_id: str) -> str:
    return os.path.join(_versions_root(head), f"{version_id}.json")


def _check_version_id(raw: Any) -> Optional[str]:
    vid = str(raw or "").strip()
    if not vid or ".." in vid or not _VID.fullmatch(vid):
        return None
    return vid


def version_id_for_report(report: Optional[Dict[str, Any]]) -> Optional[str]:
    """拟合时间作版本 id；同秒重拟合覆盖同一条。"""
    if not isinstance(report, dict):
        return None
    stamp = model_fit_id(report) or report.get("fitted_at")
    base = _SAFE_VID.sub("_", str(stamp or "")).strip("._")
    return base[:96] if base else None


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_index(head: str) -> List[Dict[str, Any]]:
    raw = _read_json(_index_path(head)) or {}
    items = raw.get("items")
    if not isinstance(items, list):
        return []
    return [dict(it) for it in items if isinstance(it, dict) and it.get("id")]


def _write_index(head: str, items: List[Dict[str, Any]]) -> None:
    os.makedirs(_versions_root(head), exist_ok=True)
    atomic_write_json(
        _index_path(head),
        {"version": 1, "factory": "HL", "head": _norm_head(head), "items": items},
    )


def _num(metrics: Dict[str, Any], key: str) -> Optional[float]:
    try:
        value = float((metrics or {}).get(key))
    except (TypeError, ValueError):
        return None
    return value if value == value else None


def _metrics(report: Dict[str, Any]) -> Dict[str, Any]:
    oos = report.get("oos") if isinstance(report.get("oos"), dict) else {}
    tree = oos.get("tree") if isinstance(oos.get("tree"), dict) else oos
    out: Dict[str, Any] = {}
    for key in (
        "auc",
        "brier",
        "acc_at_50",
        "hit_rate",
        "cs_ic",
        "cs_rank_ic",
        "auc_day_mean",
        "auc_tau_mean",
        "n_test",
        "n_valid",
    ):
        value = _num(tree or {}, key)
        if value is None:
            value = _num(oos, key)
        if value is not None:
            out[key] = value
    gate = report.get("promote_gate") if isinstance(report.get("promote_gate"), dict) else {}
    if gate.get("ok") is not None:
        out["gate_ok"] = bool(gate.get("ok"))
    return out


def _slim_report(report: Dict[str, Any], version_id: str) -> Dict[str, Any]:
    doc = {k: v for k, v in report.items() if k not in _HEAVY_KEYS}
    tail = str(doc.get("log_tail") or "")
    if len(tail) > LOG_TAIL_MAX:
        doc["log_tail"] = tail[-LOG_TAIL_MAX:]
    doc["success"] = True
    doc["run_id"] = version_id
    doc["version_id"] = version_id
    doc["source"] = "yhat_hl_versions"
    return doc


def archive_horizon_l_report(
    head: str,
    report: Optional[Dict[str, Any]],
    *,
    keep: int = KEEP,
) -> Optional[str]:
    """归档一次成功的 Horizon·L 拟合；返回版本 id。

    残缺包（无 oos / 测试样本过少）不进列表，避免冒烟拟合污染下拉。
    """
    if not isinstance(report, dict) or not report.get("success"):
        return None
    h = _norm_head(head)
    oos = report.get("oos") if isinstance(report.get("oos"), dict) else {}
    n_test = _num(oos, "n_test")
    if n_test is not None and int(n_test) < 100:
        logger.info("skip archive horizon-l %s: n_test=%s", h, n_test)
        return None
    vid = version_id_for_report(report)
    if not vid:
        return None
    atomic_write_json(_snap_path(h, vid), _slim_report(report, vid))
    metrics = _metrics(report)
    item: Dict[str, Any] = {
        "id": vid,
        "version_id": vid,
        "fitted_at": str(report.get("fitted_at") or "") or None,
        "status": "done",
        "suite": "research",
        "deletable": True,
        "label_mode": report.get("label_mode"),
        "holdout_trading_days": report.get("holdout_trading_days"),
        "sample_count": report.get("sample_count"),
        **metrics,
    }
    items = [it for it in _read_index(h) if str(it.get("id")) != vid]
    items.insert(0, item)
    dropped = items[max(0, int(keep)) :]
    items = items[: max(0, int(keep))]
    for it in dropped:
        old = _check_version_id(it.get("id"))
        if old:
            try:
                os.remove(_snap_path(h, old))
            except OSError:
                pass
    _write_index(h, items)
    return vid


def _ensure_migrated(head: str) -> None:
    """版本库空时把当前 last_report 收成第一条，避免升级后下拉仍是空的。"""
    if _read_index(head):
        return
    try:
        from core.research.horizon_lgb_desk import load_lgb_last_report

        last = load_lgb_last_report(head)
    except Exception:  # noqa: BLE001
        logger.debug("migrate horizon-l last failed %s", head, exc_info=True)
        return
    if isinstance(last, dict) and last.get("success"):
        archive_horizon_l_report(head, last)


def list_horizon_l_versions(head: str) -> Dict[str, Any]:
    h = _norm_head(head)
    _ensure_migrated(h)
    items = _read_index(h)
    return {"success": True, "factory": "HL", "head": h, "items": items, "count": len(items)}


def preview_horizon_l_version(head: str, run_id: Any) -> Dict[str, Any]:
    h = _norm_head(head)
    vid = _check_version_id(run_id)
    if not vid:
        raise ValueError("run_id required")
    doc = _read_json(_snap_path(h, vid))
    if not isinstance(doc, dict):
        raise FileNotFoundError(f"version not found: {run_id}")
    doc = dict(doc)
    doc["success"] = True
    doc["head"] = h
    doc["run_id"] = vid
    return doc


def delete_horizon_l_version(head: str, run_id: Any) -> Dict[str, Any]:
    h = _norm_head(head)
    vid = _check_version_id(run_id)
    if not vid:
        raise ValueError("run_id required")
    items = _read_index(h)
    kept = [it for it in items if str(it.get("id")) != vid]
    existed = len(kept) != len(items)
    if not existed:
        raise FileNotFoundError(f"version not found: {run_id}")
    try:
        os.remove(_snap_path(h, vid))
    except OSError:
        pass
    _write_index(h, kept)
    return {"success": True, "head": h, "run_id": vid, "items": kept, "count": len(kept)}
