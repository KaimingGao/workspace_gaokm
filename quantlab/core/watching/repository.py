"""观察池 JSON CRUD：读写、校验、名单增删与行情列表。"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

from core.io_atomic import atomic_write_json
from core.numbers import now_iso_local as _now_iso
from core.paths import WATCHING_EXAMPLE_PATH, WATCHING_PATH
from core.watching.policy import (
    WATCHING_DEFAULT_SIZE,
    WATCHING_MAX_SIZE,
    clamp_watching_max_size,
)
from core.watching.sources import (
    _clean_name,
    _entries_from_source,
    _resolve_entry,
)


def validate_watching(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("watching 须为 JSON 对象")
    sources = data.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources 须为数组")
    max_size = clamp_watching_max_size(data.get("max_size"), WATCHING_DEFAULT_SIZE)
    watchlist = data.get("watchlist") or []
    if not isinstance(watchlist, list):
        raise ValueError("watchlist 须为数组")
    cleaned_wl = [str(c).strip() for c in watchlist if str(c).strip()]
    cleaned_sources = []
    for i, src in enumerate(sources):
        if not isinstance(src, dict):
            raise ValueError(f"sources[{i}] 须为对象")
        stype = str(src.get("type") or "").strip().lower()
        if stype not in ("static", "screen"):
            raise ValueError(f"sources[{i}] type 须为 static 或 screen")
        cleaned_sources.append(src)
    out: Dict[str, Any] = {
        "version": int(data.get("version") or 1),
        "name": str(data.get("name") or "default"),
        "max_size": max_size,
        "sources": cleaned_sources,
        "watchlist": cleaned_wl,
        "updated_at": data.get("updated_at"),
    }
    origins = data.get("watchlist_origins")
    if isinstance(origins, list) and len(origins) == len(cleaned_wl):
        out["watchlist_origins"] = [str(x).strip() or "筛选/合并" for x in origins]
    names = data.get("watchlist_names")
    if isinstance(names, list) and len(names) == len(cleaned_wl):
        out["watchlist_names"] = [str(x).strip() for x in names]
    added = data.get("watchlist_added_at")
    if isinstance(added, list) and len(added) == len(cleaned_wl):
        out["watchlist_added_at"] = [str(x).strip() for x in added]
    reserve = data.get("watchlist_reserve")
    if isinstance(reserve, list):
        head = set(cleaned_wl)
        out["watchlist_reserve"] = [
            c for c in _clean_code_list(reserve) if c not in head
        ][:WATCHING_MAX_SIZE]
    blacklist = data.get("watchlist_blacklist")
    if isinstance(blacklist, list):
        head = set(cleaned_wl)
        out["watchlist_blacklist"] = [
            c for c in _clean_code_list(blacklist) if c not in head
        ][:WATCHING_MAX_SIZE]
    return out


def read_watching(path: Optional[str] = None) -> Dict[str, Any]:
    p = path or WATCHING_PATH
    if not os.path.isfile(p):
        raise FileNotFoundError(
            f"未找到 watching: {p}。可复制 watching.example.json 为 watching.json"
        )
    with open(p, encoding="utf-8") as f:
        return validate_watching(json.load(f))


_WATCHLIST_SIDE_KEYS = ("watchlist_origins", "watchlist_names", "watchlist_added_at")


def _clean_code_list(raw: Any) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in raw or []:
        code = str(item).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return out


def _pad_side_fields(data: Dict[str, Any], old_n: int, added: int) -> None:
    stamp = _now_iso()
    for key in _WATCHLIST_SIDE_KEYS:
        arr = list(data.get(key) or [])
        if len(arr) > old_n:
            arr = arr[:old_n]
        while len(arr) < old_n:
            arr.append("")
        if key == "watchlist_origins":
            pad = "扩容"
        elif key == "watchlist_added_at":
            pad = stamp
        else:
            pad = ""
        arr.extend([pad] * max(0, int(added)))
        data[key] = arr


def _research_codes_allowed() -> Optional[set]:
    """强制 ⊆ 研究池时返回允许集合；未强制时返回 None。"""
    try:
        from core.universe.policy import watching_subset_enforced
        from core.research_universe import research_code_set

        if not watching_subset_enforced():
            return None
        return research_code_set()
    except Exception:
        logger.debug("watching: research allow-set failed", exc_info=True)
        return None


def _filter_codes_to_research(
    codes: List[str], *, allow: Optional[set]
) -> List[str]:
    if allow is None:
        return codes
    if not allow:
        # 研究池空时无法扩容进新票
        return []
    return [c for c in codes if c in allow]


def _fill_codes_for_expand(data: Dict[str, Any]) -> List[str]:
    """扩容候选：暂存 →（未强制时）example → 研究宇宙。

    ``QUANTLAB_WATCHING_SUBSET_OF_RESEARCH=1``（默认）时只从研究宇宙补，
    暂存/示例也须 ∈ 研究池。
    """
    allow = _research_codes_allowed()
    chunks: List[str] = []
    chunks.extend(
        _filter_codes_to_research(
            _clean_code_list(data.get("watchlist_reserve")), allow=allow
        )
    )
    if allow is None:
        try:
            if os.path.isfile(WATCHING_EXAMPLE_PATH):
                with open(WATCHING_EXAMPLE_PATH, encoding="utf-8") as f:
                    example = json.load(f) or {}
                chunks.extend(_clean_code_list(example.get("watchlist")))
        except Exception:
            logger.debug("expand watchlist: example read failed", exc_info=True)
    try:
        from core.research_universe import load_research_universe

        uni = load_research_universe() or {}
        chunks.extend(_clean_code_list(uni.get("codes")))
    except Exception:
        logger.debug("expand watchlist: research_universe read failed", exc_info=True)
    return _clean_code_list(_filter_codes_to_research(chunks, allow=allow))


def _resize_watchlist(data: Dict[str, Any], cap: int, *, expand: bool) -> Dict[str, int]:
    """把 watchlist 收到 cap：超出暂存；expand 时从研究宇宙（及合法暂存）补齐。"""
    n_cap = clamp_watching_max_size(cap, WATCHING_DEFAULT_SIZE)
    wl = _clean_code_list(data.get("watchlist"))
    reserve = _clean_code_list(data.get("watchlist_reserve"))
    dropped = 0
    added = 0
    if len(wl) > n_cap:
        overflow = wl[n_cap:]
        dropped = len(overflow)
        seen_head = set(wl[:n_cap])
        reserve = overflow + [c for c in reserve if c not in seen_head and c not in overflow]
        reserve = _clean_code_list(reserve)[:WATCHING_MAX_SIZE]
        for key in _WATCHLIST_SIDE_KEYS:
            arr = data.get(key)
            if isinstance(arr, list):
                data[key] = arr[:n_cap]
        wl = wl[:n_cap]
    elif expand and len(wl) < n_cap:
        seen = set(wl)
        # 淘汰名单：补齐时跳过，避免把刚剔出的坏票原样补回
        blacklist = set(_clean_code_list(data.get("watchlist_blacklist")))
        need = n_cap - len(wl)
        restored: List[str] = []
        new_reserve: List[str] = []
        for code in reserve:
            if code in blacklist:
                continue
            if len(restored) >= need:
                if code not in seen:
                    new_reserve.append(code)
                continue
            if code in seen:
                continue
            seen.add(code)
            restored.append(code)
        if len(restored) < need:
            for code in _fill_codes_for_expand(data):
                if len(restored) >= need:
                    break
                if code in seen or code in blacklist:
                    continue
                seen.add(code)
                restored.append(code)
        added = len(restored)
        old_n = len(wl)
        wl = wl + restored
        _pad_side_fields(data, old_n, added)
        reserve = _clean_code_list(new_reserve)[:WATCHING_MAX_SIZE]
    data["watchlist"] = wl
    data["watchlist_reserve"] = reserve
    return {"dropped": dropped, "added": added, "count": len(wl)}


def _strip_watchlist_outside_research(data: Dict[str, Any]) -> List[str]:
    """强制模式下剥离不在研究池的观察票；返回被剥离代码。"""
    allow = _research_codes_allowed()
    if allow is None:
        return []
    wl = _clean_code_list(data.get("watchlist"))
    if not wl:
        return []
    keep: List[str] = []
    dropped: List[str] = []
    for i, code in enumerate(wl):
        if code in allow:
            keep.append(code)
        else:
            dropped.append(code)
    if not dropped:
        return []
    # 同步平行数组
    old_n = len(wl)
    idx_keep = [i for i, c in enumerate(wl) if c in allow]
    data["watchlist"] = keep
    for key in _WATCHLIST_SIDE_KEYS:
        arr = data.get(key)
        if isinstance(arr, list) and len(arr) == old_n:
            data[key] = [arr[i] for i in idx_keep]
    # 越界票进暂存（但仍不可再扩回，除非重回研究池）
    reserve = _clean_code_list(data.get("watchlist_reserve"))
    head = set(keep)
    for c in dropped:
        if c not in head and c not in reserve:
            reserve.append(c)
    data["watchlist_reserve"] = _filter_codes_to_research(
        _clean_code_list(reserve), allow=allow
    )[:WATCHING_MAX_SIZE]
    return dropped


def _watching_membership(data: dict) -> frozenset:
    """观察池成员（含 reserve）集合，用于判断名次截面是否需作废。"""
    head = _clean_code_list((data or {}).get("watchlist"))
    reserve = _clean_code_list((data or {}).get("watchlist_reserve"))
    return frozenset(head + reserve)


def write_watching(data: dict, path: Optional[str] = None) -> str:
    p = path or WATCHING_PATH
    prev_members: Optional[frozenset] = None
    if os.path.isfile(p):
        try:
            prev_members = _watching_membership(read_watching(p))
        except Exception:  # noqa: BLE001
            logger.debug("write_watching: previous membership read failed", exc_info=True)
            prev_members = None
    cleaned = validate_watching(data)
    stripped = _strip_watchlist_outside_research(cleaned)
    if stripped:
        logger.info(
            "write_watching: stripped %s codes not in research_universe",
            len(stripped),
        )
    _resize_watchlist(cleaned, int(cleaned["max_size"]), expand=False)
    cleaned["updated_at"] = _now_iso()
    atomic_write_json(p, cleaned)
    # 仅成员变更才作废名次快照；纯元数据写入不误伤当日截面。
    new_members = _watching_membership(cleaned)
    if prev_members is None or prev_members != new_members:
        try:
            from core.paper.rebalance.watching_matrix import invalidate_live_rank_snapshot

            invalidate_live_rank_snapshot()
        except Exception:  # noqa: BLE001
            logger.debug(
                "invalidate live rank snapshot after write_watching failed",
                exc_info=True,
            )
    return p


def reconcile_watching_to_research(
    *, path: Optional[str] = None
) -> Dict[str, Any]:
    """把观察池裁成研究宇宙子集（强制开关开启时）。"""
    data = read_watching(path)
    before = _clean_code_list(data.get("watchlist"))
    dropped = _strip_watchlist_outside_research(data)
    write_watching(data, path)
    after = _clean_code_list(read_watching(path).get("watchlist"))
    return {
        "ok": True,
        "enforced": _research_codes_allowed() is not None,
        "before": len(before),
        "after": len(after),
        "dropped": dropped,
        "dropped_count": len(dropped),
    }


def set_watching_max_size(
    max_size: int,
    path: Optional[str] = None,
    *,
    compose: bool = False,
) -> Dict[str, Any]:
    """改观察池目标只数：缩小截断并暂存，放大从研究宇宙补齐。

    ``compose=True`` 时名单改为沪深 300 打底、再按全池顺序放到目标只数。
    成分拉不到则失败，不改已有名单。
    """
    data = read_watching(path)
    before = len(_clean_code_list(data.get("watchlist")))
    # 先剥离越界票，再扩容
    _strip_watchlist_outside_research(data)
    cap = clamp_watching_max_size(max_size, WATCHING_DEFAULT_SIZE)
    if compose:
        from core.universe.feature_sets import watching_prefix

        prefix = watching_prefix(cap, fetch=True)
        if len(prefix) < 50:
            return {
                "ok": False,
                "error": "沪深300成分未就绪",
                "max_size": int(data.get("max_size") or cap),
                "count": before,
                "before": before,
            }
        data["max_size"] = clamp_watching_max_size(max(cap, len(prefix)), cap)
        data["watchlist"] = prefix
        data["watchlist_reserve"] = []
        for key in _WATCHLIST_SIDE_KEYS:
            arr = data.get(key)
            if isinstance(arr, list):
                data[key] = []
        try:
            data["watchlist_names"] = watchlist_names_for(data, allow_live=False)
        except Exception:
            logger.debug("compose watchlist: names failed", exc_info=True)
        write_watching(data, path)
        saved = read_watching(path)
        n = len(_clean_code_list(saved.get("watchlist")))
        return {
            "ok": True,
            "max_size": int(saved.get("max_size") or cap),
            "count": n,
            "dropped": max(0, before - n),
            "added": max(0, n - before),
            "reserve": 0,
            "over_cap": False,
            "before": before,
            "compose": "feature_pool",
        }
    data["max_size"] = cap
    stats = _resize_watchlist(data, cap, expand=True)
    if stats.get("added"):
        try:
            data["watchlist_names"] = watchlist_names_for(data, allow_live=False)
        except Exception:
            logger.debug("expand watchlist: names failed", exc_info=True)
    write_watching(data, path)
    saved = read_watching(path)
    n = len(_clean_code_list(saved.get("watchlist")))
    return {
        "ok": True,
        "max_size": cap,
        "count": n,
        "dropped": int(stats.get("dropped") or 0),
        "added": int(stats.get("added") or 0),
        "reserve": len(_clean_code_list(saved.get("watchlist_reserve"))),
        "over_cap": False,
        "before": before,
    }


def init_from_example(path: Optional[str] = None) -> str:
    p = path or WATCHING_PATH
    if os.path.isfile(p):
        raise FileExistsError(f"已存在: {p}")
    with open(WATCHING_EXAMPLE_PATH, encoding="utf-8") as f:
        data = json.load(f)
    data["updated_at"] = _now_iso()
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    if wl and not data.get("watchlist_added_at"):
        data["watchlist_added_at"] = [data["updated_at"]] * len(wl)
    return write_watching(data, p)


def watchlist_added_at_for(data: dict) -> List[str]:
    """与 watchlist 等长的加入时间；缺失则补空串。"""
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    saved = data.get("watchlist_added_at")
    if isinstance(saved, list) and len(saved) == len(wl):
        return [str(x).strip() for x in saved]
    return [""] * len(wl)


def watchlist_added_map(data: dict) -> Dict[str, str]:
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    times = watchlist_added_at_for(data)
    return {c: times[i] for i, c in enumerate(wl) if times[i]}


def _align_watch_meta(data: dict) -> None:
    """保证 names/origins/added_at 与 watchlist 等长。"""
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    origins = list(data.get("watchlist_origins") or [])
    names = list(data.get("watchlist_names") or [])
    added = list(data.get("watchlist_added_at") or [])
    if len(origins) != len(wl):
        origins = ["手动"] * len(wl)
    if len(names) != len(wl):
        names = watchlist_names_for({**data, "watchlist": wl})
    if len(added) != len(wl):
        # 历史名单无加入日：不伪造日期，留给 UI 显示 —
        added = (added + [""] * len(wl))[: len(wl)]
    data["watchlist"] = wl
    data["watchlist_origins"] = origins
    data["watchlist_names"] = names
    data["watchlist_added_at"] = added


def watchlist_origins_for(data: dict) -> List[str]:
    """为 watchlist 每项标注来源（优先用落盘 origins；否则解析 static 名称→代码）。"""
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    saved = data.get("watchlist_origins")
    if isinstance(saved, list) and len(saved) == len(wl):
        return [str(x).strip() or "筛选/合并" for x in saved]

    code_to_label: Dict[str, str] = {}
    for i, src in enumerate(data.get("sources") or []):
        stype = str(src.get("type") or "").lower()
        label = f"S{i + 1} {stype}"
        if stype != "static":
            continue
        for raw, _hint in _entries_from_source(src):
            raw_s = str(raw).strip()
            if raw_s and raw_s not in code_to_label:
                code_to_label[raw_s] = label
            try:
                resolved, _ = _resolve_entry(raw_s)
            except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
                resolved = ""
            if resolved and resolved not in code_to_label:
                code_to_label[resolved] = label
    return [code_to_label.get(c, "筛选/合并") for c in wl]


def watchlist_names_for(data: dict, *, allow_live: bool = True) -> List[str]:
    """为 watchlist 每项补全股票名（优先落盘；再 static 提示；可选行情解析）。

    ``allow_live=False``：绝不打行情（给 GET /api/watching 热路径用，避免满池空名时
    逐只 ``get_quote`` 把前端拖到「观察名单加载超时」）。
    """
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    saved = data.get("watchlist_names")
    if isinstance(saved, list) and len(saved) == len(wl):
        names = [_clean_name(x) for x in saved]
        if all(names):
            return names
    else:
        names = [""] * len(wl)

    code_to_name: Dict[str, str] = {}
    for src in data.get("sources") or []:
        if str(src.get("type") or "").lower() != "static":
            continue
        for raw, _hint in _entries_from_source(src):
            raw_s = str(raw).strip()
            if not raw_s or raw_s.isdigit():
                continue
            try:
                if allow_live:
                    code, name = _resolve_entry(raw_s, raw_s)
                else:
                    # 离线：非纯数字文本当显示名；纯代码留给名单空名，由 insights 补
                    code, name = "", ("" if raw_s.isdigit() else _clean_name(raw_s))
            except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
                code, name = "", raw_s
            if code and name:
                code_to_name[code] = name
            code_to_name[raw_s] = name or raw_s

    # 空名用本地码表（a_code_name / spot_a_em），不打行情。满池空名时否则主表股票列全是「—」。
    local_names: Dict[str, str] = {}
    if any(not n for n in names):
        try:
            from core.t0.intraday import _load_a_code_name_map

            local_names = _load_a_code_name_map() or {}
        except Exception:  # noqa: BLE001 — 码表缺失时留空名，不挡名单
            logger.debug("watchlist local name map failed", exc_info=True)
            local_names = {}

    for i, code in enumerate(wl):
        if names[i]:
            continue
        hint = code_to_name.get(code, "")
        if hint:
            names[i] = hint
            continue
        mapped = _clean_name(str(local_names.get(code) or ""))
        if mapped and mapped != code:
            names[i] = mapped
            continue
        if not allow_live:
            continue
        try:
            _c, name = _resolve_entry(code, hint)
            if name:
                names[i] = name
        except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
            pass
    return names


def add_watchlist_item(
    query: str,
    *,
    path: Optional[str] = None,
    sync_paper: bool = False,
) -> Dict[str, Any]:
    """按名称/代码解析后手动加入观察名单（不依赖 sources/static）。"""
    text = str(query or "").strip()
    if not text:
        raise ValueError("请输入股票名称或代码")

    code, name = _resolve_entry(text)
    if not code:
        raise ValueError(f"无法识别「{text}」")

    from core.data.facade import get_quote

    quote = get_quote(text)
    if quote.get("success") and quote.get("stock_code"):
        code = str(quote["stock_code"]).strip()
        name = _clean_name(str(quote.get("stock_name") or "")) or name or text
    elif not str(code).isdigit() and len(str(code)) != 6:
        if not quote.get("success"):
            raise ValueError(quote.get("error") or f"无法识别「{text}」")

    data = read_watching(path)
    max_size = clamp_watching_max_size(data.get("max_size"), WATCHING_DEFAULT_SIZE)
    wl = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]
    origins = list(data.get("watchlist_origins") or [])
    names = list(data.get("watchlist_names") or [])
    if len(origins) != len(wl):
        origins = ["手动"] * len(wl)
    if len(names) != len(wl):
        names = watchlist_names_for({**data, "watchlist": wl})

    if code in wl:
        return {
            "success": True,
            "added": False,
            "already": True,
            "stock_code": code,
            "stock_name": name or code,
            "watchlist": wl,
            "count": len(wl),
            "message": f"「{name or code}」已在观察名单",
        }

    if len(wl) >= max_size:
        raise ValueError(f"观察名单已满（上限 {max_size}）")

    allow = _research_codes_allowed()
    if allow is not None and code not in allow:
        raise ValueError(
            f"「{name or code}」（{code}）不在可交易研究池内；"
            "请先重建/写入 research_universe 后再加入观察池"
        )

    wl.append(code)
    origins.append("手动")
    names.append(name or code)
    added = list(data.get("watchlist_added_at") or [])
    if len(added) != len(wl) - 1:
        added = (added + [""] * (len(wl) - 1))[: len(wl) - 1]
    added.append(_now_iso())

    # 手动加回时解除淘汰标记
    if isinstance(data.get("watchlist_blacklist"), list):
        data["watchlist_blacklist"] = [
            c for c in _clean_code_list(data.get("watchlist_blacklist")) if c != code
        ]
    data["sources"] = []  # 观察名单改为纯手动，不再维护 static/screen
    data["watchlist"] = wl
    data["watchlist_origins"] = origins
    data["watchlist_names"] = names
    data["watchlist_added_at"] = added
    write_watching(data, path)

    out: Dict[str, Any] = {
        "success": True,
        "added": True,
        "already": False,
        "stock_code": code,
        "stock_name": name or code,
        "watchlist": wl,
        "count": len(wl),
        "message": f"已加入观察：{name or code}（{code}）",
    }
    if sync_paper:
        from core.watching.sync_paper import sync_paper_watchlist

        out["paper_sync"] = sync_paper_watchlist()
    return out


def remove_watchlist_items(
    codes: Sequence[str],
    *,
    path: Optional[str] = None,
    refill: bool = True,
    origin: str = "日K缺失剔除",
    blacklist: bool = False,
) -> Dict[str, Any]:
    """批量从观察池移除；``refill`` 时按 ``max_size`` 从暂存/研究宇宙补齐。

    ``blacklist=True``：把移除的票记入淘汰名单，补齐时跳过，避免同一批坏票被原样补回。
    """
    targets = []
    seen = set()
    for raw in codes or []:
        code = str(raw or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        targets.append(code)
    if not targets:
        return {
            "success": True,
            "removed": [],
            "removed_count": 0,
            "added": 0,
            "count": 0,
            "message": "没有要移除的代码",
        }

    data = read_watching(path)
    _align_watch_meta(data)
    wl = list(data.get("watchlist") or [])
    origins = list(data.get("watchlist_origins") or [])
    names = list(data.get("watchlist_names") or [])
    added_at = list(data.get("watchlist_added_at") or [])
    drop_set = set(targets)
    # 兼容未规范化代码
    for raw in list(drop_set):
        try:
            resolved, _ = _resolve_entry(raw)
        except Exception:  # noqa: BLE001
            continue
        if resolved:
            drop_set.add(str(resolved).strip())

    removed: List[Dict[str, str]] = []
    keep_wl: List[str] = []
    keep_origins: List[str] = []
    keep_names: List[str] = []
    keep_added: List[str] = []
    for i, code in enumerate(wl):
        c = str(code or "").strip()
        if c in drop_set:
            removed.append(
                {
                    "code": c,
                    "name": str(names[i] if i < len(names) else c) or c,
                    "origin": str(origin or "日K缺失剔除"),
                }
            )
            continue
        keep_wl.append(c)
        keep_origins.append(origins[i] if i < len(origins) else "手动")
        keep_names.append(names[i] if i < len(names) else c)
        keep_added.append(added_at[i] if i < len(added_at) else "")

    data["sources"] = []
    data["watchlist"] = keep_wl
    data["watchlist_origins"] = keep_origins
    data["watchlist_names"] = keep_names
    data["watchlist_added_at"] = keep_added
    if blacklist and removed:
        prev_bl = _clean_code_list(data.get("watchlist_blacklist") or [])
        data["watchlist_blacklist"] = _clean_code_list(
            prev_bl + [str(it.get("code") or "") for it in removed]
        )[:WATCHING_MAX_SIZE]
    added_n = 0
    if refill:
        cap = clamp_watching_max_size(data.get("max_size"), WATCHING_DEFAULT_SIZE)
        stats = _resize_watchlist(data, cap, expand=True)
        added_n = int(stats.get("added") or 0)
        if added_n:
            try:
                data["watchlist_names"] = watchlist_names_for(data, allow_live=False)
            except Exception:  # noqa: BLE001
                logger.debug("prune refill names failed", exc_info=True)
    write_watching(data, path)
    saved = read_watching(path)
    n = len(_clean_code_list(saved.get("watchlist")))
    sample = "、".join(
        f"{it.get('name')}（{it.get('code')}）" for it in removed[:6]
    )
    more = f" 等 {len(removed)} 只" if len(removed) > 6 else ""
    return {
        "success": True,
        "removed": removed,
        "removed_count": len(removed),
        "added": added_n,
        "count": n,
        "message": (
            f"已剔除无日 K：{sample}{more}"
            + (f"；补齐 {added_n} 只" if added_n else "")
        ),
    }


def remove_watchlist_item(
    code: str,
    *,
    path: Optional[str] = None,
    sync_paper: bool = False,
) -> Dict[str, Any]:
    """从观察名单移除一只股票（纯手动列表）。"""
    target = str(code or "").strip()
    if not target:
        raise ValueError("请指定要移除的股票代码")

    batch = remove_watchlist_items([target], path=path, refill=False)
    removed = list(batch.get("removed") or [])
    if not removed:
        raise ValueError(f"观察名单中没有「{code}」")
    hit = removed[0]
    out: Dict[str, Any] = {
        "success": True,
        "removed": True,
        "stock_code": hit.get("code") or target,
        "stock_name": hit.get("name") or target,
        "watchlist": list((read_watching(path) or {}).get("watchlist") or []),
        "count": int(batch.get("count") or 0),
        "message": f"已移除：{hit.get('name') or target}（{hit.get('code') or target}）",
    }
    if sync_paper:
        from core.watching.sync_paper import sync_paper_watchlist

        out["paper_sync"] = sync_paper_watchlist()
    return out


def list_watchlist_quotes(
    *,
    path: Optional[str] = None,
    codes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """对观察名单（或给定 codes）批量拉现价；单票失败不影响其它。"""
    from core.data.facade import batch_get_quotes

    def _blank(code: str, name: str = "", *, error: str = "") -> Dict[str, Any]:
        return {
            "stock_code": code,
            "stock_name": name or code,
            "ok": False,
            "error": error or None,
            "price": None,
            "price_raw": None,
            "change_percent": None,
            "change_amount": None,
            "open": None,
            "high": None,
            "low": None,
            "volume": None,
            "market": None,
        }

    if codes is not None:
        watch = [str(c).strip() for c in codes if str(c).strip()]
    else:
        try:
            data = read_watching(path)
        except FileNotFoundError:
            return {"ok": True, "count": 0, "items": [], "note": "尚未创建观察名单"}
        watch = [str(c).strip() for c in (data.get("watchlist") or []) if str(c).strip()]

    # 腾讯批量接口一次请求；分块避免超长 URL
    chunk_size = 40
    quotes_by: Dict[str, Any] = {}
    for i in range(0, len(watch), chunk_size):
        chunk = watch[i : i + chunk_size]
        try:
            part = batch_get_quotes(chunk) or {}
        except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
            part = {}
        if isinstance(part, dict):
            quotes_by.update(part)

    items: List[Dict[str, Any]] = []
    for code in watch:
        q = quotes_by.get(code)
        if not isinstance(q, dict) or not q.get("success"):
            items.append(
                _blank(
                    code,
                    (q or {}).get("stock_name") or code if isinstance(q, dict) else code,
                    error=(q or {}).get("error") if isinstance(q, dict) else "行情不可用",
                )
            )
            continue
        chg = q.get("change_raw")
        try:
            chg_f = float(chg) if chg is not None else None
        except (TypeError, ValueError):
            chg_f = None
        items.append(
            {
                "stock_code": str(q.get("stock_code") or code),
                "stock_name": q.get("stock_name") or code,
                "ok": True,
                "price": q.get("price"),
                "price_raw": q.get("price_raw"),
                "change_percent": chg_f,
                "change_amount": q.get("change_amount") or None,
                "open": q.get("open") or None,
                "high": q.get("high") or None,
                "low": q.get("low") or None,
                "volume": q.get("volume") or None,
                "market": q.get("market") or None,
            }
        )
    return {"ok": True, "count": len(items), "items": items}
