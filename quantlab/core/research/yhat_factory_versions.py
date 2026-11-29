"""模型工厂跑次版本：Arm·L / Arm·T 各自归档，不接 suite ``model_versions``。

选中历史版只回看参数、指标、曲线和日志。删除去掉该条归档、日志副本、曲线副本和权重目录。不写 live，也不改磁盘上的 last / job。已从列表删掉的终态跑次不再当作上次拟合，拟合日志改看列表里还在的最新一条。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

from core.io_atomic import atomic_write_json

logger = logging.getLogger(__name__)

KEEP = 20
LOG_MAX_BYTES = 262_144
_SAFE_ID = re.compile(r"[^0-9A-Za-z._+-]+")
_VID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,159}$")


def _desk():
    from core.research import yhat_tf_desk as desk

    return desk


def _factory() -> str:
    return _desk().normalize_factory()


def _versions_root(head: str) -> str:
    return os.path.join(_desk()._store_dir(), "versions", head)


def _index_path(head: str) -> str:
    return os.path.join(_versions_root(head), "index.json")


def _snap_path(head: str, version_id: str) -> str:
    return os.path.join(_versions_root(head), f"{version_id}.json")


def _log_copy_path(head: str, version_id: str) -> str:
    return os.path.join(_versions_root(head), f"{version_id}.log")


def _curve_copy_path(head: str, version_id: str) -> str:
    return os.path.join(_versions_root(head), f"{version_id}.curve.jsonl")


def _weights_dir(head: str, version_id: str) -> str:
    return os.path.join(_versions_root(head), f"{version_id}.weights")


def _check_version_id(version_id: Any) -> Optional[str]:
    vid = str(version_id or "").strip()
    if not vid or not _VID.fullmatch(vid) or ".." in vid:
        return None
    return vid


def _safe_id(raw: Any) -> str:
    base = _SAFE_ID.sub("_", str(raw or "")).strip("._")
    if not base or ".." in base:
        return ""
    return base[:140]


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    try:
        import json

        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_index(head: str) -> List[Dict[str, Any]]:
    raw = _read_json(_index_path(head))
    items = (raw or {}).get("items")
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict) and it.get("id"):
            out.append(dict(it))
    return out


def _enabled_map(head: str) -> Dict[str, str]:
    raw = (_read_json(_index_path(head)) or {}).get("enabled")
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for role in ("research", "live"):
        vid = _check_version_id(raw.get(role))
        if vid:
            out[role] = vid
    return out


def _write_index(
    head: str,
    factory: str,
    items: List[Dict[str, Any]],
    enabled: Optional[Dict[str, str]] = None,
) -> None:
    current = _enabled_map(head) if enabled is None else dict(enabled)
    ids = {str(it.get("id") or "") for it in items}
    kept = {
        role: vid
        for role, vid in current.items()
        if role in ("research", "live") and vid in ids
    }
    payload: Dict[str, Any] = {
        "version": 1,
        "factory": factory,
        "head": head,
        "items": items,
    }
    if kept:
        payload["enabled"] = kept
    atomic_write_json(_index_path(head), payload)


def _as_bool(value: Any, *, default: bool) -> bool:
    if value is None or value == "":
        return bool(default)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in {"1", "true", "yes", "on", "full"}:
            return True
        if s in {"0", "false", "no", "off", "core"}:
            return False
        return bool(default)
    return bool(value)


def _fit_params(
    job: Optional[Dict[str, Any]], last: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    if isinstance(job, dict) and isinstance(job.get("params"), dict):
        return dict(job["params"])
    if not isinstance(last, dict):
        return None
    raw = last.get("fit_params")
    if not isinstance(raw, dict):
        raw = last.get("params")
    return dict(raw) if isinstance(raw, dict) else None


def _factor_tag(head: str, params: Optional[Dict[str, Any]]) -> Optional[str]:
    # L / R / HT 固定口径，版本条不再标 core/full。
    if _factory() in ("L", "R", "HT") or not isinstance(params, dict):
        return None
    if head in ("tc", "tc_rank"):
        return "atc_full" if _as_bool(params.get("full_atc", True), default=True) else "atc_core"
    return "aoo_full" if _as_bool(params.get("full_aoo", True), default=True) else "aoo_core"


def _sample_pct(params: Optional[Dict[str, Any]]) -> Optional[float]:
    if _factory() == "R":
        return None
    if not isinstance(params, dict) or "t_sample_pct" not in params:
        return None
    try:
        pct = float(params.get("t_sample_pct"))
    except (TypeError, ValueError):
        return None
    if pct != pct:
        return None
    return pct


def _marked_suite(raw: Any) -> str:
    role = str(raw or "").strip().lower()
    return role if role in ("live", "research") else ""


def _suite_of_item(item: Dict[str, Any]) -> str:
    """执行套以拟合时的套别为准。没标套别时，Holdout 0 仍只算执行套。"""
    marked = _marked_suite(item.get("suite"))
    if marked:
        return marked
    return "live" if item.get("holdout_trading_days") == 0 else "research"


def _holdout_days(params: Optional[Dict[str, Any]]) -> Optional[int]:
    if not isinstance(params, dict) or "holdout_trading_days" not in params:
        return None
    try:
        return int(params.get("holdout_trading_days"))
    except (TypeError, ValueError):
        return None


_REGRESSION_HEADS = frozenset({"oo", "tc"})
_HORIZON_PROB_HEADS = frozenset({"t30", "t45", "t60", "t75", "t90"})


def _finite_metric(metrics: Optional[Dict[str, Any]], key: str) -> Optional[float]:
    if not isinstance(metrics, dict):
        return None
    try:
        value = float(metrics.get(key))
    except (TypeError, ValueError):
        return None
    if value != value:
        return None
    return value


def _rank_ic(metrics: Optional[Dict[str, Any]]) -> Optional[float]:
    return _finite_metric(metrics, "cs_rank_ic")


def _metrics(last: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Arm 四头读 ``metrics``；Horizon·T 从 ``oos`` / ``promote_gate`` 合成。"""
    if not isinstance(last, dict):
        return None
    metrics = last.get("metrics")
    if isinstance(metrics, dict) and metrics:
        return dict(metrics)
    oos = last.get("oos") if isinstance(last.get("oos"), dict) else {}
    tf = oos.get("transformer") if isinstance(oos.get("transformer"), dict) else oos
    if not isinstance(tf, dict):
        tf = {}
    gate = last.get("promote_gate") if isinstance(last.get("promote_gate"), dict) else {}
    out: Dict[str, Any] = {}
    for key in ("auc", "brier", "acc_at_50", "hit_rate", "n_test", "n_valid"):
        if tf.get(key) is not None:
            out[key] = tf.get(key)
        elif oos.get(key) is not None:
            out[key] = oos.get(key)
    if gate.get("ok") is not None:
        out["gate_pass"] = bool(gate.get("ok"))
    return out or None


