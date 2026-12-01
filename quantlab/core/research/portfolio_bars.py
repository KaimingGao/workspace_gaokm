"""组合回测数据加载：日线 + 基本面批量（P51）；经 DataService。"""


import logging
from typing import Dict, List, Optional, Tuple

from core.signal.config import load_signal_config
from core.signal.fundamentals_bridge import fetch_fundamentals_batch

# 日报/轻量回测：超过此数则只读缓存、优先离线日线，并截断候选。
from core.watching.policy import DAILY_PORTFOLIO_MAX_NAMES, WATCHING_MAX_SIZE
_REMOTE_ITEM_TIMEOUT = 25.0

logger = logging.getLogger(__name__)


def materialize_alpha_pad() -> Optional[int]:
    """物化用的 alpha 垫窗。导入失败或不达标返回 ``None``（禁止静默用 35）。"""
    try:
        from core.signal.factors.alpha_oo import ALPHA_OO_MIN_BARS, ALPHA_OO_PANEL_WINDOW

        pad = int(ALPHA_OO_PANEL_WINDOW)
        need = int(ALPHA_OO_MIN_BARS) + 1
        if pad < need:
            return None
        return pad
    except Exception:  # noqa: BLE001
        logger.debug("materialize alpha pad unavailable", exc_info=True)
        return None


def should_fetch_backtest_fundamentals(config: Optional[dict] = None) -> bool:
    cfg = config or load_signal_config()
    fund_cfg = cfg.get("fundamentals") or {}
    if not fund_cfg.get("enabled", True):
        return False
    return bool(fund_cfg.get("use_in_backtest", True))


