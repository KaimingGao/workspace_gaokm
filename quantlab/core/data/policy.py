"""DataService / store TTL 与质量阈值（DS-R1）。

上层与 skills 应引用本模块常量，避免魔法数字散落。
"""


import contextvars
import os
from contextlib import contextmanager
from typing import Iterator
# —— 缓存 TTL ——
DAILY_CACHE_HOURS = 24.0
FUNDAMENTALS_CACHE_HOURS = 24.0
NEWS_CACHE_HOURS = 6.0
MINUTE_CACHE_HOURS = 12.0
QUOTE_MEM_TTL_SECONDS = 60
# 竞价未定开时 success 但 open=""；短 TTL 避免持仓盯市把空今开钉满 60s
QUOTE_EMPTY_OPEN_TTL_SECONDS = 5
QUOTE_STALE_MAX_SECONDS = 1800
SPOT_DISK_MAX_AGE_HOURS = 24.0 * 14
COVERAGE_STALE_HOURS = 36.0

# —— 质量 / 增量 ——
QUALITY_STALE_BAR_DAYS = 10
THIN_MIN_BARS = 15
QFQ_LONG_GAP_DAYS = 40
# 观察池日 K 写入窗（交易日）。拉取条数 = 本窗 + alpha_oo 垫窗（见 bars_daily_fetch_limit）。
BARS_DAILY_LOOKBACK = 1060
# 须 ≥ 拉取条数，否则增量补齐会把齐窗当成短仓反复整窗替换。
DAILY_BARS_MAX_KEEP = 1200
# 5m 全日约 48 根；12000 ≈ 250 交易日，供 path 150d 回看
MINUTE_BARS_MAX_KEEP = 12000
# 单票直拉（非批量）远端成功后的间隔。批量增量/强更走开工闸，子进程里不再睡这段。
MINUTE_FETCH_DELAY_SEC = 10.0
MINUTE_FETCH_DELAY_MAX_SEC = 30.0
# 批量分钟：父进程匀速开工，同时在途少，避免一阵连发。失败后再拉长间隔。
MINUTE_WARMUP_WORKERS = 2
MINUTE_WARMUP_WORKERS_MAX = 4
# 新浪日线：同时在途上限，以及两次开工的最小间隔。一次前复权内部还有多次 HTTP。
SINA_DAILY_MAX_INFLIGHT = 2
SINA_DAILY_PACE_SEC = 1.0
# akshare 的 requests.get 不带 timeout。连接挂起会占死进程池工人，
# 父进程 60s 放弃后名额仍不释放。元组是 (连接秒, 读取秒)。
SINA_DAILY_HTTP_TIMEOUT = (5.0, 12.0)
# 进程被杀掉后，超过此时长的在途名额收回，避免闸门被占死
SINA_DAILY_SLOT_STALE_SEC = 180.0
MINUTE_WARMUP_PACE_SEC = 2.0
MINUTE_WARMUP_PACE_MAX_SEC = 30.0
# 空返回 / 超时 / 断连后，本轮后续开工间隔乘这个倍数，封顶见下一项。
MINUTE_PACE_STRETCH = 2.0
MINUTE_PACE_STRETCH_MAX_SEC = 8.0
# 观察池 5m 强更/增量：整票子进程隔离超时（新浪近端）
MINUTE_ISOLATED_TIMEOUT_SEC = 45.0
MINUTE_ISOLATED_TIMEOUT_MAX_SEC = 180.0
FUNDAMENTALS_HISTORY_MAX_POINTS = 40

# —— 财务 PIT 门禁（DS-R3）——
ANN_MISSING_CODE_RATIO_WARN = 0.3
ANN_MISSING_CODE_RATIO_BLOCK = 0.5
DEFAULT_ANN_MISSING_POLICY = "zero_weight"  # warn | zero_weight | hard_reject
DEFAULT_ADJUST_POLICY = "qfq"

# —— 行业 ——
UNMAPPED_SECTOR = "未分类"
MIN_SECTOR_MAP_COVERAGE_WARN = 0.5
MIN_SECTOR_MAP_COVERAGE_BLOCK = 0.3
DEFAULT_REQUIRE_SECTOR_MAP = False
# 板别启发式标签（不得当作行业限额键；历史 sync 可能已写入 sector_map）
BOARD_LABELS = frozenset(
    {
        "科创",
        "创业板",
        "主板沪",
        "主板深",
        "港股",
        "其他",
        "未分类",
        "美股",
    }
)


def is_board_label(label: str | None) -> bool:
    s = str(label or "").strip()
    if not s:
        return True
    if s in BOARD_LABELS:
        return True
    if s.startswith("板别:") or s.startswith("板别："):
        return True
    return False


def sina_daily_max_inflight() -> int:
    """新浪日线同时在途的股票数。``QUANTLAB_SINA_DAILY_MAX_INFLIGHT`` 可覆盖，上限 8。"""
    raw = os.environ.get("QUANTLAB_SINA_DAILY_MAX_INFLIGHT", str(SINA_DAILY_MAX_INFLIGHT))
    try:
        v = int(raw)
    except (TypeError, ValueError):
        v = int(SINA_DAILY_MAX_INFLIGHT)
    return max(1, min(v, 8))


