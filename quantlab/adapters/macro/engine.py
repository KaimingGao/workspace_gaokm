"""跨市场宏观数据采集：美股科技 / A50 / 汇率 / 美债。"""


import logging
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from core.numbers import to_float as _to_float
from adapters.market.history import fetch_us_daily_bars, normalize_bars

logger = logging.getLogger(__name__)

_FETCH_TIMEOUT_SEC = float(os.environ.get("MACRO_FETCH_TIMEOUT_SEC", "18"))
_YFINANCE_FIRST = os.environ.get("MACRO_YFINANCE_FIRST", "").strip().lower() in (
    "1",
    "true",
    "yes",
)

# 新浪美股/指数（国内网络通常比 Yahoo / 东财美股 hist 更稳）
_SINA_US_SYMBOL = {
    "QQQ": "qqq",
    "KWEB": "kweb",
    "SOXX": "soxx",
}
_SINA_INDEX_SYMBOL = {
    "费城半导体": ".sox",
    "纳斯达克": ".ndx",
}


def _call_with_timeout(fn, *args, timeout: Optional[float] = None, **kwargs):
    """避免 akshare 卡死拖垮 pre_market_ingest。

    超时后立刻返回。daemon 线程，不在退出时再等挂死的远端调用。
    """
    lim = float(timeout if timeout is not None else _FETCH_TIMEOUT_SEC)
    if lim <= 0:
        return fn(*args, **kwargs)
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn(*args, **kwargs)
        except Exception as exc:
            box["error"] = exc

    worker = threading.Thread(
        target=run,
        name=f"macro-{getattr(fn, '__name__', 'fetch')}",
        daemon=True,
    )
    worker.start()
    worker.join(lim)
    if worker.is_alive():
        logger.warning("macro fetch timeout after %.0fs: %s", lim, getattr(fn, "__name__", fn))
        return None
    if box.get("error") is not None:
        logger.warning(
            "macro fetch raised in thread: %s",
            getattr(fn, "__name__", fn),
            exc_info=box["error"],
        )
        return None
    return box.get("value")


# 符号别名 → ingest 键
MACRO_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "sox": ("index", "费城半导体"),
    "ndx": ("index", "纳斯达克"),
    "qqq": ("us_etf", "QQQ"),
    "kweb": ("us_etf", "KWEB"),
    "a50": ("futures", "A50"),
    "nq_fut": ("futures", "小型纳指"),
    "es_fut": ("futures", "小型标普"),
    "wti": ("commodity", "WTI原油"),
    "copper": ("commodity", "COMEX铜"),
    "qvix": ("vol", "50ETF波动"),
    "cnh": ("fx", "USD/CNH"),
    "us10y": ("bond", "US10Y"),
}

# 东财全球期货 spot：同一次拉表解析多合约（避免 A50/NQ/ES 各打一轮）
_EM_SPOT_CACHE: Dict[str, Any] = {"ts": 0.0, "df": None}
_EM_SPOT_TTL_SEC = 90.0
_EM_CONTINUOUS = {
    "a50": "A50期指当月连续",
    "nq_fut": "小型纳指当月连续",
    "es_fut": "小型标普当月连续",
    "copper": "COMEX铜",  # 连续点；无则按成交量挑 COMEX铜*
}

_EM_VOLUME_PATTERNS = {
    "wti": "NYMEX原油",
    "copper": "COMEX铜",
}


def _pct_change(bars: List[dict], days: int = 1) -> Optional[float]:
    if not bars or len(bars) < days + 1:
        return None
    c0 = _to_float(bars[-(days + 1)].get("close"))
    c1 = _to_float(bars[-1].get("close"))
    if c0 is None or c1 is None or c0 == 0:
        return None
    return round((c1 / c0 - 1.0) * 100.0, 4)