def _resolve_symbol(raw: str, *, allow_live: bool = True) -> str:
    """代码归一：6 位数字 / ports.resolve_market_code；仅允许 live 时才打 quote。"""
    text = str(raw or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 6:
        return digits
    try:
        from core.ports.market import resolve_market_code

        _mkt, code = resolve_market_code(text)
        if code and str(code).strip():
            return str(code).strip()
    except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
        pass
    if not allow_live:
        return text or digits or raw
    from core.data.facade import get_quote

    quote = get_quote(text)
    return str(quote.get("stock_code") if quote.get("success") else text)


def _fetch_bars_for_raw(
    raw: str,
    *,
    limit: int,
    offline_ok: bool,
    offline_only: bool = False,
) -> Tuple[str, str, List[dict]]:
    from core.data.service import get_research_service

    code = str(raw or "").strip()
    allow_live = not bool(offline_only)
    sym = _resolve_symbol(code, allow_live=allow_live)
    bars, _ = get_research_service().bars_and_source(
        code,
        limit=limit,
        offline_ok=bool(offline_ok),
        offline_only=bool(offline_only),
    )
    if not bars and str(sym) != code:
        bars, _ = get_research_service().bars_and_source(
            str(sym),
            limit=limit,
            offline_ok=bool(offline_ok),
            offline_only=bool(offline_only),
        )
    copied = [dict(b) for b in (bars or []) if isinstance(b, dict)]
    return code, str(sym), copied


def _bars_from_pack(pack: object) -> List[dict]:
    if isinstance(pack, dict):
        return list(pack.get("bars") or [])
    if isinstance(pack, tuple) and pack:
        return list(pack[0] or [])
    return []


def _resolve_market_bare(raw: str) -> Tuple[Optional[str], Optional[str]]:
    """观察池代码 → (market, bare)；解析失败时 6 位数字回退 CN。"""
    text = str(raw or "").strip()
    if not text:
        return None, None
    try:
        from core.market.symbols import resolve_market_code

        mkt, bare = resolve_market_code(text)
        if mkt and bare:
            return str(mkt).upper(), str(bare)
    except Exception:  # noqa: BLE001
        logger.debug("resolve_market_code failed raw=%s", text, exc_info=True)
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 6:
        return "CN", digits
    return None, None


def _load_offline_bars_from_store(
    raw_list: List[str],
    *,
    limit: int,
) -> Dict[str, Tuple[str, List[dict]]]:
    """单线程批量读本地日线（sqlite 单连接 + max_bars），避免线程池打库卡住。"""
    from core.store import load_daily_cache_many

    keyed: Dict[str, Tuple[str, str]] = {}
    pairs: List[Tuple[str, str]] = []
    seen = set()
    for raw in raw_list:
        text = str(raw or "").strip()
        if not text:
            continue
        mkt, bare = _resolve_market_bare(text)
        if not mkt or not bare:
            continue
        keyed[text] = (mkt, bare)
        key = (mkt, bare)
        if key not in seen:
            seen.add(key)
            pairs.append(key)

    packed = load_daily_cache_many(
        pairs,
        min_bars=1,
        ignore_age=True,
        max_bars=max(1, int(limit or 1)),
    )
    out: Dict[str, Tuple[str, List[dict]]] = {}
    lim = max(1, int(limit or 1))
    for raw, (mkt, bare) in keyed.items():
        hit = packed.get((mkt, bare))
        if not hit:
            out[raw] = (bare, [])
            continue
        bars, _meta = hit
        trimmed = list(bars[-lim:] if len(bars) > lim else bars)
        out[raw] = (bare, trimmed)
    return out


def _load_bars_parallel(
    raw_list: List[str],
    *,
    limit: int,
    need: int,
    offline_ok: bool,
    remote_fill: bool = True,
) -> Tuple[Dict[str, Tuple[str, List[dict]]], int]:
    """先读本地缓存；不够的再经进程池补远端（避开同进程 AkShare 锁）。

    本地扫盘走单线程批量（``load_daily_cache_many``）：多线程并发读
    ``bars.db`` 会互相卡住。``remote_fill=False`` 时只扫缓存。
    """
    by_raw: Dict[str, Tuple[str, List[dict]]] = {}
    n = len(raw_list)
    misses = list(raw_list)
    if offline_ok and n:
        try:
            by_raw.update(_load_offline_bars_from_store(raw_list, limit=limit))
        except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
            logger.warning(
                "portfolio batch cache bar load failed; fallback per-code",
                exc_info=True,
            )
            by_raw.clear()
            for raw in raw_list:
                try:
                    r, sym, bars = _fetch_bars_for_raw(
                        raw,
                        limit=limit,
                        offline_ok=True,
                        offline_only=True,
                    )
                    by_raw[str(r)] = (str(sym), list(bars or []))
                except Exception:  # noqa: BLE001
                    logger.warning("portfolio cache bar load failed", exc_info=True)
        for raw in raw_list:
            by_raw.setdefault(raw, (_resolve_symbol(raw, allow_live=False), []))
        misses = [raw for raw in raw_list if len(by_raw[raw][1]) < need]

    remote_n = 0
    if not remote_fill or not misses:
        if not remote_fill:
            for raw in raw_list:
                by_raw.setdefault(raw, (_resolve_symbol(raw, allow_live=False), []))
        return by_raw, remote_n

    from core.data.service import get_research_service

    # 远端补数与离线路径一致：拒 quote_fallback（经 ResearchDataService 批量）
    packs = get_research_service().get_bars_batch(
        misses,
        limit=limit,
        offline_ok=False,
        timeout=_REMOTE_ITEM_TIMEOUT,
    )
    for raw, pack in zip(misses, packs):
        bars = _bars_from_pack(pack)
        # 远端补数阶段允许 live 解析；纯离线扫盘阶段不打 quote
        allow_live = True
        if not bars:
            by_raw.setdefault(raw, (_resolve_symbol(raw, allow_live=allow_live), []))
            continue
        remote_n += 1
        prev = by_raw.get(raw)
        sym = prev[0] if prev else _resolve_symbol(raw, allow_live=allow_live)
        by_raw[raw] = (str(sym), list(bars))
    # 最终补缺：仅当本轮允许远端时才 live 解析（offline_ok 扫盘阶段保持离线）
    final_live = not bool(offline_ok) or remote_n > 0
    for raw in raw_list:
        by_raw.setdefault(raw, (_resolve_symbol(raw, allow_live=final_live), []))
    return by_raw, remote_n


def load_portfolio_stock_bars(
    candidates: List[str],
    *,
    lookback: int = 120,
    fetch_fundamentals: Optional[bool] = None,
    min_bars: Optional[int] = None,
    offline_ok: bool = True,
    fundamentals_live: Optional[bool] = None,
    max_names: Optional[int] = None,
) -> Tuple[Dict[str, List[dict]], List[str], Dict[str, dict]]:
    """拉取组合回测用日线；可选批量基本面（快照，供 value/quality）。

    min_bars：过短序列直接丢弃（默认约 lookback 的一半，且不少于 16），
    避免单票把共同交易日交集压垮。

    大宇宙（≥40）默认 ``fundamentals_live=False``：只读本地财务快照，
    避免日报在 100 票上串行打远端挂死。

    日线：线程池扫本地缓存，缺票再 ``batch_map(get_bars)`` 进程池补远端。
    """
    raw_list = [str(c).strip() for c in (candidates or []) if str(c).strip()]
    truncated = False
    cache_first = False
    stock_bars: Dict[str, List[dict]] = {}
    failures: List[str] = []
    sym_by_raw: Dict[str, str] = {}
    need = int(min_bars) if min_bars is not None else max(16, min(40, int(lookback or 120) // 2))
    # alpha_oo PIT 需 ≥62 根特征窗；lookback 之外垫够窗口，避免调仓回测 ŷ 缺 raw_*
    pad = 35
    try:
        from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

        pad = max(pad, int(ALPHA_OO_PANEL_WINDOW))
    except Exception:  # noqa: BLE001
        logger.debug("portfolio bars alpha_oo pad failed", exc_info=True)
    limit = int(lookback or 120) + pad
    cap = int(max_names) if max_names is not None and max_names > 0 else 0

    if cap and len(raw_list) > cap and offline_ok:
        # 大宇宙：先扫全池缓存，优先留有日线的票，避免 watching[:40] 丢掉后面有缓存的名字
        cache_map, _ = _load_bars_parallel(
            raw_list,
            limit=limit,
            need=need,
            offline_ok=True,
            remote_fill=False,
        )
        have = [
            r for r in raw_list if len((cache_map.get(r) or ("", []))[1]) >= need
        ]
        if len(have) >= cap:
            raw_list = have[:cap]
            by_raw = {k: cache_map[k] for k in raw_list}
            remote_n = 0
            truncated = True
            cache_first = True
        else:
            extra = [r for r in raw_list if r not in set(have)][: cap - len(have)]
            raw_list = have + extra
            truncated = True
            by_raw, remote_n = _load_bars_parallel(
                raw_list,
                limit=limit,
                need=need,
                offline_ok=bool(offline_ok),
            )
    else:
        if cap and len(raw_list) > cap:
            raw_list = raw_list[:cap]
            truncated = True
        by_raw, remote_n = _load_bars_parallel(
            raw_list,
            limit=limit,
            need=need,
            offline_ok=bool(offline_ok),
        )

    for raw in raw_list:
        sym, bars = by_raw.get(raw, (_resolve_symbol(raw), []))
        if bars and len(bars) >= need:
            # 6 位代码按请求码入账。解析符和请求码不一致时，不能把 A 的 K 线记到 B 上。
            key = str(sym)
            raw_digits = "".join(ch for ch in str(raw) if ch.isdigit())
            if len(raw_digits) == 6:
                key = raw_digits
            stock_bars[key] = [dict(b) for b in bars if isinstance(b, dict)]
            sym_by_raw[str(raw)] = key
            sym_by_raw[key] = key
        elif bars:
            failures.append(f"{raw}(日线{len(bars)}<{need})")
        else:
            failures.append(str(raw))

    from core.research.bar_identity import drop_daily_series_mismatch

    stock_bars, mismatched = drop_daily_series_mismatch(stock_bars)
    for code in mismatched:
        failures.append(f"{code}(日线与代码不符)")

    logger.info(
        "portfolio bars loaded=%d fail=%d remote=%d universe=%d truncated=%s cache_first=%s",
        len(stock_bars),
        len(failures),
        remote_n,
        len(raw_list),
        truncated,
        cache_first,
    )

    fundamentals_by_code: Dict[str, dict] = {}
    use_fund = (
        should_fetch_backtest_fundamentals()
        if fetch_fundamentals is None
        else bool(fetch_fundamentals)
    )
    live_fund = fundamentals_live
    if live_fund is None:
        # 大宇宙默认不打远端基本面（阈值不随观察池上限上调，避免日报 100 票串行挂死）
        live_fund = len(stock_bars) < 40
    if use_fund and stock_bars:
        batch = fetch_fundamentals_batch(
            list(stock_bars.keys()),
            live=bool(live_fund),
        )
        fundamentals_by_code.update(batch)

    if truncated:
        failures.append(f"universe_truncated_to_{len(raw_list)}")

    return stock_bars, failures, fundamentals_by_code
