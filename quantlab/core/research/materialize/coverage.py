"""消费前检查 L1 日期与 L2 立方是否盖住请求窗。

门槛与时钟契约见 ``cover_policy``（写入 / 消费共用）。
四头因子面板处于内存重算时，L1 日期洞不算缺口，只留立方。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core.research.materialize import consumer as _mat_consumer
from core.research.materialize.consumer import MaterializeRequired, hint_for_family
from core.research.materialize.cover_policy import LAKE_COVER_FRAC, cover_need

_OPEN_FAMILIES = ("oo", "tc", "oo_rank", "tc_rank")
_OPEN_DEFAULT = ("oo", "tc")


def recent_trading_days(n: int, *, end: str = "") -> List[str]:
    """从最近完整日线日往前数 ``n`` 个交易日（含当天）。"""
    from core.market.calendar import expected_latest_daily_bar_date, is_trading_day

    need = max(1, min(1500, int(n or 1)))
    end_s = str(end or expected_latest_daily_bar_date() or "")[:10]
    try:
        dt = datetime.strptime(end_s, "%Y-%m-%d")
    except ValueError:
        dt = datetime.now()
    out: List[str] = []
    guard = 0
    while len(out) < need and guard < need * 3 + 40:
        key = dt.strftime("%Y-%m-%d")
        if is_trading_day(key):
            out.append(key)
        dt -= timedelta(days=1)
        guard += 1
    return sorted(out)


def recent_pool_bar_dates(
    n: int,
    codes: Sequence[str],
    *,
    min_frac: float = LAKE_COVER_FRAC,
) -> List[str]:
    """最近 ``n`` 个真实成交日（本地日线里达到截面人数的日期）。

    日历回看会把未录入的休市日算进去，窗口起点偏晚，拟合却按 K 线要更早的立方。
    查不到仓时返回空列表，调用方再退回日历。
    """
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    if len(code_list) < 2:
        return []
    try:
        need_n = max(2, min(1500, int(n or 1)))
    except (TypeError, ValueError):
        need_n = 2
    need_names = cover_need(len(code_list), frac=min_frac, minimum=2)
    try:
        from core.store import list_daily_covered_dates

        days = list_daily_covered_dates(code_list, min_codes=need_names)
    except Exception:  # noqa: BLE001
        return []
    if not days:
        return []
    days = sorted({str(d)[:10] for d in days if len(str(d or "")[:10]) >= 10})
    if len(days) > need_n:
        days = days[-need_n:]
    return days


def first_buildable_day(
    codes: Sequence[str],
    days: Sequence[str],
    *,
    families: Sequence[str] = ("oo", "tc"),
    min_frac: float = LAKE_COVER_FRAC,
) -> Optional[str]:
    """``days`` 升序里第一个满足全部 family 覆盖 ≥ need 的交易日。

    用 ``peek_stock_dates`` 只读 meta/日期，不解码面板。湖空则返回 None。
    """
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    day_list = [
        str(d)[:10]
        for d in (days or [])
        if len(str(d or "")[:10]) >= 10 and str(d)[4:5] == "-" and str(d)[7:8] == "-"
    ]
    fams = [str(f).strip() for f in (families or ()) if str(f or "").strip()]
    if len(code_list) < 2 or len(day_list) < 1 or not fams:
        return None
    need = cover_need(len(code_list), frac=min_frac, minimum=2)
    want = set(day_list)
    counts = {fam: {d: 0 for d in day_list} for fam in fams}
    lake_any = False
    try:
        from core.research.feature_lake import peek_stock_dates
    except Exception:  # noqa: BLE001
        return None
    for fam in fams:
        for code in code_list:
            try:
                ok, found = peek_stock_dates(fam, code)
            except Exception:  # noqa: BLE001
                continue
            if not ok:
                continue
            lake_any = True
            if not found:
                continue
            for day in found:
                key = str(day)[:10]
                if key in want:
                    counts[fam][key] = int(counts[fam].get(key) or 0) + 1
    if not lake_any:
        return None
    for day in day_list:
        if all(int(counts[fam].get(day) or 0) >= need for fam in fams):
            return day
    return None


def complete_daily_as_of(
    codes: Sequence[str] | None = None,
    *,
    now: Optional[datetime] = None,
    min_frac: float = LAKE_COVER_FRAC,
) -> str:
    """完整日线终点。

    时钟在交易日 15:05 后会落到当天，供应商日线经常还没入库。
    本地够格成交日更早时，覆盖闸停在末根，不把未入库的当天算成硬缺。
    日线更新仍按时钟去拉当天；拉进仓之后这里自然前移。
    """
    from core.market.calendar import expected_latest_daily_bar_date

    clock = str(expected_latest_daily_bar_date(now=now) or "")[:10]
    code_list = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
    if len(code_list) < 2 or len(clock) < 10:
        return clock
    try:
        from core.store import list_daily_covered_dates

        need_names = cover_need(len(code_list), frac=min_frac, minimum=2)
        days = list_daily_covered_dates(code_list, min_codes=need_names)
    except Exception:  # noqa: BLE001
        return clock
    if not days:
        return clock
    local_days = [str(d)[:10] for d in days if len(str(d or "")[:10]) >= 10]
    if not local_days:
        return clock
    local = max(local_days)
    if local < clock:
        return local
    return clock


def l1_invalidate_decision(stored_bars_fp: Optional[str], current_bars_fp: str) -> bool:
    """无湖不删；有湖但没有价量指纹，或指纹变了，才删 L1。"""
    if stored_bars_fp is None:
        return False
    if not str(stored_bars_fp):
        return True
    return str(stored_bars_fp) != str(current_bars_fp or "")


def _iter_code_bars(items: Sequence[Any]):
    for raw in items or []:
        if isinstance(raw, (tuple, list)) and raw:
            code = str(raw[0] or "").strip()
            bars = raw[1] if len(raw) > 1 else []
        elif isinstance(raw, dict):
            code = str(raw.get("stock_code") or raw.get("code") or "").strip()
            bars = raw.get("bars") or []
        else:
            continue
        yield code, bars


def _codes(items: Sequence[Any]) -> List[str]:
    codes: List[str] = []
    seen = set()
    for code, _bars in _iter_code_bars(items):
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def scorable_bar_dates(
    items: Sequence[Any],
    *,
    min_history: int = 1,
    min_names: int = 2,
) -> Tuple[List[str], List[str]]:
    """只留下能形成截面的决策日。

    一只票要先凑满 ``min_history`` 根 K 线，这一天才算它的可算日
    （垫窗用来算特征，本身不是训练行）。当天可算的票数不到 ``min_names``
    的日子（次新、停牌、只出现在少数长历史里）不进覆盖检查。
    """
    codes: List[str] = []
    seen = set()
    hist = max(1, int(min_history or 1))
    need = max(1, int(min_names or 1))
    counts: Dict[str, int] = {}
    for code, bars in _iter_code_bars(items):
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
        ordered: List[str] = []
        got = set()
        for bar in bars or []:
            if not isinstance(bar, dict):
                continue
            day = str(bar.get("date") or bar.get("trade_date") or "")[:10]
            if len(day) >= 10 and day not in got:
                got.add(day)
                ordered.append(day)
        ordered.sort()
        for day in ordered[hist - 1 :]:
            counts[day] = counts.get(day, 0) + 1
    dates = sorted(day for day, n in counts.items() if n >= need)
    return codes, dates


def _loaded_lookback(items: Sequence[Any], min_history: int) -> int:
    """满历史序列去掉垫窗后的训练日数。垫窗边界多出来的一天不要求立方。"""
    longest = 0
    for _code, bars in _iter_code_bars(items):
        seen = set()
        n = 0
        for bar in bars or []:
            if not isinstance(bar, dict):
                continue
            day = str(bar.get("date") or bar.get("trade_date") or "")[:10]
            if len(day) >= 10 and day not in seen:
                seen.add(day)
                n += 1
        if n > longest:
            longest = n
    hist = max(1, int(min_history or 1))
    if longest <= hist:
        return 0
    return longest - hist


def _other_hash_days(clock: str, universe_hash: str) -> Set[str]:
    from core.research.day_cube import _root, _safe_clock
    from core.research.feature_registry import FEATURE_SCHEMA

    root = os.path.join(_root(), f"v{FEATURE_SCHEMA}")
    clk = _safe_clock(clock)
    found: Set[str] = set()
    if not os.path.isdir(root):
        return found
    try:
        names = os.listdir(root)
    except OSError:
        return found
    for name in names:
        if name == universe_hash or name.startswith("."):
            continue
        folder = os.path.join(root, name, clk)
        if not os.path.isdir(folder):
            continue
        try:
            files = os.listdir(folder)
        except OSError:
            continue
        for fn in files:
            if fn.endswith(".meta.json") and len(fn) >= 10:
                found.add(fn[:10])
    return found


def _problem_span(problem: Dict[str, Any]) -> str:
    """缺段的日期。同一天不写成「某日 … 某日」。"""
    start = str(problem.get("date_from") or "")[:10]
    end = str(problem.get("date_to") or "")[:10]
    if len(start) >= 10 and len(end) >= 10 and start != end:
        return f"（{start} … {end}）"
    if len(start) >= 10:
        return f"（{start}）"
    return ""


def _coverage_error_bits(problems: Sequence[Dict[str, Any]]) -> str:
    bits: List[str] = []
    for problem in list(problems or [])[:4]:
        span = _problem_span(problem)
        n_days = int(problem.get("n_days") or 0)
        if problem.get("family"):
            bits.append(f"{problem['family']} 缺 {n_days} 日{span}")
        else:
            bits.append(f"立方 {problem.get('clock')} 缺 {n_days} 日{span}")
    return "，".join(bits)


def _unique_codes(codes: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in codes or []:
        c = str(raw or "").strip()
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _daily_family_floor(family: str) -> int:
    """够格才核对湖指纹。短于 collect 门槛的次新不参与。"""
    fam = str(family or "")
    if fam in ("tc", "tc_rank"):
        from core.research.panel_matrix import _tau_bar_floor

        return int(_tau_bar_floor(12, include_alpha_tc=True))
    from core.signal.factors.alpha_oo import ALPHA_OO_PANEL_WINDOW

    return int(ALPHA_OO_PANEL_WINDOW) + 1


def _bar_day(bar: Any) -> str:
    if not isinstance(bar, dict):
        return ""
    return str(bar.get("date") or bar.get("trade_date") or "")[:10]


def _stored_window_bars(code: str, n_bars: int) -> List[dict]:
    """物化写 ``bars_fp`` 时的那一段日线。只读本地。"""
    from core.data.service import get_research_service

    res = get_research_service().get_bars(
        code,
        limit=int(n_bars),
        use_cache=True,
        offline_only=True,
        # 仅 offline_only 且 incremental=False 时不会回落过期缓存；
        # 这里核的是盘上旧窗，必须允许读过期日线，否则整窗读空被误判成指纹不一致
        offline_ok=True,
        incremental=False,
    )
    bars = getattr(res, "bars", None)
    if bars is None and hasattr(res, "as_dict"):
        bars = (res.as_dict() or {}).get("bars")
    return [b for b in (bars or []) if isinstance(b, dict)]


def _loaded_matches_stored_window(
    code: str,
    bars: Sequence[Any],
    meta: Any,
    stored_fp: str,
    *,
    window_cache: Optional[Dict[Tuple[str, int], List[dict]]] = None,
) -> bool:
    """回测窗短于物化窗时，重叠日的价量仍须等于写下 ``bars_fp`` 的那一段。

    物化指纹盖住 lookback 加特征垫窗。调仓回测只加载自己的 lookback，
    整段哈希对不上不代表日线改过。会话日叠在湖末日之后也不算过期。
    ``window_cache`` 让同一只票的 oo / tc 共用一次读取。
    """
    from core.research.panel_fingerprint import _daily_bar_crumb, bars_fingerprint

    seq = [b for b in (bars or []) if isinstance(b, dict)]
    if not seq or not stored_fp:
        return False
    if not isinstance(meta, dict):
        return False
    # 调仓会叠未入库的会话日。指纹只核湖末日及以前；更晚的根不代表 L1 过期。
    meta_end = str(meta.get("end_date") or "")[:10]
    if len(meta_end) >= 10:
        overlap = [b for b in seq if _bar_day(b) and _bar_day(b) <= meta_end]
    else:
        overlap = list(seq)
    if overlap and bars_fingerprint(overlap) == stored_fp:
        return True
    try:
        n_meta = int(meta.get("n_bars") or 0)
    except (TypeError, ValueError):
        n_meta = 0
    if n_meta < 2:
        return False
    key = (str(code), n_meta)
    canon: Optional[List[dict]] = None
    if window_cache is not None:
        canon = window_cache.get(key)
    if canon is None:
        try:
            canon = _stored_window_bars(code, n_meta)
        except Exception:  # noqa: BLE001
            return False
        if window_cache is not None:
            window_cache[key] = canon
    if len(canon) > n_meta:
        canon = canon[-n_meta:]
    if bars_fingerprint(canon) != stored_fp:
        return False
    by_day = {_bar_day(bar): _daily_bar_crumb(bar) for bar in canon if _bar_day(bar)}
    if not by_day:
        return False
    # end_date 缺失时，用物化窗末日挡会话叠日，避免误报过期。
    limit = meta_end if len(meta_end) >= 10 else max(by_day)
    if not overlap:
        # 加载序列全在湖末日之后：湖本身仍对得上就放行。
        return True
    for bar in overlap:
        day = _bar_day(bar)
        if not day:
            return False
        if day > limit:
            continue
        if by_day.get(day) != _daily_bar_crumb(bar):
            return False
    return True


def lake_bars_mismatch(
    items: Sequence[Any],
    families: Sequence[str],
) -> Optional[Dict[str, Any]]:
    """够格票的湖 ``bars_fp`` 必须对得上当前日线。

    未开只读时返回 None。缺湖、指纹窗对不上、或重叠日价量变了，
    返回 ``materialize_required`` 载荷。回测窗可以短于物化窗。
    回测可以在内存重算 X，截面 μ/σ 仍来自按湖建成的立方，这里拦住错位的 z。
    """
    if not _mat_consumer.consumer_read_only():
        return None
    fams = []
    seen = set()
    for raw in families or []:
        fam = str(raw or "").strip()
        if fam not in ("oo", "tc", "oo_rank", "tc_rank") or fam in seen:
            continue
        seen.add(fam)
        fams.append(fam)
    if not fams:
        return None
    from core.research.feature_lake import read_stock_meta

    window_cache: Dict[Tuple[str, int], List[dict]] = {}
    for code, bars in _iter_code_bars(items):
        n_bars = len(list(bars or []))
        for fam in fams:
            if n_bars < _daily_family_floor(fam):
                continue
            try:
                meta = read_stock_meta(fam, code)
            except Exception:  # noqa: BLE001
                meta = None
            stored = ""
            if isinstance(meta, dict):
                stored = str(meta.get("bars_fp") or "")
            if not _loaded_matches_stored_window(
                code, bars, meta, stored, window_cache=window_cache
            ):
                hint = hint_for_family(fam)
                return {
                    "ok": False,
                    "success": False,
                    "error_code": "materialize_required",
                    "error": f"请先{hint}：{code} 的 L1 {fam} 与当前日线不一致",
                    "layer": "l1",
                    "hint": hint,
                    "families": [fam],
                    "stock_code": code,
                }
    return None


def read_cube_codes() -> List[str]:
    """L2 目录键：物化与拟合用的完整观察池。"""
    try:
        from core.research.materialize.cube_z import universe_codes

        return _unique_codes(universe_codes())
    except Exception:  # noqa: BLE001
        return []


def assess_coverage(
    codes: Sequence[str],
    dates: Sequence[str],
    *,
    families: Sequence[str],
    clocks: Sequence[str],
    min_frac: float = LAKE_COVER_FRAC,
    cube_codes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """整日覆盖低于 ``min_frac``，或立方缺失 / 宇宙不符，则 ``ok`` 为假。

    ``cube_codes`` 是 L2 目录键。成交名单（剔 ST、分档）可以比观察池短，
    立方仍按物化时的完整观察池查找。
    """
    from core.research.day_cube import day_cube_status
    from core.research.feature_lake import load_stock_dates
    from core.research.feature_registry import universe_hash

    code_list = _unique_codes(codes)
    cube_list = _unique_codes(cube_codes) if cube_codes is not None else list(code_list)
    if len(cube_list) < 2:
        cube_list = list(code_list)
    day_list = sorted({str(d)[:10] for d in (dates or []) if len(str(d or "")[:10]) >= 10})
    fams = [str(f) for f in (families or []) if str(f)]
    clks = [str(c) for c in (clocks or []) if str(c)]
    if len(code_list) < 2 or not day_list or (not fams and not clks):
        return {"ok": True, "success": True, "skipped": True}

    need = cover_need(len(code_list), frac=min_frac, minimum=2)
    problems: List[Dict[str, Any]] = []
    uh = universe_hash(cube_list)

    for fam in fams:
        have = []
        for code in code_list:
            try:
                ds = load_stock_dates(fam, code)
            except Exception:  # noqa: BLE001
                ds = None
            if ds:
                have.append(ds)
        missing = [day for day in day_list if sum(1 for ds in have if day in ds) < need]
        if missing:
            problems.append(
                {
                    "layer": "l1",
                    "family": fam,
                    "n_days": len(missing),
                    "date_from": missing[0],
                    "date_to": missing[-1],
                    "sample": missing[:8],
                }
            )

    for clk in clks:
        try:
            foreign = _other_hash_days(clk, uh)
        except Exception:  # noqa: BLE001
            foreign = set()
        missing_days: List[str] = []
        universe = False
        thin = False
        for day in day_list:
            try:
                status = day_cube_status(day, cube_list, clock=clk)
            except Exception:  # noqa: BLE001
                status = "miss"
            if status == "ok":
                continue
            if status == "universe" or day in foreign:
                universe = True
            if status == "thin":
                thin = True
            missing_days.append(day)
        if missing_days:
            problems.append(
                {
                    "layer": "l2",
                    "clock": clk,
                    "n_days": len(missing_days),
                    "date_from": missing_days[0],
                    "date_to": missing_days[-1],
                    "universe_changed": universe,
                    "thin": thin,
                    "sample": missing_days[:8],
                }
            )

    if not problems:
        return {
            "ok": True,
            "success": True,
            "n_codes": len(code_list),
            "n_dates": len(day_list),
            "universe_hash": uh,
        }

    def _is_open_clock(raw: Any) -> bool:
        return str(raw or "").strip().lower() in ("open", "09:30", "0930")

    def _problem_is_minute(problem: Dict[str, Any]) -> bool:
        fam = problem.get("family")
        if fam and hint_for_family(str(fam)) == "分钟线物化":
            return True
        clk = problem.get("clock")
        if clk and not _is_open_clock(clk):
            return True
        return False

    def _problem_is_open(problem: Dict[str, Any]) -> bool:
        fam = problem.get("family")
        if fam and hint_for_family(str(fam)) == "日线物化":
            return True
        clk = problem.get("clock")
        if clk and _is_open_clock(clk):
            return True
        return False

    has_minute = any(_problem_is_minute(p) for p in problems)
    has_open = any(_problem_is_open(p) for p in problems)
    # 无法归类的缺口当混合处理，避免 request 空参
    if problems and not has_minute and not has_open:
        has_open = True
        has_minute = True
    universe_changed = any(bool(p.get("universe_changed")) for p in problems)

    def _dedupe_clocks(raw: Any) -> List[str]:
        out: List[str] = []
        seen: Set[str] = set()
        for item in raw or []:
            key = str(item or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(key)
        return out

    # universe_changed 只加说明，不吞分钟缺口（旧 hash 残留不得逼成只修 open）
    univ_note = "观察池已变，请按当前池重跑" if universe_changed else ""
    if has_minute and not has_open:
        hint = "分钟线物化"
        lead = "请先分钟线物化特征（L1/L2）"
        do_l1, do_tau = False, True
        req_fams = []
        req_clks = _dedupe_clocks(
            [c for c in clks if c and not _is_open_clock(c)]
            or [
                p.get("clock")
                for p in problems
                if p.get("clock") and not _is_open_clock(p.get("clock"))
            ]
        )
    elif has_open and not has_minute:
        hint = "日线物化"
        lead = "请先日线物化特征（L1/L2）"
        do_l1, do_tau = True, False
        req_fams = [f for f in fams if f in _OPEN_FAMILIES] or list(_OPEN_DEFAULT)
        req_clks = ["open"]
    else:
        # 混缺：一键参数两阶段都开
        hint = "分钟线物化"
        lead = "请先物化特征（L1/L2）（日线 open + 分钟 τ）"
        do_l1, do_tau = True, True
        req_fams = [f for f in fams if f in _OPEN_FAMILIES] or list(_OPEN_DEFAULT)
        req_clks = _dedupe_clocks(clks) or ["open"]
    if univ_note:
        lead = f"{univ_note}；{lead}"
    error = lead
    detail = _coverage_error_bits(problems)
    if detail:
        error = f"{lead}：{detail}"
    if do_l1 and not do_tau:
        req_clks = ["open"]
    elif do_tau and not do_l1 and not req_clks:
        req_clks = _dedupe_clocks(
            p.get("clock")
            for p in problems
            if p.get("clock") and not _is_open_clock(p.get("clock"))
        )
    return {
        "ok": False,
        "success": False,
        "error_code": "materialize_required",
        "error": error,
        "hint": hint,
        "layer": problems[0].get("layer"),
        "families": fams,
        "clocks": clks,
        "problems": problems,
        "universe_hash": uh,
        "universe_changed": universe_changed,
        "n_codes": len(code_list),
        "n_dates": len(day_list),
        "request": {
            "do_l1": bool(do_l1),
            "do_l2": True,
            "do_l1_tau_grid": bool(do_tau),
            "families": list(req_fams),
            "clocks": list(req_clks),
        },
    }


def enforce_consumer_coverage(
    items: Sequence[Any],
    *,
    families: Sequence[str],
    clocks: Sequence[str],
    min_frac: float = LAKE_COVER_FRAC,
    min_history: int = 1,
) -> None:
    """消费方在 collect 之前调用。未开只读则直接返回。

    ``min_history``：特征垫窗。日线 ŷ 传入 alpha_oo 窗长，避免把
    lookback 之前的垫根、以及凑不满截面的早期交易日当成缺口。
    """
    # 经模块属性取开关：避免单测 patch consumer 时本模块绑死 MagicMock。
    if not _mat_consumer.consumer_read_only():
        return
    code_probe = _codes(items)
    need = cover_need(len(code_probe), frac=min_frac, minimum=2)
    codes, dates = scorable_bar_dates(
        items, min_history=min_history, min_names=need
    )
    # 加载长度 = lookback + 垫窗，可算日会多出垫窗边界那一天。
    keep = _loaded_lookback(items, min_history)
    if keep and len(dates) > keep:
        dates = dates[-keep:]
    if len(codes) < 2 or not dates:
        # 消费闸：空窗不得 skipped=ok 放行
        from core.research.materialize.consumer import hint_for_family

        fam0 = str((families or [None])[0] or "")
        hint = hint_for_family(fam0) if fam0 else "日线物化"
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": "无可评分日或宇宙不足 2 只；请先补齐日线并物化",
                "hint": hint,
                "families": list(families or []),
                "clocks": list(clocks or []),
                "n_codes": len(codes),
                "n_dates": len(dates),
            }
        )
    # 内存重算只放开 L1 日期洞。重叠日价量仍须对上湖指纹那一段，否则立方 μ/σ 对不上现算 X。
    mismatch = lake_bars_mismatch(items, families)
    if mismatch:
        raise MaterializeRequired(mismatch)
    # 四头因子面板：L1 日期洞在内存重算，这道闸只留立方。
    fams = [] if _mat_consumer.memory_rebuild_active() else list(families or [])
    got = read_cube_codes()
    report = assess_coverage(
        codes,
        dates,
        families=fams,
        clocks=clocks,
        min_frac=min_frac,
        cube_codes=got if len(got) >= 2 else None,
    )
    if not report.get("ok"):
        raise MaterializeRequired(report)


def clip_replay_score_dates(
    dates: Sequence[str],
    *,
    as_of: Optional[str] = None,
    now: Optional[datetime] = None,
) -> List[str]:
    """评分窗截到完整日线 as-of。

    盘中 overlay / 半池今日 K 会把会话日塞进日历；消费闸若仍硬要该日
    open 立方，物化永远凑不齐整池。未传 ``as_of`` 时用时钟终点
    （15:05 前不含未完成会话日）。回测入口应传 ``complete_daily_as_of``，
    当天日线还没入库时停在本地末根。
    """
    day_list = [str(d)[:10] for d in (dates or []) if len(str(d or "")[:10]) >= 10]
    end = str(as_of or "")[:10]
    if len(end) < 10:
        try:
            from core.market.calendar import expected_latest_daily_bar_date

            end = str(expected_latest_daily_bar_date(now=now) or "")[:10]
        except Exception:  # noqa: BLE001
            end = ""
    if len(end) < 10:
        return day_list
    return [d for d in day_list if d <= end]


def replay_coverage_gap(
    stock_bars: Dict[str, Any],
    dates: Sequence[str],
    *,
    score_from: int,
    fill_clock: str,
    min_frac: float = LAKE_COVER_FRAC,
    as_of: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """调仓回测开跑前的覆盖结果。只读未开或已齐时返回 None。

    先核对够格票的重叠日价量是否仍等于 L1 指纹那一段，再查立方。
    四头 L1 日期洞由因子面板在内存重算，不在立方这道闸上中断。
    未传 ``as_of`` 时用 ``complete_daily_as_of``：时钟已到当天、本地还没有
    这根日线时，不把当天算进硬缺。显式 ``as_of`` 仍按传入日截断。
    """
    if not _mat_consumer.consumer_read_only():
        return None
    codes = [str(c).strip() for c in (stock_bars or {}) if str(c).strip()]
    day_list = [str(d)[:10] for d in (dates or [])]
    start = max(0, int(score_from or 0))
    end = str(as_of or "")[:10]
    if len(end) < 10:
        end = complete_daily_as_of(codes, now=now, min_frac=min_frac)
    scored = clip_replay_score_dates(
        [d for d in day_list[start:] if len(d) >= 10],
        as_of=end or None,
        now=now,
    )
    if not scored:
        return None
    bars_items = [
        (code, list(stock_bars.get(code) or []))
        for code in codes
    ]
    mismatch = lake_bars_mismatch(bars_items, ("oo", "tc"))
    if mismatch:
        mismatch["task"] = "paper_replay"
        return mismatch
    clks = ["open"]
    clock = str(fill_clock or "09:30")[:5]
    if clock not in ("", "09:30"):
        clks.append(clock)
    got = read_cube_codes()
    report = assess_coverage(
        codes,
        scored,
        families=[],
        clocks=clks,
        min_frac=min_frac,
        cube_codes=got if len(got) >= 2 else None,
    )
    if report.get("ok"):
        return None
    report["task"] = "paper_replay"
    return report