def _badges(
    head: str,
    params: Optional[Dict[str, Any]],
    last: Optional[Dict[str, Any]],
    metrics: Optional[Dict[str, Any]],
    status: str,
) -> Dict[str, Any]:
    if not metrics:
        return {
            "gate_pass": None,
            "formal": False,
            "sample_pct": _sample_pct(params),
            "factor": _factor_tag(head, params),
            "failed": status == "error",
            "cs_rank_ic": None,
            "mse": None,
            "auc": None,
        }
    parity = last.get("parity") if isinstance(last, dict) and isinstance(last.get("parity"), dict) else {}
    gate_pass = None
    if isinstance(metrics, dict) and metrics.get("gate_pass") is not None:
        gate_pass = bool(metrics.get("gate_pass"))
    elif isinstance(last, dict):
        pg = last.get("promote_gate")
        if isinstance(pg, dict) and pg.get("ok") is not None:
            gate_pass = bool(pg.get("ok"))
        else:
            hg = last.get("hard_gate_vs_arm_L")
            tg = hg.get("T") if isinstance(hg, dict) else None
            if isinstance(tg, dict) and tg.get("pass") is not None:
                gate_pass = bool(tg.get("pass"))
    formal = bool(parity.get("formal")) if parity else False
    return {
        "gate_pass": gate_pass,
        "formal": formal,
        "sample_pct": _sample_pct(params),
        "factor": _factor_tag(head, params),
        "failed": status == "error",
        "cs_rank_ic": _rank_ic(metrics),
        "mse": _finite_metric(metrics, "mse"),
        "auc": _finite_metric(metrics, "auc"),
    }


