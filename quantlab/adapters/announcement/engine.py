"""交易所公告扫描：停牌核查 / 异常波动 / 监管降温。"""


import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

REGULATORY_PATTERNS = (
    r"停牌核查",
    r"停牌审查",
    r"严重异常波动",
    r"异常波动公告",
    r"股票交易异常",
    r"核查公告",
    r"暂停交易",
    r"风险提示",
)

CONCEPT_HINTS = (
    "机器人",
    "人形机器人",
    "半导体",
    "芯片",
    "人工智能",
    "AI",
    "光通信",
    "算力",
)


def _compile_patterns() -> List[re.Pattern]:
    return [re.compile(p, re.I) for p in REGULATORY_PATTERNS]


def _call_with_timeout(fn, *, timeout: float = 20.0):
    """公告/IPO 远端调用限时返回，避免新浪挂死占住刷新。"""
    lim = float(timeout or 0)
    if lim <= 0:
        return fn()
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc

    worker = threading.Thread(target=run, name="announcement-fetch", daemon=True)
    worker.start()
    worker.join(lim)
    if worker.is_alive():
        logger.warning("announcement fetch timeout after %.0fs", lim)
        return None
    if box.get("error") is not None:
        logger.debug("announcement fetch failed", exc_info=box["error"])
        return None
    return box.get("value")


def _safe_notice_rows(*, limit: int = 200) -> List[dict]:
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    for fn_name in ("stock_notice_report", "stock_individual_notice_report"):
        fn = getattr(ak, fn_name, None)
        if not fn:
            continue
        try:
            try:
                df = fn(symbol="全部", date=(datetime.now() - timedelta(days=3)).strftime("%Y%m%d"))
            except TypeError:
                try:
                    df = fn()
                except TypeError:
                    df = fn(symbol="000001")
            if df is None or getattr(df, "empty", True):
                continue
            rows = df.to_dict(orient="records")
            return list(rows or [])[:limit]
        except Exception:
            logger.debug("%s failed", fn_name, exc_info=True)
            continue
    return []


def _fetch_ipo_calendar() -> List[dict]:
    """巨潮新股发行日历。

    ``stock_ipo_info`` 是单票发行明细（item/value，默认 600004），不是日历，
    打新浪且无超时；误用会把键值行计成「今日 N 只」且没有名称。
    ``stock_ipo_summary_cninfo`` 也要个股代码，同样不能当日历。
    """
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "stock_new_ipo_cninfo", None)
    if not fn:
        return []
    try:
        df = fn()
    except Exception:
        logger.debug("stock_new_ipo_cninfo failed", exc_info=True)
        return []
    if df is None or getattr(df, "empty", True):
        return []
    return list(df.to_dict(orient="records") or [])


def _row_text(row: dict) -> str:
    parts = []
    for k in ("公告标题", "title", "名称", "公告类型", "内容", "摘要"):
        v = row.get(k)
        if v:
            parts.append(str(v))
    return " ".join(parts)


def _row_code(row: dict) -> str:
    # 巨潮列名是「证劵代码」（劵），不是「证券代码」。
    for k in ("证劵代码", "证券代码", "代码", "股票代码", "code", "symbol"):
        v = row.get(k)
        if v:
            s = str(v).strip()
            digits = re.sub(r"\D", "", s)
            if len(digits) >= 6:
                return digits[-6:]
            return s
    return ""


def _row_name(row: dict) -> str:
    for k in ("证券简称", "股票简称", "名称", "name"):
        v = row.get(k)
        if v is None:
            continue
        text = str(v).strip()
        if text and text.lower() not in ("none", "nan"):
            return text[:40]
    return ""


def _row_list_day(row: dict) -> str:
    for k in ("上市日期", "listing_date", "date"):
        v = row.get(k)
        if v is None:
            continue
        text = str(v).strip()
        if not text or text.lower() in ("none", "nan", "nat"):
            continue
        compact = re.sub(r"\D", "", text)
        if len(compact) >= 8:
            return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return ""


