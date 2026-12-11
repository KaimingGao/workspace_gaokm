"""简单内存任务进度（Web 轮询用）+ 多槽 JobRegistry；paper 槽可落盘抗 reload。"""

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from core.io_atomic import atomic_write_json


def _pid_alive(pid: Any) -> bool:
    """任务所属进程是否还在。死进程留下的 running 不能再占槽。"""
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    try:
        os.kill(pid_i, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _job_log_pin(line: str) -> bool:
    """链式阶段标记：截断时优先保住，避免「预训练没跑」的错觉。"""
    s = str(line or "").strip()
    if not s:
        return False
    if s.startswith("===="):
        return True
    if "大池预训练完成" in s or "预训练完成" == s:
        return True
    if s.startswith("HorizonT finetune") or s.startswith("ArmT finetune"):
        return True
    if s.startswith("transformer init=pretrain"):
        return True
    return False


def _trim_job_log_rows(rows: List[str], *, keep: int = 400, hard_cap: int = 520) -> List[str]:
    """保留最近 ``keep`` 行，并把将被裁掉的阶段横幅钉在前面。"""
    if len(rows) <= keep:
        return rows
    head = rows[:-keep]
    tail = rows[-keep:]
    pinned = [r for r in head if _job_log_pin(r)]
    # 去重保序：已在 tail 的钉不再前置
    tail_set = set(tail)
    pinned = [r for r in pinned if r not in tail_set]
    out = pinned + tail
    if len(out) > hard_cap:
        # 硬顶：仍优先保住钉
        pins = [r for r in out if _job_log_pin(r)]
        rest = [r for r in out if not _job_log_pin(r)]
        budget = max(0, hard_cap - len(pins))
        out = pins + rest[-budget:]
    return out


_SLOT_STALE_POLICY: Dict[str, Dict[str, Any]] = {
    # 对话：多轮 tool + 联网 LLM 常 >5min；轮询走 /api/jobs/chat 也会 reclaim
    "chat": {
        "stale_sec": 1200.0,
        "stuck_start_sec": 600.0,
        "label": "对话任务",
    },
    "bars-refresh": {
        "stale_sec": 480.0,
        "stuck_start_sec": 420.0,
        "label": "日线更新",
    },
    "minute-refresh": {
        "stale_sec": 900.0,
        "stuck_start_sec": 600.0,
        "label": "分钟线预热",
    },
    # 满池 800 只建面板 + LightGBM 常 >15min；stuck_start 过短会误杀。
    # stale_sec：心跳停了才按 updated_at 回收；须 ≥ stuck_start。
    "t30-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "ŷ_τ30 拟合",
    },
    "t45-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "ŷ_τ45 拟合",
    },
    "t60-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "ŷ_τ60 拟合",
    },
    "t75-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "ŷ_τ75 拟合",
    },
    "t90-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "ŷ_τ90 拟合",
    },
    "tau-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        # 拉日线阶段 current 常为 0；进度靠 message/心跳，勿按零进展误杀
        "allow_zero_progress": True,
        "label": "ŷ_τc 拟合",
    },
    "oo-lgb": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "allow_zero_progress": True,
        "label": "ŷ_oo 拟合",
    },
    "oo-rank": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "allow_zero_progress": True,
        "label": "ŷ_oo_rank 拟合",
    },
    "tc-rank": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "allow_zero_progress": True,
        "label": "ŷ_τc_rank 拟合",
    },
    "t0-backtest": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "做 T 回测",
    },
    "portfolio-backtest": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        "label": "调仓回测",
    },
    "paper": {
        "stale_sec": 600.0,
        "stuck_start_sec": 300.0,
        "label": "纸面任务",
    },
    # 满池 L1 write + L2 DayCube：常 >10min；缺策略时走默认 300s，
    # 且 warmup 曾报 current=0 → zero_progress_stuck 误杀（「预热 Feature Lake」）。
    "materialize-l1l2": {
        "stale_sec": 5400.0,
        "stuck_start_sec": 5400.0,
        # L1 宏步 current 常钉在 0（子进度只改 message）；勿按零进展误杀
        "allow_zero_progress": True,
        "label": "物化",
    },
    # 滚动回测：单折重训四头仍可能较久、无 current 递增
    "roll-gate": {
        "stale_sec": 7200.0,
        "stuck_start_sec": 7200.0,
        "allow_zero_progress": True,
        "label": "滚动回测",
    },
}

# Horizon·T：链式「预训练→微调」。预训练常 ~13min 且 current 不递增，进入
# 微调「建面板 0/N」时 current 归零；若按 started_at 判零进展会立刻误杀。
for _ht_head in ("t30", "t45", "t60", "t75", "t90"):
    _SLOT_STALE_POLICY[f"yhat-ht-{_ht_head}"] = {
        "stale_sec": 7200.0,
        "stuck_start_sec": 7200.0,
        "allow_zero_progress": True,
        "label": f"ŷ_τ{_ht_head[1:]} ·T 拟合",
    }

