"""盘中政策驱动：财联社 / 东财电报里的稳市与流动性文本。

只记录已发布的标题、时间和词表立场。非 PIT，不改 ŷ。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

NOTE = "盘中政策电报·财联社优先；非 PIT，不改 ŷ。"
SESSION_CAP = 40

_STABILIZE = (
    "国常会",
    "国务院常务会议",
    "稳市",
    "平准",
    "中央汇金",
    "汇金公司",
    "国家队",
    "中长期资金",
    "增量政策",
)
_LIQUIDITY = ("降准", "降息", "MLF", "逆回购", "LPR", "印花税")
_REGULATOR = ("证监会", "交易所", "减持", "退市", "暂停IPO", "暂停 IPO")
# 产品软文。标题里带 ETF 的涨幅稿不是政策本身。
_PROMO_RE = re.compile(r"ETF|LOF|联接基金|标的指数|申购额", re.I)
# 二次传播：点评、涨幅复述。通稿和监管表态不走这些词。
_COMMENTARY_RE = re.compile(
    r"解读|如何理解|首席|经济学家|专家|鲜明信号|批量涨停|预期升温|"
    r"护盘过程|净买入|未来还可能|史上首次|值得期待"
)
# 「下调至减持」是评级动词，不是股东减持监管。
_RATING_RE = re.compile(r"评级|目标价")

_LOG_LOCK = threading.Lock()
FetchFn = Callable[[], Tuple[List[Dict[str, Any]], List[str], List[str]]]


def _today() -> str:
    from core.signal.session_pit import shanghai_now

    return shanghai_now().strftime("%Y-%m-%d")


def _events_path(day: str, log_dir: Optional[str] = None) -> str:
    if log_dir:
        base = log_dir
    else:
        from core.market.context_store import market_context_dir

        base = market_context_dir("policy_driver")
    safe_day = re.sub(r"[^\d-]", "", str(day or ""))[:10] or _today()
    return os.path.join(base, f"events-{safe_day}.jsonl")


def _norm_key(title: str) -> str:
    return re.sub(r"\W+", "", str(title or "").lower())[:40]


def _event_id(source: str, when: str, title: str) -> str:
    raw = f"{source}|{when}|{_norm_key(title)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _hhmm(when: str) -> str:
    text = str(when or "").strip()
    m = re.search(r"(\d{1,2}):(\d{2})", text)
    if not m:
        return ""
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _stamp(when: str) -> str:
    """年-月-日 + 钟点。电报跨日，只留 HH:MM 会把同一时刻配到另一天。"""
    text = str(when or "")
    hm = _hhmm(text)
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    day = m.group(1) if m else ""
    if day and hm:
        return f"{day} {hm}"
    return hm or day


def _clock(when: str) -> Optional[Tuple[int, int]]:
    hm = _hhmm(when)
    if not hm:
        return None
    hh, mm = hm.split(":")
    return int(hh), int(mm)


def _stamp_tax_stance(text: str) -> Optional[str]:
    if "印花税" not in text:
        return None
    if re.search(r"上调|提高|增加", text):
        return "risk_off"
    if re.search(r"下调|降低|减免|取消", text):
        return "risk_on"
    return "neutral"


def _lexicon_hits(title: str) -> List[str]:
    """只扫标题。摘要会复读通稿，把 ETF 软文和个股名一并收进来。"""
    hits: List[str] = []
    folded = title.replace(" ", "")
    for word in _STABILIZE + _LIQUIDITY + _REGULATOR:
        token = word.replace(" ", "")
        if token and token in folded and word not in hits:
            hits.append(word)
    if "减持" in hits and _RATING_RE.search(title) and "监管" not in title and "股东" not in title:
        hits = [word for word in hits if word != "减持"]
    return hits


def classify_flash(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """词表命中才留下。产业词（半导体、算力）故意不收。"""
    if not isinstance(row, dict):
        return None
    title = str(row.get("title") or "").strip()
    summary = str(row.get("summary") or "").strip()
    if not title or _PROMO_RE.search(title) or _COMMENTARY_RE.search(title):
        return None
    hits = _lexicon_hits(title)
    if not hits:
        return None
    stabilize = any(w in _STABILIZE for w in hits)
    liquidity = any(w in _LIQUIDITY for w in hits)
    if stabilize:
        category = "stabilize"
    elif liquidity:
        category = "liquidity"
    else:
        category = "regulator"
    tax = _stamp_tax_stance(title)
    if tax == "risk_off":
        stance = "risk_off"
    elif tax == "risk_on" or stabilize or any(w in ("降准", "降息") for w in hits):
        stance = "risk_on"
    elif tax == "neutral":
        stance = "neutral"
    else:
        stance = "neutral"
    source = str(row.get("source") or "").strip().lower()
    if source not in ("cls", "em"):
        source = "em" if "em" in source else "cls"
    when = str(row.get("time") or "")[:19]
    return {
        "id": _event_id(source, when, title),
        "time": when,
        "source": source,
        "category": category,
        "stance": stance,
        "title": title[:120],
        "summary": summary[:180],
        "url": row.get("url"),
        "hits": hits,
    }


def _earlier(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    """left 是否应取代 right：时间更早；同时刻财联社优先。"""
    lt = str(left.get("time") or "")
    rt = str(right.get("time") or "")
    if lt and rt and lt != rt:
        return lt < rt
    if not lt and rt:
        return False
    if lt and not rt:
        return True
    return str(left.get("source") or "") == "cls" and str(right.get("source") or "") != "cls"


def _is_filler(item: Dict[str, Any]) -> bool:
    return item.get("category") == "regulator" and item.get("stance") == "neutral"


def _trim(items: Sequence[Dict[str, Any]], *, cap: int = SESSION_CAP) -> List[Dict[str, Any]]:
    ordered = sorted(items, key=lambda it: str(it.get("time") or ""))
    if len(ordered) <= cap:
        return ordered
    protected = [it for it in ordered if not _is_filler(it)]
    filler = [it for it in ordered if _is_filler(it)]
    overflow = len(ordered) - cap
    if overflow < len(filler):
        filler = filler[overflow:]
    else:
        filler = []
        room = cap
        protected = protected[-room:] if room else []
    return sorted(protected + filler, key=lambda it: str(it.get("time") or ""))


def merge_events(
    existing: Sequence[Dict[str, Any]],
    fresh: Sequence[Dict[str, Any]],
    *,
    cap: int = SESSION_CAP,
) -> List[Dict[str, Any]]:
    """按归一化标题合并。同一件事跨来源只留更早的一条。"""
    by_key: Dict[str, Dict[str, Any]] = {}
    for item in list(existing or []) + list(fresh or []):
        if not isinstance(item, dict):
            continue
        key = _norm_key(str(item.get("title") or ""))
        if not key:
            continue
        prev = by_key.get(key)
        if prev is None or _earlier(item, prev):
            by_key[key] = item
    return _trim(list(by_key.values()), cap=cap)


_PRIMARY_MARKS = ("国常会", "国务院常务会议", "平准", "中央汇金", "汇金公司")


def is_primary_driver(item: Dict[str, Any]) -> bool:
    """国常会 / 汇金 / 平准本身，用来压过后面的点评标题。"""
    if not isinstance(item, dict) or item.get("stance") != "risk_on":
        return False
    blob = f"{item.get('title') or ''} {' '.join(item.get('hits') or [])}"
    return any(mark in blob for mark in _PRIMARY_MARKS)


def _headline_item(items: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not items:
        return None
    primary = [it for it in items if is_primary_driver(it)]
    if primary:
        return sorted(primary, key=lambda it: str(it.get("time") or ""))[0]
    directional = [it for it in items if it.get("stance") in ("risk_on", "risk_off")]
    pool = directional or list(items)
    return sorted(pool, key=lambda it: str(it.get("time") or ""))[-1]


def build_headline(items: Sequence[Dict[str, Any]]) -> str:
    top = _headline_item(items)
    if not top:
        return ""
    title = str(top.get("title") or "").strip()
    stamp = _stamp(str(top.get("time") or ""))
    text = f"{stamp} {title}".strip() if stamp else title
    return text[:80]


def preopen_items(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """09:25 之前发布的条目。没有钟点的不放进盘前摘要。"""
    out: List[Dict[str, Any]] = []
    for item in items or []:
        clock = _clock(str(item.get("time") or ""))
        if clock is None:
            continue
        if clock < (9, 25):
            out.append(item)
    return out


_DAY_FILE = re.compile(r"^events-(\d{4}-\d{2}-\d{2})\.jsonl$")
_DAY_TOKEN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def list_policy_event_days(*, log_dir: Optional[str] = None) -> List[str]:
    """已落盘的日期，新的在前。今天没有文件也列入，方便卡头默认停在当天。"""
    if log_dir:
        base = log_dir
    else:
        from core.market.context_store import market_context_dir

        base = market_context_dir("policy_driver")
    found: List[str] = []
    try:
        names = os.listdir(base) if os.path.isdir(base) else []
    except OSError:
        logger.debug("policy driver day list failed", exc_info=True)
        names = []
    for name in names:
        match = _DAY_FILE.match(name)
        if match:
            found.append(match.group(1))
    today = _today()
    if today not in found:
        found.append(today)
    return sorted(set(found), reverse=True)


def _public_policy_item(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    title = str(item.get("title") or "").strip()
    if not title:
        return None
    return {
        "time": str(item.get("time") or "")[:19],
        "source": str(item.get("source") or "")[:8],
        "category": str(item.get("category") or "")[:16],
        "stance": str(item.get("stance") or "neutral")[:16],
        "title": title[:120],
    }


def read_policy_driver_log(
    day: Optional[str] = None,
    *,
    log_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """只读某一天的政策日志。不拉电报，也不用现行词表重滤旧文件。"""
    today = _today()
    raw = str(day or "").strip()[:10]
    days = list_policy_event_days(log_dir=log_dir)
    explicit = bool(raw)
    valid = bool(_DAY_TOKEN.match(raw))
    if explicit and not valid:
        return {
            "ok": True,
            "day": raw,
            "today": today,
            "days": days,
            "items": [],
            "count": 0,
            "archived": False,
            "degraded": False,
            "missing": True,
            "headline": None,
            "note": NOTE,
        }
    chosen = raw if valid else today
    missing = chosen != today and chosen not in days
    stored = [] if missing else load_events(chosen, log_dir=log_dir)
    items = [row for row in (_public_policy_item(it) for it in stored) if row]
    items.sort(key=lambda row: str(row.get("time") or ""), reverse=True)
    degraded = False
    if chosen == today and log_dir is None:
        try:
            from core.market.context_store import load_policy_driver_snapshot

            snap, _meta = load_policy_driver_snapshot(max_age_hours=24 * 14)
            degraded = bool(isinstance(snap, dict) and snap.get("degraded"))
        except Exception:
            logger.debug("policy driver degraded flag skipped", exc_info=True)
    return {
        "ok": True,
        "day": chosen,
        "today": today,
        "days": days,
        "items": items,
        "count": len(items),
        "archived": chosen != today,
        "degraded": degraded,
        "missing": missing,
        "headline": build_headline(items) or None,
        "note": NOTE,
    }


def load_events(day: str, *, log_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    path = _events_path(day, log_dir)
    if not os.path.isfile(path):
        return []
    out: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("title"):
                    out.append(row)
    except OSError:
        logger.debug("policy driver log read failed", exc_info=True)
        return []
    return out


def write_events(day: str, items: Sequence[Dict[str, Any]], *, log_dir: Optional[str] = None) -> str:
    path = _events_path(day, log_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = "\n".join(json.dumps(it, ensure_ascii=False) for it in items)
    if payload:
        payload += "\n"
    with _LOG_LOCK:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(payload)
    return path


def _call_with_timeout(fn, *, timeout: float):
    """超时后立刻返回。后台线程设为 daemon，避免卡在线程池回收上。"""
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 — 快讯失败降级
            box["error"] = exc

    worker = threading.Thread(target=run, name="policy-flash", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        logger.warning("policy flash timeout after %.0fs", timeout)
        return None
    if box.get("error") is not None:
        logger.debug("policy flash failed", exc_info=box["error"])
        return None
    return box.get("value")


def _hard_fail(tag: str) -> bool:
    text = str(tag or "")
    return any(bit in text for bit in ("timeout", "fail", "missing"))


def default_fetch() -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    from adapters.macro.flash_tape import fetch_cls_rows, fetch_em_rows

    errors: List[str] = []
    sources: List[str] = []
    rows: List[Dict[str, Any]] = []
    jobs = (
        ("em", fetch_em_rows, 16.0),
        ("cls", fetch_cls_rows, 12.0),
    )
    for name, fn, timeout in jobs:
        got = _call_with_timeout(fn, timeout=timeout)
        if not isinstance(got, tuple) or len(got) != 2:
            errors.append(f"{name}:timeout_or_fail")
            continue
        batch, src = got
        if batch:
            rows.extend(batch)
            sources.append(str(src))
        else:
            errors.append(f"{name}:{src or 'empty'}")
    return rows, errors, sources


def build_policy_driver_snapshot(
    *,
    day: Optional[str] = None,
    log_dir: Optional[str] = None,
    fetch: Optional[FetchFn] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """拉电报、词表过滤、并入当日日志。拉取失败时保留已合并条目。"""
    session_day = str(day or _today())[:10]
    existing = load_events(session_day, log_dir=log_dir)
    # 成功拉到电报时，用现行词表丢掉日志里已经不再命中的旧条目。
    # 拉取失败则原样保留，避免一次超时把当天记录清掉。
    errors: List[str] = []
    sources: List[str] = []
    classified: List[Dict[str, Any]] = []
    degraded = False
    try:
        rows, errors, sources = (fetch or default_fetch)()
    except Exception:
        logger.debug("policy driver fetch raised", exc_info=True)
        rows, errors, sources = [], ["fetch:timeout_or_fail"], []
        degraded = True
    if not degraded:
        hard = [tag for tag in errors if _hard_fail(tag)]
        degraded = bool(hard) and len(hard) >= 2 and not rows
    for row in rows or []:
        item = classify_flash(row)
        if item:
            classified.append(item)
    base = existing
    if not degraded:
        base = [item for item in (classify_flash(row) for row in existing) if item]
    merged = merge_events(base, classified)
    if not degraded and merged != existing:
        try:
            write_events(session_day, merged, log_dir=log_dir)
        except OSError:
            logger.debug("policy driver log write failed", exc_info=True)
            errors.append("log:write_fail")
    polled = now or datetime.now()
    return {
        "success": not degraded,
        "degraded": degraded,
        "as_of": session_day,
        "polled_at": polled.isoformat(timespec="seconds"),
        "sources": sources,
        "errors": errors,
        "items": merged,
        "headline": build_headline(merged),
        "note": NOTE,
    }