def sina_daily_pace_sec() -> float:
    """新浪日线两次开工的最小间隔（秒）。``QUANTLAB_SINA_DAILY_PACE_SEC`` 可覆盖。"""
    raw = os.environ.get("QUANTLAB_SINA_DAILY_PACE_SEC", str(SINA_DAILY_PACE_SEC))
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(SINA_DAILY_PACE_SEC)
    return max(0.0, min(v, 30.0))


def minute_fetch_delay_sec() -> float:
    """新浪分钟远端拉取后间隔（秒）；``QUANTLAB_MINUTE_FETCH_DELAY_SEC`` 可覆盖。"""
    raw = os.environ.get("QUANTLAB_MINUTE_FETCH_DELAY_SEC", str(MINUTE_FETCH_DELAY_SEC))
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(MINUTE_FETCH_DELAY_SEC)
    return max(0.0, min(v, float(MINUTE_FETCH_DELAY_MAX_SEC)))


def minute_warmup_workers() -> int:
    """批量分钟同时在途数。默认 2。``QUANTLAB_MINUTE_WARMUP_WORKERS`` 可覆盖，上限 4。"""
    raw = os.environ.get("QUANTLAB_MINUTE_WARMUP_WORKERS", str(MINUTE_WARMUP_WORKERS))
    try:
        v = int(raw)
    except (TypeError, ValueError):
        v = int(MINUTE_WARMUP_WORKERS)
    return max(1, min(v, int(MINUTE_WARMUP_WORKERS_MAX)))


def minute_warmup_pace_sec() -> float:
    """批量分钟两次开工的最小间隔（秒）。增量与强更共用。``QUANTLAB_MINUTE_WARMUP_PACE_SEC`` 可覆盖。"""
    raw = os.environ.get("QUANTLAB_MINUTE_WARMUP_PACE_SEC", str(MINUTE_WARMUP_PACE_SEC))
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(MINUTE_WARMUP_PACE_SEC)
    return max(0.0, min(v, float(MINUTE_WARMUP_PACE_MAX_SEC)))


MINUTE_WARMUP_STALE_HOURS = 24.0
MINUTE_WARMUP_READY_MIN_SPAN_DAYS = 40
MINUTE_WARMUP_MAX_CAL_GAP_DAYS = 4


def minute_warmup_skip_if_ready() -> bool:
    """批量分钟预热：本地已 Ready 则跳过远端（``QUANTLAB_MINUTE_WARMUP_SKIP_IF_READY=0`` 关闭）。"""
    raw = os.environ.get("QUANTLAB_MINUTE_WARMUP_SKIP_IF_READY", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def minute_warmup_ready_min_span_days() -> int:
    """与 UI Ready 闸一致：最近这么多个交易日必须无缺。默认 40。"""
    raw = os.environ.get(
        "QUANTLAB_MINUTE_WARMUP_READY_MIN_SPAN_DAYS", str(MINUTE_WARMUP_READY_MIN_SPAN_DAYS)
    )
    try:
        v = int(raw)
    except (TypeError, ValueError):
        v = int(MINUTE_WARMUP_READY_MIN_SPAN_DAYS)
    return max(1, min(v, 120))


def minute_warmup_stale_hours() -> float:
    raw = os.environ.get(
        "QUANTLAB_MINUTE_WARMUP_STALE_HOURS", str(MINUTE_WARMUP_STALE_HOURS)
    )
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(MINUTE_WARMUP_STALE_HOURS)
    return max(1.0, min(v, 168.0))


# —— 读路径禁写 ——
# 产品消费上下文（``materialized_consumer``）只读 L0 仓，不允许远端补拉落盘；
# 只有 L0 刷新任务与显式按钮可写。用 ContextVar 而非环境变量：并发回测
# 不能把禁写打到物化 / L0 线程上。spawn 进程池不复制 contextvar，
# initializer 里要按父进程采样再绑一次。
_cache_write_allowed: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "quantlab_cache_write_allowed",
    default=True,
)


def cache_write_allowed() -> bool:
    """当前上下文是否允许把远端日线写进本地仓。"""
    return bool(_cache_write_allowed.get())


def set_cache_write_allowed(allowed: bool) -> None:
    """进程池 initializer 用：直接覆盖，不取 token（工人线程复用会残留）。"""
    _cache_write_allowed.set(bool(allowed))


@contextmanager
def cache_write_scope(allowed: bool) -> Iterator[bool]:
    """临时切换本上下文的日线写仓许可。"""
    token = _cache_write_allowed.set(bool(allowed))
    try:
        yield bool(allowed)
    finally:
        _cache_write_allowed.reset(token)


def minute_isolated_timeout_sec() -> float:
    """观察池 5m 强更/增量单票子进程超时（秒）。

    ``QUANTLAB_MINUTE_ISOLATED_TIMEOUT_SEC`` 可覆盖（默认 45）。
    ``0`` 关闭隔离（退回进程内直调，仅单测）。
    """
    raw = os.environ.get(
        "QUANTLAB_MINUTE_ISOLATED_TIMEOUT_SEC",
        str(MINUTE_ISOLATED_TIMEOUT_SEC),
    )
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(MINUTE_ISOLATED_TIMEOUT_SEC)
    if v <= 0:
        return 0.0
    return max(1.0, min(v, float(MINUTE_ISOLATED_TIMEOUT_MAX_SEC)))
