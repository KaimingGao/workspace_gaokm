"""滚动回测（回测中心）：沪深300 walk-forward。

宇宙 = 当前沪深300成分固定池，贯穿全部训练与评测日期，不用大池（股票分档已下线，不再切 A 档）。
模型跟调仓：读研究枢纽 ``arms.json``。回归头 Arm·R 用 Ridge（ŷ_oo 同
``fit_oo_ridge_matrix``，ŷ_τc 同 ``fit_tc_ridge_matrix``），Arm·L 用 LightGBM。
排序头 Arm·L 用 LambdaMART，Arm·R 用日内稠密名次的 Ridge。每折在 fit_end 前重训。

四头各自独立评测，互不联合过闸：
- 回归头 ``oo`` / ``tc``：按 ``ŷ_*`` 降序，取前 6 等权；
- 排序头 ``oo_rank`` / ``tc_rank``：按排序分降序，取前 6 等权。
名次 1 = 该头排序信号最高。有仓日收益 = 入选等权均值；命中 = 等权收益 > 0。

选股宽度写死（``HEAD_TOP_N=6``），不可配置。
默认 lookback=300、holdout=1、folds=10。
API / Job wire：``roll-gate``；落盘 ``roll_gate_last.json`` / ``jobs/roll_gate.json``；
成功结果另归档 ``roll_gate_history/``（近 30 次，供 UI 下拉回看）。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

logger = logging.getLogger(__name__)

_ROLL_OPEN_JOB: Dict[str, Optional[str]] = {"id": None}


def _abandon_open_roll_gate() -> None:
    """进程退出时，未跑完的滚动回测落成失败，避免 last 文件仍像成功。"""
    job_id = _ROLL_OPEN_JOB.get("id")
    if not job_id:
        return
    try:
        persist_last(
            {
                "success": False,
                "partial": True,
                "error": "进程退出，滚动回测未完成",
                "job_id": job_id,
            }
        )
    except Exception:  # noqa: BLE001
        logger.debug("roll_gate abandon persist failed", exc_info=True)
    _ROLL_OPEN_JOB["id"] = None


atexit.register(_abandon_open_roll_gate)

DEFAULT_LOOKBACK = 300
DEFAULT_HOLDOUT = 1
DEFAULT_FOLDS = 10

# ---- 四头独立选股协议（写死，不可配置）----
HEAD_TOP_N = 6  # 每个头按各自排序信号取前 N 等权

# ---- roll_gate-only regularization params (no live impact) ----
ROLL_GATE_RIDGE_LAMBDA = 10.0  # stronger Ridge in short LB
ROLL_GATE_LGB_EXTRA = {"min_data_in_leaf": 50, "max_depth": 4, "num_leaves": 15}
ROLL_GATE_LAMBDA_EXTRA = {"min_child_samples": 50, "max_depth": 4}

# ---- Ensemble cold-start params ----
DEFAULT_ENSEMBLES = 1  # 默认单模型；UI 可选 1~3
ENSEMBLE_MAX_SPLITS = 3


def _ensemble_weights(n: int) -> List[float]:
    """按段数生成旧→新递增加权。n=1→[1.0]; n=2→[0.4,0.6]; n=3→[0.25,0.35,0.40]。"""
    if n <= 1:
        return [1.0]
    # 线性递增：第 0 段权重 = 1 - 累加(其余)
    raw = [i + 1 for i in range(n)]
    s = sum(raw)
    return [round(r / s, 2) for r in raw]

ProgressCb = Optional[Callable[[int, int, str], None]]

_progress_lock = threading.Lock()
_progress: Dict[str, Any] = {
    "status": "idle",
    "message": "",
    "fold": 0,
    "folds": 0,
    "partial": None,
}


def progress_snapshot() -> Dict[str, Any]:
    with _progress_lock:
        return dict(_progress)


def _set_progress(**kwargs: Any) -> None:
    with _progress_lock:
        _progress.update(kwargs)


def last_path() -> str:
    """落盘路径。"""
    from core.paths import ROLL_GATE_LAST_PATH

    return ROLL_GATE_LAST_PATH


def load_last() -> Optional[Dict[str, Any]]:
    path = last_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def _atomic_write(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix="roll_gate_", suffix=".json.tmp", dir=os.path.dirname(path) or "."
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def attach_saved_at(doc: Dict[str, Any], path: str) -> Dict[str, Any]:
    """无完成/写入时刻时，用结果文件 mtime 补 ``saved_at``（不改盘）。"""
    if not isinstance(doc, dict):
        return doc
    if doc.get("finished_at") or doc.get("updated_at"):
        return doc
    if not path or not os.path.isfile(path):
        return doc
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return doc
    out = dict(doc)
    out["saved_at"] = datetime.fromtimestamp(mt, tz=timezone.utc).isoformat()
    return out


def enrich_stock_names(doc: Dict[str, Any]) -> Dict[str, Any]:
    """给 folds[*].*.days[*].all_stocks 补中文名（旧落盘缺 name；不改盘）。"""
    if not isinstance(doc, dict):
        return doc
    try:
        from core.t0.intraday import _load_a_code_name_map, resolve_stock_name

        name_map = _load_a_code_name_map() or {}
    except Exception:  # noqa: BLE001
        return doc
    if not name_map:
        return doc
    folds = doc.get("folds")
    if not isinstance(folds, list):
        return doc
    for fold in folds:
        if not isinstance(fold, dict):
            continue
        for arm in ("oo", "tc", "oo_rank", "tc_rank"):
            pack = fold.get(arm)
            if not isinstance(pack, dict):
                continue
            days = pack.get("days")
            if not isinstance(days, list):
                continue
            for day in days:
                if not isinstance(day, dict):
                    continue
                stocks = day.get("all_stocks")
                if not isinstance(stocks, list):
                    continue
                for stock in stocks:
                    if not isinstance(stock, dict):
                        continue
                    code = str(stock.get("code") or "").strip()
                    if not code:
                        continue
                    cur = str(stock.get("name") or "").strip()
                    if cur and cur != code:
                        continue
                    name = resolve_stock_name(code, name_by_code=name_map)
                    if name and name != code:
                        stock["name"] = name
    return doc


def prepare_roll_gate_doc(doc: Dict[str, Any], path: str) -> Dict[str, Any]:
    """API 出站：补 saved_at + 股票中文名。"""
    out = attach_saved_at(dict(doc) if isinstance(doc, dict) else {}, path)
    return enrich_stock_names(out)


def persist_last(doc: Dict[str, Any]) -> str:
    path = last_path()
    payload = dict(doc) if isinstance(doc, dict) else {"success": False}
    try:
        from core.signal.score_display import json_safe

        safe = json_safe(payload)
        if isinstance(safe, dict):
            payload = safe
    except Exception:  # noqa: BLE001
        pass
    _atomic_write(path, payload)
    archive_run(payload)
    return path


HISTORY_LIMIT = 30
_HISTORY_ID_RE = re.compile(r"^\d{8}T\d{6}(?:-\d+)?$")


def history_dir() -> str:
    """历史结果目录。"""
    from core.paths import ROLL_GATE_HISTORY_DIR

    return ROLL_GATE_HISTORY_DIR


def _history_index_path() -> str:
    return os.path.join(history_dir(), "index.json")


def _history_id(doc: Mapping[str, Any]) -> str:
    raw = str(
        doc.get("finished_at") or doc.get("updated_at") or ""
    ).strip()
    dt = None
    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            dt = None
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")


def run_meta(doc: Mapping[str, Any], run_id: str) -> Dict[str, Any]:
    """下拉列表用的轻量元数据（不含逐日明细）。"""
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    meta: Dict[str, Any] = {
        "run_id": run_id,
        "finished_at": doc.get("finished_at") or doc.get("updated_at") or "",
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    for key in ("lookback", "holdout", "folds", "ensembles"):
        if params.get(key) is not None:
            meta[key] = params[key]
    for arm in ("oo", "tc", "oo_rank", "tc_rank"):
        arm_doc = summary.get(arm) if isinstance(summary.get(arm), dict) else {}
        for key in ("hit_pct", "pick_hit_pct", "n", "pick_n"):
            meta[f"{arm}_{key}"] = arm_doc.get(key)
    return meta


def _read_history_index() -> List[Dict[str, Any]]:
    path = _history_index_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return []
    runs = doc.get("runs") if isinstance(doc, dict) else doc
    if not isinstance(runs, list):
        return []
    return [r for r in runs if isinstance(r, dict)]


def archive_run(doc: Mapping[str, Any]) -> Optional[str]:
    """成功跑完的结果归档一份到历史，保留最近 ``HISTORY_LIMIT`` 次。"""
    if not isinstance(doc, dict):
        return None
    if doc.get("success") is not True or doc.get("partial") is True:
        return None
    if not isinstance(doc.get("folds"), list) or not doc.get("folds"):
        return None
    try:
        root = history_dir()
        os.makedirs(root, exist_ok=True)
        run_id = _history_id(doc)
        base = run_id
        idx = 2
        while os.path.isfile(os.path.join(root, f"{run_id}.json")):
            run_id = f"{base}-{idx}"
            idx += 1
        payload: Dict[str, Any] = dict(doc)
        try:
            from core.signal.score_display import json_safe

            safe = json_safe(payload)
            if isinstance(safe, dict):
                payload = safe
        except Exception:  # noqa: BLE001
            pass
        _atomic_write(os.path.join(root, f"{run_id}.json"), payload)
        entries = [
            e for e in _read_history_index()
            if str(e.get("run_id") or "") != run_id
        ]
        entries.insert(0, run_meta(payload, run_id))
        entries = entries[:HISTORY_LIMIT]
        keep = {str(e.get("run_id") or "") for e in entries}
        for name in os.listdir(root):
            if not name.endswith(".json") or name == "index.json":
                continue
            if name[: -len(".json")] in keep:
                continue
            try:
                os.remove(os.path.join(root, name))
            except OSError:
                pass
        _atomic_write(_history_index_path(), {"runs": entries})
        return run_id
    except Exception:  # noqa: BLE001
        logger.debug("roll_gate history archive failed", exc_info=True)
        return None


def list_history(limit: int = HISTORY_LIMIT) -> List[Dict[str, Any]]:
    """历史执行记录（新→旧），仅返回文件仍在的条目。"""
    root = history_dir()
    out: List[Dict[str, Any]] = []
    for entry in _read_history_index():
        run_id = str(entry.get("run_id") or "").strip()
        if not run_id or not _HISTORY_ID_RE.match(run_id):
            continue
        if not os.path.isfile(os.path.join(root, f"{run_id}.json")):
            continue
        out.append(entry)
        if len(out) >= max(1, int(limit)):
            break
    return out


def history_path(run_id: str) -> str:
    rid = str(run_id or "").strip()
    if not _HISTORY_ID_RE.match(rid):
        return ""
    return os.path.join(history_dir(), f"{rid}.json")


def load_history(run_id: str) -> Optional[Dict[str, Any]]:
    """按 run_id 读历史结果；``last`` 读当前 last。"""
    rid = str(run_id or "").strip()
    if rid == "last":
        return load_last()
    path = history_path(rid)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def _pool_codes() -> List[str]:
    """滚动回测宇宙：当前沪深300成分，固定贯穿全部历史窗口。"""
    from core.universe.feature_sets import codes_for_feature_set

    return codes_for_feature_set("hs300", fetch=False)


def _load_pool(lookback: int, codes: Optional[Sequence[str]] = None) -> List[dict]:
    """拉当前沪深300固定池日线。"""
    from core.data.facade import get_bars_batch

    watch = [
        str(c).strip()
        for c in (codes if codes is not None else _pool_codes())
        if str(c).strip()
    ]
    if not watch:
        return []
    packs = get_bars_batch(watch, limit=int(lookback))
    out: List[dict] = []
    for pack in packs:
        if not isinstance(pack, dict):
            continue
        code = str(pack.get("stock_code") or pack.get("code") or "").strip()
        bars = list(pack.get("bars") or [])
        if not code or len(bars) < 40:
            continue
        out.append({"code": code, "bars": bars})
    return out


def _train_cutoff(uniq: Sequence[str], eval_start: str, *, embargo: int = 1) -> str:
    days = [str(d)[:10] for d in uniq if len(str(d)[:10]) >= 10]
    i = days.index(eval_start)
    cut = i - max(0, int(embargo))
    if cut <= 0:
        return ""
    return days[cut - 1]


def _rolling_train_dates(uniq: Sequence[str], fit_end: str, lookback: int) -> Set[str]:
    days = [str(d)[:10] for d in uniq if len(str(d)[:10]) >= 10]
    if fit_end not in days:
        return set()
    j = days.index(fit_end)
    start = max(0, j - int(lookback) + 1)
    return set(days[start : j + 1])


def _stack_days(
    days: Sequence[dict],
) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]]:
    xs: List[np.ndarray] = []
    ys: List[float] = []
    dates: List[str] = []
    names: Optional[List[str]] = None
    for day in days:
        x = day.get("X")
        if not isinstance(x, np.ndarray) or x.ndim != 2:
            continue
        n = int(x.shape[0])
        nm = [str(n_) for n_ in (day.get("names") or [])]
        yrow = list(day.get("ys") or [])
        date = str(day.get("date") or "")[:10]
        if n == 0 or len(nm) != x.shape[1] or len(yrow) != n or len(date) < 10:
            continue
        if names is None:
            names = nm
        elif nm != names:
            continue
        xs.append(np.asarray(x, dtype=np.float32))
        for y in yrow:
            try:
                ys.append(float(y))
            except (TypeError, ValueError):
                ys.append(float("nan"))
        dates.extend([date] * n)
    if not xs or not names:
        return (
            np.zeros((0, 0), dtype=np.float32),
            np.zeros(0, dtype=np.float64),
            [],
            [],
        )
    return np.vstack(xs), np.asarray(ys, dtype=np.float64), names, dates


def _rebalance_arms(
    overrides: Optional[Mapping[str, Any]] = None,
) -> Dict[str, str]:
    """调仓四头当前臂；显式覆盖仅用于本次滚动回测，不写全局配置。"""
    from core.research.yhat_hub_arms import HEADS, read_hub_arms

    raw = read_hub_arms() if overrides is None else overrides
    return {h: str(raw.get(h) or "").strip().upper() for h in HEADS}


def _return_backend(arm: str) -> str:
    a = str(arm or "").strip().upper()
    if a == "R":
        return "ridge"
    if a == "L":
        return "lightgbm"
    return ""


def _rank_backend(arm: str) -> str:
    a = str(arm or "").strip().upper()
    if a == "L":
        return "lambdarank"
    if a == "R":
        return "ridge"
    return ""


def unsupported_roll_arms(arms: Mapping[str, Any]) -> List[str]:
    """Arm·T 不在这条 walk-forward 里拟合。返回 ``head=arm``。"""
    bad: List[str] = []
    for head in ("oo", "tc"):
        if not _return_backend(str(arms.get(head) or "")):
            bad.append(f"{head}={arms.get(head)}")
    for head in ("oo_rank", "tc_rank"):
        if not _rank_backend(str(arms.get(head) or "")):
            bad.append(f"{head}={arms.get(head)}")
    return bad


def _result_params(
    *,
    lookback: int,
    holdout: int,
    folds: int,
    arms: Mapping[str, str],
    ensembles: int = DEFAULT_ENSEMBLES,
) -> Dict[str, Any]:
    return {
        "lookback": lookback,
        "holdout": holdout,
        "folds": folds,
        "ensembles": ensembles,
        "universe": "hs300",
        "embargo": 1,
        # 选股协议写死：每头取前 6
        "head_top_n": HEAD_TOP_N,
        "arms": {h: arms.get(h) for h in ("oo", "tc", "oo_rank", "tc_rank")},
        "oo_backend": _return_backend(arms.get("oo") or ""),
        "tc_backend": _return_backend(arms.get("tc") or ""),
        "oo_rank_backend": _rank_backend(arms.get("oo_rank") or ""),
        "tc_rank_backend": _rank_backend(arms.get("tc_rank") or ""),
        "tc_clock": "open",
    }


def _return_fit_label(head: str, backend: str) -> str:
    name = "oo" if head == "oo" else "τc"
    if backend == "ridge":
        return f"{name} Ridge"
    return f"{name} LightGBM"


def _rank_fit_label(head: str, backend: str) -> str:
    name = "oo" if head == "oo" else "τc"
    if backend == "ridge":
        return f"{name} 名次 Ridge"
    return f"{name} LambdaMART"


def _ensemble_splits(full_lb: int, ensembles: int = DEFAULT_ENSEMBLES) -> List[Tuple[int, int]]:
    """把 full_lb 切成 ``ensembles`` 段，旧→新。允许段间 1-2 天重叠（LB 不能整除时）。

    返回 [(start_off, end_off), ...]，都是相对于 fit_end 的负数。
    例 full_lb=900, ens=3 → [(-900,-600), (-600,-300), (-300,0)] 无重叠
    例 full_lb=700, ens=3 → [(-700,-467), (-466,-233), (-232,0)] 段间重叠 1 天
    """
    full = max(1, int(full_lb))
    n = max(1, min(int(ensembles), ENSEMBLE_MAX_SPLITS))
    if n == 1:
        return [(-full, 0)]
    # 每段 ceil(full/n) → 自然产生重叠（约 1-2 天）
    import math as _math

    per = _math.ceil(full / n)  # 例 LB=700,n=3 → per=234
    splits: List[Tuple[int, int]] = []
    for i in range(n):
        # 从最新往最老算
        end_off = (i - n + 1) * per  # 最后一段 i=n-1 → end=0
        start_off = end_off - per
        splits.append((start_off, end_off))
    # 第一段（最老）对齐 -full，允许它覆盖最老数据
    splits[0] = (-full, splits[0][1])
    return splits


def _select_train_dates(full_train_dates: Set[str], slice_start_off: int, slice_end_off: int) -> Set[str]:
    """从完整 train_dates 里按相对偏移切一段。offset 都是相对于最新日期（fit_end）的负数。

    full_train_dates 是 LB 长度的完整训练窗口，最新日期在末尾。
    例 LB=900, full_train_dates 长度 900：
      (-900,-600) → 最老 300 天
      (-300, 0)   → 最新 300 天
    """
    sorted_dates = sorted(full_train_dates)
    n = len(sorted_dates)
    if n == 0:
        return set()
    # offset 是负数，用 n 来转绝对位置
    start_idx = max(0, n + int(slice_start_off))
    end_idx = max(start_idx, n + int(slice_end_off) + 1)
    return set(sorted_dates[start_idx:end_idx])


def _theme_day_weights(x: np.ndarray, names: Sequence[str]) -> Optional[np.ndarray]:
    """ŷ_τc 回归头按票主题权重（与枢纽 / 工厂同口径）。"""
    from core.research.tau_theme import theme_row_weights_from_matrix

    return theme_row_weights_from_matrix(x, names)


def _fit_tc_lgb(
    days: Sequence[dict],
    train_dates: Set[str],
    *,
    fit_end: str,
) -> Optional[Any]:
    """ŷ_τc 收益头：Arm·L 时的内存 LightGBM。滚动闸不写盘。"""
    from core.research.tc_lgb import fit_tc_lgb_matrix

    use = [d for d in days if str(d.get("date") or "")[:10] in train_dates]
    if len(use) < 20:
        return None
    x, y, names, dates = _stack_days(use)
    if x.shape[0] < 80 or not names:
        return None
    theme_w = _theme_day_weights(x, names)
    model, report = fit_tc_lgb_matrix(
        x,
        y,
        names,
        min_samples=80,
        fitted_as_of=fit_end,
        row_dates=dates,
        cross_section_zscore=True,
        cross_section_zscore_y=True,
        clock="open",
        sample_weights=(
            None if theme_w is None else [float(v) for v in theme_w.tolist()]
        ),
        extra_params=ROLL_GATE_LGB_EXTRA,
    )
    if model is None or not (isinstance(report, dict) and report.get("success")):
        return None
    return model


def _fit_oo_lgb(
    days: Sequence[dict],
    train_dates: Set[str],
    *,
    fit_end: str,
) -> Optional[Any]:
    """ŷ_oo 收益头：Arm·L 时的内存 LightGBM。"""
    from core.research.oo_lgb import fit_oo_lgb_matrix

    use = [d for d in days if str(d.get("date") or "")[:10] in train_dates]
    if len(use) < 20:
        return None
    x, y, names, dates = _stack_days(use)
    if x.shape[0] < 80 or not names:
        return None
    model, report = fit_oo_lgb_matrix(
        x,
        y,
        names,
        horizon_days=1,
        min_samples=80,
        fitted_as_of=fit_end,
        row_dates=dates,
        cross_section_zscore=True,
        cross_section_zscore_y=True,
        extra_params=ROLL_GATE_LGB_EXTRA,
    )
    if model is None or not (isinstance(report, dict) and report.get("success")):
        return None
    return model


def _fit_rank_lambda(
    days: Sequence[dict],
    train_dates: Set[str],
    *,
    embargo_days: int = 1,
) -> Optional[dict]:
    from core.research.oo_rank_lambdarank import _collect_feature_names, fit_lambdarank

    use = [d for d in days if str(d.get("date") or "")[:10] in train_dates]
    if len(use) < 20:
        return None
    names = _collect_feature_names(use)
    if not names:
        return None
    fit = fit_lambdarank(
        use,
        feature_names=names,
        cross_section_zscore=True,
        train_codes=None,
        embargo_days=max(0, int(embargo_days)),
        **ROLL_GATE_LAMBDA_EXTRA,
    )
    if not isinstance(fit, dict) or not fit.get("success"):
        return None
    return fit


def _fit_return_model(
    days: Sequence[dict],
    train_dates: Set[str],
    *,
    head: str,
    arm: str,
    fit_end: str,
) -> Tuple[str, Any]:
    """按调仓臂拟合回归头。返回 ``(backend, model)``；失败时 backend 为空。"""
    backend = _return_backend(arm)
    if backend == "lightgbm":
        model = (
            _fit_tc_lgb(days, train_dates, fit_end=fit_end)
            if head == "tc"
            else _fit_oo_lgb(days, train_dates, fit_end=fit_end)
        )
        return ("lightgbm", model) if model is not None else ("", None)
    if backend != "ridge":
        return "", None
    use = [d for d in days if str(d.get("date") or "")[:10] in train_dates]
    if len(use) < 20:
        return "", None
    x, y, names, dates = _stack_days(use)
    if x.shape[0] < 80 or not names:
        return "", None
    if head == "oo":
        from core.research.oo_ridge import fit_oo_ridge_matrix

        model, report = fit_oo_ridge_matrix(
            x,
            y,
            names,
            horizon_days=1,
            ridge_lambda=ROLL_GATE_RIDGE_LAMBDA,
            min_samples=80,
            fitted_as_of=fit_end,
            row_dates=dates,
            cross_section_zscore=True,
            cross_section_zscore_y=True,
        )
        if model is None or not (isinstance(report, dict) and report.get("success")):
            return "", None
        return "ridge", model
    from core.research.tc_ridge import fit_tc_ridge_matrix

    theme_w = _theme_day_weights(x, names)
    fit = fit_tc_ridge_matrix(
        np.asarray(x, dtype=np.float64),
        y,
        names,
        ridge_lambda=ROLL_GATE_RIDGE_LAMBDA,
        sample_weights=None if theme_w is None else [float(v) for v in theme_w.tolist()],
        row_dates=dates,
        cross_section_zscore=True,
        cross_section_zscore_y=True,
    )
    if not isinstance(fit, dict) or not fit.get("success"):
        return "", None
    return "ridge", fit


def _predict_return(
    backend: str,
    head: str,
    model: Any,
    x: np.ndarray,
    names: Sequence[str],
    date: str,
) -> List[Any]:
    n = int(np.asarray(x).shape[0])
    dates = [date] * n
    idx = list(range(n))
    if backend == "lightgbm":
        if head == "oo":
            from core.research.oo_lgb import predict_oo_lgb_matrix

            return predict_oo_lgb_matrix(model, x, names, idx, row_dates=dates)
        from core.research.tc_lgb import predict_tc_lgb_matrix

        return predict_tc_lgb_matrix(model, x, names, idx, row_dates=dates)
    if head == "oo":
        from core.research.oo_ridge import predict_oo_matrix

        return predict_oo_matrix(model, x, names, idx, row_dates=dates)
    from core.research.tc_ridge import predict_tc_ridge_matrix

    return predict_tc_ridge_matrix(model, x, names, row_dates=dates)


def _fit_rank_model(
    days: Sequence[dict],
    train_dates: Set[str],
    *,
    arm: str,
    embargo_days: int = 1,
) -> Tuple[str, Any]:
    """按调仓臂拟合排序头。Ridge 包可直接交给 ``_predict_oo_rank_matrix``。"""
    backend = _rank_backend(arm)
    if backend == "lambdarank":
        fit = _fit_rank_lambda(
            days,
            train_dates,
            embargo_days=max(0, int(embargo_days)),
        )
        return ("lambdarank", fit) if fit is not None else ("", None)
    if backend != "ridge":
        return "", None
    use = [d for d in days if str(d.get("date") or "")[:10] in train_dates]
    if len(use) < 20:
        return "", None
    x, y, names, dates = _stack_days(use)
    if x.shape[0] < 80 or not names:
        return "", None
    from core.research.materialize.cube_z import cs_z_matrix_prefer_cube
    from core.research.oo_rank_lambdarank import LAMBDARANK_Z_CLIP
    from core.research.yhat_ridge import dense_rank_targets, fit_ridge

    xz = cs_z_matrix_prefer_cube(
        np.asarray(x, dtype=np.float64), names, dates, clock="open"
    )
    clip = float(LAMBDARANK_Z_CLIP)
    if clip > 0:
        xz = np.clip(xz, -clip, clip)
    xz = np.where(np.isfinite(xz), xz, 0.0)
    local = list(range(int(y.shape[0])))
    y_fit, fit_rows = dense_rank_targets(y, dates, local, min_names=8)
    if len(fit_rows) < 24:
        return "", None
    ii = np.asarray(fit_rows, dtype=np.int64)
    solved = fit_ridge(xz[ii], y_fit[ii], 1.0)
    if solved is None:
        return "", None
    intercept, coef = solved
    coef_map = {
        names[j]: float(coef[j]) for j in range(len(names)) if np.isfinite(coef[j])
    }
    if not coef_map:
        return "", None
    return "ridge", {
        "success": True,
        "backend": "ridge",
        "solver": "ridge",
        "target": "rank",
        "intercept": float(intercept),
        "coefficients": coef_map,
        "active_features": list(coef_map.keys()),
        "feature_zscore": True,
        "zscore_scope": "cross_section",
    }


def _pick_head_top_n(
    day: dict,
    *,
    y_preds: Sequence[Any],
    rank_preds: Sequence[Any],
    mode: str,
    top_n: int = HEAD_TOP_N,
) -> Dict[str, Any]:
    """单头独立选股：按各自排序信号取前 ``top_n`` 等权。

    ``mode="return"``（回归头 oo / tc）：排序信号 = ``ŷ_*``，前端应显示"回归分"。
    ``mode="rank"``（排序头 oo_rank / tc_rank）：排序信号 = 排序分，前端应显示"排序分"。
    返回里 ``mode`` 字段告诉前端当前头的类型，``signal`` 是本头的排序信号值
    （回归头下=ŷ，排序头下=排序分），避免跨头显示。
    """
    codes = [str(c) for c in (day.get("codes") or [])]
    ys = list(day.get("ys") or [])
    n = len(codes)
    if n == 0 or len(ys) != n or len(y_preds) != n or len(rank_preds) != n:
        return {
            "empty": True,
            "reason": "bad_day",
            "pick_hits": 0,
            "pick_n": 0,
            "pick_hit_pct": None,
            "mode": mode,
        }
    rows: List[Tuple[str, float, float, float]] = []
    for code, p_y, p_rk, y in zip(codes, y_preds, rank_preds, ys):
        try:
            y_hat = float(p_y)
            score = float(p_rk)
            lab = float(y)
        except (TypeError, ValueError):
            continue
        if y_hat != y_hat or score != score or lab != lab:
            continue
        rows.append((code, y_hat, score, lab))
    if not rows:
        return {
            "empty": True,
            "reason": "no_rows",
            "pick_hits": 0,
            "pick_n": 0,
            "pick_hit_pct": None,
            "mode": mode,
        }
    is_return = mode == "return"
    # 本头排序信号：回归头用 ŷ，排序头用排序分
    def _sig(y_hat: float, score: float) -> float:
        return y_hat if is_return else score
    # 回归头按 ŷ 降序，排序头按排序分降序
    sort_key = (lambda t: -_sig(t[1], t[2]))
    rows.sort(key=sort_key)
    k = max(1, int(top_n or HEAD_TOP_N))
    ranked = [
        (i, code, y_hat, score, lab, _sig(y_hat, score))
        for i, (code, y_hat, score, lab) in enumerate(rows, start=1)
    ]
    picked = ranked[:k]
    labs = [lab for _r, _c, _y, _s, lab, _sg in picked]
    mean_lab = sum(labs) / len(labs)
    pick_hits = sum(1 for lab in labs if float(lab) > 1e-12)
    pick_n = len(labs)
    top_rank, top_code, top_y, top_score, _, top_sig = picked[0]
    # 懒加载代码→名称映射（展示用，拿不到不报错）
    try:
        from core.t0.intraday import _load_a_code_name_map

        _name_map = _load_a_code_name_map()
    except Exception:  # noqa: BLE001
        _name_map = {}
    # 完整股票明细：每条只带本头信号，不再跨头携带另一头的分数。
    all_stocks = [
        {
            "rank": int(i),
            "code": str(code),
            "name": str(_name_map.get(str(code), "")),
            "signal": float(sig),
            "y_true": float(lab),
        }
        for i, code, _y_hat, _score, lab, sig in ranked
    ]
    # 返回里只带本头的分：回归头不带 rank_score，排序头不带 y_hat。
    ret: Dict[str, Any] = {
        "empty": False,
        "mode": mode,
        "code": top_code,
        "signal": top_sig,
        "rank": top_rank,
        "label": mean_lab,
        "hit": 1 if mean_lab > 1e-12 else 0,
        "n_picks": len(picked),
        "pick_hits": pick_hits,
        "pick_n": pick_n,
        "pick_hit_pct": round(100.0 * pick_hits / pick_n, 2) if pick_n else None,
        "codes": [c for _r, c, _y, _s, _lab, _sg in picked],
        "all_stocks": all_stocks,
    }
    if is_return:
        ret["y_hat"] = top_y              # 回归头：留 y_hat，删 rank_score
    else:
        ret["rank_score"] = top_score     # 排序头：留 rank_score，删 y_hat
    return ret


def _arm_stats(day_rows: Sequence[dict]) -> Dict[str, Any]:
    active = [r for r in day_rows if not r.get("empty")]
    empty = len(day_rows) - len(active)
    if not active:
        return {
            "hits": 0,
            "n": 0,
            "empty": empty,
            "hit_pct": None,
            "pick_hits": 0,
            "pick_n": 0,
            "pick_hit_pct": None,
            "mean_ret": None,
            "days": list(day_rows),
        }
    hits = sum(int(r.get("hit") or 0) for r in active)
    n = len(active)
    pick_hits = sum(int(r.get("pick_hits") or 0) for r in active)
    pick_n = sum(int(r.get("pick_n") or 0) for r in active)
    rets: List[float] = []
    for r in active:
        try:
            v = float(r.get("label"))
        except (TypeError, ValueError):
            continue
        if v == v and abs(v) != float("inf"):
            rets.append(v)
    mean_ret = (sum(rets) / len(rets)) if rets else None
    return {
        "hits": hits,
        "n": n,
        "empty": empty,
        "hit_pct": round(100.0 * hits / n, 2),
        "pick_hits": pick_hits,
        "pick_n": pick_n,
        "pick_hit_pct": round(100.0 * pick_hits / pick_n, 2) if pick_n else None,
        "mean_ret": round(mean_ret, 4) if mean_ret is not None else None,
        "days": list(day_rows),
    }


def _baseline_from_day(day: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """单日全池等权 open→open 收益与上涨股票数；无有效标签返回 ``None``。"""
    ew_sum = 0.0
    up = n = 0
    for v in day.get("ys") or []:
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if fv != fv or abs(fv) == float("inf"):
            continue
        ew_sum += fv
        n += 1
        if fv > 1e-12:
            up += 1
    if not n:
        return None
    return {"ew": ew_sum / n, "up": up, "n": n}


def _baseline_stats(day_rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """沪深300 全池等权 open→open 基线（Holdout 参考）。

    日行 ``{ew: 全池当日等权收益(%), up: 正收益股票数, n: 有效股票数}``；
    胜率 = 等权组合上涨的交易日占比（对标策略有仓胜率）；
    上涨比例 = 正收益股票日 / 全部股票日（对标策略按笔命中率）。
    """
    up_days = up = n = n_days = 0
    for row in day_rows:
        try:
            ew = float(row.get("ew"))
            n_d = int(row.get("n") or 0)
            up_d = int(row.get("up") or 0)
        except (TypeError, ValueError):
            continue
        if ew != ew or abs(ew) == float("inf") or n_d <= 0:
            continue
        if ew > 1e-12:
            up_days += 1
        up += up_d
        n += n_d
        n_days += 1
    return {
        "n_days": n_days,
        "up_days": up_days,
        "up_day_pct": round(100.0 * up_days / n_days, 2) if n_days else None,
        "up_stocks": up,
        "n_stocks": n,
        "up_stock_pct": round(100.0 * up / n, 2) if n else None,
    }


def _sum_baseline(folds: Sequence[dict]) -> Dict[str, Any]:
    """跨折汇总基线：上涨交易日与上涨股票日直接相加。"""
    up_days = up = n = n_days = 0
    for fold in folds:
        base = fold.get("baseline") if isinstance(fold.get("baseline"), dict) else {}
        if not int(base.get("n_days") or 0):
            continue
        up_days += int(base.get("up_days") or 0)
        up += int(base.get("up_stocks") or 0)
        n += int(base.get("n_stocks") or 0)
        n_days += int(base.get("n_days") or 0)
    return {
        "n_days": n_days,
        "up_days": up_days,
        "up_day_pct": round(100.0 * up_days / n_days, 2) if n_days else None,
        "up_stocks": up,
        "n_stocks": n,
        "up_stock_pct": round(100.0 * up / n, 2) if n else None,
    }


def _sum_arm(folds: Sequence[dict], key: str) -> Dict[str, Any]:
    hits = n = empty = total_days = 0
    pick_hits = pick_n = 0
    ret_sum = 0.0
    ret_n = 0
    for fold in folds:
        arm = fold.get(key) if isinstance(fold.get(key), dict) else {}
        hits += int(arm.get("hits") or 0)
        n += int(arm.get("n") or 0)
        pick_hits += int(arm.get("pick_hits") or 0)
        pick_n += int(arm.get("pick_n") or 0)
        empty += int(arm.get("empty") or 0)
        total_days += int(arm.get("n") or 0) + int(arm.get("empty") or 0)
        if arm.get("n") and arm.get("mean_ret") is not None:
            try:
                mr = float(arm["mean_ret"])
            except (TypeError, ValueError):
                continue
            if mr == mr and abs(mr) != float("inf"):
                ret_sum += mr * int(arm["n"])
                ret_n += int(arm["n"])
    out: Dict[str, Any] = {
        "hits": hits,
        "n": n,
        "empty": empty,
        "total_days": total_days,
        "hit_pct": round(100.0 * hits / n, 2) if n else None,
        "pick_hits": pick_hits,
        "pick_n": pick_n,
        "pick_hit_pct": round(100.0 * pick_hits / pick_n, 2) if pick_n else None,
        "mean_ret": round(ret_sum / ret_n, 4) if ret_n else None,
    }
    return out


def run_roll_gate(
    *,
    lookback: int = DEFAULT_LOOKBACK,
    holdout: int = DEFAULT_HOLDOUT,
    folds: int = DEFAULT_FOLDS,
    ensembles: int = DEFAULT_ENSEMBLES,
    arms: Optional[Mapping[str, str]] = None,
    progress_cb: ProgressCb = None,
    persist: bool = True,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """同步跑完；``progress_cb(cur, tot, msg)``；可选落盘 last.json。

    ``job_id`` 写入进度与 last，供 UI 区分「本轮」与上一轮落盘，避免运行中误读旧结果。
    股票池钉在沪深300，截面 μ/σ 也读这一套，不跟大池。

    选股协议写死：四头各自取前 6（见 ``HEAD_TOP_N``）。
    """
    from core.universe.feature_sets import feature_set_scope

    with feature_set_scope("hs300"):
        return _run_roll_gate(
            lookback=lookback,
            holdout=holdout,
            folds=folds,
            ensembles=ensembles,
            arms=arms,
            progress_cb=progress_cb,
            persist=persist,
            job_id=job_id,
        )


def _run_roll_gate(
    *,
    lookback: int = DEFAULT_LOOKBACK,
    holdout: int = DEFAULT_HOLDOUT,
    folds: int = DEFAULT_FOLDS,
    ensembles: int = DEFAULT_ENSEMBLES,
    arms: Optional[Mapping[str, str]] = None,
    progress_cb: ProgressCb = None,
    persist: bool = True,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    from core.research.rank_day_panels import (
        build_rank_day_panels,
        select_tau_day_panels_for_fold,
    )

    from core.data.policy import BARS_DAILY_LOOKBACK

    lb = max(300, min(int(BARS_DAILY_LOOKBACK), int(lookback or DEFAULT_LOOKBACK)))
    hold_n = max(1, min(10, int(holdout if holdout is not None else DEFAULT_HOLDOUT)))
    n_folds = max(1, min(30, int(folds if folds is not None else DEFAULT_FOLDS)))
    run_id = str(job_id or "").strip() or None
    arms = _rebalance_arms(arms)
    bad_arms = unsupported_roll_arms(arms)
    if bad_arms:
        err = "滚动回测只接调仓的 Ridge / LightGBM，当前臂无法拟合：" + ", ".join(bad_arms)
        out = {"success": False, "error": err, "params": _result_params(
            lookback=lb,
            holdout=hold_n,
            folds=n_folds,
            arms=arms,
        )}
        if run_id:
            out["job_id"] = run_id
        _set_progress(status="failed", message=err)
        if persist:
            try:
                persist_last(out)
            except Exception:  # noqa: BLE001
                logger.debug("roll_gate arm persist failed", exc_info=True)
        return out
    params = _result_params(
        lookback=lb,
        holdout=hold_n,
        folds=n_folds,
        arms=arms,
        ensembles=ensembles,
    )
    # 垫窗须 ≥ alpha_oo 热身（62）；原先 +40 会让「必须重算」的票首日随 folds 滑动
    from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

    need = lb + hold_n * n_folds + int(ALPHA_OO_PANEL_WINDOW)

    def _emit(cur: int, tot: int, msg: str) -> None:
        patch: Dict[str, Any] = {
            "status": "running",
            "message": str(msg or ""),
            "fold": int(cur),
            "folds": int(tot),
        }
        if run_id:
            patch["job_id"] = run_id
        _set_progress(**patch)
        if progress_cb:
            try:
                progress_cb(int(cur), max(1, int(tot)), str(msg or ""))
            except Exception:  # noqa: BLE001
                logger.debug("roll_gate progress_cb failed", exc_info=True)

    _emit(0, n_folds, "拉当前沪深300固定池日线…")
    pool_codes = _pool_codes()
    if not pool_codes:
        out = {"success": False, "error": "沪深300成分未就绪"}
        _set_progress(status="failed", message=out["error"])
        return out
    stock_bars = _load_pool(need, pool_codes)
    if len(stock_bars) < 20:
        out = {
            "success": False,
            "error": f"沪深300有效标的不足 n={len(stock_bars)}（候选 {len(pool_codes)}）",
        }
        _set_progress(status="failed", message=out["error"])
        return out

    _emit(0, n_folds, "建 oo 日面板…")
    oo_days = build_rank_day_panels(
        stock_bars, family="oo_rank", horizon_days=1, excess_mode="none"
    )
    _emit(0, n_folds, "建 τc 日面板…")
    tc_panel_days = build_rank_day_panels(
        stock_bars,
        family="tc",
        head="y_tc",
        cache_head="tc_roll_gate",
    )
    oo_by = {str(d.get("date") or "")[:10]: d for d in oo_days}
    tc_by = {str(d.get("date") or "")[:10]: d for d in tc_panel_days}
    common = sorted(set(oo_by) & set(tc_by))
    need_test = hold_n * n_folds
    if len(common) < lb + need_test + 2:
        out = {
            "success": False,
            "error": f"可对齐日不足 common={len(common)} need≈{lb + need_test + 2}",
        }
        _set_progress(status="failed", message=out["error"])
        return out

    test_days = common[-need_test:]
    cal = list(common)
    # 回测数据快照：一次性预读本轮回测所有日期的 L2 立方 μ/σ，整个回测生命周期
    # 复用同一份，隔离物化任务并发重写立方导致的不可复现（排序头 lambdarank 对
    # μ/σ 变化敏感，是结果不一致的主因；回归头也读同一立方）。roll_gate 运行于
    # 独立子进程，模块级快照不影响 live 打分与 Web 主进程。
    from core.research.materialize.cube_z import (
        build_cube_z_snapshot,
        clear_cube_z_snapshot,
        set_cube_z_snapshot,
    )

    clear_cube_z_snapshot()  # 防御：子进程复用时清掉残留
    _emit(0, n_folds, "冻结 L2 立方快照（隔离物化并发）…")
    set_cube_z_snapshot(build_cube_z_snapshot(cal, clocks=["open"]))
    try:
        fold_rows: List[dict] = []

        for fi in range(n_folds):
            seg = test_days[fi * hold_n : (fi + 1) * hold_n]
            if not seg:
                fold_rows.append({"fold": fi + 1, "ok": False, "error": "评测窗为空"})
                continue
            eval_start = seg[0]
            try:
                fit_end = _train_cutoff(cal, eval_start, embargo=1)
            except ValueError:
                fit_end = ""
            if not fit_end:
                fold_rows.append(
                    {
                        "fold": fi + 1,
                        "ok": False,
                        "error": "缺少训练切点",
                        "eval_start": eval_start,
                    }
                )
                continue
            train_dates = _rolling_train_dates(cal, fit_end, lb)
            if len(train_dates) < max(60, lb // 2):
                fold_rows.append(
                    {
                        "fold": fi + 1,
                        "ok": False,
                        "error": "训练窗太短",
                        "eval_start": eval_start,
                        "fit_end": fit_end,
                    }
                )
                continue

            t0 = time.time()
            fold_dates = sorted(train_dates | set(seg))
            tc_fold_days = select_tau_day_panels_for_fold(
                [tc_by[d] for d in fold_dates], sorted(train_dates)
            )
            tc_fold_by = {str(d.get("date") or "")[:10]: d for d in tc_fold_days}
            tc_fold_names = list(tc_fold_days[0].get("names") or []) if tc_fold_days else []

            # --- ensemble cold-start: 切成 ensembles 段独立 fit ---
            ens_splits = _ensemble_splits(lb, ensembles)
            ens_weights = _ensemble_weights(len(ens_splits))
            n_sub_per_fold = 4 * len(ens_splits) + 1  # 4 个头 × ensembles + 打分
            _sub_i = {"v": 0}  # 闭包共享计数器

            def _emit_sub(desc: str) -> None:
                _sub_i["v"] += 1
                _emit(fi + 1, n_folds,
                      f"fold {fi + 1}/{n_folds} [{_sub_i['v']}/{n_sub_per_fold}] {desc}")

            _emit_sub(f"准备（LB={lb}, ens={len(ens_splits)}, fit_end={fit_end}）")

            def _ensemble_fit_return(days_arg, *, head_arg, arm_arg):
                """对 splits 每段独立 fit 回归头，返回 (backend, [model1, model2, ...], [weight1, ...])。"""
                models, ws = [], []
                label = _return_fit_label(head_arg, _return_backend(arm_arg))
                for sp_i, (off_s, off_e) in enumerate(ens_splits):
                    sub_train = _select_train_dates(train_dates, off_s, off_e)
                    if len(sub_train) < max(60, lb // 2 // max(1, len(ens_splits))):
                        continue
                    _emit_sub(f"{label} 段{sp_i+1}/{len(ens_splits)}")
                    be, m = _fit_return_model(days_arg, sub_train, head=head_arg, arm=arm_arg, fit_end=fit_end)
                    if be and m is not None:
                        models.append((be, m))
                        ws.append(float(ens_weights[sp_i]))
                return (models[0][0] if models else "", models, ws)

            def _ensemble_fit_rank(days_arg, *, arm_arg, embargo_days: int = 1):
                """对 splits 每段独立 fit 排序头，返回 (backend, [rank_fit_dicts], [weights])。"""
                fits, ws = [], []
                label = _rank_fit_label("", _rank_backend(arm_arg))
                for sp_i, (off_s, off_e) in enumerate(ens_splits):
                    sub_train = _select_train_dates(train_dates, off_s, off_e)
                    if len(sub_train) < max(60, lb // 2 // max(1, len(ens_splits))):
                        continue
                    _emit_sub(f"{label} 段{sp_i+1}/{len(ens_splits)}")
                    be, f = _fit_rank_model(
                        days_arg,
                        sub_train,
                        arm=arm_arg,
                        embargo_days=embargo_days,
                    )
                    if be and f is not None:
                        fits.append((be, f))
                        ws.append(float(ens_weights[sp_i]))
                return (fits[0][0] if fits else "", fits, ws)

            oo_be_fit, oo_models, oo_ws = _ensemble_fit_return(oo_days, head_arg="oo", arm_arg=arms.get("oo") or "")
            oo_rk_fit, oo_rks, oo_rk_ws = _ensemble_fit_rank(
                oo_days, arm_arg=arms.get("oo_rank") or "", embargo_days=1
            )
            tc_be_fit, tc_models, tc_ws = _ensemble_fit_return(tc_fold_days, head_arg="tc", arm_arg=arms.get("tc") or "")
            tc_rk_fit, tc_rks, tc_rk_ws = _ensemble_fit_rank(
                tc_fold_days, arm_arg=arms.get("tc_rank") or "", embargo_days=0
            )
            if not oo_be_fit or not oo_rk_fit or not tc_be_fit or not tc_rk_fit:
                fold_rows.append(
                    {
                        "fold": fi + 1,
                        "eval_start": seg[0],
                        "eval_end": seg[-1],
                        "fit_end": fit_end,
                        "ok": False,
                        "error": "fit_failed",
                        "oo": _arm_stats([]),
                        "tc": _arm_stats([]),
                        "oo_rank": _arm_stats([]),
                        "tc_rank": _arm_stats([]),
                    }
                )
                continue

            def _ensemble_predict_return(models_ws, *, head_arg, x_arg, names_arg, date_arg):
                """多 model 的 ŷ 预测加权平均。"""
                if not models_ws:
                    return []
                models, ws = models_ws
                w_sum = sum(ws)
                raw_preds = [np.asarray(_predict_return(be, head_arg, m, x_arg, names_arg, date_arg), dtype=np.float64)
                             for be, m in models]
                stacked = np.vstack(raw_preds)
                avg = np.average(stacked, axis=0, weights=ws) if w_sum > 0 else stacked.mean(axis=0)
                return avg.tolist()

            def _ensemble_predict_rank(ranks_ws, *, day_arg):
                """多 rank_fit 的排序分加权平均。"""
                if not ranks_ws:
                    return []
                ranks, ws = ranks_ws
                w_sum = sum(ws)
                from core.research.oo_rank_lambdarank import _predict_oo_rank_matrix
                raw_preds = [np.asarray(_predict_oo_rank_matrix(f, day_arg), dtype=np.float64) for _, f in ranks]
                stacked = np.vstack(raw_preds)
                avg = np.average(stacked, axis=0, weights=ws) if w_sum > 0 else stacked.mean(axis=0)
                return avg.tolist()

            _emit_sub("打分")
            oo_day_rows: List[dict] = []
            oo_rank_day_rows: List[dict] = []
            tc_day_rows: List[dict] = []
            tc_rank_day_rows: List[dict] = []
            baseline_days: List[dict] = []
            for date in seg:
                od = oo_by.get(date)
                td = tc_fold_by.get(date)
                base = {"date": date, "fold": fi + 1}
                bl = _baseline_from_day(od) if od is not None else None
                if bl:
                    baseline_days.append(bl)
                if od is None:
                    oo_day_rows.append({**base, "empty": True, "reason": "no_day"})
                    oo_rank_day_rows.append({**base, "empty": True, "reason": "no_day"})
                else:
                    xx = od.get("X")
                    names = list(od.get("names") or [])
                    n = int(xx.shape[0]) if isinstance(xx, np.ndarray) else 0
                    if n <= 0:
                        oo_day_rows.append({**base, "empty": True, "reason": "bad_day"})
                        oo_rank_day_rows.append({**base, "empty": True, "reason": "bad_day"})
                    else:
                        y_preds = _ensemble_predict_return((oo_models, oo_ws), head_arg="oo", x_arg=xx, names_arg=names, date_arg=date)
                        rk_preds = _ensemble_predict_rank((oo_rks, oo_rk_ws), day_arg=od)
                        # oo 回归头：按 ŷ 降序取前 6（无 y 闸）
                        oo_day_rows.append({
                            **base,
                            **_pick_head_top_n(od, y_preds=y_preds, rank_preds=rk_preds, mode="return"),
                        })
                        # oo_rank 排序头：按排序分降序取前 6
                        oo_rank_day_rows.append({
                            **base,
                            **_pick_head_top_n(od, y_preds=y_preds, rank_preds=rk_preds, mode="rank"),
                        })

                if td is None:
                    tc_day_rows.append({**base, "empty": True, "reason": "no_day"})
                    tc_rank_day_rows.append({**base, "empty": True, "reason": "no_day"})
                else:
                    xx = td.get("X")
                    names = list(td.get("names") or [])
                    n = int(xx.shape[0]) if isinstance(xx, np.ndarray) else 0
                    if n <= 0:
                        tc_day_rows.append({**base, "empty": True, "reason": "bad_day"})
                        tc_rank_day_rows.append({**base, "empty": True, "reason": "bad_day"})
                    else:
                        y_preds = _ensemble_predict_return((tc_models, tc_ws), head_arg="tc", x_arg=xx, names_arg=names, date_arg=date)
                        rk_preds = _ensemble_predict_rank((tc_rks, tc_rk_ws), day_arg=td)
                        # τc 回归头：按 ŷ 降序取前 6（无 y 闸）
                        tc_day_rows.append({
                            **base,
                            **_pick_head_top_n(td, y_preds=y_preds, rank_preds=rk_preds, mode="return"),
                        })
                        # τc_rank 排序头：按排序分降序取前 6
                        tc_rank_day_rows.append({
                            **base,
                            **_pick_head_top_n(td, y_preds=y_preds, rank_preds=rk_preds, mode="rank"),
                        })

            fold_pack = {
                "fold": fi + 1,
                "eval_start": seg[0],
                "eval_end": seg[-1],
                "fit_end": fit_end,
                "ok": True,
                "tc_n_features": len(tc_fold_names),
                "tc_n_raw_atc": sum(
                    str(name).startswith("raw_atc_") for name in tc_fold_names
                ),
                "elapsed_s": round(time.time() - t0, 1),
                "oo": _arm_stats(oo_day_rows),
                "tc": _arm_stats(tc_day_rows),
                "oo_rank": _arm_stats(oo_rank_day_rows),
                "tc_rank": _arm_stats(tc_rank_day_rows),
                "baseline": _baseline_stats(baseline_days),
            }
            fold_rows.append(fold_pack)
            partial: Dict[str, Any] = {
                "success": False,
                "partial": True,
                "params": params,
                "window": {
                    "start": test_days[0],
                    "end": test_days[-1],
                    "n_test_days": len(test_days),
                    "n_pool": len(stock_bars),
                    "n_candidates": len(pool_codes),
                },
                "folds": list(fold_rows),
                "summary": {
                    "oo": _sum_arm(fold_rows, "oo"),
                    "tc": _sum_arm(fold_rows, "tc"),
                    "oo_rank": _sum_arm(fold_rows, "oo_rank"),
                    "tc_rank": _sum_arm(fold_rows, "tc_rank"),
                    "baseline": _sum_baseline(fold_rows),
                },
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if run_id:
                partial["job_id"] = run_id
            prog_patch: Dict[str, Any] = {"partial": partial}
            if run_id:
                prog_patch["job_id"] = run_id
            _set_progress(**prog_patch)
            if persist:
                try:
                    persist_last(partial)
                except Exception:  # noqa: BLE001
                    logger.debug("roll_gate partial persist failed", exc_info=True)

        ok_folds = [f for f in fold_rows if f.get("ok") is True]
        if len(ok_folds) < n_folds:
            err = f"成功 {len(ok_folds)}/{n_folds} 折（跳过或失败的折不算完成）"
            out: Dict[str, Any] = {
                "success": False,
                "error": err,
                "partial": bool(fold_rows),
                "params": params,
                "window": {
                    "n_pool": len(stock_bars),
                    "n_candidates": len(pool_codes),
                },
                "folds": fold_rows,
                "summary": {
                    "oo": _sum_arm(fold_rows, "oo"),
                    "tc": _sum_arm(fold_rows, "tc"),
                    "oo_rank": _sum_arm(fold_rows, "oo_rank"),
                    "tc_rank": _sum_arm(fold_rows, "tc_rank"),
                    "baseline": _sum_baseline(fold_rows),
                },
            }
            if run_id:
                out["job_id"] = run_id
            _set_progress(status="failed", message=err, fold=n_folds, folds=n_folds, partial=out)
            if persist:
                try:
                    persist_last(out)
                except Exception:  # noqa: BLE001
                    logger.debug("roll_gate failed persist failed", exc_info=True)
            return out

        summary = {
            "oo": _sum_arm(fold_rows, "oo"),
            "tc": _sum_arm(fold_rows, "tc"),
            "oo_rank": _sum_arm(fold_rows, "oo_rank"),
            "tc_rank": _sum_arm(fold_rows, "tc_rank"),
            "baseline": _sum_baseline(fold_rows),
        }
        doc: Dict[str, Any] = {
            "success": True,
            "partial": False,
            "params": params,
            "window": {
                "start": test_days[0] if test_days else None,
                "end": test_days[-1] if test_days else None,
                "n_test_days": len(test_days),
                "n_pool": len(stock_bars),
                "n_candidates": len(pool_codes),
            },
            "folds": fold_rows,
            "summary": summary,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }
        if run_id:
            doc["job_id"] = run_id
        if persist:
            persist_last(doc)
        _set_progress(
            status="done",
            message="完成",
            fold=n_folds,
            folds=n_folds,
            partial=doc,
        )
        return doc

    finally:
        clear_cube_z_snapshot()


def start_roll_gate_job(
    *,
    lookback: int = DEFAULT_LOOKBACK,
    holdout: int = DEFAULT_HOLDOUT,
    folds: int = DEFAULT_FOLDS,
    ensembles: int = DEFAULT_ENSEMBLES,
    arms: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    from core.platform.job_progress import roll_gate_job

    roll_gate_job.reclaim_if_stale()
    n_folds = max(1, min(30, int(folds if folds is not None else DEFAULT_FOLDS)))
    arm_snapshot = dict(arms) if arms is not None else None
    job_id, started_or_running = roll_gate_job.try_start(
        kind="roll-gate",
        total=n_folds,
        message="排队中…",
    )
    if job_id is None:
        return {
            "ok": True,
            "success": True,
            "background": True,
            "reused": True,
            "job": started_or_running or roll_gate_job.get(),
        }

    # 新开槽：清掉上一轮内存 partial，避免 UI 把旧折表当成当前进度
    _set_progress(
        status="running",
        message="排队中…",
        fold=0,
        folds=n_folds,
        partial=None,
        job_id=job_id,
    )

    def _start_subprocess() -> bool:
        """Web 进程只轮询；训练在独立进程跑，SIGSEGV 不会带走服务。"""
        from core.research import fit_runner as fr

        if not fr.fit_subprocess_enabled():
            return False
        try:
            spec = fr.prepare_fit_job(
                "roll-gate",
                job_id,
                task="roll_gate",
                params={
                    "lookback": int(lookback),
                    "holdout": int(holdout),
                    "folds": int(folds),
                    "ensembles": int(ensembles),
                    "arms": arm_snapshot,
                },
            )
        except (TypeError, ValueError, OSError) as exc:
            logger.debug("roll_gate subprocess spec unusable: %s", exc)
            return False

        def _proc_worker() -> None:
            try:
                proc = fr.spawn_fit_job(spec)
            except OSError as exc:
                err = f"无法启动滚动回测子进程：{exc}"
                _set_progress(status="failed", message=err, job_id=job_id)
                roll_gate_job.finish(error=err, job_id=job_id)
                fr.cleanup_fit_job(spec, keep_log=True)
                return
            cancel_at = None
            last_mtime = None
            try:
                while True:
                    prog = fr.read_progress(spec)
                    if isinstance(prog, dict):
                        cur = int(prog.get("current") or 0)
                        tot = max(1, int(prog.get("total") or n_folds))
                        msg = str(prog.get("message") or "")
                        _set_progress(
                            status="running",
                            message=msg,
                            fold=cur,
                            folds=tot,
                            job_id=job_id,
                        )
                        try:
                            roll_gate_job.update(
                                current=cur,
                                total=tot,
                                pct=100.0 * float(cur) / float(max(1, tot)),
                                message=msg,
                                job_id=job_id,
                            )
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "roll_gate job update failed", exc_info=True
                            )
                    # 子进程每折落盘的 partial 不跨进程；按 mtime 回填 Web 内存，
                    # 否则 /progress 的 partial 永远为空，折表不会自动更新。
                    try:
                        mtime = os.path.getmtime(last_path())
                    except OSError:
                        mtime = None
                    if mtime is not None and mtime != last_mtime:
                        last_mtime = mtime
                        doc = load_last()
                        if (
                            isinstance(doc, dict)
                            and str(doc.get("job_id") or "") == str(job_id)
                        ):
                            _set_progress(partial=doc)
                    if roll_gate_job.is_cancel_requested():
                        if cancel_at is None:
                            cancel_at = time.time()
                            fr.request_cancel(spec)
                        elif time.time() - cancel_at > 5.0:
                            fr.terminate_fit_job(proc)
                    rc = proc.poll()
                    if rc is not None:
                        break
                    if not roll_gate_job.touch(job_id=job_id):
                        fr.request_cancel(spec)
                        fr.terminate_fit_job(proc)
                        break
                    time.sleep(2.0)
            finally:
                rc = proc.poll()
                if rc is None:
                    fr.terminate_fit_job(proc)
                    rc = proc.poll()
            result = fr.read_result(spec)
            if rc == 0 and isinstance(result, dict):
                if result.get("success"):
                    _set_progress(
                        status="done",
                        message="完成",
                        fold=n_folds,
                        folds=n_folds,
                        partial=result,
                        job_id=job_id,
                    )
                    try:
                        roll_gate_job.update(
                            message="滚动回测完成", job_id=job_id
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    roll_gate_job.finish(result=result, job_id=job_id)
                else:
                    err = str(result.get("error") or "failed")
                    _set_progress(status="failed", message=err, job_id=job_id)
                    roll_gate_job.finish(error=err, job_id=job_id)
                fr.cleanup_fit_job(spec)
                return
            err = fr.exit_error_text(spec, rc)
            _set_progress(status="failed", message=err, job_id=job_id)
            roll_gate_job.finish(error=err, job_id=job_id)
            fr.cleanup_fit_job(spec, keep_log=True)

        threading.Thread(
            target=_proc_worker, name="roll-gate-proc", daemon=False
        ).start()
        return True

    if _start_subprocess():
        return {
            "ok": True,
            "success": True,
            "background": True,
            "reused": False,
            "job": roll_gate_job.get(),
        }

    def _worker() -> None:
        _ROLL_OPEN_JOB["id"] = job_id
        stop_hb = threading.Event()

        def _hb() -> None:
            while not stop_hb.wait(30.0):
                try:
                    roll_gate_job.touch(job_id=job_id)
                except Exception:  # noqa: BLE001
                    break

        def _pcb(cur: int, tot: int, msg: str) -> None:
            try:
                pct = 100.0 * float(cur) / float(max(1, tot))
                roll_gate_job.update(
                    current=int(cur),
                    total=int(tot),
                    pct=pct,
                    message=str(msg or ""),
                    job_id=job_id,
                )
            except Exception:  # noqa: BLE001
                logger.debug("roll_gate job update failed", exc_info=True)

        threading.Thread(
            target=_hb, name="roll-gate-hb", daemon=True
        ).start()
        try:
            result = run_roll_gate(
                lookback=lookback,
                holdout=holdout,
                folds=folds,
                ensembles=ensembles,
                arms=arm_snapshot,
                progress_cb=_pcb,
                persist=True,
                job_id=job_id,
            )
            if result.get("success"):
                try:
                    roll_gate_job.update(
                        message="滚动回测完成", job_id=job_id
                    )
                except Exception:  # noqa: BLE001
                    pass
                roll_gate_job.finish(result=result, job_id=job_id)
            else:
                roll_gate_job.finish(
                    error=str(result.get("error") or "failed"),
                    job_id=job_id,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("roll_gate job failed")
            try:
                roll_gate_job.finish(error=str(exc), job_id=job_id)
            except Exception:  # noqa: BLE001
                pass
            _set_progress(status="failed", message=str(exc))
        finally:
            stop_hb.set()
            if _ROLL_OPEN_JOB.get("id") == job_id:
                _ROLL_OPEN_JOB["id"] = None

    threading.Thread(target=_worker, name="roll-gate", daemon=False).start()
    return {
        "ok": True,
        "success": True,
        "background": True,
        "reused": False,
        "job": roll_gate_job.get(),
    }
