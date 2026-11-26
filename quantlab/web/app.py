"""FastAPI Web：量化交易工作台（对话 + 观察/模拟/回溯 + 校验）。"""


import logging

logger = logging.getLogger(__name__)
import os
import sys

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.env import load_env_file  # noqa: E402
from core.paths import ROOT_DIR  # noqa: E402

load_env_file(os.path.join(ROOT_DIR, ".env"))
os.environ.setdefault("TQDM_DISABLE", "1")

try:
    from core.data.ak_lock import install_akshare_lock

    install_akshare_lock()
except Exception:  # noqa: BLE001 — best-effort 降级分支；不阻塞主流程
    pass

from web import deps  # noqa: E402
from web.page_html import render_tool_html  # noqa: E402
from web.routers import (  # noqa: E402
    chat,
    daily,
    evals,
    live_ws,
    meta,
    paper,
    platform,
    quant,
    quant_backtest,
    quant_cluster,
    quant_config,
    quant_dashboard,
    quant_research,
    quant_yhat_tf,
    strategy,
    watching,
)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# 兼容查阅：与 web.deps 为同一实例（路由以 deps 为准）
_chat = deps.chat
_paper = deps.paper
_evals = deps.evals
_daily = deps.daily
_quant = deps.quant

@asynccontextmanager

async def _app_lifespan(app: FastAPI):
    try:
        from adapters.market.ak_worker import reap_orphaned_pool_workers

        reap_orphaned_pool_workers()
    except Exception:  # noqa: BLE001
        logger.debug("orphan pool reap skipped", exc_info=True)
    try:
        from core.research.yhat_tf_desk import reap_orphaned_fit_jobs

        out = reap_orphaned_fit_jobs()
        reaped = out.get("reaped") or []
        if reaped:
            logger.info("yhat orphan fit jobs reaped: %s", reaped)
    except Exception:  # noqa: BLE001
        logger.debug("yhat orphan fit reap skipped", exc_info=True)
    try:
        from core.paths import PAPER_PATH
        from core.paper.rebalance.auto_worker import (
            load_enabled_flag as _load_rebalance_enabled,
            rebalance_auto_worker,
        )
        from core.t0.auto_worker import _load_enabled_flag, t0_auto_worker
        from services.paper_service import PaperService

        if _load_enabled_flag():
            try:
                PaperService(PAPER_PATH).set_t0_worker(True)
            except FileNotFoundError:
                t0_auto_worker.restore()
        if _load_rebalance_enabled():
            rebalance_auto_worker.restore()
    except Exception:  # noqa: BLE001
        logger.debug("auto worker restore skipped", exc_info=True)
    yield
    try:
        from adapters.market.ak_worker import shutdown_pool

        shutdown_pool()
    except Exception:  # noqa: BLE001
        logger.debug("ak_worker shutdown skipped", exc_info=True)
    try:
        from core.paper.rebalance.auto_worker import rebalance_auto_worker
        from core.t0.auto_worker import t0_auto_worker

        # 进程退出只停线程。stop() 默认会把开关写成关，下次启动就恢复不回来。
        t0_auto_worker.stop(persist=False)
        rebalance_auto_worker.stop(persist=False)
    except Exception:  # noqa: BLE001
        logger.debug("auto worker shutdown skipped", exc_info=True)


app = FastAPI(
    title="QuantLab · 量化交易",
    description="QuantLab 量化交易 Web（融合 AI）：业务模块 + 全局 AI 命令",
    version="0.1.0",
    lifespan=_app_lifespan,
)

app.include_router(meta.router)
app.include_router(chat.router)
app.include_router(paper.router)
app.include_router(strategy.router)
app.include_router(daily.router)
app.include_router(quant.router)
app.include_router(quant_config.router)
app.include_router(quant_research.router)
app.include_router(quant_cluster.router)
app.include_router(quant_backtest.router)
app.include_router(quant_dashboard.router)
app.include_router(quant_yhat_tf.router)
app.include_router(watching.router)
app.include_router(evals.router)
app.include_router(platform.router)
app.include_router(live_ws.router)


@app.get("/")
def index() -> RedirectResponse:
    """根路径进入仪表盘。"""
    return RedirectResponse(url="/dashboard", status_code=302)