_DEFAULT_STALE_POLICY = {
    "stale_sec": 300.0,
    "stuck_start_sec": 240.0,
    "label": "任务",
}
_TERMINAL_JOB_STATUS = frozenset(
    {"done", "failed", "error", "success", "finished"}
)
_MATERIALIZE_KINDS = frozenset(
    {"materialize_open", "materialize_tau", "materialize_l1l2"}
)
# 日线/分钟状态条会回放非 idle Job；重启中断勿长期挂 FAIL，直接回 idle 让用户重点更新。
_REFRESH_SLOTS_CLEAR_ON_RESTART = frozenset({"bars-refresh", "minute-refresh"})
_RESTART_INTERRUPT_ERR = "任务因服务重启中断，请重试"


def slim_materialize_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """物化终态留给状态条：track / 模式位 / L2 计数。丢掉 by_family 等大明细。"""
    track = result.get("track") if isinstance(result.get("track"), dict) else None
    l1 = result.get("l1") if isinstance(result.get("l1"), dict) else {}
    l1tau = (
        result.get("l1_tau_grid")
        if isinstance(result.get("l1_tau_grid"), dict)
        else {}
    )
    l2 = result.get("l2") if isinstance(result.get("l2"), dict) else {}
    by_clock = l2.get("by_clock") if isinstance(l2.get("by_clock"), dict) else {}
    by_clock_slim: Dict[str, Any] = {}
    for clk, row in by_clock.items():
        if not isinstance(row, dict):
            continue
        by_clock_slim[str(clk)] = {
            k: row[k]
            for k in ("ok", "cubes_hit", "cubes_built", "days", "error")
            if k in row
        }
    l1_slim = None
    if l1:
        l1_slim = {k: l1[k] for k in ("ok", "elapsed_s", "error") if k in l1}
    l1tau_slim = None
    if l1tau:
        l1tau_slim = {
            k: l1tau[k]
            for k in ("ok", "elapsed_s", "clocks", "clocks_ok", "error")
            if k in l1tau
        }
    l2_slim = None
    if l2:
        l2_slim = {
            k: l2[k]
            for k in ("ok", "elapsed_s", "minute_span", "minute_days", "error")
            if k in l2
        }
        if by_clock_slim:
            l2_slim["by_clock"] = by_clock_slim
        tails = l2.get("open_tails")
        if isinstance(tails, list) and tails:
            l2_slim["open_tails"] = [
                {
                    "name": str(row.get("name") or ""),
                    "open_end": str(row.get("open_end") or ""),
                    "missing_n": int(row.get("missing_n") or 0),
                    "missing": [
                        str(day)[:10]
                        for day in (row.get("missing") or [])
                        if len(str(day or "")[:10]) >= 10
                    ][:8],
                }
                for row in tails
                if isinstance(row, dict)
            ]
    return {
        "success": result.get("success"),
        "ok": bool(result.get("ok", result.get("success"))),
        "persisted_truncated": True,
        "task": result.get("task") or "materialize_l1l2",
        "do_l1": result.get("do_l1"),
        "do_l1_tau_grid": result.get("do_l1_tau_grid"),
        "do_l2": result.get("do_l2"),
        "schema": result.get("schema"),
        "elapsed_s": result.get("elapsed_s"),
        "track": track,
        "l1": l1_slim,
        "l1_tau_grid": l1tau_slim,
        "l2": l2_slim,
        "error": result.get("error"),
    }


_MINUTE_WARMUP_KEYS = (
    "ok",
    "mode",
    "kind",
    "warmed",
    "total",
    "skipped_today",
    "skipped_aligned",
    "skipped_ready",
    "topped",
    "bootstrapped",
    "timed_out",
    "error",
)
_BARS_REFRESH_KEYS = (
    "ok",
    "mode",
    "kind",
    "force_latest",
    "full_window",
    "note",
    "remote_count",
    "total",
    "cache_count",
    "gap_count",
    "failed_count",
    "error",
)
_BARS_DIFF_KEYS = (
    "headline",
    "price_count",
    "volume_count",
    "tail_count",
    "unchanged_count",
    "compared",
)


def slim_minute_refresh_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """分钟终态留给完成条：模式 + 跳过/补拉计数。丢掉 status 覆盖明细。"""
    mw = (
        result.get("minute_warmup")
        if isinstance(result.get("minute_warmup"), dict)
        else {}
    )
    mw_slim = {k: mw[k] for k in _MINUTE_WARMUP_KEYS if k in mw}
    return {
        "success": result.get("success"),
        "ok": bool(result.get("success")),
        "task": result.get("task") or "minute_refresh",
        "mode": result.get("mode") or mw.get("mode"),
        "watching_limit": result.get("watching_limit"),
        "universe_count": result.get("universe_count"),
        "period": result.get("period"),
        "minute_warmup": mw_slim or None,
        "error": result.get("error"),
    }


