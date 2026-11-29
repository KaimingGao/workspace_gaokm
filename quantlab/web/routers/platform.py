"""D1–D6 平台 API：jobs / memory / decisions / feedback / schedule / order prefill。"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from web import deps

router = APIRouter(tags=["platform"])


class MemoryBody(BaseModel):
    preferences: Dict[str, Any] = Field(default_factory=dict)


class FeedbackBody(BaseModel):
    paper_metrics: Optional[Dict[str, Any]] = None
    backtest_metrics: Optional[Dict[str, Any]] = None
    monitor_alerts: Optional[List[Any]] = None


class ScheduleBody(BaseModel):
    kind: str = Field(
        ...,
        description=(
            "watch_alert | daily_review | sentiment_scan | bars_warmup | minute_warmup | "
            "spot_refresh | fundamentals_warmup | paper_open_fill | validation_prepare | "
            "pre_market_ingest | concept_graph_refresh | macro_backfill | "
            "news_archive_poll | policy_driver_poll"
        ),
    )
    codes: Optional[List[str]] = None
    limit: int = 5
    simulate_buy: bool = False
    strategy: str = "short_conservative"
    force: bool = False
    # fundamentals_warmup
    ingest_history: Optional[bool] = True
    ingest_max_points: int = Field(default=8, ge=1, le=24)
    # validation_prepare（write_excludes 已废弃，忽略）
    write_excludes: bool = False
    warmup_bars: Optional[bool] = True
    warmup_sentiment: Optional[bool] = True
    # minute_warmup
    period: str = "5"
    cap: int = Field(default=25, ge=1, le=200)


class RecordAdviceBody(BaseModel):
    advice: Dict[str, Any]
    source: str = "api"
    session_id: str = ""
    persist: bool = True


class PrefillQuery(BaseModel):
    limit: int = 10
    fmt: str = "json"

@router.get("/api/jobs")

def list_jobs() -> Dict[str, Any]:
    return deps.platform.list_jobs()

@router.get("/api/jobs/{name}")

def get_job(name: str, progress: int = 0) -> Dict[str, Any]:
    """``progress=1``：轮询轻量快照（去掉大 result），避免 3MB JSON 拖垮前端。

    物化槽终态保留 track 摘要，并附上被挤掉的日线/分钟终态，供刷新后各自恢复。
    """
    from core.platform.job_progress import (
        job_registry,
        materialize_progress_job,
        refresh_progress_job,
    )
    from core.signal.score_display import json_safe

    name = str(name or "").strip()
    if not job_registry.has(name):
        raise HTTPException(status_code=404, detail="unknown job")
    out = deps.platform.get_job(name)
    if name == "materialize-l1l2":
        last = job_registry.slot(name).last_terminal_public()
        if last:
            out = {**out, "last_terminal": last}
    if progress and isinstance(out.get("job"), dict):
        job = dict(out["job"])
        if name == "materialize-l1l2":
            job = materialize_progress_job(job)
        elif name in ("minute-refresh", "bars-refresh"):
            job = refresh_progress_job(job, name)
        elif job.get("result") is not None:
            job["result"] = None
            job["result_omitted"] = True
        out = {**out, "job": job}
    # 完整 result 可能含 ±inf/NaN（旧内存 Job）；须清洗后再交给 Starlette
    return json_safe({**out, "canonical": True})

@router.post("/api/jobs/{name}/cancel")

def cancel_job(name: str, force: bool = False) -> Dict[str, Any]:
    """取消运行中任务。``force=true`` 时立即标失败并释放槽位（卡住的拉数线程仍可能在后台收尾）。"""
    from core.platform.job_progress import job_registry

    name = str(name or "").strip()
    if not job_registry.has(name):
        raise HTTPException(status_code=404, detail="unknown job")
    slot = job_registry.slot(name)
    if force:
        ok = slot.force_fail("用户强制结束")
        return {
            "ok": ok,
            "cancelled": ok,
            "forced": True,
            "job": slot.get(),
            "note": "已强制结束，可重新开跑" if ok else "当前无运行中任务",
        }
    ok = slot.request_cancel()
    return {
        "ok": ok,
        "cancelled": ok,
        "forced": False,
        "job": slot.get(),
        "note": "已请求取消" if ok else "当前无运行中任务",
    }

@router.get("/api/memory")

def get_memory() -> Dict[str, Any]:
    return deps.platform.get_memory()

@router.get("/api/prefs")

def get_prefs() -> Dict[str, Any]:
    """研究/回测默认偏好（已钳制 horizon 等）。"""
    return deps.platform.get_effective_prefs()

@router.put("/api/memory")

def put_memory(body: MemoryBody) -> Dict[str, Any]:
    return deps.platform.save_memory(body.preferences)

@router.get("/api/decisions")

def get_decisions(limit: int = 50) -> Dict[str, Any]:
    return deps.platform.list_decisions(limit=limit)

@router.post("/api/decisions/record")

def post_decision(body: RecordAdviceBody) -> Dict[str, Any]:
    out = deps.platform.record_advice(
        body.advice,
        source=body.source,
        session_id=body.session_id,
        persist=body.persist,
    )
    if not out.get("ok"):
        raise HTTPException(status_code=400, detail=out.get("error") or "record failed")
    return out

@router.post("/api/feedback/suggest")

def post_feedback(body: FeedbackBody) -> Dict[str, Any]:
    return deps.platform.suggest_feedback(
        paper_metrics=body.paper_metrics,
        backtest_metrics=body.backtest_metrics,
        monitor_alerts=body.monitor_alerts,
    )

@router.post("/api/schedule/run")

def post_schedule(body: ScheduleBody) -> Dict[str, Any]:
    out = deps.platform.run_schedule(
        body.kind,
        codes=body.codes,
        limit=body.limit,
        simulate_buy=body.simulate_buy,
        strategy=body.strategy,
        force=body.force,
        ingest_history=body.ingest_history,
        ingest_max_points=body.ingest_max_points,
        write_excludes=body.write_excludes,
        warmup_bars=body.warmup_bars,
        warmup_sentiment=body.warmup_sentiment,
        period=body.period,
        cap=body.cap,
    )
    if not out.get("ok"):
        raise HTTPException(status_code=400, detail=out.get("error") or "schedule failed")
    return out

@router.get("/api/schedule/job")

def schedule_job() -> Dict[str, Any]:
    out = deps.platform.get_job("schedule")
    return {**out, "deprecated": True, "canonical": "/api/jobs/schedule"}

@router.get("/api/schedule/last")

def schedule_last() -> Dict[str, Any]:
    return deps.platform.get_schedule_last()

@router.get("/api/audit/timeline")

def audit_timeline(limit: int = 40) -> Dict[str, Any]:
    """W2.5 · 决策 / 调度 / 告警 / promote 只读时间线。"""
    from web.audit_timeline import build_audit_timeline

    return build_audit_timeline(limit=limit)

@router.post("/api/audit/timeline/clear")

def audit_timeline_clear() -> Dict[str, Any]:
    """清空时间线日志：DecisionRecord + 最近告警快照。不改晋升 / 调度 last-run。"""
    out = deps.platform.clear_audit_timeline()
    if not out.get("ok"):
        raise HTTPException(status_code=500, detail=out.get("error") or "clear failed")
    return out

@router.get("/api/north-star")

def north_star(refresh: bool = True) -> Dict[str, Any]:
    """R0 · 产品北极星二级指标（纸面夏普/卡玛 · 拟合 · TTM · 拦截流水）。"""
    out = deps.platform.get_north_star(refresh=refresh)
    if not out.get("ok"):
        raise HTTPException(status_code=400, detail=out.get("error") or "north-star failed")
    return out

@router.get("/api/ops/sample-status")

def ops_sample_status() -> Dict[str, Any]:
    """样本运营覆盖（TTM / 财务 history / 纸面快照 / 拦截标注）。"""
    return deps.platform.get_sample_status()

@router.get("/api/ops/empty-fundamentals")

def ops_empty_fundamentals() -> Dict[str, Any]:
    """V0.5 · 空财务码列表（补拉或移出验证宇宙）。"""
    return deps.platform.get_empty_fundamentals()

@router.get("/api/ops/validation-hygiene")

def ops_validation_hygiene(as_of: str = "") -> Dict[str, Any]:
    """验证宇宙卫生：日线覆盖 + 空财务 + 舆情 history 面板。"""
    return deps.platform.get_validation_hygiene(as_of=as_of or None)


class ValidationPrepareBody(BaseModel):
    codes: Optional[List[str]] = None
    write_excludes: bool = False
    warmup_bars: bool = True
    warmup_sentiment: bool = True
    bars_limit: int = Field(default=60, ge=10, le=120)

@router.post("/api/ops/validation-prepare")

def ops_validation_prepare(body: ValidationPrepareBody | None = None) -> Dict[str, Any]:
    """一键准备验证宇宙（预热日线/舆情 news.db；write_excludes 已废弃忽略）。"""
    body = body or ValidationPrepareBody()
    return deps.platform.run_validation_prepare(
        codes=body.codes,
        write_excludes=body.write_excludes,
        warmup_bars=body.warmup_bars,
        warmup_sentiment=body.warmup_sentiment,
        bars_limit=body.bars_limit,
    )

@router.get("/api/ops/sentiment-as-of")

def ops_sentiment_as_of(code: str, as_of: str) -> Dict[str, Any]:
    """FS · 决策日 as_of 舆情面板（news.db PIT；不进 ŷ）。"""
    from core.sentiment import sentiment_as_of

    if not str(code or "").strip() or not str(as_of or "").strip():
        raise HTTPException(status_code=400, detail="需要 code 与 as_of")
    return sentiment_as_of(str(code).strip(), str(as_of).strip()[:10])

@router.get("/api/ops/data-quality")

def ops_data_quality() -> Dict[str, Any]:
    """D4 · 数据质量中心（覆盖率/财务多期/源审计/日历）。"""
    return deps.platform.get_data_quality()


class IngestNudgeBody(BaseModel):
    codes: Optional[List[str]] = None
    write: bool = True
    max_points: int = Field(default=8, ge=2, le=24)

@router.post("/api/ops/fundamentals-ingest-nudge")

def ops_fundamentals_ingest_nudge(body: IngestNudgeBody | None = None) -> Dict[str, Any]:
    """DC3 · ann_missing TopN 催办 ingest（路径内运营）。"""
    body = body or IngestNudgeBody()
    return deps.platform.run_fundamentals_ingest_nudge(
        codes=body.codes,
        write=body.write,
        max_points=body.max_points,
    )

@router.get("/api/ops/factor-health")

def ops_factor_health() -> Dict[str, Any]:
    """X3 · 生产面因子健康（proxy / 无源权重）。"""
    from core.signal.factors.meta.health import assess_factor_health

    return assess_factor_health()

@router.get("/api/ops/source-audit")

def ops_source_audit(lookback: int = 40) -> Dict[str, Any]:
    """D1 · live/回测源一致性审计。"""
    return deps.platform.get_source_audit(lookback=lookback)

@router.get("/api/ops/maturity-gate")

def ops_maturity_gate() -> Dict[str, Any]:
    """V5 · 策略验证成熟闸门只读评估。"""
    return deps.platform.get_maturity_gate()

@router.post("/api/ops/validation-pack")

def ops_validation_pack(body: dict = None) -> Dict[str, Any]:
    """V4.1 · 导出策略验证包（JSON + markdown）。"""
    body = body or {}
    return deps.platform.export_validation_pack(
        backtest_result=(body or {}).get("result") or (body or {}).get("backtest"),
        note=str((body or {}).get("note") or ""),
    )

@router.post("/api/ops/fit-gap")

def ops_fit_gap(body: dict = None) -> Dict[str, Any]:
    """V1.3 · 回测–纸面拟合落差启发式归因。"""
    body = body or {}
    return deps.platform.get_fit_gap(
        backtest_result=(body or {}).get("result") or (body or {}).get("backtest")
    )

@router.get("/api/alerts/last")

def alerts_last() -> Dict[str, Any]:
    """最近一次出站告警（页内铃铛 / Notification）。"""
    from web.audit_timeline import read_alerts_last

    return read_alerts_last()

@router.get("/api/orders/prefill")

def orders_prefill(limit: int = 10, fmt: str = "json") -> Any:
    if fmt not in ("json", "csv"):
        raise HTTPException(status_code=400, detail="fmt must be json|csv")
    return deps.platform.order_prefill(limit=limit, fmt=fmt)
