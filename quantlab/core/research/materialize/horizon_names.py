"""ŷ_τ* / 按钟 L1 列清单：τc ∪ 窗头（H 轨契约）。"""

from __future__ import annotations

from typing import List, Sequence, Tuple

from core.research.materialize.cover_policy import HORIZON_COVER_FRAC


def horizon_l1_feature_names() -> List[str]:
    """物化 ``tc_HHMM`` 时写入的特征列（去重保序）。"""
    from core.signal.factors.z_th import Z_TH_FIT_FEATURES
    from core.yhat.keys import TAU_Z_FEATURES

    out: List[str] = []
    seen = set()
    for n in list(TAU_Z_FEATURES) + list(Z_TH_FIT_FEATURES):
        key = str(n or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    try:
        from core.signal.factors.alpha_th import alpha_th_fit_features_for_head

        for head in ("t30", "t45", "t60", "t75", "t90"):
            for n in alpha_th_fit_features_for_head(head):
                key = str(n or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    out.append(key)
    except Exception:  # noqa: BLE001
        pass
    return out


def horizon_cube_required_names() -> Tuple[str, ...]:
    """按钟 L2 至少应覆盖的窗头入模列（用于拒 slim）。"""
    from core.signal.factors.z_th import Z_TH_FIT_DROP_ALIASES, Z_TH_FIT_FEATURES

    return tuple(k for k in Z_TH_FIT_FEATURES if k not in Z_TH_FIT_DROP_ALIASES)


def open_tc_required_names() -> Tuple[str, ...]:
    """开盘 τc 入模列（非分钟）：缺任一带 → open 立方 thin / 消费 fail-closed。"""
    from core.signal.factors.z_tc import Z_TC_FIT_FEATURES, Z_TC_MINUTE_KEYS

    minute = set(Z_TC_MINUTE_KEYS)
    return tuple(
        str(k)
        for k in Z_TC_FIT_FEATURES
        if str(k or "").strip() and k not in minute
    )


# 物化默认 fetch_fundamentals=False，这些 z_oo_* 永远算不出，不得当 open 硬门槛。
_OPEN_FUNDAMENTAL_Z_OO = frozenset(
    {
        "z_oo_value",
        "z_oo_quality",
        "z_oo_size",
        "z_oo_earnings_yield",
        "z_oo_growth",
        "z_oo_dividend",
        "z_oo_idio_momentum",
    }
)


def open_fundamental_z_oo_names() -> Tuple[str, ...]:
    """依赖基本面快照的 z_oo 列（物化默认不拉）。"""
    return tuple(sorted(_OPEN_FUNDAMENTAL_Z_OO))


def open_cube_required_names(*, include_fundamentals: bool = False) -> Tuple[str, ...]:
    """日线 open 立方必须盖住的入模列：oo、开盘 τc。不含分钟键。

    默认排除基本面 z_oo_*（与物化 ``fetch_fundamentals=False`` 对齐）。
    """
    from core.signal.factors.alpha_oo import (
        ALPHA_OO_FIELD_NAMES,
        ALPHA_OO_RAW_PREFIX,
        Z_OO_DROP_WHEN_AOO_CORE,
    )
    from core.signal.factors.z_oo import Z_OO_SKIP_PACKS, to_z_oo_key, z_oo_legacy_keys

    need: List[str] = []
    seen = set()

    def _add(name: str) -> None:
        key = str(name or "").strip()
        if key and key not in seen:
            seen.add(key)
            need.append(key)

    for name in z_oo_legacy_keys():
        if name in Z_OO_DROP_WHEN_AOO_CORE:
            continue
        canon = to_z_oo_key(name)
        if not canon or canon in Z_OO_SKIP_PACKS:
            continue
        if (not include_fundamentals) and canon in _OPEN_FUNDAMENTAL_Z_OO:
            continue
        _add(canon)
    for key in ALPHA_OO_FIELD_NAMES:
        _add(f"{ALPHA_OO_RAW_PREFIX}{key}")
    for key in open_tc_required_names():
        _add(key)
    return tuple(need)


def minute_horizon_required_names() -> Tuple[str, ...]:
    """分钟立方入模列：窗头 Z 列加上五个头的 raw_ath_*。"""
    need: List[str] = []
    seen = set()
    for n in horizon_cube_required_names():
        key = str(n or "").strip()
        if key and key not in seen:
            seen.add(key)
            need.append(key)
    try:
        from core.signal.factors.alpha_th import alpha_th_fit_features_for_head

        for head in ("t30", "t45", "t60", "t75", "t90"):
            for n in alpha_th_fit_features_for_head(head):
                key = str(n or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    need.append(key)
    except Exception:  # noqa: BLE001
        pass
    return tuple(need)


def _name_list(cube_or_names: Sequence[str] | object) -> List[str]:
    if cube_or_names is None:
        return []
    named = getattr(cube_or_names, "names", None)
    if named is not None and not callable(named):
        try:
            return [str(n) for n in named if str(n or "").strip()]
        except TypeError:
            return []
    if isinstance(cube_or_names, (list, tuple, set)):
        return [str(n) for n in cube_or_names if str(n or "").strip()]
    return []


def names_cover_horizon(
    cube_or_names: Sequence[str] | object,
    *,
    min_frac: float = HORIZON_COVER_FRAC,
    need: Sequence[str] | None = None,
) -> bool:
    """Cube.names 或 name 列表是否足够覆盖窗头列。"""
    if cube_or_names is None:
        return False
    got = set(_name_list(cube_or_names))
    if len(got) < 3:
        return False
    required = (
        horizon_cube_required_names()
        if need is None
        else [str(n) for n in need if str(n or "").strip()]
    )
    if not required:
        return len(got) >= 3
    try:
        from core.signal.factors.z_th import to_legacy_key
    except Exception:  # noqa: BLE001
        to_legacy_key = lambda k: k  # type: ignore[assignment, misc]
    hit = 0
    for key in required:
        bare = str(to_legacy_key(key) or key)
        if key in got or bare in got:
            hit += 1
    thresh = max(3, int(len(required) * float(min_frac) + 0.999))
    return hit >= thresh


__all__ = [
    "HORIZON_COVER_FRAC",
    "horizon_l1_feature_names",
    "horizon_cube_required_names",
    "minute_horizon_required_names",
    "open_cube_required_names",
    "open_fundamental_z_oo_names",
    "open_tc_required_names",
    "names_cover_horizon",
]