def scan_regulatory_notices(rows: Optional[List[dict]] = None) -> Dict[str, Any]:
    """扫描公告标题，提取监管降温信号。"""
    patterns = _compile_patterns()
    data = list(rows or _safe_notice_rows())
    hits: List[Dict[str, Any]] = []
    concept_tags: Set[str] = set()
    penalty_codes: Set[str] = set()
    for row in data:
        text = _row_text(row)
        if not text:
            continue
        if not any(p.search(text) for p in patterns):
            continue
        code = _row_code(row)
        hit = {
            "stock_code": code or None,
            "title": text[:200],
            "category": "regulatory_review",
        }
        hits.append(hit)
        if code:
            penalty_codes.add(code[-6:])
        for hint in CONCEPT_HINTS:
            if hint in text:
                concept_tags.add(hint)
    return {
        "count": len(hits),
        "hits": hits[:30],
        "concept_tags": sorted(concept_tags),
        "penalty_codes": sorted(penalty_codes),
        "active": len(hits) > 0,
    }


def build_ipo_drain_metrics(*, sector_daily_amount: Optional[float] = None) -> Dict[str, Any]:
    """超级 IPO 流动性虹吸：概念成交额 + 新股市值估算。"""
    from adapters.announcement.ipo_metrics import (
        compute_drain_ratios,
        concept_turnover_map,
        enrich_ipo_events,
    )

    ipo_rows = _call_with_timeout(_fetch_ipo_calendar, timeout=20.0) or []
    today = datetime.now().strftime("%Y-%m-%d")
    upcoming: List[Dict[str, Any]] = []
    for row in ipo_rows:
        if not isinstance(row, dict):
            continue
        list_date = _row_list_day(row)
        if list_date != today:
            continue
        name = _row_name(row)
        code = _row_code(row)
        if not name and not code:
            continue
        text = _row_text(row)
        issue_amt = (
            row.get("总发行数量")
            or row.get("发行总数")
            or row.get("issue_amount")
            or row.get("募资总额")
        )
        upcoming.append(
            {
                "name": name or None,
                "code": code or None,
                "stock_code": code or None,
                "list_date": list_date,
                "issue_amount": issue_amt,
                "issue_price": row.get("发行价") or row.get("issue_price"),
                "title": text[:120],
            }
        )

    upcoming = enrich_ipo_events(upcoming)
    concept_amounts = _call_with_timeout(concept_turnover_map, timeout=20.0) or {}
    if sector_daily_amount and sector_daily_amount > 0:
        concept_amounts.setdefault("sector_proxy", float(sector_daily_amount))

    drain = compute_drain_ratios(upcoming, concept_amounts)
    ratio = drain.get("liquidity_drain_ratio")
    if ratio is None and sector_daily_amount and drain.get("max_ipo_market_cap"):
        ratio = round(float(drain["max_ipo_market_cap"]) / float(sector_daily_amount), 4)

    return {
        "ipo_today_count": len(upcoming),
        "ipo_events": upcoming[:10],
        "extreme_ipo_day": bool(drain.get("extreme_ipo_day") or len(upcoming) >= 1),
        "liquidity_drain_ratio": ratio,
        "liquidity_drain_ratio_proxy": ratio,
        "max_ipo_market_cap": drain.get("max_ipo_market_cap"),
        "drain_ratios_by_concept": drain.get("drain_ratios_by_concept"),
        "concept_turnover": drain.get("concept_turnover"),
        "note": "IPO 虹吸：概念板块成交额 vs 估算首日市值。",
    }


def build_announcement_snapshot(
    *,
    sector_daily_amount: Optional[float] = None,
    enrich_concept_graph: bool = True,
) -> Dict[str, Any]:
    """公告 + IPO 合并快照。"""
    rows = _call_with_timeout(_safe_notice_rows, timeout=20.0) or []
    regulatory = scan_regulatory_notices(rows)
    concept_index: Dict[str, Any] = {}
    if enrich_concept_graph and regulatory.get("active"):
        try:
            from adapters.announcement.concept_graph import enrich_regulatory_with_concepts

            regulatory = enrich_regulatory_with_concepts(
                regulatory,
                concept_hints=list(regulatory.get("concept_tags") or []),
            )
            concept_index = dict(regulatory.get("code_concepts") or {})
        except Exception:
            logger.debug("concept graph enrich failed", exc_info=True)
    ipo = build_ipo_drain_metrics(sector_daily_amount=sector_daily_amount)
    as_of = datetime.now().strftime("%Y-%m-%d")
    return {
        "success": True,
        "as_of": as_of,
        "regulatory": regulatory,
        "ipo": ipo,
        "concept_index": concept_index,
        "note": "公告扫描快照；非 PIT，供 prior 层。",
    }