def _short_stamp(raw: Any) -> str:
    s = str(raw or "")
    if len(s) >= 16 and s[4] == "-" and s[7] == "-":
        return f"{s[5:10]} {s[11:16]}"
    return s[:16]


def _metric_token(head: str, badges: Dict[str, Any]) -> str:
    """回归头 MSE；排序头 RankIC；Horizon·T 概率头 AUC。"""
    if head in _HORIZON_PROB_HEADS:
        auc = badges.get("auc")
        if isinstance(auc, (int, float)) and auc == auc:
            return f"AUC {float(auc):.3f}"
        return ""
    if head in _REGRESSION_HEADS:
        mse = badges.get("mse")
        if isinstance(mse, (int, float)) and mse == mse:
            return f"MSE {float(mse):.3f}"
        return ""
    ic = badges.get("cs_rank_ic")
    if isinstance(ic, (int, float)) and ic == ic:
        return f"RankIC {float(ic):.3f}"
    return ""


# 列表徽标只留一个字。悬停全称由页面补。旧档里的长词在展示时收成同一套字。
_BADGE_CHAR = {
    "正式": "正",
    "预训练": "预",
    "过闸": "过",
    "未过闸": "未",
    "失败": "败",
    "部分完成": "半",
}


def _shown_label(label: str, factory: str = "") -> str:
    """版本名只留时间、指标、一字徽标，末尾补 R/L/T（Horizon·T 标 T）。"""
    drop = {"core", "full", "l2", "lambdarank"}
    kept = []
    for bit in str(label or "").split(" · "):
        text = bit.strip()
        low = text.lower()
        if not text or text.startswith("λ") or text.endswith("%") or low in drop or low in {"r", "l", "t", "ht"}:
            continue
        kept.append(_BADGE_CHAR.get(text, text))
    fac = str(factory or "").strip().upper()
    if fac == "HT":
        kept.append("T")
    elif fac in {"R", "L", "T"}:
        kept.append(fac)
    return " · ".join(kept)


def _stored_mse(head: str, item: Dict[str, Any]) -> Optional[float]:
    """回归头列表用的 MSE。徽章没有时读归档快照。"""
    badges = item.get("badges") if isinstance(item.get("badges"), dict) else {}
    mse = _finite_metric(badges, "mse")
    if mse is not None:
        return mse
    vid = _check_version_id(item.get("id"))
    if not vid:
        return None
    snap = _read_json(_snap_path(head, vid))
    metrics = snap.get("metrics") if isinstance(snap, dict) else None
    return _finite_metric(metrics if isinstance(metrics, dict) else None, "mse")


def _strip_live_metrics(label: str) -> str:
    """执行套没有 Holdout，版本名不留指标和过闸徽标。失败仍保留。"""
    drop = {"过", "未", "过闸", "未过闸"}
    kept = []
    for bit in str(label or "").split(" · "):
        text = bit.strip()
        if not text or text in drop or text.startswith(("AUC ", "MSE ", "RankIC ")):
            continue
        kept.append(text)
    return " · ".join(kept)