def _fetch_yfinance_bars(symbol: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    """Yahoo Finance 备用（akshare 美股/指数不可用时）。"""

    def _pull() -> Tuple[List[dict], str]:
        sym = str(symbol or "").strip()
        if not sym:
            return [], "yfinance_empty"
        try:
            import yfinance as yf
        except ImportError:
            return [], "yfinance_missing"
        df = yf.Ticker(sym).history(period="6mo", interval="1d", auto_adjust=True)
        if df is None or getattr(df, "empty", True):
            return [], "yfinance_empty"
        rows = []
        for idx, row in df.iterrows():
            d = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            rows.append(
                {
                    "date": d,
                    "open": row.get("Open"),
                    "high": row.get("High"),
                    "low": row.get("Low"),
                    "close": row.get("Close"),
                    "volume": row.get("Volume"),
                }
            )
        bars = normalize_bars(rows)
        if bars:
            return bars[-limit:], f"yfinance:{sym}"
        return [], "yfinance_empty"

    try:
        got = _call_with_timeout(_pull, timeout=min(_FETCH_TIMEOUT_SEC, 12.0))
        if isinstance(got, tuple) and got[0]:
            return got
    except Exception:
        logger.debug("yfinance fetch failed for %s", symbol, exc_info=True)
    return [], "yfinance_empty"


_YF_INDEX_BY_NAME = {
    "费城半导体": ("^SOX", "SOXX"),
    "纳斯达克": ("^NDX", "QQQ"),
}


def _fetch_us_sina_bars(
    symbol: str,
    *,
    limit: int = 30,
    raw: bool = False,
) -> Tuple[List[dict], str]:
    """新浪美股/指数日线（symbol 如 qqq / kweb / .sox）。"""
    if raw:
        sym = str(symbol or "").strip()
    else:
        sym = _SINA_US_SYMBOL.get(str(symbol or "").strip().upper()) or str(
            symbol or ""
        ).strip().lower()
    if not sym:
        return [], "empty"
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "index_us_stock_sina", None)
    if not fn:
        return [], "missing_api"
    try:
        df = fn(symbol=sym)
        bars = normalize_bars(
            df.to_dict(orient="records") if hasattr(df, "to_dict") else list(df)
        )
        if bars:
            return bars[-limit:], f"index_us_stock_sina:{sym}"
    except Exception:
        logger.debug("index_us_stock_sina failed for %s", sym, exc_info=True)
    return [], "empty"


def _fetch_sox_macro_bars(*, limit: int = 30) -> Tuple[List[dict], str]:
    """东方财富 SOX 宏观序列（费城半导体备用）。"""
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "macro_global_sox_index", None)
    if not fn:
        return [], "missing_api"
    try:
        df = fn()
        rows = []
        for row in df.to_dict(orient="records"):
            d = row.get("日期")
            close = _to_float(row.get("最新值"))
            if d is None or close is None:
                continue
            ds = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10]
            rows.append({"date": ds, "close": close})
        bars = normalize_bars(rows)
        if bars:
            return bars[-limit:], "macro_global_sox_index"
    except Exception:
        logger.debug("macro_global_sox_index failed", exc_info=True)
    return [], "empty"


def _load_em_global_spot_df():
    """缓存东财全球期货 spot 表（短 TTL，单次 ingest 内复用）。"""
    import time

    now = time.time()
    cached = _EM_SPOT_CACHE.get("df")
    ts = float(_EM_SPOT_CACHE.get("ts") or 0.0)
    if cached is not None and now - ts < _EM_SPOT_TTL_SEC:
        return cached
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "futures_global_spot_em", None)
    if not fn:
        return None
    try:
        df = fn()
    except Exception:
        logger.debug("futures_global_spot_em load failed", exc_info=True)
        return None
    if df is None or getattr(df, "empty", True):
        return None
    _EM_SPOT_CACHE["ts"] = now
    _EM_SPOT_CACHE["df"] = df
    return df


def _bars_from_em_spot_row(row: Any, *, limit: int = 30) -> Tuple[List[dict], str]:
    close = _to_float(row.get("最新价"))
    settle = _to_float(row.get("昨结"))
    if close is None:
        return [], "empty"
    today = datetime.now().strftime("%Y-%m-%d")
    rows: List[dict] = []
    if settle is not None and settle > 0:
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        rows = [
            {"date": yesterday, "close": settle},
            {"date": today, "close": close},
        ]
    else:
        rows = [{"date": today, "close": close}]
    bars = normalize_bars(rows)
    code = str(row.get("代码") or "")
    if bars:
        return bars[-limit:], f"futures_global_spot_em:{code}"
    return [], "empty"


