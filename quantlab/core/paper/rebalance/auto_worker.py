"""Web 内自动调仓后台 worker。

Live 窗跟 ``live_fill_clock``（启动时间，默认 09:30；可选 09:25），与回测 ``fill_clock`` 分立。
窗起点=启动时间本身：09:25 集合竞价定开后即可算 fuse / 挂开盘单；09:30 起连续竞价现价；
更晚要等对应 5m。过 10:00 不补跑。
≤09:30 的 ŷ_τc 走开盘 Z，不拉当天 5m（与回测成交钟 09:30 同口径）。
手动执行是 09:30 开盘预估分复现，不走此窗口、不写账。
开关与 last_run_session 持久化到 data/rebalance_auto_worker.json。

轮询：窗内 ``TICK_INTERVAL_SEC``=30s，窗外 ``IDLE_TICK_INTERVAL_SEC``=60s。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

WINDOW_AFTER = (9, 25)  # 缺配置 / 解析失败时的最早起点
WINDOW_UNTIL = (10, 0)
TICK_INTERVAL_SEC = 30.0
IDLE_TICK_INTERVAL_SEC = 60.0


def rebalance_fill_clock(paper: Optional[dict] = None) -> str:
    """Live 启动时间：读 ``live_fill_clock``，默认 09:30（可含 09:25）。

    不读回测 ``fill_clock``，避免 /replay 改钟拖动 live。
    """
    try:
        from core.backtest.paper_replay import LIVE_FILL_CLOCK, clamp_live_fill_clock
        from core.paper.rebalance.rank_lots import get_rank_lot_cfg

        cfg = get_rank_lot_cfg(paper)
        return clamp_live_fill_clock(cfg.get("live_fill_clock"), LIVE_FILL_CLOCK)
    except Exception:  # noqa: BLE001
        logger.debug("resolve live_fill_clock failed", exc_info=True)
        return "09:30"


def rebalance_window_after_hm(paper: Optional[dict] = None) -> Tuple[int, int]:
    """Live 窗起点＝启动时间（09:25–10:00，按所选钟点原样开窗）。"""
    clock = rebalance_fill_clock(paper)
    try:
        hh, mm = clock.split(":")
        return int(hh), int(mm)
    except (TypeError, ValueError):
        return WINDOW_AFTER


def rebalance_window_label(paper: Optional[dict] = None) -> str:
    hh, mm = rebalance_window_after_hm(paper)
    return f"{hh:02d}:{mm:02d}–10:00"


def _load_paper_for_clock() -> Optional[dict]:
    try:
        from core.paper import load_paper
        from core.paths import PAPER_PATH

        if not os.path.isfile(PAPER_PATH):
            return None
        return load_paper(PAPER_PATH)
    except Exception:  # noqa: BLE001
        logger.debug("load paper for rebalance clock failed", exc_info=True)
        return None


def _now_ts() -> float:
    return time.time()


def _worker_config_path() -> str:
    from core.paths import REBALANCE_AUTO_WORKER_PATH

    return REBALANCE_AUTO_WORKER_PATH


def _load_state() -> Dict[str, Any]:
    path = _worker_config_path()
    if not os.path.isfile(path):
        return {}
    try:
        import json

        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return dict(raw or {}) if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        logger.debug("load rebalance worker config failed", exc_info=True)
        return {}


def _save_state(patch: Dict[str, Any]) -> Dict[str, Any]:
    from core.io_atomic import atomic_write_json

    cur = _load_state()
    cur.update(patch)
    cur["updated_at"] = _now_ts()
    atomic_write_json(_worker_config_path(), cur)
    return cur


def load_enabled_flag() -> bool:
    return bool(_load_state().get("enabled"))


def last_run_session() -> str:
    return str(_load_state().get("last_run_session") or "").strip()[:10]


def mark_run_session(
    session: str,
    *,
    fill_action: str = "",
    buy_count: int = 0,
    sell_count: int = 0,
    note: str = "",
    source: str = "auto",
) -> None:
    sess = str(session or "").strip()[:10]
    if not sess:
        return
    _save_state(
        {
            "enabled": load_enabled_flag(),
            "last_run_session": sess,
            "last_run_ts": _now_ts(),
            "last_fill_action": str(fill_action or ""),
            "last_buy_count": int(buy_count),
            "last_sell_count": int(sell_count),
            "last_note": str(note or ""),
            "last_source": str(source or "auto"),
        }
    )


def _shanghai_hm(now: Any = None) -> Tuple[int, int]:
    from core.signal.session_pit import shanghai_now

    n = shanghai_now(now)
    return int(n.hour), int(n.minute)


def resolve_session(now: Any = None) -> str:
    from core.market.calendar import resolve_session_date
    from core.signal.session_pit import shanghai_now

    return str(resolve_session_date(now=shanghai_now(now)) or "").strip()[:10]


def is_trading_session(now: Any = None) -> bool:
    from core.market.calendar import is_trading_day
    from core.signal.session_pit import shanghai_now

    n = shanghai_now(now)
    day = n.strftime("%Y-%m-%d")
    try:
        return bool(is_trading_day(day))
    except Exception:  # noqa: BLE001
        logger.debug("is_trading_day failed", exc_info=True)
        return n.weekday() < 5


def in_auto_rebalance_window(now: Any = None, *, paper: Optional[dict] = None) -> bool:
    if not is_trading_session(now):
        return False
    hm = _shanghai_hm(now)
    after = rebalance_window_after_hm(paper)
    if after >= WINDOW_UNTIL:
        return hm == WINDOW_UNTIL
    return after <= hm < WINDOW_UNTIL


def after_auto_rebalance_window(now: Any = None, *, paper: Optional[dict] = None) -> bool:
    if not is_trading_session(now):
        return False
    after = rebalance_window_after_hm(paper)
    hm = _shanghai_hm(now)
    if after >= WINDOW_UNTIL:
        return hm > WINDOW_UNTIL
    return hm >= WINDOW_UNTIL


def before_auto_rebalance_window(now: Any = None, *, paper: Optional[dict] = None) -> bool:
    """交易日且尚未到 live 启动时间。"""
    if not is_trading_session(now):
        return False
    return _shanghai_hm(now) < rebalance_window_after_hm(paper)


CLOCK_BLOCK_ACTIONS = ("wait_clock", "miss_window", "holiday")


def _clock_block_payload(
    *,
    fill_action: str,
    note: str,
    paper: Optional[dict] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    return {
        "success": True,
        "ok": True,
        "mode": "watching_matrix",
        "dry_run": bool(dry_run),
        "matrix_mode": True,
        "fill_action": fill_action,
        "fill_clock": rebalance_fill_clock(paper),
        "window_label": rebalance_window_label(paper),
        "confirm_supported": False,
        "sell_trades": [],
        "buy_trades": [],
        "rebalance_report": [],
        "note": note,
        "empty_reason": fill_action,
    }


def rebalance_window_gate(
    now: Any = None,
    *,
    paper: Optional[dict] = None,
    dry_run: bool = False,
) -> Optional[Dict[str, Any]]:
    """窗内返回 None；窗外拦截手动预演/落账（与自动 Worker 同一窗口）。"""
    window = rebalance_window_label(paper)
    if in_auto_rebalance_window(now, paper=paper):
        return None
    if not is_trading_session(now):
        return _clock_block_payload(
            fill_action="holiday",
            note=f"非交易日，窗口 {window}；过点不补跑",
            paper=paper,
            dry_run=dry_run,
        )
    if before_auto_rebalance_window(now, paper=paper):
        return _clock_block_payload(
            fill_action="wait_clock",
            note=f"未到启动时间 {window.split('–')[0]}，窗口 {window}；到点后再预演/落账",
            paper=paper,
            dry_run=dry_run,
        )
    return _clock_block_payload(
        fill_action="miss_window",
        note=f"已过启动窗口 {window}，过点不补跑、不挂开盘单",
        paper=paper,
        dry_run=dry_run,
    )


def already_ran_today(now: Any = None) -> bool:
    sess = resolve_session(now)
    return bool(sess) and last_run_session() == sess


def _maybe_materialize_session_open(out: Optional[dict]) -> bool:
    """调仓返回缺会话日 open L2 时，正式物化补齐并返回是否已写入。"""
    if not isinstance(out, dict):
        return False
    if out.get("success") or out.get("ok"):
        return False
    req = out.get("request") if isinstance(out.get("request"), dict) else {}
    need = bool(req.get("do_session_open_l2")) or (
        str(out.get("error_code") or "") == "materialize_required"
        and "开盘 L2" in str(out.get("error") or out.get("hint") or "")
    )
    if not need:
        return False
    try:
        from core.research.materialize import run_materialize

        day = str(req.get("cycle_day") or out.get("cycle_day") or "")[:10]
        report = run_materialize(
            do_session_open_l2=True,
            do_l1=False,
            do_l1_tau_grid=False,
            do_l2=True,
            clocks=["open"],
            cycle_day=day or None,
        )
        ok = bool(report.get("ok") or report.get("success"))
        if not ok:
            logger.warning(
                "session open L2 materialize failed: %s",
                report.get("error") or report,
            )
            return False
        sess = report.get("session_open_l2") or report.get("l2") or {}
        if report.get("needs_final") or (
            isinstance(sess, dict) and sess.get("needs_final")
        ):
            logger.warning(
                "session open L2 provisional (needs_final) day=%s lake_error=%s",
                day or sess.get("cycle_day"),
                sess.get("lake_error") or report.get("lake_error"),
            )
        return True
    except Exception:  # noqa: BLE001
        logger.exception("session open L2 materialize raised")
        return False


def t0_wait_for_rebalance(now: Any = None) -> Tuple[bool, str]:
    """自动调仓开启且今日尚未在窗口内跑完时，做 T 不新开腿。"""
    if not load_enabled_flag():
        return False, ""
    if already_ran_today(now):
        return False, ""
    paper = _load_paper_for_clock()
    if after_auto_rebalance_window(now, paper=paper):
        return False, ""
    return True, "等待调仓"


def should_record_follow_run(fill_action: str, now: Any = None) -> bool:
    """手动确认在开盘窗内现价成交，或 09:30 前挂开盘单时，占今日自动调仓名额。"""
    action = str(fill_action or "").strip()
    if action not in ("immediate", "staged", ""):
        return False
    return in_auto_rebalance_window(now, paper=_load_paper_for_clock())


class RebalanceAutoWorker:
    """本 Web 进程内的后台 worker。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._news_poll_lock = threading.Lock()
        self._policy_poll_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._enabled = False
        self._inflight = False
        self._runtime: Dict[str, Any] = {
            "started_at": None,
            "last_tick_ts": None,
            "last_tick_message": "",
            "last_error": None,
            "last_run_session": last_run_session() or None,
        }

    def _thread_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def is_running(self) -> bool:
        return self._thread_alive()

    def status(self) -> Dict[str, Any]:
        persisted = _load_state()
        paper = _load_paper_for_clock()
        with self._lock:
            rt = dict(self._runtime)
            alive = self._thread_alive()
            enabled = bool(self._enabled)
            last_sess = str(
                rt.get("last_run_session") or persisted.get("last_run_session") or ""
            ).strip()[:10]
            in_window = in_auto_rebalance_window(paper=paper)
            interval = TICK_INTERVAL_SEC if in_window else IDLE_TICK_INTERVAL_SEC
            out: Dict[str, Any] = {
                "enabled": enabled,
                "running": alive,
                "thread_alive": alive,
                "started_at": rt.get("started_at"),
                "last_tick_ts": rt.get("last_tick_ts"),
                "last_tick_message": rt.get("last_tick_message") or "",
                "last_error": rt.get("last_error"),
                "last_run_session": last_sess or None,
                "last_run_ts": persisted.get("last_run_ts"),
                "last_buy_count": persisted.get("last_buy_count"),
                "last_sell_count": persisted.get("last_sell_count"),
                "last_note": persisted.get("last_note") or "",
                "last_source": persisted.get("last_source") or "",
                "in_window": in_window,
                # fill_clock：兼容旧前端；live_fill_clock：启动时间正式键
                "fill_clock": rebalance_fill_clock(paper),
                "live_fill_clock": rebalance_fill_clock(paper),
                "window_label": rebalance_window_label(paper),
                "tick_interval_sec": interval,
            }
            if alive and rt.get("last_tick_ts"):
                elapsed = _now_ts() - float(rt["last_tick_ts"])
                out["next_tick_in_sec"] = max(0, int(interval - elapsed))
            else:
                out["next_tick_in_sec"] = None
            out["inflight"] = bool(self._inflight)
            if self._inflight:
                out["state"] = "running"
            elif enabled and not alive:
                out["state"] = "starting"
            elif alive:
                out["state"] = "running"
            else:
                out["state"] = "stopped"
            return out

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self._thread and self._thread.is_alive():
                self._enabled = True
                _save_state({"enabled": True})
                return {
                    "ok": True,
                    "worker": self.status(),
                    "message": "后台进程已在运行",
                }
            self._stop.clear()
            self._enabled = True
            self._runtime["started_at"] = _now_ts()
            self._runtime["last_error"] = None
            self._thread = threading.Thread(
                target=self._loop,
                name="rebalance-auto-worker",
                daemon=True,
            )
            self._thread.start()
        _save_state({"enabled": True})
        return {"ok": True, "worker": self.status(), "message": "已启动后台进程"}

    def stop(self, *, persist: bool = True) -> Dict[str, Any]:
        with self._lock:
            self._enabled = False
            self._stop.set()
            th = self._thread
        if th and th.is_alive():
            th.join(timeout=IDLE_TICK_INTERVAL_SEC + 5)
        with self._lock:
            self._thread = None
        if persist:
            _save_state({"enabled": False})
        return {"ok": True, "worker": self.status(), "message": "已停止后台进程"}

    def set_enabled(self, enabled: bool) -> Dict[str, Any]:
        if enabled:
            return self.start()
        return self.stop()

    def restore(self) -> None:
        if load_enabled_flag():
            self.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                logger.exception("rebalance auto worker tick failed")
                with self._lock:
                    self._runtime["last_error"] = str(e)
            wait = (
                TICK_INTERVAL_SEC
                if in_auto_rebalance_window(paper=_load_paper_for_clock())
                else IDLE_TICK_INTERVAL_SEC
            )
            self._stop.wait(wait)

    def _set_tick(self, message: str, *, error: Optional[str] = None, session: str = "") -> None:
        with self._lock:
            self._runtime["last_tick_ts"] = _now_ts()
            self._runtime["last_tick_message"] = message
            self._runtime["last_error"] = error
            if session:
                self._runtime["last_run_session"] = session

    def _kick_news_archive_poll(self) -> None:
        """整池拉取走旁路线程，避免堵住开盘窗里的调仓。"""
        if not self._news_poll_lock.acquire(blocking=False):
            return

        def run() -> None:
            try:
                from core.news_archive import maybe_poll_news_archive

                maybe_poll_news_archive()
            except Exception:  # noqa: BLE001
                logger.debug("news archive poll skipped", exc_info=True)
            finally:
                self._news_poll_lock.release()

        threading.Thread(target=run, name="news-archive-poll", daemon=True).start()

    def _kick_policy_driver_poll(self) -> None:
        """盘中政策电报走旁路线程，不堵住开盘窗里的调仓。"""
        if not self._policy_poll_lock.acquire(blocking=False):
            return

        def run() -> None:
            try:
                from core.market.policy_driver_poll import maybe_poll_policy_driver

                maybe_poll_policy_driver()
            except Exception:  # noqa: BLE001
                logger.debug("policy driver poll skipped", exc_info=True)
            finally:
                self._policy_poll_lock.release()

        threading.Thread(target=run, name="policy-driver-poll", daemon=True).start()

    def _tick(self) -> None:
        from core.paths import PAPER_PATH
        from core.ports.paper_cycle import get_paper_cycle

        with self._lock:
            if not self._enabled:
                self._set_tick("后台进程已关闭")
                return
            if self._inflight:
                self._set_tick("执行中…")
                return
        self._kick_news_archive_poll()
        self._kick_policy_driver_poll()

        sess = resolve_session()
        paper = _load_paper_for_clock()
        if already_ran_today():
            if str(_load_state().get("last_fill_action") or "") == "staged":
                self._flush_preopen(sess)
            else:
                self._set_tick("今日已调仓", session=sess)
            return
        if not in_auto_rebalance_window(paper=paper):
            if after_auto_rebalance_window(paper=paper):
                self._set_tick("错过开盘窗", session=sess)
            else:
                self._set_tick(f"等待 {rebalance_window_label(paper)} 开盘窗", session=sess)
            return

        svc = get_paper_cycle()

        try:
            svc.t0_auto_status()
        except FileNotFoundError:
            self._set_tick("纸面账户未初始化", session=sess)
            return

        pending_msg = ""
        leftover = False
        preopen_plan = False
        pending_fill: Dict[str, Any] = {}
        try:
            try:
                from core.paper import load_paper

                before = load_paper(PAPER_PATH)
            except Exception:  # noqa: BLE001
                logger.debug("load paper before fill_pending failed", exc_info=True)
                before = None
            po0 = (before or {}).get("pending_orders") if isinstance(before, dict) else None
            preopen_plan = bool(
                isinstance(po0, dict) and po0.get("live_preopen") and (po0.get("legs") or [])
            )
            pending_fill = svc.fill_pending()
            if pending_fill.get("filled"):
                n = len(pending_fill.get("trades") or [])
                mode = str(pending_fill.get("mode") or "chase")
                pending_msg = f"挂单{mode}成交 {n}"
            paper = None
            try:
                from core.paper import load_paper

                paper = load_paper(PAPER_PATH)
            except Exception:  # noqa: BLE001
                logger.debug("load paper after fill_pending failed", exc_info=True)
            po = (paper or {}).get("pending_orders") if isinstance(paper, dict) else None
            leftover = bool(isinstance(po, dict) and (po.get("legs") or []))
        except Exception:  # noqa: BLE001
            logger.debug("rebalance worker fill_pending skipped", exc_info=True)

        if leftover:
            self._set_tick(
                (pending_msg + " · " if pending_msg else "") + "挂单未完成，本次未调仓",
                session=sess,
            )
            return
        if preopen_plan and pending_fill.get("filled"):
            trades = list(pending_fill.get("trades") or [])
            buys = sum(1 for t in trades if t.get("side") == "buy")
            sells = sum(1 for t in trades if t.get("side") == "sell")
            note = pending_msg or f"开盘挂单成交 · 卖 {sells} · 买 {buys}"
            mark_run_session(
                sess,
                fill_action="open_fill",
                buy_count=buys,
                sell_count=sells,
                note=note,
                source="auto",
            )
            self._set_tick(note, session=sess)
            return

        with self._lock:
            self._inflight = True
        self._set_tick(
            (pending_msg + " · " if pending_msg else "") + "执行中…",
            session=sess,
        )
        try:
            out = svc.rebalance(dry_run=False, offline_only=False)
            if _maybe_materialize_session_open(out):
                self._set_tick(
                    (pending_msg + " · " if pending_msg else "")
                    + "已补齐当日开盘 L2 · 重试调仓…",
                    session=sess,
                )
                out = svc.rebalance(dry_run=False, offline_only=False)
        except Exception as e:  # noqa: BLE001
            logger.exception("rebalance auto worker commit failed")
            self._set_tick(f"失败：{e}", error=str(e), session=sess)
            return
        finally:
            with self._lock:
                self._inflight = False

        if not (out.get("success") or out.get("ok")):
            err = str(out.get("error") or out.get("note") or "调仓失败")
            self._set_tick(f"失败：{err}", error=err, session=sess)
            return

        fill_action = str(out.get("fill_action") or "immediate")
        if fill_action in CLOCK_BLOCK_ACTIONS:
            self._set_tick(str(out.get("note") or fill_action), session=sess)
            return
        if fill_action == "staged":
            note = str(out.get("note") or fill_action)
            buys = len(out.get("buy_trades") or [])
            sells = len(out.get("sell_trades") or [])
            mark_run_session(
                sess,
                fill_action="staged",
                buy_count=buys,
                sell_count=sells,
                note=note,
                source="auto",
            )
            self._set_tick(note, session=sess)
            return
        if fill_action in ("kept_pending", "open_fill_pending", "session_chase_pending"):
            note = str(out.get("note") or fill_action)
            self._set_tick(note, session=sess)
            return

        buys = len(out.get("buy_trades") or [])
        sells = len(out.get("sell_trades") or [])
        note = str(out.get("note") or f"落账 · 卖 {sells} · 买 {buys}")
        mark_run_session(
            sess,
            fill_action=fill_action or "immediate",
            buy_count=buys,
            sell_count=sells,
            note=note,
            source="auto",
        )
        try:
            from core.paper.rebalance.desk import persist_desk_from_result

            persist_desk_from_result(out, sess, source="auto", filled=True)
        except Exception:  # noqa: BLE001
            logger.debug("persist rebalance desk after auto fill failed", exc_info=True)
        self._set_tick(note, session=sess)

    def _flush_preopen(self, sess: str) -> None:
        """今日名额已由开盘挂单占用：只成交这批单，不再重算 fuse。"""
        from core.paths import PAPER_PATH
        from core.ports.paper_cycle import get_paper_cycle

        try:
            from core.paper import load_paper

            paper = load_paper(PAPER_PATH)
        except Exception:  # noqa: BLE001
            logger.debug("load paper for preopen flush failed", exc_info=True)
            self._set_tick("今日已挂开盘单", session=sess)
            return
        po = paper.get("pending_orders") if isinstance(paper, dict) else None
        if not (isinstance(po, dict) and po.get("live_preopen") and (po.get("legs") or [])):
            mark_run_session(
                sess,
                fill_action="open_fill",
                buy_count=int(_load_state().get("last_buy_count") or 0),
                sell_count=int(_load_state().get("last_sell_count") or 0),
                note=str(_load_state().get("last_note") or "开盘挂单已成交"),
                source="auto",
            )
            self._set_tick("今日已调仓", session=sess)
            return
        try:
            pending_fill = get_paper_cycle().fill_pending()
        except Exception:  # noqa: BLE001
            logger.debug("preopen fill_pending failed", exc_info=True)
            self._set_tick("开盘挂单待成交", session=sess)
            return
        if not pending_fill.get("filled"):
            self._set_tick("开盘挂单待成交", session=sess)
            return
        try:
            paper = load_paper(PAPER_PATH)
        except Exception:  # noqa: BLE001
            logger.debug("reload paper after preopen fill failed", exc_info=True)
            paper = None
        left = paper.get("pending_orders") if isinstance(paper, dict) else None
        if isinstance(left, dict) and (left.get("legs") or []):
            self._set_tick("开盘挂单未完成", session=sess)
            return
        trades = list(pending_fill.get("trades") or [])
        buys = sum(1 for t in trades if t.get("side") == "buy")
        sells = sum(1 for t in trades if t.get("side") == "sell")
        note = f"开盘挂单成交 · 卖 {sells} · 买 {buys}"
        mark_run_session(
            sess,
            fill_action="open_fill",
            buy_count=buys,
            sell_count=sells,
            note=note,
            source="auto",
        )
        self._set_tick(note, session=sess)


rebalance_auto_worker = RebalanceAutoWorker()
