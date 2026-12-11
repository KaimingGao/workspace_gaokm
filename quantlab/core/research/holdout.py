"""研究 / 执行两套模型：holdout 切分与版本槽。

拟合只训 **一套**：近 N 交易日 Holdout 不进训练（默认 20），在 Holdout 前样本上估 β。
``research`` / ``live`` 是同一份 β 的两个落盘槽（版本前后），不是两套系数：
- **启用研究** = 草稿 → 研究槽（供历史回测）
- **启用执行** = 研究槽 → 执行槽（晋级；禁止从草稿直接上 live）

标题测试指标与等权买持用 Holdout 整段；回测天数由 /replay「回测窗口」独立设置。
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

MODEL_ROLE_LIVE = "live"
MODEL_ROLE_RESEARCH = "research"
DEFAULT_HOLDOUT_TRADING_DAYS = 20

_SCORING_MODEL_ROLE: ContextVar[str] = ContextVar(
    "scoring_model_role", default=MODEL_ROLE_LIVE
)


def normalize_model_role(role: Optional[str]) -> str:
    """打分上下文用：认不出的字符串仍落到执行槽。

    落盘请用 ``parse_persist_role``。这里不拒绝，避免没传角色的打分路径读不到模型。
    """
    raw = str(role or "").strip().lower()
    if raw in {"research", "holdout", "oos", "backtest"}:
        return MODEL_ROLE_RESEARCH
    return MODEL_ROLE_LIVE


def parse_persist_role(role: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """落盘角色。只接受 live / research 两类写法；空串和拼写错误不写文件。"""
    raw = str(role if role is not None else "").strip().lower()
    if raw in {"live", "execution", "exec", "执行"}:
        return MODEL_ROLE_LIVE, None
    if raw in {"research", "holdout", "oos", "backtest"}:
        return MODEL_ROLE_RESEARCH, None
    shown = raw if raw else "空"
    return None, f"persist_role 无法识别（{shown}）；只接受 live 或 research"


def stamp_persist_outcome(report: Dict[str, Any], saved: Any) -> None:
    """请求落盘时，顶层 success 只表示文件写完。"""
    pack = dict(saved) if isinstance(saved, Mapping) else {"success": False, "error": "persist 无结果"}
    report["persisted"] = pack
    if pack.get("promoted_at"):
        report["promoted_at"] = pack["promoted_at"]
    if pack.get("promote_gate"):
        report["promote_gate"] = pack["promote_gate"]
    if pack.get("success"):
        return
    report["success"] = False
    report["error"] = pack.get("error") or "启用失败"


def empty_holdout_preds(
    preds: Optional[Sequence[Any]],
    *,
    holdout_trading_days: int,
) -> bool:
    """Holdout>0 且评测行都没有预测。缺几天立方只让这几行为 None；整段都没有立方才整段是 None。"""
    try:
        hold_n = int(holdout_trading_days or 0)
    except (TypeError, ValueError):
        hold_n = 0
    if hold_n <= 0:
        return False
    rows = list(preds or [])
    if not rows:
        return False
    return all(p is None for p in rows)


def refuse_insufficient_holdout(split_meta: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """Holdout>0 且留不出评测窗时，拟合应直接失败。"""
    if not isinstance(split_meta, Mapping):
        return None
    if str(split_meta.get("split_mode") or "") != "insufficient":
        return None
    return {
        "success": False,
        "error": "样本不足，无法留出 Holdout",
        "split_mode": "insufficient",
        "split": dict(split_meta),
    }


def refuse_ungated_full_sample(has_research: bool) -> Optional[Dict[str, Any]]:
    """全样本写入执行槽必须已有研究套，用来拷贝样本外门禁。"""
    if has_research:
        return None
    return {
        "success": False,
        "error": "全样本部署需要已有研究套；未写入执行槽",
    }


def normalize_backtest_model_role(role: Optional[str] = None) -> str:
    """回测默认研究套；仅显式 live / 执行 才用执行槽版本。

    两槽系数同源（Holdout 前训）；差别是版本晋级前后，故须显式选择才切 live。
    """
    raw = str(role or "").strip().lower()
    if raw in {"live", "execution", "exec", "执行"}:
        return MODEL_ROLE_LIVE
    return MODEL_ROLE_RESEARCH


def current_scoring_model_role() -> str:
    return normalize_model_role(_SCORING_MODEL_ROLE.get())


@contextmanager
def scoring_model_role_context(role: str) -> Iterator[None]:
    """回测加载研究模型；live 路径不要进入本上下文。"""
    token = _SCORING_MODEL_ROLE.set(normalize_model_role(role))
    try:
        yield
    finally:
        _SCORING_MODEL_ROLE.reset(token)


def research_model_path(live_path: str) -> str:
    """``tau_lgb_model.json`` → ``tau_lgb_model_research.json``."""
    root, ext = os.path.splitext(str(live_path or ""))
    if not root:
        return str(live_path or "")
    return f"{root}_research{ext or '.json'}"


def model_fit_id(doc: Optional[Mapping[str, Any]]) -> Optional[str]:
    """该份模型的拟合时间标识（不是启用写入时间）。"""
    if not isinstance(doc, Mapping):
        return None
    for key in ("fitted_at", "source_saved_at", "saved_at"):
        val = doc.get(key)
        if val:
            return str(val)
    nested = doc.get("return_model") or doc.get("model")
    if isinstance(nested, Mapping):
        for key in ("fitted_at", "fitted_as_of"):
            val = nested.get(key)
            if val:
                return str(val)
    # 旧盘只有 promoted_at：退化为启用时间，避免卡头空白
    val = doc.get("promoted_at")
    return str(val) if val else None


def stamp_fitted_at(doc: Dict[str, Any]) -> Dict[str, Any]:
    """拟合产物打 fitted_at；已有则保留（启用不得改标识）。"""
    if not isinstance(doc, dict):
        return doc
    if not doc.get("fitted_at"):
        from core.numbers import now_iso_utc

        existing = model_fit_id(doc)
        doc["fitted_at"] = existing or now_iso_utc()
    return doc


def load_research_promoted_json(live_path: str) -> Optional[Dict[str, Any]]:
    """只读研究套文件；缺文件返回 None（不回退 live）。"""
    import json

    path = research_model_path(live_path)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        return None
    if isinstance(doc, dict) and isinstance(doc.get("return_model"), dict):
        return doc
    return None


def research_sidecar_flags(
    live_path: str,
    *,
    accept: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> Dict[str, Any]:
    """研究套 sidecar 是否已启用（不回退 live）。

    ``accept``：文档可用性闸（如 ŷ_τc 须 LightGBM）；不通过则当缺。
    """
    path = research_model_path(live_path)

    def _ok(doc: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(doc, dict):
            return False
        if accept is not None and not accept(doc):
            return False
        return True

    doc = load_research_promoted_json(live_path)
    if _ok(doc):
        return {
            "research_exists": True,
            "research_path": path,
            "research_promoted_at": doc.get("promoted_at"),
            "research_fitted_at": model_fit_id(doc),
        }
    return {
        "research_exists": False,
        "research_path": path,
        "research_promoted_at": None,
        "research_fitted_at": None,
    }


def calendar_dates_from_stock_bars(stock_bars: Sequence[Any]) -> List[str]:
    """观察池日线日历：各 Ridge 头共用，避免标签窗短的头把 Holdout 窗口平移。"""
    days = set()
    for item in stock_bars or []:
        if not isinstance(item, dict):
            continue
        for bar in item.get("bars") or []:
            if not isinstance(bar, dict):
                continue
            d = str(bar.get("date") or bar.get("trade_date") or "")[:10]
            if len(d) >= 10:
                days.add(d)
    return sorted(days)


def clip_calendar_lookback(
    dates: Sequence[str],
    lookback: Optional[int],
) -> List[str]:
    """训练窗只留最近 ``lookback`` 个交易日。

    拉日线会在窗前再垫特征根。这些根若已有 L1 行，不裁日历就会进训练，
    进度里的训练日数会大于窗长。缺省或非正数时不裁。
    """
    out = sorted({str(d)[:10] for d in (dates or []) if len(str(d)[:10]) >= 10})
    if lookback is None:
        return out
    try:
        n = int(lookback)
    except (TypeError, ValueError):
        return out
    if n <= 0 or len(out) <= n:
        return out
    return out[-n:]


def split_by_holdout_days(
    dates: Sequence[str],
    *,
    holdout_trading_days: int = DEFAULT_HOLDOUT_TRADING_DAYS,
    label_horizon_days: int = 0,
    calendar_dates: Optional[Sequence[str]] = None,
) -> Tuple[List[int], List[int], Dict[str, Any]]:
    """按唯一交易日切分：截止日前全训，近 N 日全测。同日多行不拆到两侧。

    ``label_horizon_days=h``：标签在决策日 +h 才实现，再从训练集末尾
    隔离 h 个交易日，避免训练 y 落进评估窗。embargo 日不进训也不进测。

    ``calendar_dates``：共用交易日历（通常来自日线）。缺省用行日期。
    隔夜等标签较短的面板仍对齐同一 eval_start。
    """
    n = len(dates)
    # 0 = 全样本训练、无 Holdout 评估窗（部署重训）；None/缺省用默认 N
    if holdout_trading_days is None:
        requested = int(DEFAULT_HOLDOUT_TRADING_DAYS)
    else:
        try:
            requested = max(0, int(holdout_trading_days))
        except (TypeError, ValueError):
            requested = int(DEFAULT_HOLDOUT_TRADING_DAYS)
    hold_n = requested
    h = max(0, int(label_horizon_days or 0))
    row_days = [str(d)[:10] for d in dates]
    uniq_rows = sorted({d for d in row_days if d})
    uniq = uniq_rows
    if calendar_dates is not None:
        cal = sorted({str(d)[:10] for d in calendar_dates if str(d)[:10]})
        # 日历可能领先数据（例如池内日线没刷新到最新交易日）。若整个
        # 评估窗都落在数据末日之后（test=0），以数据末日为锚截断日历；
        # 只缺最后 1 天这类正常情况仍保留日历 eval_start。
        if cal and uniq_rows and hold_n > 0:
            data_last = uniq_rows[-1]
            cand_eval = cal[max(0, len(cal) - max(1, hold_n))]
            if data_last < cand_eval:
                logger.warning(
                    "split_by_holdout_days: 评估窗 %s 晚于数据末日 %s，按数据末日对齐",
                    cand_eval, data_last,
                )
                cal = [d for d in cal if d <= data_last]
                if cal and cal[-1] != data_last:
                    cal = sorted(set(cal) | {data_last})
        if len(cal) >= 4:
            uniq = cal
    empty_meta = {
        "fit_end": None,
        "eval_start": None,
        "holdout_trading_days": hold_n,
        "label_horizon_days": h,
        "n_train_days": 0,
        "n_test_days": 0,
        "train_days": [],
        "test_days": [],
        "embargo_days": [],
        "split_mode": None,
        "requested_holdout_trading_days": requested,
    }
    if n < 4 or len(uniq) < 4:
        if hold_n > 0:
            logger.warning(
                "split_by_holdout_days: 样本过少（n=%d, uniq=%d），Holdout=%d 无法留出，拒绝训练",
                n, len(uniq), hold_n,
            )
            blocked = dict(empty_meta)
            blocked["split_mode"] = "insufficient"
            return [], [], blocked
        logger.warning(
            "split_by_holdout_days: 样本过少（n=%d, uniq=%d），Holdout=0 退回全量训练",
            n, len(uniq),
        )
        all_idx = list(range(n))
        return all_idx, [], dict(empty_meta)

    # Holdout=0：全训不测（可选 label embargo，避免末端未实现标签进训）
    if hold_n == 0:
        embargo_n = min(h, max(0, len(uniq) - 3))
        train_end_idx = max(0, len(uniq) - embargo_n)
        train_days = uniq[:train_end_idx]
        embargo_days = uniq[train_end_idx:]
        train_set = set(train_days)
        train_idx = [i for i, d in enumerate(row_days) if d in train_set]
        if len(train_idx) < 4:
            logger.warning(
                "split_by_holdout_days(hold_n=0): embargo 后训练样本不足（%d 行），退回全量训练",
                len(train_idx),
            )
            return list(range(n)), [], dict(empty_meta)
        return train_idx, [], {
            "fit_end": train_days[-1] if train_days else None,
            "eval_start": None,
            "holdout_trading_days": 0,
            "label_horizon_days": h,
            "n_train_days": len(train_days),
            "n_test_days": 0,
            "train_days": list(train_days),
            "test_days": [],
            "embargo_days": list(embargo_days),
            "split_mode": "full_sample",
            "requested_holdout_trading_days": 0,
        }

    hold_n = min(hold_n, max(1, len(uniq) - 3))
    eval_start = uniq[-hold_n]
    try:
        idx_d = uniq.index(eval_start)
    except ValueError:
        idx_d = max(0, len(uniq) - hold_n)
    embargo_n = min(h, max(0, idx_d - 3))
    train_end_idx = max(0, idx_d - embargo_n)
    train_days = uniq[:train_end_idx]
    embargo_days = uniq[train_end_idx:idx_d]
    test_days = uniq[idx_d:]
    if len(train_days) < 3 or len(test_days) < 1:
        logger.warning(
            "split_by_holdout_days: 训练日=%d / 测试日=%d 不足，按 cut 兜底（embargo 保留 %d 日）",
            len(train_days), len(test_days), h,
        )
        cut = max(3 + h, len(uniq) - hold_n)
        train_days = uniq[: max(0, cut - h)]
        embargo_days = uniq[max(0, cut - h) : cut]  # 保留 label embargo
        test_days = uniq[cut:]
        eval_start = test_days[0] if test_days else None

    train_set = set(train_days)
    test_set = set(test_days)
    train_idx = [i for i, d in enumerate(row_days) if d in train_set]
    test_idx = [i for i, d in enumerate(row_days) if d in test_set]
    fit_end = train_days[-1] if train_days else None
    meta = {
        "fit_end": fit_end,
        "eval_start": eval_start,
        "holdout_trading_days": hold_n,
        "label_horizon_days": h,
        "n_train_days": len(train_days),
        "n_test_days": len(test_days),
        "train_days": list(train_days),
        "test_days": list(test_days),
        "embargo_days": list(embargo_days),
        "split_mode": "holdout_days",
        "requested_holdout_trading_days": requested,
    }
    if len(train_idx) < 4:
        if hold_n > 0:
            logger.warning(
                "split_by_holdout_days: 训练行不足（%d），Holdout=%d 无法留出，拒绝训练",
                len(train_idx), hold_n,
            )
            blocked = dict(empty_meta)
            blocked["split_mode"] = "insufficient"
            blocked["holdout_trading_days"] = hold_n
            return [], [], blocked
        return list(range(n)), [], dict(empty_meta)
    return train_idx, test_idx, meta


def split_internal_validation(
    dates: Sequence[str],
    *,
    valid_ratio: float = 0.15,
    min_valid_days: int = 5,
    max_valid_days: int = 20,
    min_train_days: int = 10,
    embargo_days: int = 1,
) -> Tuple[List[bool], List[bool], Dict[str, Any]]:
    """训练窗内再切一段**时间序**验证集，供 LightGBM 早停。

    与 Holdout 不同：这里只动训练窗内部，验证段取训练窗最后若干交易日，
    并在验证段前隔离 ``embargo_days`` 个交易日（标签 horizon 未实现）。
    样本或交易日太少时返回全训练掩码，调用方退回固定树数。
    """
    row_days = [str(d)[:10] for d in dates]
    uniq = sorted({d for d in row_days if d})
    n = len(row_days)
    meta: Dict[str, Any] = {
        "enabled": False,
        "n_dates": len(uniq),
        "valid_ratio": float(valid_ratio),
        "embargo_days": int(max(0, embargo_days)),
    }
    if n == 0 or len(uniq) < max(1, min_train_days) + max(1, min_valid_days):
        return [True] * n, [False] * n, meta

    try:
        ratio = float(valid_ratio)
    except (TypeError, ValueError):
        ratio = 0.15
    if not (0.0 < ratio < 0.5):
        ratio = 0.15
    n_valid = int(round(len(uniq) * ratio))
    n_valid = max(int(min_valid_days), min(int(max_valid_days), n_valid))
    embargo = max(0, int(embargo_days))
    valid_start = len(uniq) - n_valid
    train_end = valid_start - embargo
    if train_end < max(1, min_train_days):
        return [True] * n, [False] * n, meta

    train_days = set(uniq[:train_end])
    valid_days = set(uniq[valid_start:])
    train_mask = [d in train_days for d in row_days]
    valid_mask = [d in valid_days for d in row_days]
    if not any(train_mask) or not any(valid_mask):
        return [True] * n, [False] * n, meta
    meta.update(
        {
            "enabled": True,
            "n_train_days": len(train_days),
            "n_valid_days": len(valid_days),
            "fit_end": uniq[train_end - 1],
            "valid_start": uniq[valid_start],
            "valid_end": uniq[-1],
            "embargo_days": embargo,
        }
    )
    return train_mask, valid_mask, meta


def resolve_holdout_split(
    *args: Any,
    **kwargs: Any,
) -> Tuple[List[int], List[int], Dict[str, Any]]:
    """Holdout 切分。``resolve_ridge_split`` 是旧名。"""
    return resolve_ridge_split(*args, **kwargs)


def resolve_ridge_split(
    dates: Sequence[str],
    *,
    holdout_trading_days: int = DEFAULT_HOLDOUT_TRADING_DAYS,
    label_horizon_days: int = 0,
    calendar_dates: Optional[Sequence[str]] = None,
) -> Tuple[List[int], List[int], Dict[str, Any]]:
    """近 N 交易日 Holdout。不回退时间比例。

    Holdout>0 且留不出至少 4 行训练时拒绝（``split_mode=insufficient``）。
    请求天数大于可留窗口时，缩短到「唯一日期 − 3」，并保留
    ``requested_holdout_trading_days``。Holdout=0 仍全样本训练。
    """
    train_idx, test_idx, split_meta = split_by_holdout_days(
        dates,
        holdout_trading_days=holdout_trading_days,
        label_horizon_days=label_horizon_days,
        calendar_dates=calendar_dates,
    )
    pack = dict(split_meta)
    if test_idx or pack.get("eval_start"):
        pack.setdefault("split_mode", "holdout_days")
    return train_idx, test_idx, pack


def make_research_model(train_fit: Dict[str, Any]) -> Dict[str, Any]:
    """Holdout 前训练集拟合 → 唯一 β（落盘前可暂标 research）。"""
    research = dict(train_fit or {})
    research["model_role"] = MODEL_ROLE_RESEARCH
    return research


def _usable_fit_return_model(rm: Any) -> bool:
    """Ridge 系数包，或 horizon Tree（feature_names + booster）包。"""
    if not isinstance(rm, dict):
        return False
    if rm.get("coefficients") or rm.get("intercept") is not None:
        return True
    if rm.get("feature_names") and (
        isinstance(rm.get("booster"), dict) or rm.get("booster_b64")
    ):
        return True
    return False


def select_fit_return_model(report: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """从拟合/草稿报告取唯一 Holdout 前训包（Ridge β 或 Tree booster）。"""
    if not isinstance(report, Mapping):
        return None
    for key in (
        "return_model_research",
        "return_model",
        "research_model",
        "model",
    ):
        rm = report.get(key)
        if _usable_fit_return_model(rm):
            return dict(rm)
    return None


def require_research_suite(
    live_path: str,
    *,
    accept: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """启用执行前读取研究槽；缺则返回错误包。

    ``accept``：不通过则当缺。
    """
    import json

    path = research_model_path(live_path)
    doc = load_research_promoted_json(live_path)
    if not isinstance(doc, dict) and path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                doc = raw
        except Exception:
            doc = None

    def _ok(cand: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(cand, dict):
            return False
        if not (
            isinstance(cand.get("return_model"), dict)
            or isinstance(cand.get("model"), dict)
        ):
            return False
        if accept is not None and not accept(cand):
            return False
        return True

    if _ok(doc):
        return doc, {}
    return None, {
        "success": False,
        "error": "无研究套可晋级；请先在研究视图点「拟合」，或切到执行视图全样本拟合",
        "research_path": path,
        "live_path": live_path,
    }


def stamp_full_sample_live_fitted_at(
    live_doc: Dict[str, Any],
    *,
    source: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """全样本写入执行槽：现铸 ``fitted_at``，覆盖研究套拷贝与草稿时间。

    研究→执行晋级可同 β 同 fitted_at；Holdout=0 重训是新模型，版本 id 必须新开一行。
    勿复用 source / 研究套时间：否则 archive 同 id 覆盖，卡头看不到新时间标识。
    ``source`` 仅保留调用兼容，不参与取时。
    """
    if not isinstance(live_doc, dict):
        return live_doc
    from core.numbers import now_iso_utc

    _ = source  # 兼容旧调用；全样本必须现铸，不取 source 时间
    fit_id = now_iso_utc()
    live_doc["fitted_at"] = fit_id
    for key in ("return_model", "model", "return_model_research"):
        blob = live_doc.get(key)
        if isinstance(blob, dict):
            blob["fitted_at"] = fit_id
    backends = live_doc.get("backends")
    if isinstance(backends, dict):
        for pack in backends.values():
            if not isinstance(pack, dict):
                continue
            pack["fitted_at"] = fit_id
            for nested_key in ("return_model", "model", "return_model_research"):
                nested = pack.get(nested_key)
                if isinstance(nested, dict):
                    nested["fitted_at"] = fit_id
    return live_doc


def _report_holdout_trading_days(report: Optional[Mapping[str, Any]]) -> Optional[int]:
    """读拟合报告 Holdout 日数（顶层或 oos）。"""
    if not isinstance(report, Mapping):
        return None
    raw = report.get("holdout_trading_days")
    if raw is None and isinstance(report.get("oos"), Mapping):
        raw = report["oos"].get("holdout_trading_days")
    try:
        if raw is None:
            return None
        return int(raw)
    except (TypeError, ValueError):
        return None


def require_full_sample_report(report: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """全样本晋级：须 Holdout=0 成功报告/草稿；否则返回 error dict。

    拟合报告带 ``success``；ŷ_oo 草稿常无顶层 ``success``，只看 Holdout 日数。
    """
    if not isinstance(report, dict):
        return {
            "success": False,
            "error": "全样本晋级须先 Holdout=0 拟合出成功报告",
        }
    # 显式失败才拒；草稿 payload 往往省略 success
    if report.get("success") is False:
        return {
            "success": False,
            "error": "全样本晋级须先 Holdout=0 拟合出成功报告",
        }
    hold = _report_holdout_trading_days(report)
    if hold is None or int(hold) != 0:
        return {
            "success": False,
            "error": f"全样本晋级须 Holdout=0 报告（当前 holdout={hold}）",
        }
    return None


def stamp_live_suite_doc(
    research_doc: Mapping[str, Any],
    *,
    note: str = "",
) -> Dict[str, Any]:
    """研究槽文档 → 执行槽文档（同 β，改 role / promoted_at）。"""
    from core.numbers import now_iso_utc

    doc = dict(research_doc)
    doc["model_role"] = MODEL_ROLE_LIVE
    doc["promoted_at"] = now_iso_utc()
    doc["promoted_from"] = "research"
    if note:
        doc["note"] = note
    elif not doc.get("note"):
        doc["note"] = "research → live promote"
    rm = doc.get("return_model")
    if isinstance(rm, dict):
        rm = dict(rm)
        rm["model_role"] = MODEL_ROLE_LIVE
        doc["return_model"] = rm
    model = doc.get("model")
    if isinstance(model, dict):
        model = dict(model)
        model["model_role"] = MODEL_ROLE_LIVE
        doc["model"] = model
    # 执行槽不保留第二套键（旧双 β 草稿残留）
    doc.pop("return_model_research", None)
    doc.pop("research_model", None)
    return doc


def attach_holdout_meta(report: Dict[str, Any], meta: Optional[Dict[str, Any]]) -> None:
    pack = dict(meta or {})
    report["fit_end"] = pack.get("fit_end")
    report["eval_start"] = pack.get("eval_start")
    report["holdout_trading_days"] = pack.get("holdout_trading_days")
    if pack.get("label_horizon_days") is not None:
        report["label_horizon_days"] = pack.get("label_horizon_days")
    if pack.get("split_mode") is not None:
        report["split_mode"] = pack.get("split_mode")
    oos = report.get("oos")
    if isinstance(oos, dict):
        oos["fit_end"] = pack.get("fit_end")
        oos["eval_start"] = pack.get("eval_start")
        oos["holdout_trading_days"] = pack.get("holdout_trading_days")
        oos["n_train_days"] = pack.get("n_train_days")
        oos["n_test_days"] = pack.get("n_test_days")
        if pack.get("split_mode") is not None:
            oos["split_mode"] = pack.get("split_mode")


def select_persist_return_model(
    report: Dict[str, Any],
    *,
    role: Optional[str] = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """从拟合报告取唯一 Holdout 前训模型（研究/执行同源，仅槽位不同）。

    ``role`` 只决定返回的角色标签；β 始终是 Holdout 前训那一套。
    启用执行应走 ``require_research_suite``（研究槽→执行槽），勿用本函数从草稿直接上 live。
    """
    role_n = normalize_model_role(role)
    return role_n, select_fit_return_model(report)
