"""L2 CrossSection DayCube：按日截面统计（μ/σ、breadth、gap 池）。

布局::

    {DAY_CUBE_DIR}/v{SCHEMA}/{universe_hash}/universe.json
    {DAY_CUBE_DIR}/v{SCHEMA}/{universe_hash}/{clock}/{date}.npz
    {DAY_CUBE_DIR}/v{SCHEMA}/{universe_hash}/{clock}/{date}.meta.json

``universe.json`` 记下这个目录名对应的代码名单。``clock``：``eod`` / ``open`` / ``tau_HHMM``。

开关：``QUANTLAB_DAY_CUBE=0`` 绕过磁盘；内存构建仍可用。
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from core.research.feature_registry import FEATURE_SCHEMA, universe_hash

logger = logging.getLogger(__name__)

_ENV_DISABLE = "QUANTLAB_DAY_CUBE"

# 进程内当日 cube（live 复用）。拟合结束由 release_allocator_cache 卸掉。
_MEMORY: Dict[str, "DayCube"] = {}


def enabled() -> bool:
    raw = str(os.environ.get(_ENV_DISABLE, "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _root() -> str:
    override = os.environ.get("QUANTLAB_DAY_CUBE_DIR")
    if override:
        return str(override)
    from core.paths import DAY_CUBE_DIR

    return str(DAY_CUBE_DIR)


def _safe_clock(clock: str) -> str:
    s = "".join(ch for ch in str(clock or "open") if ch.isalnum() or ch in "_-") or "open"
    return s


def snap_clock_to_disk(codes: Sequence[str], clock: str) -> str:
    """请求钟没有立方目录时，落到不晚于它的最近已落盘钟。

    午盘 12:25 这类网格外时刻没有 ``1225`` 立方；继续按这个钟去扫 L1
    会把整池日特征都打开。有 ``1100`` 就用 ``1100``，再没有才退回 ``open``。
    """
    clk = _safe_clock(clock)
    if clk == "open":
        return "open"
    uh = universe_hash(codes)
    root = os.path.join(_root(), f"v{FEATURE_SCHEMA}", uh)
    if not os.path.isdir(root):
        return clk
    have: List[str] = []
    try:
        names = os.listdir(root)
    except OSError:
        return clk
    for name in names:
        if name != "open" and not (len(name) == 4 and name.isdigit()):
            continue
        if os.path.isdir(os.path.join(root, name)):
            have.append(name)
    if clk in have:
        return clk
    earlier = [name for name in have if name.isdigit() and name <= clk]
    if earlier:
        return max(earlier)
    if "open" in have:
        return "open"
    return clk


@dataclass
class DayCube:
    """单日截面块。"""

    date: str
    codes: List[str]
    names: List[str]
    X_raw: np.ndarray  # (N, P)
    z_mean: np.ndarray  # (P,)
    z_std: np.ndarray  # (P,)
    universe_hash: str
    clock: str = "open"
    slim: Dict[str, Any] = field(default_factory=dict)
    schema: int = FEATURE_SCHEMA
    # 参与哈希的完整名单。矩阵 ``codes`` 可以少几只（当天没有特征行）。
    universe_codes: List[str] = field(default_factory=list)

    def z_matrix(self, *, min_names: int = 2, eps: float = 1e-12) -> np.ndarray:
        """用预计算 μ/σ 做 z；与 ``cross_section_zscore_matrix`` 单组语义对齐。"""
        x = np.asarray(self.X_raw, dtype=np.float64)
        out = np.array(x, copy=True)
        n, p = out.shape
        need = max(1, int(min_names))
        for j in range(p):
            col = out[:, j]
            finite = np.isfinite(col)
            m = int(finite.sum())
            mu = float(self.z_mean[j]) if j < len(self.z_mean) else float("nan")
            sd = float(self.z_std[j]) if j < len(self.z_std) else float("nan")
            if m < need or (not math.isfinite(mu)):
                if m:
                    out[finite, j] = 0.0
                continue
            if (not math.isfinite(sd)) or sd <= eps:
                out[finite, j] = 0.0
                continue
            out[finite, j] = (col[finite] - mu) / sd
        return out

    def to_tau_pool_day(self) -> Dict[str, Any]:
        """兼容 ``seed_tau_cross_section_day`` 的 pool_day 形状。"""
        slim = dict(self.slim or {})
        out: Dict[str, Any] = {}
        for key in (
            "pool_gaps",
            "sector_gap_breadth",
            "gaps_by_code",
            "ref_by_code",
        ):
            if key in slim:
                out[key] = slim[key]
        return out


def _compute_mu_sigma(
    X: np.ndarray,
    *,
    min_names: int = 2,
    eps: float = 1e-12,
) -> Tuple[np.ndarray, np.ndarray]:
    x = np.asarray(X, dtype=np.float64)
    n, p = x.shape if x.ndim == 2 else (0, 0)
    mu = np.full(p, np.nan, dtype=np.float64)
    sd = np.full(p, np.nan, dtype=np.float64)
    need = max(1, int(min_names))
    for j in range(p):
        col = x[:, j]
        finite = np.isfinite(col)
        m = int(finite.sum())
        if m < need:
            continue
        vals = col[finite]
        m_u = float(vals.mean())
        var = float(np.mean((vals - m_u) ** 2))
        mu[j] = m_u
        if math.isfinite(var) and var > eps:
            s = math.sqrt(var)
            sd[j] = s if s >= 1e-12 else np.nan
    return mu, sd


def _universe_code_list(codes: Optional[Sequence[str]]) -> List[str]:
    return sorted({str(c).strip() for c in (codes or []) if str(c or "").strip()})


def build_day_cube(
    date: str,
    code_feats: Mapping[str, Mapping[str, Any]],
    *,
    names: Optional[Sequence[str]] = None,
    clock: str = "open",
    slim: Optional[Dict[str, Any]] = None,
    min_names: int = 2,
    universe_codes: Optional[Sequence[str]] = None,
) -> Optional[DayCube]:
    """从 ``{code: feature_dict}`` 构建 DayCube。

    ``universe_codes`` 有值时，哈希用这份完整名单（与 live/T0 的观察池读取键一致）。
    矩阵仍只含有特征行的代码；缺行的代码不进 μ/σ。
    """
    day = str(date or "")[:10]
    if len(day) < 10 or not code_feats:
        return None
    codes = sorted({str(c).strip() for c in code_feats.keys() if str(c or "").strip()})
    if not codes:
        return None
    uh_codes = _universe_code_list(universe_codes) or codes
    if names is None:
        keys = set()
        for feats in code_feats.values():
            if isinstance(feats, Mapping):
                keys.update(str(k) for k in feats.keys())
        name_list = sorted(keys)
    else:
        name_list = [str(n) for n in names]
    if not name_list:
        return None
    n, p = len(codes), len(name_list)
    X = np.full((n, p), np.nan, dtype=np.float64)
    for i, code in enumerate(codes):
        src = code_feats.get(code) or {}
        if not isinstance(src, Mapping):
            continue
        for j, name in enumerate(name_list):
            v = src.get(name)
            if v is None or v == "":
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                X[i, j] = fv
    mu, sd = _compute_mu_sigma(X, min_names=min_names)
    uh = universe_hash(uh_codes)
    return DayCube(
        date=day,
        codes=codes,
        names=name_list,
        X_raw=X,
        z_mean=mu,
        z_std=sd,
        universe_hash=uh,
        clock=_safe_clock(clock),
        slim=dict(slim or {}),
        universe_codes=list(uh_codes),
    )


def build_from_matrix(
    date: str,
    codes: Sequence[str],
    X: np.ndarray,
    names: Sequence[str],
    *,
    clock: str = "open",
    slim: Optional[Dict[str, Any]] = None,
    min_names: int = 2,
) -> Optional[DayCube]:
    """已对齐矩阵直接建 cube。哈希用矩阵里的代码顺序。"""
    day = str(date or "")[:10]
    code_list = [str(c).strip() for c in codes if str(c or "").strip()]
    x_arr = np.asarray(X, dtype=np.float64)
    name_list = [str(n) for n in names]
    if len(day) < 10 or not code_list or x_arr.ndim != 2:
        return None
    if x_arr.shape[0] != len(code_list) or x_arr.shape[1] != len(name_list):
        return None
    mu, sd = _compute_mu_sigma(x_arr, min_names=min_names)
    uh_codes = _universe_code_list(code_list)
    return DayCube(
        date=day,
        codes=list(code_list),
        names=name_list,
        X_raw=x_arr,
        z_mean=mu,
        z_std=sd,
        universe_hash=universe_hash(uh_codes),
        clock=_safe_clock(clock),
        slim=dict(slim or {}),
        universe_codes=uh_codes,
    )


def build_aligned_cube(
    date: str,
    codes: Sequence[str],
    X: np.ndarray,
    names: Sequence[str],
    *,
    clock: str = "open",
    slim: Optional[Dict[str, Any]] = None,
    min_names: int = 2,
    universe_codes: Optional[Sequence[str]] = None,
) -> Optional[DayCube]:
    """已对齐矩阵建 cube。哈希用 ``universe_codes``，矩阵行只含有特征的代码。"""
    day = str(date or "")[:10]
    code_list = [str(c).strip() for c in codes if str(c or "").strip()]
    x_arr = np.asarray(X, dtype=np.float64)
    name_list = [str(n) for n in names]
    if len(day) < 10 or not code_list or x_arr.ndim != 2:
        return None
    if x_arr.shape[0] != len(code_list) or x_arr.shape[1] != len(name_list):
        return None
    mu, sd = _compute_mu_sigma(x_arr, min_names=min_names)
    uh_codes = _universe_code_list(universe_codes) or code_list
    return DayCube(
        date=day,
        codes=list(code_list),
        names=name_list,
        X_raw=x_arr,
        z_mean=mu,
        z_std=sd,
        universe_hash=universe_hash(uh_codes),
        clock=_safe_clock(clock),
        slim=dict(slim or {}),
        universe_codes=list(uh_codes),
    )


def _disk_paths(uh: str, clock: str, date: str) -> Dict[str, str]:
    root = os.path.join(_root(), f"v{FEATURE_SCHEMA}", str(uh), _safe_clock(clock))
    base = os.path.join(root, str(date)[:10])
    return {"dir": root, "npz": base + ".npz", "meta": base + ".meta.json"}


def universe_note_path(uh: str) -> str:
    """哈希目录下的名单说明。同一份名单只写一次，不按日重复。"""
    return os.path.join(_root(), f"v{FEATURE_SCHEMA}", str(uh), "universe.json")


def write_universe_note(codes: Sequence[str]) -> bool:
    """把哈希的原始名单写到对应目录。名单对不上哈希、或文件已在，则不改写。"""
    listed = _universe_code_list(codes)
    uh = universe_hash(listed)
    if not listed or uh == "empty":
        return False
    path = universe_note_path(uh)
    if os.path.isfile(path):
        return True
    payload = {
        "universe_hash": uh,
        "schema": FEATURE_SCHEMA,
        "n_codes": len(listed),
        "algorithm": "sha1(','.join(sorted(unique(codes))))[:12]",
        "note": (
            "目录名是 plaintext 的 SHA1 十六进制前 12 位。"
            "plaintext 是排序、去重后的股票代码，用英文逗号拼接，与传入顺序无关。"
            "某一天立方里的代码可以少于此名单（当天没有特征行），哈希仍用这份完整名单。"
        ),
        "codes": listed,
        "plaintext": ",".join(listed),
    }
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic_write_json(path, payload, indent=2)
    except Exception:
        logger.debug("day cube universe note failed %s", path, exc_info=True)
        return False
    return True


def _note_codes_for_cube(cube: "DayCube") -> List[str]:
    """只在名单确实哈希到这个目录时才落说明，避免用缺行子集冒充明文。"""
    listed = _universe_code_list(cube.universe_codes) or _universe_code_list(cube.codes)
    if universe_hash(listed) != cube.universe_hash:
        return []
    return listed


def _mem_key(uh: str, clock: str, date: str) -> str:
    return f"{uh}|{_safe_clock(clock)}|{str(date)[:10]}"


def _atomic_write_bytes(path: str, data: bytes) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cube_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_json(
    path: str,
    payload: Dict[str, Any],
    *,
    indent: Optional[int] = None,
) -> None:
    if indent is None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    else:
        raw = (json.dumps(payload, ensure_ascii=False, indent=indent) + "\n").encode("utf-8")
    _atomic_write_bytes(path, raw)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def save_day_cube(cube: DayCube) -> bool:
    if cube is None or not enabled():
        return False
    paths = _disk_paths(cube.universe_hash, cube.clock, cube.date)
    os.makedirs(paths["dir"], exist_ok=True)
    try:
        payload = {
            "X_raw": np.asarray(cube.X_raw, dtype=np.float64),
            "z_mean": np.asarray(cube.z_mean, dtype=np.float64),
            "z_std": np.asarray(cube.z_std, dtype=np.float64),
            "codes": np.asarray(cube.codes, dtype="U16"),
            "names": np.asarray(cube.names, dtype="U64"),
        }
        buf = io.BytesIO()
        # 默认不压缩：deflate 吃 CPU，单方 ~0.6→0.8MB，磁盘可接受。
        # QUANTLAB_DAY_CUBE_COMPRESS=1 可回退 compressed。
        compress = str(os.environ.get("QUANTLAB_DAY_CUBE_COMPRESS", "0") or "0").strip() != "0"
        (np.savez_compressed if compress else np.savez)(buf, **payload)
        _atomic_write_bytes(paths["npz"], buf.getvalue())
    except Exception:
        logger.debug("day cube save npz failed %s", paths["npz"], exc_info=True)
        return False
    slim = dict(cube.slim or {})
    meta = {
        "schema": FEATURE_SCHEMA,
        "date": cube.date,
        "clock": cube.clock,
        "universe_hash": cube.universe_hash,
        "n_codes": len(cube.codes),
        "n_cols": len(cube.names),
        "names": list(cube.names),
        "slim": slim,
    }
    # 开盘 PIT provenance：抬到 meta 顶栏，warmup 只读 meta 即可判终态
    for key in (
        "phase",
        "open_source",
        "builder",
        "eod_as_of",
        "built_at",
        "missing_open_n",
    ):
        val = slim.get(key)
        if val is not None and val != "":
            meta[key] = val
    try:
        _atomic_write_json(paths["meta"], meta)
    except Exception:
        logger.debug("day cube save meta failed %s", paths["meta"], exc_info=True)
        return False
    note_codes = _note_codes_for_cube(cube)
    if note_codes:
        write_universe_note(note_codes)
    _MEMORY[_mem_key(cube.universe_hash, cube.clock, cube.date)] = cube
    return True


def discard_day_cube(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
) -> None:
    """删掉该日该钟的立方文件和内存副本。窗头检查失败时不留瘦立方。"""
    day = str(date or "")[:10]
    if len(day) < 10:
        return
    uh = universe_hash(list(codes or []))
    clk = _safe_clock(clock)
    _MEMORY.pop(_mem_key(uh, clk, day), None)
    paths = _disk_paths(uh, clk, day)
    for key in ("npz", "meta"):
        try:
            os.remove(paths[key])
        except OSError:
            pass


def read_day_cube_meta(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
) -> Optional[Dict[str, Any]]:
    """只读 meta（含 provenance）。宇宙 hash 不一致仍返回 meta，由调用方自辨。"""
    day = str(date or "")[:10]
    if len(day) < 10:
        return None
    uh = universe_hash(codes)
    clk = _safe_clock(clock)
    paths = _disk_paths(uh, clk, day)
    meta = _read_json(paths["meta"])
    if not meta or int(meta.get("schema") or 0) != FEATURE_SCHEMA:
        return None
    return meta


def day_cube_status(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
) -> str:
    """``ok`` / ``miss`` / ``thin`` / ``universe``。只读 meta，不把矩阵载入内存。"""
    day = str(date or "")[:10]
    if len(day) < 10:
        return "miss"
    uh = universe_hash(codes)
    clk = _safe_clock(clock)
    paths = _disk_paths(uh, clk, day)
    meta = _read_json(paths["meta"])
    if meta and int(meta.get("schema") or 0) == FEATURE_SCHEMA:
        if str(meta.get("universe_hash") or "") != uh:
            return "universe"
        if int(meta.get("n_cols") or 0) < 2:
            return "thin"
        stored = meta.get("names")
        if not isinstance(stored, list) or not stored:
            return "thin"
        try:
            from core.research.materialize.horizon_names import (
                HORIZON_COVER_FRAC,
                minute_horizon_required_names,
                names_cover_horizon,
                open_cube_required_names,
            )

            if clk in ("open", "0930"):
                required = open_cube_required_names()
                # 整体仍按 HORIZON_COVER_FRAC；开盘 τc 子集必须齐全（禁 oo 单边过半）
                from core.research.materialize.horizon_names import (
                    open_tc_required_names,
                )

                if not names_cover_horizon(
                    stored, min_frac=1.0, need=open_tc_required_names()
                ):
                    return "thin"
            else:
                required = minute_horizon_required_names()
            if not names_cover_horizon(
                stored, min_frac=HORIZON_COVER_FRAC, need=required
            ):
                return "thin"
        except Exception:  # noqa: BLE001
            return "thin"
        if not os.path.isfile(paths["npz"]):
            return "miss"
        return "ok"
    return "miss"


def attach_slim(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
    slim: Dict[str, Any],
) -> bool:
    """把 τ 池等字段并进已有立方的 slim，不改 ``X_raw`` / μ/σ。

    不写入 ``_MEMORY``：物化扫千日时若 remember，会把整窗立方堆到十几 GB。
    """
    cube = load_day_cube(date, codes, clock=clock, remember=False)
    if cube is None or not isinstance(slim, dict) or not slim:
        return False
    merged = dict(cube.slim or {})
    merged.update(slim)
    cube.slim = merged
    ok = bool(save_day_cube(cube))
    # 落盘后丢掉引用，避免调用方循环里隐式堆积
    del cube
    return ok


def load_day_cube(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
    remember: bool = True,
    names_only: bool = False,
    with_matrix: bool = True,
) -> Optional[DayCube]:
    """按当前宇宙 hash 加载；宇宙不一致则 miss。

    ``remember=False`` 只把这一份交给调用方，不放进进程缓存。
    ``names_only`` 只读列名，不把 ``X_raw`` 解进内存，也不写入进程缓存。
    ``with_matrix=False`` 只读 μ/σ 和列名（拟合截面 z 用），不读 ``X_raw``，
    也不写入进程缓存。扫千日若 remember 整表，会把约 3MB×1000 天留在进程里。
    """
    day = str(date or "")[:10]
    uh = universe_hash(codes)
    clk = _safe_clock(clock)
    mk = _mem_key(uh, clk, day)
    hit = _MEMORY.get(mk)
    if hit is not None and not names_only:
        return hit
    if not enabled() or len(day) < 10:
        return None
    paths = _disk_paths(uh, clk, day)
    meta = _read_json(paths["meta"])
    if not meta or int(meta.get("schema") or 0) != FEATURE_SCHEMA:
        return None
    if str(meta.get("universe_hash") or "") != uh:
        return None
    if not os.path.isfile(paths["npz"]):
        return None
    try:
        with np.load(paths["npz"], allow_pickle=False) as z:
            name_list = [str(n) for n in z["names"].tolist()]
            if names_only or not with_matrix:
                X = np.zeros((0, len(name_list)), dtype=np.float64)
                code_list = []
                if names_only:
                    mu = np.zeros(len(name_list), dtype=np.float64)
                    sd = np.zeros(len(name_list), dtype=np.float64)
                else:
                    mu = np.asarray(z["z_mean"], dtype=np.float64)
                    sd = np.asarray(z["z_std"], dtype=np.float64)
            else:
                X = np.asarray(z["X_raw"], dtype=np.float64)
                mu = np.asarray(z["z_mean"], dtype=np.float64)
                sd = np.asarray(z["z_std"], dtype=np.float64)
                code_list = [str(c) for c in z["codes"].tolist()]
    except (OSError, ValueError, KeyError, EOFError) as exc:
        logger.debug("day cube load failed %s: %s", paths["npz"], exc)
        return None
    cube = DayCube(
        date=day,
        codes=code_list,
        names=name_list,
        X_raw=X,
        z_mean=mu,
        z_std=sd,
        universe_hash=uh,
        clock=clk,
        slim=dict(meta.get("slim") or {}),
    )
    if remember and not names_only and with_matrix:
        _MEMORY[mk] = cube
    return cube


def remember(cube: DayCube) -> None:
    if cube is None:
        return
    _MEMORY[_mem_key(cube.universe_hash, cube.clock, cube.date)] = cube


def clear_memory() -> None:
    _MEMORY.clear()


def forget_dates(
    dates: Sequence[str],
    *,
    clocks: Optional[Sequence[str]] = None,
) -> int:
    """丢掉这些交易日的进程内立方，其它日期留着。

    ``clocks`` 给定时只丢这些钟（``09:30`` 视为 open）。未给定则该日每个钟都丢。
    """
    wanted: set = set()
    for raw in dates or ():
        day = str(raw or "").strip()[:10]
        if len(day) == 10 and day[4] == "-" and day[7] == "-":
            wanted.add(day)
    if not wanted:
        return 0
    clock_keys: Optional[set] = None
    if clocks is not None:
        clock_keys = set()
        for raw in clocks:
            key = _safe_clock(str(raw or ""))
            if key in {"0930", "930"}:
                key = "open"
            if key:
                clock_keys.add(key)
    drop = []
    for key in list(_MEMORY):
        _uh, clk, day = key.split("|", 2)
        if day not in wanted:
            continue
        if clock_keys is not None and clk not in clock_keys:
            continue
        drop.append(key)
    for key in drop:
        _MEMORY.pop(key, None)
    return len(drop)


def forget_clocks(clocks: Sequence[str]) -> int:
    """丢掉这些钟的全部进程内立方，其它钟留着。"""
    clock_keys: set = set()
    for raw in clocks or ():
        key = _safe_clock(str(raw or ""))
        if key in {"0930", "930"}:
            key = "open"
        if key:
            clock_keys.add(key)
    if not clock_keys:
        return 0
    drop = [key for key in list(_MEMORY) if key.split("|", 2)[1] in clock_keys]
    for key in drop:
        _MEMORY.pop(key, None)
    return len(drop)


def build_or_load(
    date: str,
    code_feats: Mapping[str, Mapping[str, Any]],
    *,
    names: Optional[Sequence[str]] = None,
    clock: str = "open",
    slim: Optional[Dict[str, Any]] = None,
    persist: bool = True,
    universe_codes: Optional[Sequence[str]] = None,
    replace: bool = False,
) -> Optional[DayCube]:
    """已有立方则直接返回。``replace=True`` 时用这次的特征盖掉旧文件。

    覆盖写盘失败则返回 ``None``，内存里仍留着旧立方，避免报告写成成功。
    """
    codes = [str(c).strip() for c in (code_feats or {}).keys() if str(c or "").strip()]
    lookup = _universe_code_list(universe_codes) or codes
    if not replace:
        hit = load_day_cube(date, lookup, clock=clock)
        if hit is not None:
            return hit
    cube = build_day_cube(
        date,
        code_feats,
        names=names,
        clock=clock,
        slim=slim,
        universe_codes=lookup,
    )
    if cube is None:
        return None
    if persist:
        if not save_day_cube(cube):
            if replace:
                logger.warning(
                    "day cube replace save failed date=%s clock=%s",
                    str(date)[:10],
                    clock,
                )
                return None
        return cube
    remember(cube)
    return cube


def _open_panel_drops_tc(clock: str, names: Sequence[str]) -> bool:
    """开盘面板没有 τc 列时，不能拿它盖掉已经落盘的 open 立方。"""
    clk = str(clock or "open").strip().lower()
    if clk in ("09:30", "0930"):
        clk = "open"
    if clk != "open":
        return False
    try:
        from core.research.materialize.horizon_names import (
            names_cover_horizon,
            open_tc_required_names,
        )
    except Exception:  # noqa: BLE001
        return False
    return not names_cover_horizon(
        list(names), min_frac=1.0, need=open_tc_required_names()
    )


def _active_cube_universes() -> List[List[str]]:
    """当前仍会读的截面名单：FEATURE_SET / 观察池 / 拟合池。"""
    out: List[List[str]] = []
    seen: set = set()

    def _take(raw: Sequence[str]) -> None:
        listed = _universe_code_list(raw)
        if len(listed) < 2:
            return
        key = universe_hash(listed)
        if key in seen:
            return
        seen.add(key)
        out.append(listed)

    try:
        from core.research.materialize.coverage import read_cube_codes

        _take(read_cube_codes())
    except Exception:  # noqa: BLE001
        logger.debug("active cube universe read_cube_codes failed", exc_info=True)
    try:
        from core.universe.feature_sets import materialize_universes

        for _name, lst in materialize_universes(fetch=False):
            _take(lst)
    except Exception:  # noqa: BLE001
        logger.debug("active cube universe feature sets failed", exc_info=True)
    return out


def _resolve_panel_universe(
    universe_codes: Optional[Sequence[str]],
    row_codes: Sequence[str],
) -> List[str]:
    """目录键：完整请求名单优先；「只等于面板行」的子集升到当前截面。

    未传名单时，若面板行落在 ``read_cube_codes`` / FEATURE_SET 内，用那份截面。
    这样缺行日不会再按 297 只另开哈希。
    """
    listed = _universe_code_list(universe_codes)
    rows = _universe_code_list(row_codes)
    row_set = set(rows)
    actives = _active_cube_universes()
    primary = actives[0] if actives else []
    primary_set = set(primary)
    if listed:
        listed_set = set(listed)
        # 调用方若把「有行代码」当成宇宙，升到当前截面。
        if (
            primary_set
            and listed_set == row_set
            and listed_set < primary_set
            and listed_set <= primary_set
        ):
            return primary
        return listed
    if primary_set and row_set and row_set <= primary_set:
        return primary
    for active in actives[1:]:
        if row_set and row_set <= set(active):
            return active
    return rows


def _thin_open_day_occupied(
    day: str,
    *,
    clock: str,
    probe: Sequence[str],
    row_codes: Sequence[str],
) -> bool:
    """薄开盘面板：任一相关正式宇宙已有该日 open，就视为占用。"""
    row_set = set(_universe_code_list(row_codes))
    candidates: List[Sequence[str]] = []
    if probe:
        candidates.append(probe)
    candidates.extend(_active_cube_universes())
    seen: set = set()
    for univ in candidates:
        listed = _universe_code_list(univ)
        if len(listed) < 2:
            continue
        key = universe_hash(listed)
        if key in seen:
            continue
        seen.add(key)
        if row_set and not row_set <= set(listed):
            continue
        if day_cube_status(day, listed, clock=clock) != "miss":
            return True
    return False


def cubes_from_stacked_panel(
    dates: Sequence[str],
    codes: Sequence[str],
    X: np.ndarray,
    names: Sequence[str],
    *,
    clock: str = "open",
    persist: bool = True,
    universe_codes: Optional[Sequence[str]] = None,
) -> Dict[str, DayCube]:
    """训练堆叠面板 → 按日 DayCube（codes 与行一一对应）。

    ``universe_codes`` 是目录键。传入时按这份完整名单哈希，也按它判断当天是否已有立方。
    某一天少几行只少矩阵里的代码，不另开目录。未传时：当日行若落在当前截面内，
    用当前截面；否则退回当天矩阵里的代码。

    oo 面板只有 ``z_oo_*`` / ``raw_aoo_*``。已有 open 立方（哪怕是薄的）不再被它覆盖，
    否则 Arm·T 截面 z 会缺 ``z_τc_*``。当天还没有立方时仍可落盘。
    薄开盘立方还会检查其它正式宇宙：目标日已在沪深300 / 1600 等键下，就不另开子集目录。
    """
    date_list = [str(d)[:10] for d in dates]
    code_list = [str(c).strip() for c in codes]
    x_arr = np.asarray(X, dtype=np.float64)
    name_list = [str(n) for n in names]
    out: Dict[str, DayCube] = {}
    if x_arr.ndim != 2 or len(date_list) != x_arr.shape[0] or len(code_list) != x_arr.shape[0]:
        return out
    drop_tc = _open_panel_drops_tc(clock, name_list)
    lookup = _resolve_panel_universe(universe_codes, code_list)
    buckets: Dict[str, List[int]] = {}
    for i, d in enumerate(date_list):
        buckets.setdefault(d, []).append(i)
    skipped_existing = 0
    for day, idxs in buckets.items():
        sub_codes = [code_list[i] for i in idxs]
        sub_X = x_arr[np.asarray(idxs, dtype=np.int64)]
        day_lookup = lookup or _universe_code_list(sub_codes)
        cube = build_aligned_cube(
            day,
            sub_codes,
            sub_X,
            name_list,
            clock=clock,
            universe_codes=day_lookup or None,
        )
        if cube is None:
            continue
        if persist:
            if drop_tc and _thin_open_day_occupied(
                day, clock=clock, probe=day_lookup, row_codes=sub_codes
            ):
                skipped_existing += 1
                continue
            save_day_cube(cube)
        else:
            remember(cube)
        out[day] = cube
    if skipped_existing:
        logger.info(
            "stacked panel skipped %s open days with existing cube uh=%s",
            skipped_existing,
            universe_hash(lookup) if lookup else "day",
        )
    return out


def apply_cube_z_to_dicts(
    rows: Sequence[Mapping[str, Any]],
    codes: Sequence[str],
    cube: DayCube,
) -> List[dict]:
    """用 cube μ/σ 对特征 dict 列表做 z（与行 codes 对齐）。

    必须从冻结的 raw 快照读值：裸名↔canon 会双写，
    ``mirror_z_alias_value`` 写回一侧后若再按另一侧键用已更新的 src 算 z，
    会把 z 再套一层 μ/σ（tip 里 z≈−6~−7 的典型来源）。
    """
    out: List[dict] = []
    name_set = set(cube.names)
    mu_map = {n: float(cube.z_mean[j]) for j, n in enumerate(cube.names)}
    sd_map = {n: float(cube.z_std[j]) for j, n in enumerate(cube.names)}
    for row in rows:
        src = dict(row) if isinstance(row, Mapping) else {}
        # 冻结 raw：避免 mirror 裸名↔canon 后二次 (z−μ)/σ
        raw_snap = dict(src)
        # codes 仅对齐调用方行序；即使不在 cube.codes 仍用当日 μ/σ
        for name in list(raw_snap.keys()):
            if name not in name_set:
                continue
            v = raw_snap.get(name)
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fv):
                continue
            mu = mu_map.get(name)
            sd = sd_map.get(name)
            if mu is None or (not math.isfinite(mu)):
                zval = 0.0
            elif sd is None or (not math.isfinite(sd)) or sd < 1e-12:
                zval = 0.0
            else:
                zval = (fv - mu) / sd
            try:
                from core.research.feature_standardize import mirror_z_alias_value

                mirror_z_alias_value(src, name, zval)
            except Exception:  # noqa: BLE001
                src[name] = zval
        out.append(src)
    return out


def load_tau_pool_day(
    date: str,
    codes: Sequence[str],
    *,
    clock: str = "open",
) -> Optional[Dict[str, Any]]:
    cube = load_day_cube(date, codes, clock=clock)
    if cube is None:
        return None
    pool = cube.to_tau_pool_day()
    return pool or None