@app.get("/chat")
def chat_page(tab: str | None = None) -> RedirectResponse:
    """全屏对话已下线：统一走顶栏 AI 抽屉（⌘K）；旧书签重定向。"""
    if tab == "platform":
        return RedirectResponse(url="/follow", status_code=302)
    return RedirectResponse(url="/watching", status_code=302)


@app.get("/platform")
def platform_page() -> RedirectResponse:
    """收盘纸面日更已下线。开盘调仓在交易执行。"""
    return RedirectResponse(url="/follow", status_code=302)


@app.get("/data")
def data_page() -> HTMLResponse:
    """数据中心：概览定观察池只数并对齐；为这份名单写日 K / 5m 与新闻舆情，并物化特征。"""
    return HTMLResponse(
        render_tool_html("data"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/quant")
def quant_page() -> HTMLResponse:
    return HTMLResponse(
        render_tool_html("quant"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/watching")
def watching_page() -> HTMLResponse:
    return HTMLResponse(
        render_tool_html("watching"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/dashboard")
def dashboard_page() -> HTMLResponse:
    """仪表盘：全局 KPI · 净值曲线 · 板块热力 · 信号告警。"""
    return HTMLResponse(
        render_tool_html("dashboard"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/market-prior")
def market_prior_page() -> HTMLResponse:
    """市场先验：概览 · 跨市场 · 事件暴露 · Regime 只读。"""
    return HTMLResponse(
        render_tool_html("strategy"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/strategy")
def strategy_page() -> RedirectResponse:
    """旧「策略中心」地址；页面已改为市场先验。策略晋级 API 仍是 /api/strategy。"""
    return RedirectResponse(url="/market-prior", status_code=302)


@app.get("/replay")
def replay_page() -> HTMLResponse:
    return HTMLResponse(
        render_tool_html("replay"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/follow")
def follow_page() -> HTMLResponse:
    return HTMLResponse(
        render_tool_html("follow"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/paper")
def paper_page() -> RedirectResponse:
    """旧「纸面」入口并入交易执行；API 仍为 /api/paper（内部 canonical）。"""
    return RedirectResponse(url="/follow", status_code=302)


@app.get("/yhat-l")
def yhat_l_page() -> HTMLResponse:
    """模型中心 · Arm·L：四头 LightGBM Holdout；仅 ⌘⇧K 入口；不写生产 score。"""
    return HTMLResponse(
        render_tool_html("yhat_l"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-t")
def yhat_t_page() -> HTMLResponse:
    """模型中心 · Arm·T：四头 Transformer Holdout；仅 ⌘⇧K 入口；不写生产 score。"""
    return HTMLResponse(
        render_tool_html("yhat_t"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-r")
def yhat_r_page() -> HTMLResponse:
    """模型中心 · Arm·R：四头 Ridge Holdout；仅 ⌘⇧K 入口；不写生产 score。"""
    return HTMLResponse(
        render_tool_html("yhat_r"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-hl")
def yhat_hl_page() -> HTMLResponse:
    """模型中心 · Horizon·L：ŷ_τ30…90 Ridge+LightGBM 基线；仅 ⌘⇧K；启用在研究枢纽。"""
    return HTMLResponse(
        render_tool_html("yhat_hl"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-ht")
def yhat_ht_page() -> HTMLResponse:
    """模型中心 · Horizon·T：ŷ_τ30…90 Transformer 验证；仅 ⌘⇧K；一期不写 live。"""
    return HTMLResponse(
        render_tool_html("yhat_ht"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-h")
def yhat_h_page() -> RedirectResponse:
    """旧 Horizon 入口 → Horizon·L 基线。"""
    return RedirectResponse(url="/yhat-hl", status_code=302)


@app.get("/yhat-bt")
def yhat_bt_page() -> HTMLResponse:
    """回测中心：拼三家工厂已落盘的研究套。仅 ⌘⇧K 入口；不写生产 score。"""
    return HTMLResponse(
        render_tool_html("yhat_bt"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/yhat-tf")
def yhat_tf_page() -> RedirectResponse:
    """旧模型中心入口 → Arm·T 工厂。"""
    return RedirectResponse(url="/yhat-t", status_code=302)


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.middleware("http")
async def _static_no_store(request, call_next):
    """嵌套 ES module 无 ?v= 时避免浏览器 304 旧脚本。"""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