def slim_bars_refresh_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """日线终态留给完成条：模式 + 缺口/已齐/差异计数。丢掉逐票明细。"""
    br = (
        result.get("bars_refresh")
        if isinstance(result.get("bars_refresh"), dict)
        else {}
    )
    br_slim = {k: br[k] for k in _BARS_REFRESH_KEYS if k in br}
    diff = br.get("diff") if isinstance(br.get("diff"), dict) else None
    if diff:
        br_slim["diff"] = {k: diff[k] for k in _BARS_DIFF_KEYS if k in diff}
    return {
        "success": result.get("success"),
        "ok": bool(result.get("success")),
        "task": result.get("task") or "bars_refresh",
        "mode": result.get("mode") or br.get("mode"),
        "watching_limit": result.get("watching_limit"),
        "universe_count": result.get("universe_count"),
        "lookback": result.get("lookback"),
        "bars_refresh": br_slim or None,
        "error": result.get("error"),
    }


def materialize_progress_job(job: Dict[str, Any]) -> Dict[str, Any]:
    """``progress=1``：终态留物化摘要，进行中仍丢掉大 result。"""
    out = dict(job)
    res = out.get("result")
    st = str(out.get("status") or "").lower()
    if isinstance(res, dict) and st in _TERMINAL_JOB_STATUS:
        out["result"] = slim_materialize_result(res)
    elif res is not None:
        out["result"] = None
        out["result_omitted"] = True
    return out


def refresh_progress_job(job: Dict[str, Any], slot_name: str) -> Dict[str, Any]:
    """``progress=1``：日线/分钟终态留完成条摘要，进行中仍丢掉大 result。

    轮询若把 result 整段置空，前端看不到 mode，增量完成会被标成「强更完成」。
    """
    out = dict(job)
    res = out.get("result")
    st = str(out.get("status") or "").lower()
    if isinstance(res, dict) and st in _TERMINAL_JOB_STATUS:
        if slot_name == "minute-refresh":
            out["result"] = slim_minute_refresh_result(res)
        elif slot_name == "bars-refresh":
            out["result"] = slim_bars_refresh_result(res)
        else:
            out["result"] = None
            out["result_omitted"] = True
        return out
    if res is not None:
        out["result"] = None
        out["result_omitted"] = True
    return out


