"""研究枢纽模型臂选择。

四头 ŷ_oo / τc / oo_rank / τc_rank：Arm·R / L / T（缺省 T）。
ŷ_τ30…90：Horizon·L（套槽）/ Horizon·T（工厂版本）（缺省 L，保持现网套槽）。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Mapping

from core.paths import LIVE_DIR

HEADS = ("oo", "tc", "oo_rank", "tc_rank")
HORIZON_HEADS = ("t30", "t45", "t60", "t75", "t90")
ALL_HEADS = HEADS + HORIZON_HEADS


def arms_path() -> str:
    return os.path.join(LIVE_DIR, "yhat_hub", "arms.json")


def normalize_arm(raw: Any, *, head: str = "") -> str:
    from core.research.yhat_tf_desk import normalize_factory

    h = str(head or "").strip().lower()
    fac = normalize_factory(raw)
    if h in HORIZON_HEADS:
        # Horizon 轴只有 L / T；HT 归一成 T
        if fac in ("HT", "T"):
            return "T"
        return "L"
    return fac if fac in ("R", "L", "T") else "T"


def _default_arm(head: str) -> str:
    return "L" if head in HORIZON_HEADS else "T"


def read_hub_arms() -> Dict[str, str]:
    raw: Any = {}
    path = arms_path()
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, json.JSONDecodeError):
            doc = {}
        if isinstance(doc, dict):
            nested = doc.get("arms")
            raw = nested if isinstance(nested, dict) else doc
    if not isinstance(raw, dict):
        raw = {}
    out: Dict[str, str] = {}
    for head in ALL_HEADS:
        if head in raw:
            out[head] = normalize_arm(raw.get(head), head=head)
        else:
            out[head] = _default_arm(head)
    return out


def write_hub_arms(incoming: Mapping[str, Any]) -> Dict[str, str]:
    cur = read_hub_arms()
    src: Any = incoming
    if isinstance(incoming, Mapping) and isinstance(incoming.get("arms"), Mapping):
        src = incoming.get("arms")
    if isinstance(src, Mapping):
        for head in ALL_HEADS:
            if head in src:
                cur[head] = normalize_arm(src.get(head), head=head)
    path = arms_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"arms": cur}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return cur


def horizon_arm(head: str) -> str:
    """ŷ_τ* 当前臂：L=套槽 · T=Horizon·T 工厂启用版本。"""
    h = str(head or "").strip().lower()
    if h not in HORIZON_HEADS:
        return "L"
    return read_hub_arms().get(h, "L")
