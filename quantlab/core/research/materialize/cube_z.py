"""拟合侧：用 DayCube μ/σ 对训练矩阵按日/钟打 z（不取代 L1 样本行）。"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# 回测数据快照：roll_gate 等长任务启动时一次性预填 (day, clock) → 立方元数据，
# 整个生命周期复用，隔离物化任务并发重写 L2 立方导致的不可复现。
# 值为 None 表示该日无立方；键缺失（_SNAP_NOT_COVERED）表示快照未覆盖，
# 此时退回实时读（不影响正确性，仅失去快照保护）。live 路径不安装快照，行为不变。
# ─────────────────────────────────────────────────────────────
_CUBE_Z_SNAPSHOT: Optional[Dict[Tuple[str, str], Optional[Any]]] = None
_SNAP_NOT_COVERED: Any = object()


def set_cube_z_snapshot(
    snapshot: Optional[Dict[Tuple[str, str], Optional[Any]]],
) -> None:
    """安装回测立方快照（``build_cube_z_snapshot`` 的返回值）；传 None 清除。"""
    global _CUBE_Z_SNAPSHOT
    _CUBE_Z_SNAPSHOT = snapshot


def clear_cube_z_snapshot() -> None:
    global _CUBE_Z_SNAPSHOT
    _CUBE_Z_SNAPSHOT = None


def build_cube_z_snapshot(
    dates: Sequence[str],
    clocks: Sequence[str] = ("open",),
    codes: Optional[Sequence[str]] = None,
) -> Dict[Tuple[str, str], Optional[Any]]:
    """预加载一批 ``(date, clock)`` 的 L2 立方元数据，返回快照 dict。

    用于回测等长任务在启动时冻结 μ/σ 视图，隔离物化并发重写。值为 ``None``
    表示该日无立方（与实时读 miss 等价）。``codes`` 缺省用当前特征宇宙。
    """
    from core.research.day_cube import load_day_cube

    univ = [str(c).strip() for c in (codes or universe_codes()) if str(c or "").strip()]
    snap: Dict[Tuple[str, str], Optional[Any]] = {}
    for d in dates or []:
        day = str(d or "")[:10]
        if len(day) < 10:
            continue
        for clk in clocks or ():
            c = str(clk or "open")
            key = (day, c)
            if key in snap:
                continue
            try:
                cube = load_day_cube(
                    day, univ, clock=c, remember=False, with_matrix=False
                )
            except Exception:  # noqa: BLE001
                cube = None
            snap[key] = cube
    return snap


def _snap_load_cube(
    day: str,
    univ: Sequence[str],
    clock: str,
    *,
    names_only: bool,
    with_matrix: bool,
    remember: bool,
    allow_open_fb: bool,
) -> Tuple[Optional[Any], bool]:
    """快照优先的立方加载。返回 ``(cube, used_open_fallback)``。

    快照未覆盖时退回实时 ``load_day_cube``（保持原参数，不影响 live 行为）。
    """
    from core.research.day_cube import load_day_cube

    snap = _CUBE_Z_SNAPSHOT

    def _lookup(d: str, c: str) -> Any:
        if snap is None:
            return _SNAP_NOT_COVERED
        return snap.get((str(d)[:10], str(c)), _SNAP_NOT_COVERED)

    used_fb = False
    hit = _lookup(day, clock)
    if hit is _SNAP_NOT_COVERED:
        try:
            cube = load_day_cube(
                str(day)[:10],
                univ,
                clock=str(clock),
                names_only=names_only,
                with_matrix=with_matrix,
                remember=remember,
            )
        except Exception:  # noqa: BLE001
            cube = None
    else:
        cube = hit
    if cube is None and allow_open_fb and str(clock) != "open":
        used_fb = True
        hit_o = _lookup(day, "open")
        if hit_o is _SNAP_NOT_COVERED:
            try:
                cube = load_day_cube(
                    str(day)[:10],
                    univ,
                    clock="open",
                    names_only=names_only,
                    with_matrix=with_matrix,
                    remember=remember,
                )
            except Exception:  # noqa: BLE001
                cube = None
        else:
            cube = hit_o
    return cube, used_fb


def universe_codes() -> List[str]:
    try:
        from core.universe.feature_sets import active_feature_codes

        chosen = active_feature_codes()
        if chosen:
            return list(chosen)
    except Exception:  # noqa: BLE001
        logger.debug("feature set universe failed", exc_info=True)
    try:
        from core.research_universe import resolve_model_fit_codes

        return list((resolve_model_fit_codes() or {}).get("codes") or [])
    except Exception:  # noqa: BLE001
        pass
    try:
        from core.t0.score_policy import _watching_codes_for_z

        return list(_watching_codes_for_z() or [])
    except Exception:  # noqa: BLE001
        return []


def _day_clock_from_group(group: Any, *, default_clock: str) -> Tuple[str, str]:
    """分组键 → ``(YYYY-MM-DD, clock)``；``date|τ`` 用 τ，否则用 default_clock。"""
    from core.research.feature_standardize import normalize_cs_group_key

    key = normalize_cs_group_key(group)
    if not key or len(key) < 10:
        return "", str(default_clock or "open")
    if "|" in key:
        day, _, clk = key.partition("|")
        day = day[:10]
        clk = str(clk or "").strip() or "open"
        return day, clk
    return key[:10], str(default_clock or "open")


def _groups_have_tau_clock(groups: Sequence[Any]) -> bool:
    """任一分组为 ``date|τ`` 则视为窗头/按钟 PIT。"""
    for g in groups or []:
        s = str(g or "")
        if "|" in s and len(s) >= 12:
            return True
    return False


def _l2_materialize_hint(
    groups: Sequence[Any],
    *,
    default_clock: str = "open",
) -> Tuple[str, List[str]]:
    """消费缺 L2 时的提示：有分钟钟 → 分钟线物化；否则日线物化。"""
    clocks: List[str] = []
    seen = set()
    for g in groups or []:
        _day, clk = _day_clock_from_group(g, default_clock=default_clock)
        c = str(clk or "open").strip() or "open"
        if c not in seen:
            seen.add(c)
            clocks.append(c)
    if not clocks:
        clocks = [str(default_clock or "open")]
    minute = [
        c
        for c in clocks
        if str(c).lower() not in ("open", "09:30", "0930")
    ]
    if minute:
        return "分钟线物化", minute
    return "日线物化", clocks


def _cube_disk_span(clock: str) -> Tuple[str, ...]:
    """本地该钟已有 ``.npz`` 的排序日期；无则空元组。"""
    try:
        import os

        from core.research.day_cube import _disk_paths  # noqa: PLC0415
        from core.research.feature_registry import universe_hash

        uh = universe_hash(universe_codes())
        if not uh:
            return ()
        root = _disk_paths(uh, clock, "1970-01-01").get("dir") or ""
        if not root or not os.path.isdir(root):
            return ()
        return tuple(
            sorted(
                {
                    name[:10]
                    for name in os.listdir(root)
                    if name.endswith(".npz") and len(name) >= 14
                }
            )
        )
    except Exception:  # noqa: BLE001
        logger.debug("cube disk span failed", exc_info=True)
        return ()


def _cube_mu_width(cube: Any) -> int:
    """列名与 μ/σ 对齐后的宽度。截面 z 用这份宽度；读不出则为 0。"""
    if cube is None:
        return 0
    names = list(getattr(cube, "names", None) or [])
    try:
        mu_n = int(np.asarray(getattr(cube, "z_mean", None), dtype=np.float64).size)
        sd_n = int(np.asarray(getattr(cube, "z_std", None), dtype=np.float64).size)
    except (TypeError, ValueError):
        return 0
    return min(len(names), mu_n, sd_n)


def first_readable_cube_day(clock: str = "open") -> Tuple[str, int]:
    """磁盘跨度上第一份能给截面 z 用的立方。

    与 ``cs_z_matrix_prefer_cube`` 一样只读 μ/σ，不读整表。跨度开头读失败、或截面
    票数没到物化覆盖门槛的旧薄立方跳过，不算起点。后面的缺口留在原处。没有可用
    立方时日期为空串。

    Returns:
        ``(YYYY-MM-DD, skipped_leading)``。
    """
    clk = str(clock or "open")
    days = _cube_disk_span(clk)
    if not days:
        return "", 0
    from core.research.day_cube import load_day_cube, read_day_cube_meta

    univ = universe_codes()
    need = 2
    try:
        from core.research.materialize.cover_policy import (
            LAKE_COVER_FRAC,
            cover_need,
        )

        need = cover_need(len(univ), frac=LAKE_COVER_FRAC, minimum=2)
    except Exception:  # noqa: BLE001
        logger.debug("cube cover need failed", exc_info=True)
    skipped = 0
    for day in days:
        cube = None
        try:
            cube = load_day_cube(
                day, univ, clock=clk, remember=False, with_matrix=False
            )
        except Exception:  # noqa: BLE001
            logger.debug("cube start probe failed %s", day, exc_info=True)
            cube = None
        if _cube_mu_width(cube) >= 1:
            n_codes = 0
            try:
                meta = read_day_cube_meta(day, univ, clock=clk)
                n_codes = int((meta or {}).get("n_codes") or 0)
            except Exception:  # noqa: BLE001
                n_codes = 0
            if not n_codes or n_codes >= need:
                if skipped:
                    logger.warning(
                        "cube span skipped %s unusable leading files clock=%s start=%s",
                        skipped,
                        clk,
                        day,
                    )
                return str(day)[:10], skipped
            logger.debug(
                "cube start skip thin %s n_codes=%s need=%s", day, n_codes, need
            )
        skipped += 1
    return "", skipped


def _cube_disk_span_note(clock: str, *, miss_day: str = "") -> str:
    """本地该钟已有 Cube 的日期跨度（便于区分「没物化」vs「物化窗短于 lookback」）。"""
    days = _cube_disk_span(clock)
    if not days:
        return ""
    if len(days) == 1:
        note = f"；本地 {clock} Cube 仅有 {days[0]}（n=1，多半只跑过会话日 open L2）"
    else:
        note = f"；本地 {clock} Cube 仅有 {days[0]}→{days[-1]}（n={len(days)}）"
    md = str(miss_day or "")[:10]
    if len(md) >= 10 and md < days[0]:
        note += "；缺日早于立方起点，请加大日线物化 lookback（或减小 Holdout lookback）"
    elif len(md) >= 10 and md > days[-1]:
        note += "；缺日晚于立方末端，请重跑日线物化补近端"
    return note


def _format_l2_miss_error(meta: Optional[Mapping[str, Any]], *, default_clock: str) -> str:
    base = str((meta or {}).get("error") or "截面立方缺失")
    # cube miss YYYY-MM-DD|HH:MM → 附本地已有跨度
    clk = str((meta or {}).get("clock") or "").strip()
    miss_day = ""
    if "cube miss" in base and "|" in base:
        # "cube miss 2022-09-22|open"
        token = base.split("cube miss", 1)[-1].strip()
        day_part, _, clk_part = token.partition("|")
        miss_day = day_part.strip()[:10]
        if not clk:
            clk = clk_part.strip()
    if not clk:
        clk = str(default_clock or "open")
    note = _cube_disk_span_note(clk, miss_day=miss_day)
    open_clk = str(clk).lower() in ("", "open", "09:30", "0930")
    which = "日线物化" if open_clk else "分钟线物化"
    column_miss = ("缺" in base) and ("列" in base)
    if column_miss:
        days = _cube_disk_span(clk)
        if len(days) >= 2:
            note = (
                f"；本地 {clk} Cube 覆盖 {days[0]}→{days[-1]}（n={len(days)}），"
                f"其中有日期缺这些列。请重跑{which}补全缺列的日子，并确认宇宙键一致"
            )
        elif len(days) == 1:
            note = (
                f"；本地 {clk} Cube 仅有 {days[0]}（n=1），且缺这些列。"
                f"请重跑{which}补全，并确认宇宙键一致"
            )
    if note:
        if "请加大" not in note and "请重跑" not in note:
            note += f"；请先跑{which}覆盖该窗（lookback≥Holdout），并确认宇宙键一致"
    else:
        note = f"；本地无 {clk} Cube，请先跑{which}"
    return "请先物化 L2：" + base + note


# 拟合时由本头标签现算，日立方不会有这两列。缺列时在当日该钟点截面上 z，不填 0。
_FIT_TIME_CS_Z = frozenset({"raw_ath_H_LAG1", "raw_ath_H_MA5"})


def _requested_open_tc_names(requested_names: Sequence[str]) -> List[str]:
    """本次请求里属于开盘 τc 的列。ŷ_oo 的请求这里是空的。"""
    try:
        from core.research.materialize.horizon_names import open_tc_required_names

        critical = set(open_tc_required_names())
    except Exception:  # noqa: BLE001
        return []
    return [str(n) for n in requested_names if str(n or "").strip() and str(n) in critical]


def _day_covers_names(
    names: Sequence[str],
    mu_map: Mapping[str, float],
    sd_map: Mapping[str, float],
) -> bool:
    for name in names:
        mu, _sd = _cube_mu_sd_for_name(str(name), mu_map, sd_map)
        if mu is None:
            return False
    return True


def _critical_open_tc_missing(
    missing_cols: Sequence[str],
    requested_names: Sequence[str],
) -> List[str]:
    """请求了开盘 τc 列且立方缺失时返回缺列（fail-closed，禁止静默填 0）。"""
    try:
        from core.research.materialize.horizon_names import open_tc_required_names

        critical = set(open_tc_required_names())
    except Exception:  # noqa: BLE001
        return []
    want = {str(n) for n in (requested_names or []) if str(n or "").strip()}
    need = critical & want
    if not need:
        return []
    miss = [str(c) for c in (missing_cols or []) if str(c) in need]
    return miss


def _zscore_bucket_column(
    out: np.ndarray,
    ix: np.ndarray,
    j: int,
    *,
    eps: float,
    need: int,
) -> None:
    """桶内现算 z。样本不够或几乎无波动则填 0。"""
    col = out[ix, j]
    finite = np.isfinite(col)
    m = int(finite.sum())
    if m < need:
        if m:
            out[ix[finite], j] = 0.0
        return
    vals = col[finite]
    mu_v = float(vals.mean())
    if not math.isfinite(mu_v):
        out[ix[finite], j] = 0.0
        return
    var = float(np.mean((vals - mu_v) ** 2))
    if (not math.isfinite(var)) or var <= 0.0:
        out[ix[finite], j] = 0.0
        return
    sd_v = math.sqrt(var)
    if (not math.isfinite(sd_v)) or sd_v <= eps:
        out[ix[finite], j] = 0.0
        return
    out[ix[finite], j] = (vals - mu_v) / sd_v


def _cube_mu_sd_for_name(
    name: str,
    mu_map: Mapping[str, float],
    sd_map: Mapping[str, float],
) -> Tuple[Optional[float], Optional[float]]:
    """Cube μ/σ 查找：精确名 → 裸名 / z_τh / z_τc 别名。"""
    key = str(name or "")
    if key in mu_map:
        return mu_map.get(key), sd_map.get(key)
    try:
        from core.signal.factors.z_tc import to_z_tc_key
        from core.signal.factors.z_th import to_legacy_key, to_z_th_key
    except Exception:  # noqa: BLE001
        return None, None
    bare = str(to_legacy_key(key) or "").strip()
    if not bare or bare == key:
        bare = key
    for cand in (bare, to_z_th_key(bare), to_z_tc_key(bare)):
        c = str(cand or "").strip()
        if c and c in mu_map:
            return mu_map.get(c), sd_map.get(c)
    return None, None


def _zero_nonfinite_inplace(z: np.ndarray) -> np.ndarray:
    """把非有限值写成 0。按列做，避免再分配一整块布尔掩码。"""
    if not isinstance(z, np.ndarray) or z.size == 0:
        return z
    out = z if z.flags.writeable else np.array(z, copy=True)
    if out.ndim != 2:
        bad = ~np.isfinite(out)
        if bad.any():
            out[bad] = 0.0
        return out
    for j in range(int(out.shape[1])):
        col = out[:, j]
        bad = ~np.isfinite(col)
        if bad.any():
            col[bad] = 0.0
    return out


def apply_day_cube_mu_sigma_matrix(
    x: np.ndarray,
    names: Sequence[str],
    dates: Sequence[str],
    *,
    clock: str = "open",
    codes: Optional[Sequence[str]] = None,
    min_names: int = 2,
    eps: float = 1e-12,
    fallback_open: Optional[bool] = None,
    inplace: bool = False,
) -> Tuple[Optional[np.ndarray], Dict[str, Any]]:
    """按行分组键读 L2 μ/σ 打 z（不进批现算）。

    分组可为纯日期或 ``date|τ``（PIT）。``date|τ`` 优先读该钟 Cube；miss 且
    ``fallback_open`` 时再试 ``open``。``fallback_open=None`` 时：含 ``date|τ``
    默认关（禁静默 open），纯日期默认开。

    任一日缺 Cube → ``ok=False``。Cube 缺列：尝试裸名 /
    ``z_τh_*``/``z_τc_*`` 别名；仍无则该列填 0（不桶内现算）。
    开盘 τc 列只缺在第一份齐全立方之前时，这些行保持 0，整单仍成功。
    齐全日之后再缺 τc 列则整单失败。ŷ_oo 不请求这些列。
    ``raw_ath_H_LAG1`` / ``raw_ath_H_MA5`` 不在立方里，缺列时按当日该钟点截面现算 z。
    """
    from core.research.day_cube import enabled, load_day_cube

    base = np.asarray(x)
    # inplace：调用方已拥有这块 float32/float64，z 直接写进去，不再并行留一份原矩阵。
    if (
        inplace
        and isinstance(base, np.ndarray)
        and base.ndim == 2
        and base.dtype in (np.float32, np.float64)
        and base.flags.writeable
    ):
        out = base
    else:
        # float32 输入保持 float32（树模型切片）。float64 与其它类型仍用 float64，
        # Ridge / 立方统计不因这里改精度。
        out_dt = (
            base.dtype
            if getattr(base, "dtype", None) in (np.float32, np.float64)
            else np.float64
        )
        out = np.array(base, dtype=out_dt, copy=True)
    name_list = [str(n) for n in names]
    n, p = out.shape if out.ndim == 2 else (0, 0)
    if n == 0 or p == 0 or len(dates) != n or len(name_list) != p:
        return None, {"ok": False, "error": "shape mismatch"}
    if not enabled():
        return None, {"ok": False, "error": "day_cube disabled"}

    univ = [str(c).strip() for c in (codes or universe_codes()) if str(c or "").strip()]
    if len(univ) < 2:
        return None, {"ok": False, "error": "universe < 2"}

    allow_open_fb = (
        bool(fallback_open)
        if fallback_open is not None
        else (not _groups_have_tau_clock(dates))
    )

    buckets: Dict[Tuple[str, str], List[int]] = {}
    for i, d in enumerate(dates):
        day, clk = _day_clock_from_group(d, default_clock=clock)
        if len(day) < 10:
            continue
        buckets.setdefault((day, clk), []).append(i)

    if not buckets:
        return None, {"ok": False, "error": "no date buckets"}

    hit = 0
    miss = 0
    open_fb = 0
    need = max(1, int(min_names))
    miss_buckets: List[Tuple[str, str, List[int]]] = []
    missing_col_seen: List[str] = []
    missing_col_set: set = set()
    # 早段 open 立方往往只有 oo 列。ŷ_oo 能用；ŷ_τc 从第一份带齐 τc 列的日子算起，
    # 更早的行保持 0。齐全日之后再缺列仍整段失败。
    critical_need = _requested_open_tc_names(name_list)
    days_missing_critical: List[str] = []
    days_cover_critical: List[str] = []
    for (day, clk), idxs in buckets.items():
        cube, used_fb = _snap_load_cube(
            day,
            univ,
            clk,
            names_only=False,
            with_matrix=False,
            remember=False,
            allow_open_fb=allow_open_fb and str(clk) != "open",
        )
        if used_fb:
            open_fb += 1
        if cube is None:
            miss += 1
            miss_buckets.append((day, clk, list(idxs)))
            continue
        cube_names = list(getattr(cube, "names", None) or [])
        try:
            z_mean = np.asarray(getattr(cube, "z_mean", None), dtype=np.float64).reshape(
                -1
            )
            z_std = np.asarray(getattr(cube, "z_std", None), dtype=np.float64).reshape(
                -1
            )
        except (TypeError, ValueError):
            z_mean = np.zeros(0, dtype=np.float64)
            z_std = np.zeros(0, dtype=np.float64)
        width = min(len(cube_names), int(z_mean.size), int(z_std.size))
        if width < 1:
            miss += 1
            miss_buckets.append((day, clk, list(idxs)))
            continue
        hit += 1
        mu_map = {str(cube_names[j]): float(z_mean[j]) for j in range(width)}
        sd_map = {str(cube_names[j]): float(z_std[j]) for j in range(width)}
        if critical_need:
            if _day_covers_names(critical_need, mu_map, sd_map):
                days_cover_critical.append(day)
            else:
                days_missing_critical.append(day)
        ix = np.asarray(
            [int(i) for i in idxs if 0 <= int(i) < n],
            dtype=np.int64,
        )
        if ix.size == 0:
            continue
        for j, name in enumerate(name_list):
            mu, sd = _cube_mu_sd_for_name(str(name), mu_map, sd_map)
            if mu is None:
                key = str(name)
                if key in _FIT_TIME_CS_Z:
                    # 本头滞后不在立方里；有截面差就现算，常数仍是 0
                    _zscore_bucket_column(out, ix, j, eps=eps, need=need)
                    continue
                if key not in missing_col_set:
                    missing_col_set.add(key)
                    missing_col_seen.append(key)
                # 缺列不进批现算：填 0
                col = out[ix, j]
                finite = np.isfinite(col)
                if int(finite.sum()):
                    out[ix[finite], j] = 0.0
                continue
            col = out[ix, j]
            finite = np.isfinite(col)
            m = int(finite.sum())
            if m < need or (not math.isfinite(float(mu))):
                if m:
                    out[ix[finite], j] = 0.0
                continue
            if sd is None or (not math.isfinite(float(sd))) or float(sd) <= eps:
                out[ix[finite], j] = 0.0
                continue
            out[ix[finite], j] = (col[finite] - float(mu)) / float(sd)

    if miss > 0 or hit == 0:
        day0, clk0, _idxs0 = miss_buckets[0] if miss_buckets else ("", clock, [])
        return None, {
            "ok": False,
            "error": f"cube miss {day0}|{clk0}",
            "hit_days": hit,
            "miss_days": miss,
            "missing_cols": missing_col_seen[:32],
            "open_fallback": open_fb,
            "fallback_open": allow_open_fb,
            "clock": clk0 or clock,
        }

    critical_miss = _critical_open_tc_missing(missing_col_seen, name_list)
    prefix_zeroed = 0
    tc_column_start = ""
    if critical_miss and days_cover_critical:
        tc_column_start = min(days_cover_critical)
        if days_missing_critical and all(d < tc_column_start for d in days_missing_critical):
            prefix_zeroed = len(set(days_missing_critical))
            critical_miss = []
            logger.warning(
                "open τc columns start %s; %s earlier cube days stay 0",
                tc_column_start,
                prefix_zeroed,
            )
    if critical_miss:
        return None, {
            "ok": False,
            "error": f"open 立方缺 τc 列: {', '.join(critical_miss[:6])}",
            "hit_days": hit,
            "miss_days": 0,
            "missing_cols": missing_col_seen[:32],
            "critical_missing_cols": critical_miss[:16],
            "open_fallback": open_fb,
            "fallback_open": allow_open_fb,
            "clock": clock,
        }

    return out, {
        "ok": True,
        "hit_days": hit,
        "miss_days": 0,
        "missing_cols": missing_col_seen[:32],
        "open_fallback": open_fb,
        "fallback_open": allow_open_fb,
        "clock": clock,
        "n_buckets": len(buckets),
        "tc_prefix_zeroed": prefix_zeroed,
        "tc_column_start": tc_column_start,
    }


def _warn_cube_cs_partial(meta: Optional[Mapping[str, Any]], *, where: str) -> None:
    """open 回退 / 缺列填 0 写 WARNING，避免拟合侧静默吞掉。

    基本面 z_oo_* 物化默认不算，不进噪音告警。
    """
    if not isinstance(meta, dict):
        return
    open_fb = int(meta.get("open_fallback") or 0)
    miss_cols = [str(c) for c in (meta.get("missing_cols") or []) if str(c or "").strip()]
    try:
        from core.research.materialize.horizon_names import open_fundamental_z_oo_names

        fund = set(open_fundamental_z_oo_names())
        miss_cols = [c for c in miss_cols if c not in fund]
    except Exception:  # noqa: BLE001
        pass
    miss_cols = miss_cols[:8]
    if open_fb <= 0 and not miss_cols:
        return
    logger.warning(
        "%s L2 partial: open_fallback=%s missing_cols=%s hit=%s",
        where,
        open_fb,
        miss_cols,
        meta.get("hit_days"),
    )


def groups_with_day_cube(
    groups: Sequence[Any],
    *,
    clock: str = "open",
    fallback_open: Optional[bool] = None,
) -> Tuple[np.ndarray, List[str]]:
    """行是否有可读 L2：单票 L1 可能比池立方更早，拟合应丢掉无 Cube 日。

    Returns:
        ``(row_mask, miss_day_samples)``；``miss_day_samples`` 最多 8 个缺日键。
    """
    from core.research.day_cube import enabled, load_day_cube

    n = len(groups or [])
    mask = np.zeros(n, dtype=bool)
    if n == 0:
        return mask, []
    if not enabled():
        return mask, ["day_cube disabled"]

    default_clock = str(clock or "open")
    if fallback_open is None:
        allow_open_fb = not _groups_have_tau_clock(groups)
    else:
        allow_open_fb = bool(fallback_open)
    univ = universe_codes()
    cache: Dict[Tuple[str, str], bool] = {}
    miss_seen: List[str] = []
    miss_set = set()

    for i, g in enumerate(groups):
        day, clk = _day_clock_from_group(g, default_clock=default_clock)
        if len(day) < 10:
            continue
        key = (day, clk)
        hit = cache.get(key)
        if hit is None:
            cube, _used_fb = _snap_load_cube(
                day,
                univ,
                clk,
                names_only=True,
                with_matrix=True,
                remember=True,
                allow_open_fb=allow_open_fb and clk != "open",
            )
            hit = cube is not None
            cache[key] = hit
            if not hit:
                tag = f"{day}|{clk}"
                if tag not in miss_set and len(miss_seen) < 8:
                    miss_set.add(tag)
                    miss_seen.append(tag)
        mask[i] = bool(hit)
    return mask, miss_seen


def filter_rows_to_day_cube(
    groups: Sequence[Any],
    columns: Sequence[Sequence[Any]],
    *,
    clock: str = "open",
    require_any: bool = True,
) -> Tuple[List[Any], List[list], List[str]]:
    """丢掉没有 L2 的 ``日期|钟`` 行。同一天的其他钟留下。

    ``columns`` 与 ``groups`` 等长。一行都不剩且 ``require_any`` 时抛
    ``MaterializeRequired``。返回 ``(groups_kept, columns_kept, miss_keys)``。
    """
    from core.research.materialize.consumer import MaterializeRequired

    group_list = list(groups or [])
    n = len(group_list)
    cols = [list(col or []) for col in (columns or [])]
    for col in cols:
        if len(col) != n:
            raise ValueError("filter_rows_to_day_cube column length != groups")
    mask, miss = groups_with_day_cube(group_list, clock=clock)
    keep = [i for i in range(n) if bool(mask[i])]
    n_drop = n - len(keep)
    if not keep and require_any:
        hint, clks = _l2_materialize_hint(group_list, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": _format_l2_miss_error(
                    {
                        "error": f"cube miss {miss[0]}" if miss else "截面立方缺失",
                        "clock": clks[0] if clks else clock,
                    },
                    default_clock=clock,
                ),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        )
    if n_drop > 0:
        logger.warning(
            "fit drop %s/%s rows without L2 day|clock; miss e.g. %s",
            n_drop,
            n,
            miss[:5],
        )
    groups_kept = [group_list[i] for i in keep]
    cols_kept = [[col[i] for i in keep] for col in cols]
    return groups_kept, cols_kept, miss


def align_fit_rows_to_l2(
    x: np.ndarray,
    y: np.ndarray,
    dates: Sequence[Any],
    *,
    clock: str = "open",
    fallback_open: Optional[bool] = None,
    x_dtype: Any = None,
) -> Tuple[np.ndarray, np.ndarray, List[str], np.ndarray]:
    """拟合前丢掉无 L2 的行（不进批现算；全日无 Cube 仍 ``MaterializeRequired``）。

    Returns:
        ``(x_keep, y_keep, dates_keep, row_mask)``；``row_mask`` 相对输入行。

    先查哪些行有立方，再拷贝。行都在时，与 ``x_dtype`` 相同的输入原样返回，
    不再布尔索引复制一整块。``x_dtype`` 缺省 float64。
    """
    from core.research.materialize.consumer import MaterializeRequired

    from core.research.feature_standardize import normalize_cs_group_key

    x_dt = np.dtype(np.float64 if x_dtype is None else x_dtype)
    x_arr = np.asarray(x)
    y_arr = np.asarray(y)
    n = int(x_arr.shape[0]) if getattr(x_arr, "ndim", 0) == 2 else 0
    y_n = int(y_arr.shape[0]) if getattr(y_arr, "ndim", 0) >= 1 else 0
    if n == 0 or len(dates) != n or y_n != n:
        arr_x = np.asarray(x_arr, dtype=x_dt)
        arr_y = np.asarray(y_arr, dtype=np.float64)
        full = np.ones(max(0, n), dtype=bool)
        return (
            arr_x,
            arr_y,
            [normalize_cs_group_key(d) for d in (dates or [])],
            full,
        )

    mask, miss = groups_with_day_cube(
        dates, clock=clock, fallback_open=fallback_open
    )
    n_keep = int(mask.sum())
    n_drop = n - n_keep
    if n_keep == 0:
        hint, clks = _l2_materialize_hint(dates, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": _format_l2_miss_error(
                    {
                        "error": f"cube miss {miss[0]}" if miss else "截面立方缺失",
                        "clock": clks[0] if clks else clock,
                    },
                    default_clock=clock,
                ),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        )
    if n_drop > 0:
        logger.warning(
            "fit drop %s/%s rows without L2 (per-stock L1 earlier than pool cubes); miss e.g. %s",
            n_drop,
            n,
            miss[:5],
        )
        kept = np.flatnonzero(mask)
        arr_x = np.asarray(x_arr[kept], dtype=x_dt)
        arr_y = np.asarray(y_arr[kept], dtype=np.float64)
        dates_out = [normalize_cs_group_key(dates[int(i)]) for i in kept.tolist()]
        return arr_x, arr_y, dates_out, mask
    arr_x = np.asarray(x_arr, dtype=x_dt)
    arr_y = np.asarray(y_arr, dtype=np.float64)
    dates_out = [normalize_cs_group_key(d) for d in dates]
    return arr_x, arr_y, dates_out, mask


def cs_z_matrix_prefer_cube(
    x: np.ndarray,
    names: Sequence[str],
    groups: Sequence[Any],
    *,
    clock: str = "open",
    fallback_open: Optional[bool] = None,
    inplace: bool = False,
) -> np.ndarray:
    """拟合/OOS：只用全池 L2 μ/σ；缺 Cube → ``MaterializeRequired``（不进批现算）。"""
    from core.research.materialize.consumer import MaterializeRequired

    try:
        z, meta = apply_day_cube_mu_sigma_matrix(
            x,
            names,
            groups,
            clock=clock,
            fallback_open=fallback_open,
            inplace=inplace,
        )
        if z is not None and meta.get("ok"):
            _warn_cube_cs_partial(meta, where="cs_z_matrix_prefer_cube")
            return _zero_nonfinite_inplace(z)
        hint, clks = _l2_materialize_hint(groups, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": _format_l2_miss_error(meta, default_clock=clock),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        )
    except MaterializeRequired:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("cs_z_matrix_prefer_cube cube path failed", exc_info=True)
        hint, clks = _l2_materialize_hint(groups, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": "请先物化 L2：截面立方读取失败"
                + _cube_disk_span_note(str(clock or "open")),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        ) from exc


def cs_z_kept_rows(
    x: np.ndarray,
    names: Sequence[str],
    groups: Sequence[Any],
    *,
    clock: str = "open",
    fallback_open: Optional[bool] = None,
    inplace: bool = False,
) -> Tuple[np.ndarray, np.ndarray]:
    """只对有 L2 的行打截面 z。缺日留在 ``keep_idx`` 外面。

    ``cs_z_matrix_prefer_cube`` 任一日缺立方就整批失败。拟合用
    ``align_fit_rows_to_l2`` 先丢掉这些行；推理若把缺日和有立方的日子放进同一次
    调用，Holdout 末端缺几天会把整段预测都变成空。

    Returns:
        ``(z_rows, keep_idx)``。``keep_idx`` 是输入行下标，与 ``z_rows`` 行序一致。
        一行都没有时抛 ``MaterializeRequired``。
    """
    x_arr = np.asarray(x)
    n = int(x_arr.shape[0]) if getattr(x_arr, "ndim", 0) == 2 else 0
    group_list = [g for g in (groups or [])]
    if n == 0 or len(group_list) != n:
        z = cs_z_matrix_prefer_cube(
            x,
            names,
            groups,
            clock=clock,
            fallback_open=fallback_open,
            inplace=inplace,
        )
        return z, np.arange(n, dtype=np.int64)

    mask, miss = groups_with_day_cube(
        group_list, clock=clock, fallback_open=fallback_open
    )
    keep = np.flatnonzero(np.asarray(mask, dtype=bool))
    if int(keep.size) == 0 or int(keep.size) == n:
        z = cs_z_matrix_prefer_cube(
            x_arr,
            names,
            group_list,
            clock=clock,
            fallback_open=fallback_open,
            inplace=inplace,
        )
        if int(keep.size) == 0:
            keep = np.arange(n, dtype=np.int64)
        return z, keep

    logger.warning(
        "cs-z keep %s/%s rows; drop without L2 miss e.g. %s",
        int(keep.size),
        n,
        miss[:5],
    )
    x_keep = np.array(x_arr[keep], copy=True)
    groups_keep = [group_list[int(i)] for i in keep.tolist()]
    z = cs_z_matrix_prefer_cube(
        x_keep,
        names,
        groups_keep,
        clock=clock,
        fallback_open=fallback_open,
        inplace=True,
    )
    return z, keep


def cs_z_dicts_prefer_cube(
    rows: Sequence[Mapping[str, Any]],
    names: Sequence[str],
    groups: Sequence[Any],
    *,
    clock: str = "open",
    fallback_open: Optional[bool] = None,
) -> List[dict]:
    """dict 版：只用 L2；语义同 ``cs_z_matrix_prefer_cube``。"""
    from core.research.materialize.consumer import MaterializeRequired

    try:
        out, meta = apply_day_cube_mu_sigma_dicts(
            rows, names, groups, clock=clock, fallback_open=fallback_open
        )
        if out is not None and meta.get("ok"):
            _warn_cube_cs_partial(meta, where="cs_z_dicts_prefer_cube")
            return out
        hint, clks = _l2_materialize_hint(groups, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": _format_l2_miss_error(meta, default_clock=clock),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        )
    except MaterializeRequired:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("cs_z_dicts_prefer_cube cube path failed", exc_info=True)
        hint, clks = _l2_materialize_hint(groups, default_clock=clock)
        raise MaterializeRequired(
            {
                "error_code": "materialize_required",
                "error": "请先物化 L2：截面立方读取失败"
                + _cube_disk_span_note(str(clock or "open")),
                "layer": "l2",
                "hint": hint,
                "clocks": clks,
            }
        ) from exc


def apply_day_cube_mu_sigma_dicts(
    rows: Sequence[Mapping[str, Any]],
    names: Sequence[str],
    groups: Sequence[Any],
    *,
    clock: str = "open",
    codes: Optional[Sequence[str]] = None,
    min_names: int = 2,
    fallback_open: Optional[bool] = None,
) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
    """dict 面板版：与 ``cross_section_zscore_dicts`` 同形。

    语义同 ``apply_day_cube_mu_sigma_matrix``：任一日缺 Cube → ``ok=False``。
    """
    from core.research.feature_standardize import mirror_z_alias_value

    keys = [str(n) for n in names]
    n = len(rows)
    if n == 0 or len(groups) != n or not keys:
        return None, {"ok": False, "error": "shape mismatch"}
    mat = np.full((n, len(keys)), np.nan, dtype=np.float64)
    for i, row in enumerate(rows):
        src = row if isinstance(row, Mapping) else {}
        for j, name in enumerate(keys):
            v = src.get(name)
            if v is None or v == "":
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                mat[i, j] = fv
    z_mat, meta = apply_day_cube_mu_sigma_matrix(
        mat,
        keys,
        [str(g) for g in groups],
        clock=clock,
        codes=codes,
        min_names=min_names,
        fallback_open=fallback_open,
    )
    if z_mat is None or not meta.get("ok"):
        return None, meta
    out: List[dict] = []
    for i, row in enumerate(rows):
        src = dict(row) if isinstance(row, Mapping) else {}
        for j, name in enumerate(keys):
            val = float(z_mat[i, j])
            if math.isfinite(val):
                mirror_z_alias_value(src, name, val)
        out.append(src)
    return out, meta