class JobProgress:
    def __init__(
        self,
        *,
        name: str = "default",
        persist_path: Optional[str] = None,
    ) -> None:
        self.name = name
        self._persist_path = persist_path
        self._lock = threading.Lock()
        self._job: Dict[str, Any] = self._idle()
        # 日线 / 分钟物化共用一槽：被挤掉的终态留在这里，刷新后各自恢复。
        self._last_terminal: Dict[str, Dict[str, Any]] = {}
        if persist_path:
            self._load()

    @staticmethod
    def _idle() -> Dict[str, Any]:
        return {
            "id": None,
            "name": None,
            "kind": None,
            "status": "idle",
            "current": 0,
            "total": 0,
            "pct": 0,
            "message": "",
            "error": None,
            "result": None,
            "cancel_requested": False,
            "started_at": None,
            "updated_at": None,
            "owner_pid": None,
        }

    def _load(self) -> None:
        path = self._persist_path
        if not path or not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            job = self._idle()
            for k in job:
                if k in data:
                    job[k] = data[k]
            # 只打断已经死掉的属主。活进程（含本进程再挂一块槽）仍在写，
            # 这里标失败会和它的下一次落盘对打。没有进程号的旧文件无法证明还活着。
            owner = job.get("owner_pid")
            owner_alive = owner not in (None, "", 0) and _pid_alive(owner)
            interrupted = job.get("status") == "running" and not owner_alive
            stale_restart_fail = (
                self.name in _REFRESH_SLOTS_CLEAR_ON_RESTART
                and str(job.get("status") or "") == "failed"
                and _RESTART_INTERRUPT_ERR in str(job.get("error") or "")
            )
            self._job = job
            last = data.get("last_terminal")
            if isinstance(last, dict):
                restored: Dict[str, Dict[str, Any]] = {}
                for key, snap in last.items():
                    if isinstance(snap, dict) and snap.get("kind"):
                        restored[str(key)] = snap
                self._last_terminal = restored
            if interrupted and self.name in _REFRESH_SLOTS_CLEAR_ON_RESTART:
                # 日线/分钟：回 idle，避免状态条永久「更新失败 · 请重试」
                self._clear_to_idle_unlocked()
            elif interrupted:
                self._mark_interrupted_unlocked(_RESTART_INTERRUPT_ERR)
            elif stale_restart_fail:
                self._clear_to_idle_unlocked()
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass

    def _save_unlocked(self) -> None:
        path = self._persist_path
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            payload = dict(self._job)
            # 结果可能很大；落盘保留摘要字段，完整 result 仍在内存供同进程轮询
            result = payload.get("result")
            if isinstance(result, dict):
                try:
                    result_bytes = len(json.dumps(result, default=str))
                except (TypeError, ValueError):
                    result_bytes = 0
                if result_bytes > 80_000:
                    slot_name = str(self.name or "")
                    if slot_name == "t0-backtest":
                        payload["result"] = {
                            "success": result.get("success"),
                            "ok": result.get("success"),
                            "persisted_truncated": True,
                            "task": result.get("task") or "t0_backtest",
                            "ok_count": result.get("ok_count"),
                            "t0_pnl_total": result.get("t0_pnl_total"),
                        }
                    elif slot_name == "portfolio-backtest":
                        metrics = (
                            result.get("metrics")
                            if isinstance(result.get("metrics"), dict)
                            else {}
                        )
                        payload["result"] = {
                            "success": result.get("success"),
                            "ok": result.get("success"),
                            "persisted_truncated": True,
                            "task": result.get("task") or "portfolio_backtest",
                            "trade_count": metrics.get("trade_count")
                            or result.get("trade_count"),
                            "error": result.get("error"),
                            "error_code": result.get("error_code"),
                            "hint": result.get("hint"),
                        }
                    elif slot_name in (
                        "t30-lgb",
                        "t45-lgb",
                        "t60-lgb",
                        "t75-lgb",
                        "t90-lgb",
                        "tau-lgb",
                        "oo-lgb",
                        "oo-rank",
                        "tc-rank",
                    ):
                        # ŷ_* 大报告：勿裁成调仓 stub；oo/rank 同族落盘摘要
                        oos = (
                            result.get("oos")
                            if isinstance(result.get("oos"), dict)
                            else {}
                        )
                        oos_slim = {
                            k: oos[k]
                            for k in (
                                "auc",
                                "brier",
                                "acc_at_50",
                                "hit_rate",
                                "precision_at_50",
                                "recall_at_50",
                                "pred_up_rate",
                                "gate_lift",
                                "gate_mean_y",
                                "ndcg",
                                "spearman",
                                "n_test",
                                "n_test_days",
                                "n_train_days",
                                "holdout_trading_days",
                            )
                            if k in oos
                        }
                        payload["result"] = {
                            "success": result.get("success"),
                            "ok": bool(result.get("success")),
                            "persisted_truncated": True,
                            "task": result.get("task") or slot_name.replace("-", "_"),
                            "schema": result.get("schema"),
                            "recommended_backend": result.get("recommended_backend")
                            or result.get("backend"),
                            "oos": oos_slim or None,
                            "error": result.get("error"),
                            "watching_limit": result.get("watching_limit"),
                            "minute_codes_hit": result.get("minute_codes_hit"),
                            "fitted_at": result.get("fitted_at"),
                        }
                    elif slot_name == "minute-refresh":
                        # 丢弃庞大 status；保留 minute_warmup 摘要供 UI 完成态
                        slim = slim_minute_refresh_result(result)
                        slim["persisted_truncated"] = True
                        payload["result"] = slim
                    elif slot_name == "bars-refresh":
                        slim = slim_bars_refresh_result(result)
                        slim["persisted_truncated"] = True
                        payload["result"] = slim
                    elif slot_name == "materialize-l1l2":
                        # 刷新后状态条要 track / 模式位；丢弃庞大 by_family 明细
                        payload["result"] = slim_materialize_result(result)
                    elif slot_name == "chat":
                        reply = str(result.get("reply") or "")
                        if len(reply) > 2000:
                            reply = reply[:2000] + "…"
                        arts = result.get("artifacts")
                        payload["result"] = {
                            "ok": result.get("ok", True),
                            "persisted_truncated": True,
                            "reply": reply,
                            "session_id": result.get("session_id"),
                            "primary_tab": result.get("primary_tab"),
                            "artifacts_count": len(arts)
                            if isinstance(arts, list)
                            else 0,
                        }
                    elif slot_name == "paper":
                        payload["result"] = {
                            "ok": result.get("ok", True),
                            "persisted_truncated": True,
                            "observation_pool_count": result.get(
                                "observation_pool_count"
                            ),
                            "new_trades": result.get("new_trades")
                            or result.get("buy_trades"),
                            "sell_trades": result.get("sell_trades"),
                            "cash_impact": result.get("cash_impact"),
                            "risk_gate": result.get("risk_gate"),
                            "ops_report": result.get("ops_report"),
                            "rebalance_report": (
                                result.get("rebalance_report") or []
                            )[:30],
                        }
                    else:
                        payload["result"] = {
                            "success": result.get("success"),
                            "ok": result.get("ok", result.get("success")),
                            "persisted_truncated": True,
                            "task": result.get("task")
                            or slot_name.replace("-", "_"),
                            "error": result.get("error"),
                        }
            if self.name == "materialize-l1l2" and self._last_terminal:
                payload["last_terminal"] = {
                    k: dict(v) for k, v in self._last_terminal.items()
                }
            atomic_write_json(path, payload)
        except OSError:
            logger.warning("job persist failed path=%s", path, exc_info=True)

    def _archive_outgoing_unlocked(self) -> None:
        """开新任务前，把刚结束的日线/分钟物化终态按 kind 留下。"""
        if self.name != "materialize-l1l2":
            return
        job = self._job
        kind = str(job.get("kind") or "")
        st = str(job.get("status") or "").lower()
        if kind not in _MATERIALIZE_KINDS or st not in _TERMINAL_JOB_STATUS:
            return
        snap: Dict[str, Any] = {
            "id": job.get("id"),
            "name": job.get("name") or self.name,
            "kind": kind,
            "status": job.get("status"),
            "current": job.get("current"),
            "total": job.get("total"),
            "pct": job.get("pct"),
            "message": job.get("message"),
            "error": job.get("error"),
            "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"),
        }
        result = job.get("result")
        if isinstance(result, dict):
            snap["result"] = slim_materialize_result(result)
        self._last_terminal[kind] = snap

    def last_terminal_public(self) -> Dict[str, Any]:
        with self._lock:
            return {k: dict(v) for k, v in self._last_terminal.items()}

    def get(self) -> Dict[str, Any]:
        with self._lock:
            out = dict(self._job)
            out["slot"] = self.name
            policy = _SLOT_STALE_POLICY.get(self.name, _DEFAULT_STALE_POLICY)
            out["stale_policy"] = {
                "stale_sec": float(policy["stale_sec"]),
                "stuck_start_sec": float(policy["stuck_start_sec"]),
                "allow_zero_progress": bool(policy.get("allow_zero_progress")),
                "label": str(policy.get("label") or "任务"),
            }
            out["persisted"] = bool(self._persist_path)
            return out

    def policy(self) -> Dict[str, Any]:
        p = _SLOT_STALE_POLICY.get(self.name, _DEFAULT_STALE_POLICY)
        return {
            "slot": self.name,
            "stale_sec": float(p["stale_sec"]),
            "stuck_start_sec": float(p["stuck_start_sec"]),
            "allow_zero_progress": bool(p.get("allow_zero_progress")),
            "label": str(p.get("label") or "任务"),
            "persisted": bool(self._persist_path),
        }

    def start(
        self,
        *,
        kind: str,
        total: int = 0,
        message: str = "",
        params: Optional[Dict[str, Any]] = None,
    ) -> str:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._archive_outgoing_unlocked()
            self._job = {
                "id": job_id,
                "name": self.name,
                "kind": kind,
                "status": "running",
                "current": 0,
                "total": max(0, int(total)),
                "pct": 0,
                "message": message or "启动中…",
                "error": None,
                "result": None,
                "cancel_requested": False,
                "started_at": now,
                "updated_at": now,
                "owner_pid": os.getpid(),
            }
            if isinstance(params, dict) and params:
                self._job["params"] = dict(params)
            self._save_unlocked()
        return job_id

    def try_start(
        self,
        *,
        kind: str,
        total: int = 0,
        message: str = "",
        params: Optional[Dict[str, Any]] = None,
    ) -> tuple[Optional[str], Dict[str, Any]]:
        """原子：仅 idle/非 running 时开槽。成功 ``(job_id, snap)``，冲突 ``(None, running_snap)``。"""
        now = time.time()
        with self._lock:
            if self._job.get("status") == "running":
                return None, dict(self._job)
            self._archive_outgoing_unlocked()
            job_id = uuid.uuid4().hex[:12]
            self._job = {
                "id": job_id,
                "name": self.name,
                "kind": kind,
                "status": "running",
                "current": 0,
                "total": max(0, int(total)),
                "pct": 0,
                "message": message or "启动中…",
                "error": None,
                "result": None,
                "cancel_requested": False,
                "started_at": now,
                "updated_at": now,
                "owner_pid": os.getpid(),
            }
            if isinstance(params, dict) and params:
                self._job["params"] = dict(params)
            self._save_unlocked()
            return job_id, dict(self._job)

    def update(
        self,
        *,
        current: Optional[int] = None,
        total: Optional[int] = None,
        message: Optional[str] = None,
        pct: Optional[float] = None,
        job_id: Optional[str] = None,
        log_line: Optional[str] = None,
    ) -> None:
        with self._lock:
            if job_id is not None and self._job.get("id") != job_id:
                return
            if self._job.get("status") != "running":
                return
            if current is not None:
                self._job["current"] = int(current)
            if total is not None:
                self._job["total"] = max(0, int(total))
            if message is not None:
                self._job["message"] = message
            if log_line is not None:
                text = str(log_line).strip()
                if text:
                    prev = str(self._job.get("log_tail") or "")
                    rows = prev.split("\n") if prev else []
                    if not rows or rows[-1] != text:
                        rows.append(text)
                        # 尾部保留；链式阶段横幅（==== / 预训练完成 / init=pretrain）不挤掉
                        rows = _trim_job_log_rows(rows)
                        self._job["log_tail"] = "\n".join(rows)
            tot = int(self._job.get("total") or 0)
            cur = int(self._job.get("current") or 0)
            if pct is not None:
                self._job["pct"] = max(0.0, min(100.0, float(pct)))
            elif tot > 0:
                self._job["pct"] = round(100.0 * cur / tot, 1)
            self._job["updated_at"] = time.time()
            self._save_unlocked()

    def touch(self, *, job_id: Optional[str] = None) -> bool:
        """仅刷新 updated_at（心跳），不改 message/进度。"""
        with self._lock:
            if job_id is not None and self._job.get("id") != job_id:
                return False
            if self._job.get("status") != "running":
                return False
            self._job["updated_at"] = time.time()
            self._save_unlocked()
            return True

    def finish(
        self,
        *,
        result: Optional[dict] = None,
        error: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> bool:
        """结束任务。``job_id`` 不匹配时忽略（防孤儿 worker 覆盖新任务）。"""
        with self._lock:
            if job_id is not None and self._job.get("id") != job_id:
                return False
            self._job["status"] = "failed" if error else "done"
            self._job["error"] = error
            # Starlette JSONResponse allow_nan=False；OLS 指标常含 ±inf/NaN
            if isinstance(result, dict):
                try:
                    from core.signal.score_display import json_safe

                    result = json_safe(result)
                except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
                    pass
            self._job["result"] = result
            if not error:
                self._job["pct"] = 100.0
                if self._job.get("total"):
                    self._job["current"] = self._job["total"]
                self._job["message"] = self._job.get("message") or "完成"
            self._job["updated_at"] = time.time()
            self._save_unlocked()
            return True

    def is_running(self) -> bool:
        with self._lock:
            return self._job.get("status") == "running"

    def request_cancel(self) -> bool:
        """协作取消：标记 cancel_requested；worker 需轮询 ``is_cancel_requested``。"""
        with self._lock:
            if self._job.get("status") != "running":
                return False
            self._job["cancel_requested"] = True
            self._job["message"] = self._job.get("message") or "取消中…"
            self._job["updated_at"] = time.time()
            self._save_unlocked()
            return True

    def force_fail(self, error: str = "已强制结束") -> bool:
        """立即标失败（卡住的 worker 仍可能在跑，但槽位可重新开跑）。"""
        with self._lock:
            if self._job.get("status") != "running":
                return False
            self._job["cancel_requested"] = True
            self._job["status"] = "failed"
            self._job["error"] = error or "已强制结束"
            self._job["message"] = "已中断"
            self._job["updated_at"] = time.time()
            self._save_unlocked()
            return True

    def reclaim_if_stale(
        self,
        *,
        stale_sec: Optional[float] = None,
        stuck_start_sec: Optional[float] = None,
    ) -> bool:
        """轮询路径：无进展过久则 force_fail，释放槽位。

        Limit=100 时起点阶段（合并宇宙/拉日线 0）可能数十秒无 done 递增，
        但 touch/心跳会刷新 updated_at；仅当 updated_at 本身过旧才回收。
        """
        policy = _SLOT_STALE_POLICY.get(self.name, _DEFAULT_STALE_POLICY)
        stale_sec = float(
            policy["stale_sec"] if stale_sec is None else stale_sec
        )
        stuck_start_sec = float(
            policy["stuck_start_sec"]
            if stuck_start_sec is None
            else stuck_start_sec
        )
        label = str(policy.get("label") or "任务")
        with self._lock:
            if self._job.get("status") != "running":
                return False
            owner = self._job.get("owner_pid")
            if owner not in (None, "", 0) and not _pid_alive(owner):
                if self.name in _REFRESH_SLOTS_CLEAR_ON_RESTART:
                    self._clear_to_idle_unlocked()
                else:
                    self._mark_interrupted_unlocked(_RESTART_INTERRUPT_ERR)
                return True
            ts = self._job.get("updated_at")
            try:
                stale = max(0.0, time.time() - float(ts))
            except (TypeError, ValueError):
                stale = stale_sec
            msg = str(self._job.get("message") or "")
            # 有计时/远端/心跳字样 → 长阈值；纯起点文案 → 稍短但仍 ≥4min（满池）
            heartbeating = (
                "远端" in msg
                or "拉指数" in msg
                or "心跳" in msg
                or "思考" in msg
                or "·" in msg
                or "s）" in msg
                or "s)" in msg
            )
            stuck_at_start = (not heartbeating) and (
                "拉日线 0/" in msg
                or msg.startswith("排队")
                or msg.startswith("启动")
                or msg.startswith("合并宇宙")
                or msg.startswith("回测入队")
            )
            threshold = stuck_start_sec if stuck_at_start else stale_sec
            # 心跳会刷 updated_at；进度长期 0 时改看 started_at，避免假活锁槽
            # allow_zero_progress：宏步钉 current（如物化 L1）时只按心跳 stale 回收
            cur = int(self._job.get("current") or 0)
            try:
                started_age = max(
                    0.0, time.time() - float(self._job.get("started_at") or 0.0)
                )
            except (TypeError, ValueError):
                started_age = stale
            allow_zp = bool(policy.get("allow_zero_progress"))
            zero_progress_stuck = (
                (not allow_zp) and cur <= 0 and started_age >= stuck_start_sec
            )
            if stale < threshold and not zero_progress_stuck:
                return False
            age_show = int(started_age if zero_progress_stuck else stale)
            self._mark_interrupted_unlocked(
                f"{label}无进展已 {age_show}s，已自动释放（{msg or 'running'}）"
            )
            return True

    def _mark_interrupted_unlocked(self, error: str) -> None:
        self._job["cancel_requested"] = True
        self._job["status"] = "failed"
        self._job["error"] = error or _RESTART_INTERRUPT_ERR
        self._job["message"] = "已中断"
        self._job["updated_at"] = time.time()
        self._save_unlocked()

    def _clear_to_idle_unlocked(self) -> None:
        """日线/分钟重启中断：回 idle（须已持锁）。"""
        self._job = self._idle()
        self._save_unlocked()

    def reset_idle(self) -> Dict[str, Any]:
        """清空槽位为 idle（清掉粘滞的 failed/done，供日线/分钟状态条恢复）。"""
        with self._lock:
            self._clear_to_idle_unlocked()
            return dict(self._job)

    def is_cancel_requested(self) -> bool:
        with self._lock:
            return bool(self._job.get("cancel_requested"))

    def lost_or_cancelled(self, job_id: str) -> bool:
        """槽已换主、已结束，或本槽被取消。同一把锁里看，避免旧线程漏停。"""
        with self._lock:
            if str(self._job.get("id") or "") != str(job_id or ""):
                return True
            if self._job.get("status") != "running":
                return True
            return bool(self._job.get("cancel_requested"))


class JobRegistry:
    """命名任务槽：paper / evals / schedule / generic。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: Dict[str, JobProgress] = {}

    def slot(self, name: str, *, persist_path: Optional[str] = None) -> JobProgress:
        key = (name or "default").strip() or "default"
        with self._lock:
            if key not in self._slots:
                self._slots[key] = JobProgress(name=key, persist_path=persist_path)
            return self._slots[key]

    def has(self, name: str) -> bool:
        key = (name or "").strip()
        if not key:
            return False
        with self._lock:
            return key in self._slots

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [s.get() for s in self._slots.values()]

    def get(self, name: str) -> Dict[str, Any]:
        return self.slot(name).get()

    def reclaim_all_stale(self) -> List[str]:
        """对已注册槽统一跑 reclaim；返回被回收的槽名。"""
        reclaimed: List[str] = []
        with self._lock:
            names = list(self._slots.keys())
        for name in names:
            slot = self.slot(name)
            if slot.reclaim_if_stale():
                reclaimed.append(name)
        return reclaimed

    def list_policies(self) -> List[Dict[str, Any]]:
        with self._lock:
            slots = list(self._slots.values())
        # 保证长任务槽出现在策略表（即便尚未 start）
        for name in (
            "paper",
            "chat",
            "t30-lgb",
            "t45-lgb",
            "t60-lgb",
            "t75-lgb",
            "t90-lgb",
            "yhat-ht-t30",
            "yhat-ht-t45",
            "yhat-ht-t60",
            "yhat-ht-t75",
            "yhat-ht-t90",
            "tau-lgb",
            "oo-lgb",
            "oo-rank",
            "tc-rank",
            "t0-backtest",
            "portfolio-backtest",
            "materialize-l1l2",
            "roll-gate",
        ):
            self.slot(name)
        with self._lock:
            slots = list(self._slots.values())
        return [s.policy() for s in slots]

# 全局注册表；paper / ols / chat 落盘抗 uvicorn reload
job_registry = JobRegistry()
try:
    from core.paths import (
        CHAT_JOB_PATH,
        BARS_REFRESH_JOB_PATH,
        MATERIALIZE_JOB_PATH,
        MINUTE_REFRESH_JOB_PATH,
        PAPER_JOB_PATH,
        T30_LGB_JOB_PATH,
        T45_LGB_JOB_PATH,
        T60_LGB_JOB_PATH,
        T75_LGB_JOB_PATH,
        T90_LGB_JOB_PATH,
        YHAT_HT_T30_JOB_PATH,
        YHAT_HT_T45_JOB_PATH,
        YHAT_HT_T60_JOB_PATH,
        YHAT_HT_T75_JOB_PATH,
        YHAT_HT_T90_JOB_PATH,
        TAU_LGB_JOB_PATH,
        OO_LGB_JOB_PATH,
        OO_RANK_JOB_PATH,
        TC_RANK_JOB_PATH,
        T0_BACKTEST_JOB_PATH,
        PORTFOLIO_BACKTEST_JOB_PATH,
        ROLL_GATE_JOB_PATH,
    )

    paper_job = job_registry.slot("paper", persist_path=PAPER_JOB_PATH)
    bars_refresh_job = job_registry.slot(
        "bars-refresh", persist_path=BARS_REFRESH_JOB_PATH
    )
    materialize_job = job_registry.slot(
        "materialize-l1l2", persist_path=MATERIALIZE_JOB_PATH
    )
    minute_refresh_job = job_registry.slot(
        "minute-refresh", persist_path=MINUTE_REFRESH_JOB_PATH
    )
    chat_job = job_registry.slot("chat", persist_path=CHAT_JOB_PATH)
    t30_lgb_job = job_registry.slot("t30-lgb", persist_path=T30_LGB_JOB_PATH)
    t45_lgb_job = job_registry.slot("t45-lgb", persist_path=T45_LGB_JOB_PATH)
    t60_lgb_job = job_registry.slot("t60-lgb", persist_path=T60_LGB_JOB_PATH)
    t75_lgb_job = job_registry.slot("t75-lgb", persist_path=T75_LGB_JOB_PATH)
    t90_lgb_job = job_registry.slot("t90-lgb", persist_path=T90_LGB_JOB_PATH)
    yhat_ht_t30_job = job_registry.slot(
        "yhat-ht-t30", persist_path=YHAT_HT_T30_JOB_PATH
    )
    yhat_ht_t45_job = job_registry.slot(
        "yhat-ht-t45", persist_path=YHAT_HT_T45_JOB_PATH
    )
    yhat_ht_t60_job = job_registry.slot(
        "yhat-ht-t60", persist_path=YHAT_HT_T60_JOB_PATH
    )
    yhat_ht_t75_job = job_registry.slot(
        "yhat-ht-t75", persist_path=YHAT_HT_T75_JOB_PATH
    )
    yhat_ht_t90_job = job_registry.slot(
        "yhat-ht-t90", persist_path=YHAT_HT_T90_JOB_PATH
    )
    tau_lgb_job = job_registry.slot("tau-lgb", persist_path=TAU_LGB_JOB_PATH)
    oo_lgb_job = job_registry.slot("oo-lgb", persist_path=OO_LGB_JOB_PATH)
    oo_rank_job = job_registry.slot("oo-rank", persist_path=OO_RANK_JOB_PATH)
    tc_rank_job = job_registry.slot("tc-rank", persist_path=TC_RANK_JOB_PATH)
    t0_backtest_job = job_registry.slot("t0-backtest", persist_path=T0_BACKTEST_JOB_PATH)
    portfolio_backtest_job = job_registry.slot(
        "portfolio-backtest", persist_path=PORTFOLIO_BACKTEST_JOB_PATH
    )
    roll_gate_job = job_registry.slot("roll-gate", persist_path=ROLL_GATE_JOB_PATH)
except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
    paper_job = job_registry.slot("paper")
    bars_refresh_job = job_registry.slot("bars-refresh")
    materialize_job = job_registry.slot("materialize-l1l2")
    minute_refresh_job = job_registry.slot("minute-refresh")
    chat_job = job_registry.slot("chat")
    t30_lgb_job = job_registry.slot("t30-lgb")
    t45_lgb_job = job_registry.slot("t45-lgb")
    t60_lgb_job = job_registry.slot("t60-lgb")
    t75_lgb_job = job_registry.slot("t75-lgb")
    t90_lgb_job = job_registry.slot("t90-lgb")
    yhat_ht_t30_job = job_registry.slot("yhat-ht-t30")
    yhat_ht_t45_job = job_registry.slot("yhat-ht-t45")
    yhat_ht_t60_job = job_registry.slot("yhat-ht-t60")
    yhat_ht_t75_job = job_registry.slot("yhat-ht-t75")
    yhat_ht_t90_job = job_registry.slot("yhat-ht-t90")
    tau_lgb_job = job_registry.slot("tau-lgb")
    oo_lgb_job = job_registry.slot("oo-lgb")
    oo_rank_job = job_registry.slot("oo-rank")
    tc_rank_job = job_registry.slot("tc-rank")
    t0_backtest_job = job_registry.slot("t0-backtest")
    portfolio_backtest_job = job_registry.slot("portfolio-backtest")
    roll_gate_job = job_registry.slot("roll-gate")


def public_refresh_job_snapshot(
    slot: JobProgress,
    *,
    result_summary_key: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """数据中心日线/分钟强更 Job 的公开快照（status API + Web 恢复进度）。

    返回非 idle 任务的轻量快照；done 时可带 ``result_summary``。
    """
    job = slot.get()
    if not isinstance(job, dict):
        return None
    status = str(job.get("status") or "idle")
    if status == "idle":
        return None
    snap: Dict[str, Any] = {
        "id": job.get("id"),
        "name": job.get("name"),
        "kind": job.get("kind"),
        "status": status,
        "current": job.get("current"),
        "total": job.get("total"),
        "pct": job.get("pct"),
        "message": job.get("message"),
        "error": job.get("error"),
        "started_at": job.get("started_at"),
        "updated_at": job.get("updated_at"),
    }
    if status == "done" and result_summary_key:
        res = job.get("result")
        if isinstance(res, dict) and isinstance(res.get(result_summary_key), dict):
            snap["result_summary"] = res[result_summary_key]
    return snap