def _fetch_em_continuous_spot(name: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    """按精确合约名取当月连续（如 小型纳指当月连续）。"""
    target = str(name or "").strip()
    if not target:
        return [], "empty"
    try:
        df = _load_em_global_spot_df()
        if df is None:
            return [], "empty"
        sub = df[df["名称"].astype(str) == target]
        if sub.empty:
            return [], "empty"
        active = sub[sub["最新价"].notna()]
        if active.empty:
            return [], "empty"
        return _bars_from_em_spot_row(active.iloc[0], limit=limit)
    except Exception:
        logger.debug("em continuous spot failed for %s", target, exc_info=True)
    return [], "empty"


def _fetch_em_volume_spot(pattern: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    """按名称前缀/包含挑成交量最大的有价合约（原油/铜）。"""
    pat = str(pattern or "").strip()
    if not pat:
        return [], "empty"
    try:
        df = _load_em_global_spot_df()
        if df is None:
            return [], "empty"
        sub = df[df["名称"].astype(str).str.contains(pat, na=False)].copy()
        active = sub[sub["最新价"].notna()].copy()
        if active.empty:
            return [], "empty"
        active["_vol"] = active["成交量"].apply(lambda x: _to_float(x) or 0.0)
        row = active.sort_values("_vol", ascending=False).iloc[0]
        return _bars_from_em_spot_row(row, limit=limit)
    except Exception:
        logger.debug("em volume spot failed for %s", pat, exc_info=True)
    return [], "empty"


def _fetch_qvix_bars(*, limit: int = 30) -> Tuple[List[dict], str]:
    """A 股 50ETF 期权波动率指数（QVIX）——美股 VIX 不可达时的波动代理。"""
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    # 优先 50ETF；失败再试沪深300 ETF
    for fn_name in ("index_option_50etf_qvix", "index_option_300etf_qvix"):
        fn = getattr(ak, fn_name, None)
        if not fn:
            continue
        try:
            df = fn()
            if df is None or getattr(df, "empty", True):
                continue
            rows = []
            for row in df.to_dict(orient="records"):
                d = row.get("date") or row.get("日期")
                close = _to_float(row.get("close") if "close" in row else row.get("收盘"))
                if d is None or close is None:
                    continue
                ds = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10]
                rows.append(
                    {
                        "date": ds,
                        "open": _to_float(row.get("open")),
                        "high": _to_float(row.get("high")),
                        "low": _to_float(row.get("low")),
                        "close": close,
                    }
                )
            bars = normalize_bars(rows)
            if bars:
                return bars[-limit:], fn_name
        except Exception:
            logger.debug("qvix fetch failed via %s", fn_name, exc_info=True)
            continue
    # Yahoo ^VIX 备用（多数环境拉不到）
    bars, src = _fetch_yfinance_bars("^VIX", limit=limit)
    if bars:
        return bars, src
    return [], "empty"


def _fetch_a50_spot_bars(*, limit: int = 30) -> Tuple[List[dict], str]:
    """A50：优先当月连续，否则成交量最大的有价 A50 期指。"""
    try:
        # 1) 当月连续
        bars, src = _fetch_em_continuous_spot(_EM_CONTINUOUS["a50"], limit=limit)
        if bars:
            return bars, src
        df = _load_em_global_spot_df()
        if df is None:
            return [], "empty"
        sub = df[df["名称"].astype(str).str.contains("A50期指", na=False)]
        active = sub[sub["最新价"].notna()].copy()
        if active.empty:
            return [], "empty"
        active["_vol"] = active["成交量"].apply(lambda x: _to_float(x) or 0.0)
        row = active.sort_values("_vol", ascending=False).iloc[0]
        return _bars_from_em_spot_row(row, limit=limit)
    except Exception:
        logger.debug("futures_global_spot_em A50 failed", exc_info=True)
    return [], "empty"


def _fetch_cnh_boc(*, limit: int = 30) -> Tuple[List[dict], Optional[float], Optional[float], str]:
    """央行中间价 USD/CNY（CNH 不可达时的流动性 proxy）。"""
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "currency_boc_safe", None)
    if not fn:
        return [], None, None, "missing_api"
    try:
        df = fn()
        rows = []
        for row in df.to_dict(orient="records"):
            d = row.get("日期")
            usd = _to_float(row.get("美元"))
            if d is None or usd is None:
                continue
            ds = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10]
            rows.append({"date": ds, "close": float(usd)})
        bars = normalize_bars(rows)
        if not bars:
            return [], None, None, "empty"
        tail = bars[-limit:]
        level = _to_float(tail[-1].get("close"))
        chg = _pct_change(tail, 1)
        return tail, level, chg, "currency_boc_safe:USD/CNY"
    except Exception:
        logger.debug("currency_boc_safe failed", exc_info=True)
    return [], None, None, "empty"