def _display_label(head: str, item: Dict[str, Any], factory: str) -> str:
    """回归头 MSE；Horizon 概率头 AUC；排序头 RankIC。执行套只留时间和臂。"""
    shown = _shown_label(str(item.get("label") or ""), factory)
    if _suite_of_item(item) == "live":
        return _strip_live_metrics(shown)
    if head in _HORIZON_PROB_HEADS:
        badges = item.get("badges") if isinstance(item.get("badges"), dict) else {}
        auc = _finite_metric(badges, "auc")
        if auc is None:
            return shown
        token = f"AUC {float(auc):.3f}"
        bits = [bit.strip() for bit in shown.split(" · ") if bit.strip()]
        out: List[str] = []
        placed = False
        for bit in bits:
            if bit.startswith("AUC") or bit.startswith("RankIC") or bit.startswith("MSE"):
                if not placed:
                    out.append(token)
                    placed = True
                continue
            out.append(bit)
        if not placed:
            if out and out[-1] in {"R", "L", "T"}:
                out.insert(-1, token)
            else:
                out.append(token)
        return " · ".join(out)
    if head not in _REGRESSION_HEADS:
        return shown
    mse = _stored_mse(head, item)
    if mse is None:
        return shown
    token = f"MSE {float(mse):.3f}"
    bits = [bit.strip() for bit in shown.split(" · ") if bit.strip()]
    out: List[str] = []
    placed = False
    for bit in bits:
        if bit.startswith("RankIC") or bit.startswith("MSE"):
            if not placed:
                out.append(token)
                placed = True
            continue
        out.append(bit)
    if not placed:
        if out and out[-1] in {"R", "L", "T"}:
            out.insert(-1, token)
        else:
            out.append(token)
    return " · ".join(out)


def _label_badges(badges: Dict[str, Any], holdout_days: Optional[int]) -> Dict[str, Any]:
    """Holdout=0 不把缺评测写成未过闸，也不把空指标写进版本名。"""
    if holdout_days != 0 or not isinstance(badges, dict):
        return badges
    quiet = dict(badges)
    quiet["auc"] = None
    quiet["mse"] = None
    quiet["cs_rank_ic"] = None
    quiet["gate_pass"] = None
    return quiet


def _label(
    *,
    head: str,
    started_at: Any,
    status: str,
    badges: Dict[str, Any],
) -> str:
    bits = [_short_stamp(started_at) or "—"]
    if status == "error" or badges.get("failed"):
        bits.append("失败")
        return " · ".join(bits)
    if status == "partial":
        bits.append("部分完成")
    token = _metric_token(head, badges)
    if token:
        bits.append(token)
    if badges.get("formal"):
        bits.append("正式")
    elif badges.get("gate_pass") is True:
        bits.append("过闸")
    elif badges.get("gate_pass") is False:
        bits.append("未过闸")
    return " · ".join(bit for bit in bits if bit)


def _pretrain_label(label: str, params: Optional[Dict[str, Any]]) -> str:
    """大池预训练没有微调结果，版本名单独标出来。"""
    stage = str((params or {}).get("train_stage") or "").strip().lower()
    if stage != "pretrain" or "预训练" in str(label or ""):
        return label
    return f"{label} · 预训练"


