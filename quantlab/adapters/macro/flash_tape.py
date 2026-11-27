"""财联社电报与东财 7×24 的原始快讯。

科技涨因和政策驱动共用这一层。进程内按来源缓存 90 秒，避免两条链路同时抢 ak_lock。
失败和空表不进缓存，下一轮可以重试。
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_CACHE_TTL_SEC = 90.0
_locks = {
    "em": threading.Lock(),
    "cls": threading.Lock(),
}
_cache: Dict[str, Tuple[float, List[Dict[str, Any]], str]] = {}


def _clean_text(raw: Any, *, limit: int = 180) -> str:
    s = html.unescape(str(raw or "")).strip()
    s = re.sub(r"\s+", " ", s)
    if len(s) > limit:
        return s[: limit - 1].rstrip() + "…"
    return s


def _cache_get(kind: str) -> Optional[Tuple[List[Dict[str, Any]], str]]:
    hit = _cache.get(kind)
    if not hit:
        return None
    ts, rows, src = hit
    if (time.time() - ts) > _CACHE_TTL_SEC:
        return None
    return list(rows), src


def _cache_put(kind: str, rows: List[Dict[str, Any]], src: str) -> None:
    if not rows:
        return
    _cache[kind] = (time.time(), list(rows), src)


def clear_flash_cache() -> None:
    """测试用。"""
    _cache.clear()


def _load_ak():
    from core.data.ak_lock import import_akshare

    return import_akshare()


def fetch_em_rows() -> Tuple[List[Dict[str, Any]], str]:
    """东财全球快讯原文。返回 (rows, source_tag)。"""
    with _locks["em"]:
        cached = _cache_get("em")
        if cached is not None:
            return cached
        rows, src = _fetch_em_uncached()
        _cache_put("em", rows, src)
        return rows, src


def fetch_cls_rows() -> Tuple[List[Dict[str, Any]], str]:
    """财联社电报原文。返回 (rows, source_tag)。"""
    with _locks["cls"]:
        cached = _cache_get("cls")
        if cached is not None:
            return cached
        rows, src = _fetch_cls_uncached()
        _cache_put("cls", rows, src)
        return rows, src


def _fetch_em_uncached() -> Tuple[List[Dict[str, Any]], str]:
    try:
        ak = _load_ak()
    except Exception:
        logger.debug("em flash akshare import failed", exc_info=True)
        return [], "em_fail"
    fn = getattr(ak, "stock_info_global_em", None)
    if not fn:
        return [], "em_missing"
    try:
        df = fn()
    except Exception:
        logger.debug("em flash fetch failed", exc_info=True)
        return [], "em_fail"
    if df is None or getattr(df, "empty", True):
        return [], "em_empty"
    items: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        title = _clean_text(row.get("标题"), limit=120)
        summary = _clean_text(row.get("摘要") or row.get("内容"), limit=200)
        if not title and not summary:
            continue
        url = str(row.get("链接") or "").strip()[:200] or None
        items.append(
            {
                "title": title or summary[:60],
                "summary": summary,
                "time": str(row.get("发布时间") or "")[:19],
                "url": url,
                "source": "em",
            }
        )
    return items, "stock_info_global_em"


def _fetch_cls_uncached() -> Tuple[List[Dict[str, Any]], str]:
    try:
        ak = _load_ak()
    except Exception:
        logger.debug("cls flash akshare import failed", exc_info=True)
        return [], "cls_fail"
    fn = getattr(ak, "stock_info_global_cls", None)
    if not fn:
        return [], "cls_missing"
    try:
        df = fn()
    except Exception:
        logger.debug("cls flash fetch failed", exc_info=True)
        return [], "cls_fail"
    if df is None or getattr(df, "empty", True):
        return [], "cls_empty"
    items: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        title = _clean_text(row.get("标题"), limit=120)
        content = _clean_text(row.get("内容"), limit=200)
        head = title or content[:60]
        if not head:
            continue
        tm = f"{str(row.get('发布日期') or '')[:10]} {str(row.get('发布时间') or '')}".strip()
        items.append(
            {
                "title": head,
                "summary": content,
                "time": tm[:19],
                "url": None,
                "source": "cls",
            }
        )
    return items, "stock_info_global_cls"
