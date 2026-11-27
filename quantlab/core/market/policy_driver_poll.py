"""盘中轮询政策电报。手动 schedule 用 force=True，可在收盘后补拉。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

MIN_INTERVAL_SEC = 180.0
_POLL_PHASES = {"morning", "lunch", "afternoon", "closing"}


def _fetched_age_sec(meta: Dict[str, Any]) -> Optional[float]:
    raw = str((meta or {}).get("fetched_at") or "").strip()
    if not raw:
        return None
    try:
        fetched = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if fetched.tzinfo is not None:
        fetched = fetched.replace(tzinfo=None)
    return (datetime.now() - fetched).total_seconds()


def maybe_poll_policy_driver(*, force: bool = False) -> Dict[str, Any]:
    """交易时段内至少隔 180 秒拉一次。force 忽略时段和间隔。"""
    if not force:
        try:
            from core.market.session_clock import build_session_clock

            phase = str((build_session_clock().get("a_share") or {}).get("code") or "")
        except Exception:
            logger.debug("policy driver clock skipped", exc_info=True)
            phase = ""
        if phase not in _POLL_PHASES:
            return {"ok": True, "skipped": True, "reason": phase or "closed"}
        try:
            from core.market.context_store import load_policy_driver_snapshot

            snap, meta = load_policy_driver_snapshot(max_age_hours=1.0)
        except Exception:
            logger.debug("policy driver snapshot age skipped", exc_info=True)
            snap, meta = None, {}
        age = _fetched_age_sec(meta if isinstance(meta, dict) else {})
        if (
            isinstance(snap, dict)
            and not snap.get("degraded")
            and age is not None
            and age < MIN_INTERVAL_SEC
        ):
            return {"ok": True, "skipped": True, "reason": "interval", "age_sec": round(age, 1)}
    from core.market.context import ingest_policy_driver

    try:
        result = ingest_policy_driver()
    except Exception:
        logger.debug("policy driver poll failed", exc_info=True)
        return {"ok": False, "skipped": False, "error": "ingest_failed"}
    result = dict(result or {})
    result["skipped"] = False
    return result