def _archive_id(head: str, job: Optional[Dict[str, Any]], last: Optional[Dict[str, Any]]) -> str:
    run_id = ""
    pid = 0
    started = ""
    if isinstance(job, dict):
        run_id = str(job.get("run_id") or "").strip()
        try:
            pid = int(job.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        started = str(job.get("started_at") or "").strip()
    if not started and isinstance(last, dict):
        started = str(last.get("updated_at") or "").strip()
    if not run_id:
        stamp = started.replace(":", "").replace("-", "") or "unknown"
        run_id = f"{head}-{stamp}"
    return _safe_id(f"{run_id}-p{pid}")


def _copy_log_tail(src: str, dest: str) -> str:
    if not src or not os.path.isfile(src):
        return ""
    try:
        size = os.path.getsize(src)
        with open(src, "rb") as f:
            if size > int(LOG_MAX_BYTES):
                f.seek(max(0, size - int(LOG_MAX_BYTES)))
                f.readline()
            data = f.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    try:
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        logger.exception("factory version log copy failed dest=%s", dest)
    return text


def _copy_curve(src: str, dest: str) -> None:
    """曲线文件很小，整份带走。缺文件或空文件不写副本。"""
    if not src or not os.path.isfile(src):
        return
    try:
        size = os.path.getsize(src)
    except OSError:
        return
    if size <= 0:
        return
    try:
        with open(src, "rb") as handle:
            if size > 2_000_000:
                handle.seek(size - 2_000_000)
                handle.readline()
            data = handle.read()
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(dest, "wb") as handle:
            handle.write(data)
    except OSError:
        logger.exception("factory version curve copy failed dest=%s", dest)


def _eval_fields(last: Optional[Dict[str, Any]], metrics: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """没有本跑指标时不继承上一份 last 的闸门和评测。"""
    if not metrics or not isinstance(last, dict):
        return {
            "hard_gate_vs_arm_L": None,
            "gate": None,
            "parity": None,
            "eval_universe": None,
        }
    parity = last.get("parity") if isinstance(last.get("parity"), dict) else None
    eu = last.get("eval_universe") if isinstance(last.get("eval_universe"), dict) else None
    return {
        "hard_gate_vs_arm_L": last.get("hard_gate_vs_arm_L"),
        "gate": last.get("gate"),
        "parity": parity,
        "eval_universe": eu,
    }


def archive_factory_run(
    head: str,
    *,
    job: Optional[Dict[str, Any]] = None,
    last: Optional[Dict[str, Any]] = None,
    status: str = "done",
    keep: int = KEEP,
) -> Optional[str]:
    """把一次终态跑次写入当前工厂目录。同一归档 id 覆盖。已在头锁与 factory_scope 内调用。"""
    desk = _desk()
    h = desk._validate_head(head)
    fac = _factory()
    if fac not in ("L", "T", "R", "HT"):
        fac = "T"
    st = str(status or "").strip().lower()
    if st not in ("done", "partial", "error"):
        st = "error"
    vid = _archive_id(h, job, last)
    if not vid:
        return None
    params = _fit_params(job, last)
    if params is None and isinstance(last, dict):
        # Horizon·T last.json 把超参摊在顶层
        params = {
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
        } or None
    metrics = _metrics(last)
    badges = _badges(h, params, last, metrics, st)
    eval_fields = _eval_fields(last, metrics)
    job_d = job if isinstance(job, dict) else {}
    last_d = last if isinstance(last, dict) else {}
    started_at = str(job_d.get("started_at") or last_d.get("fitted_at") or "") or None
    finished_at = str(job_d.get("finished_at") or last_d.get("fitted_at") or last_d.get("updated_at") or "") or None
    message = str(last_d.get("message") or last_d.get("error") or job_d.get("error") or "").strip()
    action = str(last_d.get("action") or "")
    if not action:
        action = "holdout_result" if st == "done" else "holdout_failed"
    backend = {"L": "lgb", "R": "ridge"}.get(fac, "transformer")
    try:
        pid = int(job_d.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    from core.research.yhat_factory_weights import (
        discard_pending_weights,
        publish_pending_weights,
        remove_version_weights,
    )

    weights_ref = None
    if st in ("done", "partial"):
        weights_ref = publish_pending_weights(
            h,
            vid,
            run_id=str(job_d.get("run_id") or ""),
            pid=pid,
        )
    else:
        discard_pending_weights(h)
    if not weights_ref:
        remove_version_weights(h, vid)
    doc: Dict[str, Any] = {
        "role": "yhat_factory_run",
        "model_id": f"{backend}:{h}:{vid}",
        "factory": fac,
        "backend": backend,
        "head": h,
        "run_id": vid,
        "source_run_id": str(job_d.get("run_id") or "") or None,
        "pid": pid,
        "status": st,
        "action": action,
        "started_at": started_at,
        "finished_at": finished_at,
        "fit_params": params,
        "metrics": metrics,
        "message": message,
        "cli": str(job_d.get("cli") or last_d.get("cli") or "") or None,
        "param_warnings": list(job_d.get("param_warnings") or []),
        "exit_hint": str(job_d.get("exit_hint") or "") or None,
        "badges": badges,
        "weights_ref": weights_ref,
        "live_allowed": False,
        **eval_fields,
    }
    holdout_days = _holdout_days(params)
    marked = _marked_suite(job_d.get("suite"))
    if not marked:
        marked = "live" if holdout_days == 0 else "research"
    if marked == "live":
        holdout_days = 0
        if isinstance(params, dict):
            params = dict(params)
            params["holdout_trading_days"] = 0
            doc["fit_params"] = params
    doc["suite"] = marked
    if fac == "HT" and isinstance(last_d.get("fit_curve"), dict):
        doc["fit_curve"] = last_d.get("fit_curve")
    if fac == "HT" and isinstance(last_d.get("oos"), dict):
        doc["oos"] = last_d.get("oos")
    if fac == "HT" and isinstance(last_d.get("promote_gate"), dict):
        doc["promote_gate"] = last_d.get("promote_gate")
    atomic_write_json(_snap_path(h, vid), doc)
    log_src = desk._log_path(h)
    _copy_log_tail(log_src, _log_copy_path(h, vid))
    if fac == "T":
        _copy_curve(desk._fit_curve_path(h), _curve_copy_path(h, vid))
    item = {
        "id": vid,
        "model_id": doc["model_id"],
        "started_at": started_at,
        "finished_at": finished_at,
        "status": st,
        "action": action,
        "label": _pretrain_label(
            _label(
                head=h,
                started_at=started_at or finished_at,
                status=st,
                badges=_label_badges(badges, holdout_days),
            ),
            params,
        ),
        "badges": badges,
        "weights_ref": weights_ref,
        "suite": marked,
    }
    if holdout_days is not None:
        item["holdout_trading_days"] = holdout_days
    items = [it for it in _read_index(h) if str(it.get("id") or "") != vid]
    items.insert(0, item)
    drop = items[int(keep) :]
    items = items[: int(keep)]
    for old in drop:
        oid = _check_version_id(old.get("id"))
        if not oid:
            continue
        from core.research.yhat_factory_weights import remove_version_weights

        remove_version_weights(h, oid)
        for path in (_snap_path(h, oid), _log_copy_path(h, oid), _curve_copy_path(h, oid)):
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                logger.exception("factory version prune failed path=%s", path)
    _write_index(h, fac, items)
    return vid


def _stamp_weights_ref(head: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """列表项带上权重目录是否还在。旧索引没有该字段时按磁盘补。"""
    from core.research.yhat_factory_weights import version_weights_dir

    out: List[Dict[str, Any]] = []
    for it in items:
        row = dict(it)
        vid = str(row.get("id") or "")
        path = version_weights_dir(head, vid) if vid else ""
        has = bool(path) and os.path.isfile(os.path.join(path, "meta.json"))
        row["weights_ref"] = f"{vid}.weights" if has else None
        out.append(row)
    return out


def _with_holdout(head: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """旧索引没有 Holdout 时从归档参数补上。0 只属于执行套。"""
    out: List[Dict[str, Any]] = []
    for it in items:
        row = dict(it)
        doc = None
        if "holdout_trading_days" not in row or not _marked_suite(row.get("suite")):
            doc = _read_json(_snap_path(head, str(row.get("id") or "")))
        if isinstance(doc, dict):
            if "holdout_trading_days" not in row:
                days = _holdout_days(doc.get("fit_params") if isinstance(doc.get("fit_params"), dict) else None)
                if days is not None:
                    row["holdout_trading_days"] = days
            if not _marked_suite(row.get("suite")):
                marked = _marked_suite(doc.get("suite"))
                if marked:
                    row["suite"] = marked
        out.append(row)
    return out


def _filter_suite(items: List[Dict[str, Any]], suite: Optional[str]) -> List[Dict[str, Any]]:
    role = str(suite or "").strip().lower()
    if role == "live":
        return [it for it in items if _suite_of_item(it) == "live"]
    if role == "research":
        return [it for it in items if _suite_of_item(it) != "live"]
    return items


def latest_transformer_pretrain(
    head: str, *, factory: Optional[str] = None
) -> Dict[str, Any]:
    """最近一次大池预训练的 Transformer 权重。微调从这里接着训。

    ``factory`` 默认 ``T``（Arm·T）；Horizon·T 传 ``HT``。
    """
    desk = _desk()
    fac = desk.normalize_factory(factory or "T")
    with desk.factory_scope(fac):
        try:
            h = desk._validate_head(head)
        except ValueError as exc:
            return {"success": False, "ok": False, "error": str(exc)}
        from core.research.yhat_factory_weights import load_factory_weights

        for it in _read_index(h):
            vid = _check_version_id(it.get("id"))
            if not vid or str(it.get("status") or "") not in ("done", "partial"):
                continue
            snap = _read_json(_snap_path(h, vid)) or {}
            params = snap.get("fit_params") if isinstance(snap.get("fit_params"), dict) else {}
            stage = str(params.get("train_stage") or "")
            fs = str(params.get("feature_set") or "")
            if stage in ("finetune", "chain") or fs == "hs300":
                continue
            if stage != "pretrain" and fs not in ("pool", "pool1600"):
                continue
            loaded = load_factory_weights(h, vid, factory=fac)
            if loaded.get("success") and isinstance(loaded.get("state_dict"), dict):
                loaded["pretrain_run_id"] = vid
                return loaded
    return {"success": False, "ok": False, "error": "还没有大池预训练权重"}


def list_factory_versions(
    head: str,
    *,
    factory: Optional[str] = None,
    suite: Optional[str] = None,
) -> Dict[str, Any]:
    desk = _desk()
    fac = desk.normalize_factory(factory)
    with desk.factory_scope(fac):
        try:
            h = desk._validate_head(head)
        except ValueError as exc:
            return {"success": False, "ok": False, "error": str(exc), "items": []}
        items = _filter_suite(_with_holdout(h, _stamp_weights_ref(h, _read_index(h))), suite)
        for it in items:
            it["label"] = _display_label(h, it, _factory())
        role = str(suite or "").strip().lower()
        enabled_id = _enabled_map(h).get(role, "")
        if enabled_id and not any(str(it.get("id") or "") == enabled_id for it in items):
            enabled_id = ""
        return {
            "success": True,
            "ok": True,
            "factory": _factory(),
            "head": h,
            "suite": str(suite or ""),
            "enabled_id": enabled_id,
            "items": items,
        }


def enable_factory_version(
    head: str,
    version_id: str,
    *,
    suite: str,
    factory: Optional[str] = None,
) -> Dict[str, Any]:
    """把一条跑次定为该套的当前版本。研究套给回测，执行套只收 Holdout = 0、给 live。"""
    desk = _desk()
    role = str(suite or "").strip().lower()
    if role not in ("research", "live"):
        return {"success": False, "ok": False, "error": "suite 须为 research 或 live"}
    vid = _check_version_id(version_id)
    if not vid:
        return {"success": False, "ok": False, "error": "invalid run_id"}
    fac = desk.normalize_factory(factory)
    with desk.factory_scope(fac):
        try:
            h = desk._validate_head(head)
        except ValueError as exc:
            return {"success": False, "ok": False, "error": str(exc)}
        items = _read_index(h)
        rows = _with_holdout(h, items)
        hit = next((it for it in rows if str(it.get("id") or "") == vid), None)
        if hit is None:
            return {"success": False, "ok": False, "error": "版本不存在", "run_id": vid}
        marked = _suite_of_item(hit)
        if role == "live" and marked != "live":
            return {
                "success": False,
                "ok": False,
                "error": "执行套只启用拟合执行产出的版本",
                "run_id": vid,
            }
        if role == "research" and marked == "live":
            return {
                "success": False,
                "ok": False,
                "error": "拟合执行的版本只属于执行套",
                "run_id": vid,
            }
        if fac == "HT":
            from core.research.yhat_factory_weights import version_weights_dir

            wdir = version_weights_dir(h, vid)
            meta_path = os.path.join(wdir, "meta.json")
            state_path = os.path.join(wdir, "state.pt")
            if not os.path.isfile(meta_path) or not os.path.isfile(state_path):
                return {
                    "success": False,
                    "ok": False,
                    "error": "权重不存在",
                    "run_id": vid,
                }
        enabled = _enabled_map(h)
        enabled[role] = vid
        _write_index(h, _factory(), items, enabled=enabled)
        return {
            "success": True,
            "ok": True,
            "factory": _factory(),
            "head": h,
            "suite": role,
            "run_id": vid,
            "enabled_id": vid,
        }


def preview_factory_version(
    head: str,
    version_id: str,
    *,
    factory: Optional[str] = None,
) -> Dict[str, Any]:
    desk = _desk()
    fac = desk.normalize_factory(factory)
    vid = _check_version_id(version_id)
    if not vid:
        return {"success": False, "ok": False, "error": "invalid run_id"}
    with desk.factory_scope(fac):
        try:
            h = desk._validate_head(head)
        except ValueError as exc:
            return {"success": False, "ok": False, "error": str(exc)}
        doc = _read_json(_snap_path(h, vid))
        if not isinstance(doc, dict):
            return {"success": False, "ok": False, "error": "版本不存在", "run_id": vid}
        log_tail = ""
        path = _log_copy_path(h, vid)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    log_tail = f.read()
            except OSError:
                log_tail = ""
        out = _desk().without_retired_param_warnings(dict(doc)) or dict(doc)
        out["log_tail"] = log_tail
        if fac in ("T", "HT"):
            from core.research.yhat_transformer.fit_curve import load_fit_curve

            curve = load_fit_curve(_curve_copy_path(h, vid))
            if not curve and isinstance(doc.get("fit_curve"), dict):
                curve = doc.get("fit_curve")
            out["fit_curve"] = curve
        else:
            out["fit_curve"] = None
        # Horizon·T preview：把归档 metrics 摊回 oos，供 console 复用
        if fac == "HT" and isinstance(doc.get("metrics"), dict) and not out.get("oos"):
            m = doc["metrics"]
            out["oos"] = {
                "transformer": dict(m),
                "auc": m.get("auc"),
                "brier": m.get("brier"),
                "acc_at_50": m.get("acc_at_50"),
                "hit_rate": m.get("hit_rate") or m.get("acc_at_50"),
                "n_test": m.get("n_test"),
                "n_valid": m.get("n_valid") or m.get("n_test"),
                "recommended_backend": "transformer",
            }
            if m.get("gate_pass") is not None:
                out["promote_gate"] = {"ok": bool(m.get("gate_pass"))}
        out["success"] = True
        out["ok"] = True
        return out


def delete_factory_version(
    head: str,
    version_id: str,
    *,
    factory: Optional[str] = None,
) -> Dict[str, Any]:
    """去掉一条跑次归档。不改 last / draft / 正在写的 fit.log。

    概览和拟合日志不把已删掉的终态跑次再当成上次拟合；那一步在读状态时做，不写回这里。
    """
    desk = _desk()
    vid = _check_version_id(version_id)
    if not vid:
        return {"success": False, "ok": False, "error": "invalid run_id"}

    def _do(h: str, factory: Optional[str] = None) -> Dict[str, Any]:
        del factory  # 锁内工厂由 factory_scope 决定
        items = _read_index(h)
        snap = _snap_path(h, vid)
        log_path = _log_copy_path(h, vid)
        curve_path = _curve_copy_path(h, vid)
        known = any(str(it.get("id") or "") == vid for it in items)
        if not known and not os.path.isfile(snap):
            return {"success": False, "ok": False, "error": "版本不存在", "run_id": vid}
        from core.research.yhat_factory_weights import remove_version_weights

        remove_version_weights(h, vid)
        for path in (snap, log_path, curve_path):
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                logger.exception("factory version delete failed path=%s", path)
                return {"success": False, "ok": False, "error": "删除失败", "run_id": vid}
        kept = [it for it in items if str(it.get("id") or "") != vid]
        _write_index(h, _factory(), kept)
        return {
            "success": True,
            "ok": True,
            "factory": _factory(),
            "head": h,
            "run_id": vid,
            "items": kept,
        }

    # 头名校验跟工厂走：Horizon·T 的 t30…t90 只在 HT 作用域里合法。
    # 先套上 scope，锁内的 _validate_head 才能认出这些头。
    fac = desk.normalize_factory(factory)
    with desk.factory_scope(fac):
        try:
            return desk._with_head_lock(_do)(head, factory=fac)
        except ValueError as exc:
            return {"success": False, "ok": False, "error": str(exc)}
