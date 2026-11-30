"""回测开盘准备。

四头分数只认工厂已启用版本。这里不再切片、不再读套槽 LightGBM / LambdaMART。
``prepare_replay_features`` 只预热 L1 覆盖；开盘分由逐日路径写 τ30–τ90，四头留给工厂。
行上已经有的公式组成仍可回填到买卖腿，不再用套槽模型现算 tip。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Collection, Dict, List, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)


def clear_open_slice() -> None:
    """兼容旧调用。套槽开盘切片已删除，这里无状态可清。"""
    return None


def prepare_replay_features(
    codes: Sequence[str],
    dates: Sequence[str],
    *,
    clock: str = "09:30",
    cancel_cb: Optional[Callable[[], bool]] = None,
) -> None:
    """预热当日 L1 覆盖。不装套槽模型，也不把历史面板留在进程里。"""
    from core.research.lake_bridge import FAMILY_OO, FAMILY_TC, family_for_tc
    from core.research.lake_replay import clear_coverage_cache, prefetch_l1_coverage

    del dates
    clear_coverage_cache()
    clear_open_slice()
    clock_hm = str(clock or "")[:5]
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    if _cancelled(cancel_cb):
        return
    fams = [FAMILY_OO, FAMILY_TC]
    if clock_hm not in ("", "09:30"):
        fams.append(family_for_tc(tau_hm=clock))
    prefetch_l1_coverage(code_list, families=fams)


def score_open_day_from_slice(
    day: str,
    *,
    date_maps: Optional[Dict[str, Dict[str, dict]]] = None,
    dates: Optional[Sequence[str]] = None,
    day_i: int = 0,
    score_codes: Optional[Sequence[str]] = None,
    tau_pool_day: Optional[Mapping[str, Any]] = None,
) -> Optional[List[dict]]:
    """套槽批量开盘分已下线。四头由工厂启用版本写入。"""
    del day, date_maps, dates, day_i, score_codes, tau_pool_day
    return None


def stamp_trade_formula_tips(
    day: str,
    tip_codes: Collection[str],
    items: List[dict],
    *,
    date_maps: Optional[Dict[str, Dict[str, dict]]] = None,
    dates: Optional[Sequence[str]] = None,
    day_i: int = 0,
    tau_pool_day: Optional[Mapping[str, Any]] = None,
) -> int:
    """套槽 formula tip 已下线。不再读套槽模型补组成。"""
    del day, tip_codes, items, date_maps, dates, day_i, tau_pool_day
    return 0


def merge_formula_tips_onto_legs(
    legs: Optional[Sequence[dict]],
    scored: Sequence[dict],
) -> int:
    """把 scored 上已有的 tip 组成回填到买卖腿（plan 时可能还没有）。"""
    from core.paper.rebalance.rank_lots import tip_explain_fields

    by_code = {
        str(it.get("stock_code") or "").strip(): it
        for it in (scored or [])
        if isinstance(it, dict) and str(it.get("stock_code") or "").strip()
    }
    n = 0
    for leg in legs or []:
        if not isinstance(leg, dict):
            continue
        code = str(leg.get("stock_code") or "").strip()
        src = by_code.get(code)
        if src is None:
            continue
        tips = tip_explain_fields(src)
        if not tips:
            continue
        tips.pop("fusion_w_oo", None)
        tips.pop("fusion_w_oc", None)
        changed = False
        for key, value in tips.items():
            existing = leg.get(key)
            if isinstance(existing, dict) and existing.get("terms"):
                continue
            if value is None:
                continue
            leg[key] = value
            changed = True
        if changed:
            n += 1
    return n


def _cancelled(cancel_cb: Optional[Callable[[], bool]]) -> bool:
    if cancel_cb is None:
        return False
    try:
        return bool(cancel_cb())
    except Exception:  # noqa: BLE001
        logger.debug("replay batch cancel_cb failed", exc_info=True)
        return False
