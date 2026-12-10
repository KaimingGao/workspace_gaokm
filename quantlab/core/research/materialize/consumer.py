"""拟合 / 回测 / 做 T / 调仓出分：只读 L1 与 L2。

默认关，单测与脚本仍可从日线现算。产品入口用 ``materialized_consumer`` 打开。
打开后缺湖或立方则抛 ``MaterializeRequired``，不再写 L1/L2。
四头因子面板例外：``factor_panel_memory_rebuild`` 里 L1 指纹未命中只在内存重算。
"""

from __future__ import annotations

import contextvars
import functools
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Tuple

from core.data.policy import cache_write_scope, set_cache_write_allowed

# 请求级标记。不用进程级环境变量：并发的回测/做 T 会把只读打到物化线程上。
# spawn 进程池不复制 contextvar，要在 initializer 再绑一次；L2 stale 用 day_cube_gc defer。
_writer: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "quantlab_materialize_writer",
    default=False,
)
_consumer: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "quantlab_materialize_consumer",
    default=False,
)
# 历史回测与回测中心共用的因子面板：L1 指纹未命中时内存重算，不写湖。
_memory_rebuild: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "quantlab_factor_panel_memory_rebuild",
    default=False,
)


def consumer_read_only() -> bool:
    """产品消费路径：禁止从 L0 现算特征或冷建 DayCube。"""
    if _writer.get():
        return False
    return bool(_consumer.get())


def writer_active() -> bool:
    """当前上下文是物化写入（含从该线程提交出去的线程池）。"""
    return bool(_writer.get())


def allow_l1_end_lag() -> bool:
    """拟合可切共同末日；物化写入时日线新于湖必须重算写穿。

    ``try_slice_shorter_lookback(allow_end_lag=True)`` 在 bars 末日晚于湖时
    只返回交集、不写盘。写入路径若走该短路，Job 仍报 ok，但 L1 停在旧日，
    下游拟合会 ``oo 缺 1 日``。
    """
    return not writer_active()


def memory_rebuild_active() -> bool:
    """因子面板允许在只读消费里用日线重算这一票，结果只留在内存。"""
    return bool(_memory_rebuild.get())


def context_initargs() -> Tuple[bool, bool, bool]:
    """父进程采样，传给池 initializer。写入优先于只读。"""
    writing = writer_active()
    return (
        writing,
        (not writing) and consumer_read_only(),
        (not writing) and memory_rebuild_active(),
    )


@contextmanager
def materialize_writer() -> Iterator[None]:
    """物化任务：本线程及它提交的线程池可以重算 L1，不受并发消费开关影响。"""
    with cache_write_scope(True):
        token = _writer.set(True)
        try:
            yield
        finally:
            _writer.reset(token)


def bind_materialize_writer(
    writer: bool = False,
    consumer: bool = False,
    memory_rebuild: bool = False,
) -> None:
    """池 initializer。三次都写上，避免工作线程复用时留下上一次的标记。"""
    if writer:
        _writer.set(True)
        _consumer.set(False)
        _memory_rebuild.set(False)
        set_cache_write_allowed(True)
        return
    _writer.set(False)
    _consumer.set(bool(consumer))
    _memory_rebuild.set(bool(memory_rebuild))
    # 消费池不得把远端日线落盘；其它研究池沿用旧行为（可写）
    set_cache_write_allowed(not consumer)


def research_pool_init(
    writer: bool = False,
    consumer: bool = False,
    memory_rebuild: bool = False,
) -> None:
    """进程池启动：限制 BLAS，并绑上父进程采样的写入/只读/因子面板内存重算。

    写入工人打开 L2 stale defer：作废日期由 job ``drain_deferred_stale`` 带回父进程，
    避免子进程看不到 ``l2_invalidation_batch`` 而每票扫盘。
    """
    from core.research.oo_blas_limit import limit_blas_threads

    limit_blas_threads()
    bind_materialize_writer(writer, consumer, memory_rebuild)
    try:
        from core.research.day_cube_gc import disable_stale_defer, enable_stale_defer

        if writer:
            enable_stale_defer()
        else:
            # 只读工人或复用进程：清掉可能残留的 defer，避免吞掉作废
            disable_stale_defer()
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "research_pool_init stale defer bind failed writer=%s",
            writer,
            exc_info=True,
        )


@contextmanager
def materialized_consumer() -> Iterator[None]:
    """只读消费：不写 L1/L2，也不把远端日线补拉落盘（读路径禁写）。"""
    with cache_write_scope(False):
        token = _consumer.set(True)
        try:
            yield
        finally:
            _consumer.reset(token)


@contextmanager
def factor_panel_memory_rebuild() -> Iterator[None]:
    """四头因子面板：历史回测与回测中心同一口径。

    外层可以仍是只读消费。这一段里 L1 指纹未命中改为内存重算，
    不写生产湖，也不把整次回测收成「请先日线物化」。
    截面立方仍由消费闸检查。
    """
    token = _memory_rebuild.set(True)
    try:
        yield
    finally:
        _memory_rebuild.reset(token)


class MaterializeRequired(Exception):
    """L1/L2 不够覆盖本次消费。``payload`` 可直接当 API 结果。"""

    def __init__(self, payload: Dict[str, Any]):
        self.payload = dict(payload or {})
        self.payload.setdefault("error_code", "materialize_required")
        self.payload.setdefault("success", False)
        self.payload.setdefault("ok", False)
        super().__init__(str(self.payload.get("error") or "请先物化特征（L1/L2）"))

    def __reduce__(self):
        # 进程池按 BaseException.args 还原。args 只剩错误文案，
        # 再进 __init__ 会被当成 payload 字典拆开。
        return (type(self), (dict(self.payload),))

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.payload)


def hint_for_family(family: str) -> str:
    fam = str(family or "")
    if fam in ("oo", "tc", "oo_rank", "tc_rank"):
        return "日线物化"
    return "分钟线物化"


def raise_if_consumer_rebuild(family: str, code: str = "") -> None:
    """L1 指纹未命中时，消费方不得再扫日线重算。

    因子面板的内存重算例外：历史回测与回测中心走同一条，不中断。
    """
    if not consumer_read_only() or memory_rebuild_active():
        return
    hint = hint_for_family(family)
    who = f"{code} 的 " if code else ""
    raise MaterializeRequired(
        {
            "error_code": "materialize_required",
            "error": f"请先{hint}：{who}L1 {family} 缺失或与当前日线不一致",
            "layer": "l1",
            "families": [str(family or "")],
            "hint": hint,
            "stock_code": str(code or ""),
        }
    )


def consume_materialized(fn: Callable) -> Callable:
    """产品拟合入口：打开只读，并把缺湖异常收成返回体。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with materialized_consumer():
            try:
                return fn(*args, **kwargs)
            except MaterializeRequired as exc:
                return exc.to_dict()

    return wrapper