def _fetch_global_index_akshare(name: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "index_global_hist_em", None)
    if not fn:
        return [], "missing_api"
    for sym in (name, name.upper(), name.lower()):
        try:
            df = fn(symbol=sym)
            bars = normalize_bars(
                df.to_dict(orient="records") if hasattr(df, "to_dict") else list(df)
            )
            if bars:
                return bars[-limit:], f"index_global_hist_em:{sym}"
        except Exception:
            logger.exception('unexpected error in _fetch_global_index_akshare')
            continue
    return [], "empty"


def _fetch_global_index(name: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    sina_sym = _SINA_INDEX_SYMBOL.get(name)
    if sina_sym:
        got = _call_with_timeout(
            _fetch_us_sina_bars,
            sina_sym,
            limit=limit,
            raw=True,
            timeout=15,
        )
        if isinstance(got, tuple) and got[0]:
            return got
    if name == "费城半导体":
        got = _call_with_timeout(_fetch_sox_macro_bars, limit=limit, timeout=25)
        if isinstance(got, tuple) and got[0]:
            return got
    skip_ak = os.environ.get("MACRO_SKIP_AKSHARE", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if not skip_ak:
        got = _call_with_timeout(_fetch_global_index_akshare, name, limit=limit, timeout=10)
        if isinstance(got, tuple) and got[0]:
            return got
        if got is None:
            return [], "timeout"
    if _YFINANCE_FIRST or not skip_ak:
        for sym in _YF_INDEX_BY_NAME.get(name, ()):
            bars, src = _fetch_yfinance_bars(sym, limit=limit)
            if bars:
                return bars, src
    if skip_ak:
        return [], "akshare_skipped"
    return [], "empty"


def _fetch_us_etf(symbol: str, *, limit: int = 30) -> Tuple[List[dict], str]:
    sym = str(symbol or "").strip().upper()

    def _akshare_paths() -> Tuple[List[dict], str]:
        got = _call_with_timeout(_fetch_us_sina_bars, sym, limit=limit, timeout=15)
        if isinstance(got, tuple) and got[0]:
            return got
        got = _call_with_timeout(fetch_us_daily_bars, sym, limit=limit + 5, timeout=12)
        bars = got if isinstance(got, list) else []
        if bars:
            return bars[-limit:], f"stock_us_hist:{sym}"
        return [], "empty"

    if _YFINANCE_FIRST:
        bars, src = _fetch_yfinance_bars(sym, limit=limit)
        if bars:
            return bars, src
        return _akshare_paths()
    bars, src = _akshare_paths()
    if bars:
        return bars, src
    bars, src = _fetch_yfinance_bars(sym, limit=limit)
    if bars:
        return bars, src
    return [], "empty"


def _fetch_a50_futures(*, limit: int = 30) -> Tuple[List[dict], str]:
    got = _call_with_timeout(_fetch_a50_spot_bars, limit=limit, timeout=30)
    if isinstance(got, tuple) and got[0]:
        return got
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    for fn_name in ("futures_global_hist_em", "futures_foreign_hist"):
        fn = getattr(ak, fn_name, None)
        if not fn:
            continue
        for sym in ("CN00Y", "SGX_CN", "A50", "富时中国A50", "FTSE China A50"):
            try:
                try:
                    df = fn(symbol=sym)
                except TypeError:
                    df = fn(symbol=sym, start_date=(datetime.now() - timedelta(days=120)).strftime("%Y%m%d"))
                bars = normalize_bars(
                    df.to_dict(orient="records") if hasattr(df, "to_dict") else list(df)
                )
                if bars:
                    return bars[-limit:], f"{fn_name}:{sym}"
            except Exception:
                logger.exception('unexpected error in _fetch_a50_futures')
                continue
    return [], "empty"


def _fetch_cnh_fx() -> Tuple[Optional[float], Optional[float], str, List[dict]]:
    """返回 (level, overnight_change_pct, source, bars)。"""
    got = _call_with_timeout(_fetch_cnh_boc, limit=45, timeout=12)
    if isinstance(got, tuple) and len(got) >= 4 and got[1] is not None:
        bars, level, chg, src = got
        return level, chg, src, bars
    if _YFINANCE_FIRST:
        bars, src = _fetch_yfinance_bars("USDCNH=X", limit=10)
        if len(bars) >= 2:
            chg = _pct_change(bars, 1)
            return _to_float(bars[-1].get("close")), chg, src, bars
    bars, src = _fetch_yfinance_bars("USDCNH=X", limit=10)
    if len(bars) >= 2:
        chg = _pct_change(bars, 1)
        return _to_float(bars[-1].get("close")), chg, src, bars
    return None, None, "empty", []


def _fetch_us10y_yfinance() -> Tuple[Optional[float], Optional[float], str]:
    bars, src = _fetch_yfinance_bars("^TNX", limit=10)
    if len(bars) >= 2:
        level = _to_float(bars[-1].get("close"))
        chg = _pct_change(bars, 1)
        if level is not None:
            return float(level), chg, src
    return None, None, "yfinance_empty"


def _fetch_us10y_fred() -> Tuple[Optional[float], Optional[float], str]:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return None, None, "fred_no_key"
    try:
        import requests

        url = (
            "https://api.stlouisfed.org/fred/series/observations"
            f"?series_id=DGS10&api_key={key}&file_type=json&sort_order=desc&limit=5"
        )
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        obs = (resp.json() or {}).get("observations") or []
        vals = [_to_float(o.get("value")) for o in obs if _to_float(o.get("value")) is not None]
        if not vals:
            return None, None, "fred_empty"
        level = float(vals[0])
        chg = round(level - float(vals[1]), 4) if len(vals) >= 2 else None
        return level, chg, "fred:DGS10"
    except Exception as e:
        logger.debug("FRED fetch failed: %s", e)
        return None, None, f"fred_error:{e}"


def _fetch_us10y_akshare() -> Tuple[Optional[float], Optional[float], str]:
    from core.data.ak_lock import import_akshare

    ak = import_akshare()
    fn = getattr(ak, "bond_zh_us_rate", None)
    if not fn:
        return None, None, "missing_api"
    try:
        start = (datetime.now() - timedelta(days=30)).strftime("%Y%m%d")
        df = fn(start_date=start)
        if df is None or getattr(df, "empty", True):
            return None, None, "empty"
        records = df.to_dict(orient="records")
        if not records:
            return None, None, "empty"
        last = records[-1]
        prev = records[-2] if len(records) >= 2 else None
        for key in ("10年", "10年期", "10Y", "ten_year"):
            if key in last:
                level = _to_float(last.get(key))
                prev_v = _to_float(prev.get(key)) if prev else None
                chg = round(level - prev_v, 4) if level is not None and prev_v is not None else None
                if level is not None:
                    return float(level), chg, "bond_zh_us_rate"
        # 列名可能是中文完整字段
        for col in last:
            if "10" in str(col) and "年" in str(col):
                level = _to_float(last.get(col))
                prev_v = _to_float(prev.get(col)) if prev else None
                chg = round(level - prev_v, 4) if level is not None and prev_v is not None else None
                if level is not None:
                    return float(level), chg, "bond_zh_us_rate"
    except Exception:
        logger.debug("bond_zh_us_rate failed", exc_info=True)
    return None, None, "empty"


def _series_payload(
    key: str,
    bars: List[dict],
    *,
    source: str,
    level: Optional[float] = None,
    change_1d_pct: Optional[float] = None,
    history_bars: int = 45,
) -> Dict[str, Any]:
    chg1 = change_1d_pct if change_1d_pct is not None else _pct_change(bars, 1)
    chg5 = _pct_change(bars, min(5, max(len(bars) - 1, 1)))
    close = level
    if close is None and bars:
        close = _to_float(bars[-1].get("close"))
    recent_bars = [
        {"date": str(b.get("date") or "")[:10], "close": _to_float(b.get("close"))}
        for b in (bars or [])[-max(5, int(history_bars)) :]
        if b.get("date") is not None and _to_float(b.get("close")) is not None
    ]
    return {
        "key": key,
        "close": close,
        "change_1d_pct": chg1,
        "change_5d_pct": chg5,
        "bars_count": len(bars or []),
        "source": source,
        "recent_bars": recent_bars,
    }


def build_macro_snapshot(*, lookback: int = 30, on_step=None) -> Dict[str, Any]:
    """拉取跨市场序列并汇总为盘前 macro 快照。"""
    lookback = max(5, min(int(lookback or 30), 120))
    series: Dict[str, Any] = {}
    errors: List[str] = []

    def _beat(label: str) -> None:
        if on_step is None:
            return
        try:
            on_step(str(label))
        except Exception:
            logger.debug("macro on_step failed", exc_info=True)

    # SOX / NDX via global index; fallback SOXX ETF
    _beat("macro · 美股指数")
    for key, idx_name in (("sox", "费城半导体"), ("ndx", "纳斯达克")):
        got = _call_with_timeout(_fetch_global_index, idx_name, limit=lookback)
        bars, src = got if isinstance(got, tuple) else ([], "timeout")
        if not bars and key == "sox":
            got = _call_with_timeout(_fetch_us_etf, "SOXX", limit=lookback)
            bars, src = got if isinstance(got, tuple) else ([], "timeout")
        if not bars and key == "ndx":
            got = _call_with_timeout(_fetch_us_etf, "QQQ", limit=lookback)
            bars, src = got if isinstance(got, tuple) else ([], "timeout")
        if bars:
            series[key] = _series_payload(key, bars, source=src)
        else:
            errors.append(f"{key}:{src}")

    _beat("macro · QQQ")
    got = _call_with_timeout(_fetch_us_etf, "QQQ", limit=lookback)
    bars, src = got if isinstance(got, tuple) else ([], "timeout")
    if bars:
        series["qqq"] = _series_payload("qqq", bars, source=src)

    _beat("macro · KWEB")
    got = _call_with_timeout(_fetch_us_etf, "KWEB", limit=lookback)
    bars, src = got if isinstance(got, tuple) else ([], "timeout")
    if bars:
        series["kweb"] = _series_payload("kweb", bars, source=src)
    else:
        errors.append(f"kweb:{src}")

    _beat("macro · A50")
    got = _call_with_timeout(_fetch_a50_futures, limit=lookback)
    bars, src = got if isinstance(got, tuple) else ([], "timeout")
    if bars:
        series["a50"] = _series_payload("a50", bars, source=src)
    else:
        errors.append(f"a50:{src}")

    # ES/NQ 当月连续：与 A50 共用东财 spot 缓存，补齐 Wind 外盘期货条
    _beat("macro · 外盘期货")
    for fut_key, fut_name in (
        ("nq_fut", _EM_CONTINUOUS["nq_fut"]),
        ("es_fut", _EM_CONTINUOUS["es_fut"]),
    ):
        got = _call_with_timeout(_fetch_em_continuous_spot, fut_name, limit=lookback, timeout=30)
        bars, src = got if isinstance(got, tuple) else ([], "timeout")
        if bars:
            series[fut_key] = _series_payload(fut_key, bars, source=src)
        else:
            errors.append(f"{fut_key}:{src}")

    # 大宗：铜优先连续名，原油按 NYMEX 成交量主力
    _beat("macro · 大宗")
    for cmd_key, exact_or_pat in (
        ("copper", _EM_CONTINUOUS["copper"]),
        ("wti", _EM_VOLUME_PATTERNS["wti"]),
    ):
        bars, src = [], "empty"
        if cmd_key == "copper":
            got = _call_with_timeout(_fetch_em_continuous_spot, exact_or_pat, limit=lookback, timeout=30)
            bars, src = got if isinstance(got, tuple) else ([], "timeout")
            if not bars:
                got = _call_with_timeout(
                    _fetch_em_volume_spot, _EM_VOLUME_PATTERNS["copper"], limit=lookback, timeout=30
                )
                bars, src = got if isinstance(got, tuple) else ([], "timeout")
        else:
            got = _call_with_timeout(_fetch_em_volume_spot, exact_or_pat, limit=lookback, timeout=30)
            bars, src = got if isinstance(got, tuple) else ([], "timeout")
        if bars:
            series[cmd_key] = _series_payload(cmd_key, bars, source=src)
        else:
            errors.append(f"{cmd_key}:{src}")

    _beat("macro · 汇率利率")
    cnh_got = _call_with_timeout(_fetch_cnh_fx) or (None, None, "timeout", [])
    cnh_level, cnh_chg, cnh_src, cnh_bars = cnh_got
    if cnh_bars:
        series["cnh"] = _series_payload(
            "cnh",
            cnh_bars[-lookback:],
            source=cnh_src,
            level=cnh_level,
            change_1d_pct=cnh_chg,
        )
    else:
        series["cnh"] = {
            "key": "cnh",
            "close": cnh_level,
            "change_1d_pct": cnh_chg,
            "source": cnh_src,
            "recent_bars": [],
        }
    if cnh_level is None:
        errors.append(f"cnh:{cnh_src}")

    us10y, us10y_chg, us10y_src = None, None, "skipped"
    if _YFINANCE_FIRST:
        us10y, us10y_chg, us10y_src = _fetch_us10y_yfinance()
    if us10y is None:
        us10y, us10y_chg, us10y_src = _call_with_timeout(_fetch_us10y_fred, timeout=8) or (
            None,
            None,
            "fred_no_key",
        )
    if us10y is None and os.environ.get("MACRO_SKIP_AKSHARE", "").strip().lower() not in (
        "1",
        "true",
        "yes",
    ):
        us10y, us10y_chg, us10y_src = _call_with_timeout(_fetch_us10y_akshare, timeout=8) or (
            None,
            None,
            "timeout",
        )
    if us10y is None and not _YFINANCE_FIRST:
        us10y, us10y_chg, us10y_src = _fetch_us10y_yfinance()
    series["us10y"] = {
        "key": "us10y",
        "close": us10y,
        "change_1d_pct": us10y_chg,
        "source": us10y_src,
    }
    if us10y is None:
        errors.append(f"us10y:{us10y_src}")

    # 波动：QVIX（A 股期权波动）作 VIX 代理
    _beat("macro · 波动")
    got = _call_with_timeout(_fetch_qvix_bars, limit=lookback, timeout=20)
    bars, src = got if isinstance(got, tuple) else ([], "timeout")
    if bars:
        series["qvix"] = _series_payload("qvix", bars, source=src)
    else:
        errors.append(f"qvix:{src}")

    # 聚合海外科技隔夜均涨跌：只吃「与最新成分同日收盘」的系列，
    # 避免 NDX/QQQ 仍停在上周五、SOX 已有周一 时把暴跌日和反弹日平均到一起。
    def _series_last_date(slot: Optional[dict]) -> str:
        bars = (slot or {}).get("recent_bars") or []
        if not bars:
            return ""
        return str(bars[-1].get("date") or "")[:10]

    tech_last_dates = [
        _series_last_date(series.get(k))
        for k in ("sox", "ndx", "qqq", "kweb")
        if _series_last_date(series.get(k))
    ]
    tech_session = max(tech_last_dates) if tech_last_dates else ""
    tech_vals: List[float] = []
    stale_tech_keys: List[str] = []
    for key in ("sox", "ndx", "qqq", "kweb"):
        slot = series.get(key) or {}
        chg = slot.get("change_1d_pct")
        last_d = _series_last_date(slot)
        if chg is None or not last_d:
            continue
        if tech_session and last_d != tech_session:
            stale_tech_keys.append(key)
            continue
        tech_vals.append(float(chg))
    overseas_tech_1d = round(sum(tech_vals) / len(tech_vals), 4) if tech_vals else None
    if stale_tech_keys:
        errors.append(
            "tech_stale:" + ",".join(stale_tech_keys) + f"@{tech_session or '?'}"
        )

    liquidity_stress = 0.0
    cnh_c = series.get("cnh", {}).get("change_1d_pct")
    if cnh_c is not None and float(cnh_c) > 0.15:
        liquidity_stress += 1.0
    if us10y_chg is not None and float(us10y_chg) > 0.05:
        liquidity_stress += 1.0

    a50_1d = series.get("a50", {}).get("change_1d_pct")
    # Lead-lag proxy：海外科技隔夜均涨 × 经验 beta → A 股科技开盘缺口预期
    lead_lag_beta = 0.55
    lead_lag_expected_gap = (
        round(float(overseas_tech_1d) * lead_lag_beta, 4)
        if overseas_tech_1d is not None
        else None
    )

    as_of = datetime.now().strftime("%Y-%m-%d")
    # 延迟导入，避免与 market_context 编排形成热重载半加载 ImportError
    from core.market.context_merge import prune_macro_errors

    return {
        "success": bool(series),
        "as_of": as_of,
        "tech_session_as_of": tech_session or None,
        "series": series,
        "overseas_tech_1d_pct": overseas_tech_1d,
        "a50_1d_pct": a50_1d,
        "lead_lag_expected_gap_pct": lead_lag_expected_gap,
        "lead_lag_beta": lead_lag_beta,
        "liquidity_stress_score": liquidity_stress,
        "stale_tech_keys": stale_tech_keys,
        "errors": prune_macro_errors(errors, series),
        "note": "跨市场宏观快照；非 PIT，仅供盘前 prior / regime 叠加。",
    }
