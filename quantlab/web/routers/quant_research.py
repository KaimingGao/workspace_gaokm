"""量化研究台 API — factor research。"""

from typing import Any, Dict, List

from fastapi import APIRouter, Body, HTTPException, Query

from web import deps
from web.schemas import (
    CrossSectionRequest,
    FactorCsIcRequest,
    ExprEvalRequest,
    FactorExperimentRequest,
    FactorOlsPoolRequest,
    OoRankRequest,
    TcRankRequest,
    T30LgbRequest,
    T45LgbRequest,
    T60LgbRequest,
    T75LgbRequest,
    T90LgbRequest,
    YhatHtEnableRequest,
    YhatHtFitRequest,
    TcLgbRequest,
    ThresholdSuggestRequest,
    WeightSuggestRequest,
    YhatResidualShadowRequest,
    ResearchTaskRequest,
    RollGateRequest,
)

router = APIRouter(tags=["quant"])


def _with_research_universe_board(
    payload: Dict[str, Any], *, include_subset_ok: bool = False
) -> Dict[str, Any]:
    """合并看板快照；Web 主入口可附 ``watching_subset_ok``。"""
    from core.research_universe import build_research_universe_board

    board = build_research_universe_board(include_coverage=False)
    out = {**payload, "board": board}
    if include_subset_ok:
        out["watching_subset_ok"] = board.get("watching_subset_ok")
    return out


@router.get("/api/quant/factors")

def quant_factors() -> Any:
    return deps.quant.list_factors()

@router.get("/api/quant/factor-panel")

def quant_factor_panel(
    code: str = "茅台",
    with_experiment: bool = False,
    lookback: int = 120,
    horizon_days: int = 3,
) -> Dict[str, Any]:
    try:
        return deps.quant.build_factor_panel(
            code,
            lookback=lookback,
            horizon_days=horizon_days,
            with_experiment=with_experiment,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/cross-section")

def quant_cross_section(body: CrossSectionRequest) -> Dict[str, Any]:
    try:
        return deps.quant.run_cross_section(
            codes=body.codes,
            limit=body.limit,
            min_score=body.min_score,
            horizon_days=body.horizon_days,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/factor-experiment")

def quant_factor_experiment(body: FactorExperimentRequest) -> Dict[str, Any]:
    try:
        return deps.quant.run_factor_experiment(
            body.code,
            lookback=body.lookback,
            horizon_days=body.horizon_days,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/factor-ols")

def quant_factor_ols(body: FactorExperimentRequest) -> Dict[str, Any]:
    try:
        return deps.quant.run_factor_ols_experiment(
            body.code,
            lookback=body.lookback,
            horizon_days=body.horizon_days,
            ridge_lambda=body.ridge_lambda,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/factor-ols-pool")

def quant_factor_ols_pool(body: FactorOlsPoolRequest) -> Dict[str, Any]:
    """研究池堆叠时序 OLS；显式触发，默认不进页自动跑。"""
    try:
        return deps.quant.run_factor_ols_pool_experiment(
            lookback=body.lookback,
            horizon_days=body.horizon_days,
            watching_limit=body.watching_limit,
            ridge_lambda=body.ridge_lambda,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/tc-lgb")

def quant_tc_lgb(body: TcLgbRequest) -> Dict[str, Any]:
    """ŷ_τc 套槽拟合已下线。研究枢纽按所选臂走工厂拟合。"""
    del body
    raise HTTPException(
        status_code=410,
        detail="ŷ_τc 套槽拟合已下线。请在研究枢纽选择 Arm·R / L / T 后拟合。",
    )

@router.post("/api/quant/yhat-residual/shadow")

def quant_yhat_residual_shadow(body: YhatResidualShadowRequest) -> Dict[str, Any]:
    """ŷ 行业残差 on/off：同截面 TopK 重叠影子对照（不写盘）。"""
    try:
        return deps.quant.run_yhat_residual_shadow(
            watching_limit=body.watching_limit,
            top_k=body.top_k,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/tc-lgb/model")

def quant_tc_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τc 模型（``tau_lgb_model.json``）。"""
    try:
        return deps.quant.get_tau_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/oo-rank")

def quant_oo_rank(body: OoRankRequest) -> Dict[str, Any]:
    """ŷ_oo_rank 套槽拟合已下线。研究枢纽按所选臂走工厂拟合。"""
    del body
    raise HTTPException(
        status_code=410,
        detail="ŷ_oo_rank 套槽拟合已下线。请在研究枢纽选择 Arm·R / L / T 后拟合。",
    )

@router.get("/api/quant/oo-rank/model")

def quant_oo_rank_model() -> Dict[str, Any]:
    """读取 ŷ_oo_rank 研究台：优先上次拟合草稿，否则已启用研究/执行套。"""
    try:
        return deps.quant.get_oo_rank_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/tc-rank")

def quant_tc_rank(body: TcRankRequest) -> Dict[str, Any]:
    """ŷ_τc_rank 套槽拟合已下线。研究枢纽按所选臂走工厂拟合。"""
    del body
    raise HTTPException(
        status_code=410,
        detail="ŷ_τc_rank 套槽拟合已下线。请在研究枢纽选择 Arm·R / L / T 后拟合。",
    )

@router.get("/api/quant/tc-rank/model")

def quant_tc_rank_model() -> Dict[str, Any]:
    """读取 ŷ_τc_rank 研究台：优先上次拟合草稿，否则已启用研究/执行套。"""
    try:
        return deps.quant.get_tc_rank_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/model-versions")
def quant_model_versions(
    head: str = Query(..., description="oo | tau | oo_rank | tc_rank"),
    role: str = Query("research", description="research | live"),
) -> Dict[str, Any]:
    """四头研究/执行套历史版本列表（按拟合时间）。"""
    try:
        from core.research.model_versions import list_suite_versions

        return list_suite_versions(head, role)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/model-versions/preview")
def quant_model_versions_preview(
    head: str = Query(..., description="oo | tau | oo_rank | tc_rank"),
    role: str = Query("research", description="research | live"),
    version_id: str = Query(..., description="版本 id（拟合时间戳）"),
) -> Dict[str, Any]:
    """预览历史版本面板（不写槽、不启用）。"""
    try:
        from core.research.model_versions import preview_suite_version

        out = preview_suite_version(head, role, version_id)
        if not out.get("success"):
            raise HTTPException(
                status_code=404, detail=out.get("error") or "version not found"
            )
        return out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/model-versions/restore")
def quant_model_versions_restore(
    body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """把历史版本写回当前研究/执行槽，并刷新卡头展示。"""
    try:
        from core.research.model_versions import restore_suite_version

        head = str((body or {}).get("head") or "")
        role = str((body or {}).get("role") or "research")
        version_id = str((body or {}).get("version_id") or "")
        out = restore_suite_version(head, role, version_id)
        if not out.get("success"):
            raise HTTPException(status_code=400, detail=out.get("error") or "restore failed")
        return out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/model-versions/delete")
def quant_model_versions_delete(
    body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """删除版本库中的指定版本（不改当前槽）。"""
    try:
        from core.research.model_versions import delete_suite_version

        head = str((body or {}).get("head") or "")
        role = str((body or {}).get("role") or "research")
        version_id = str((body or {}).get("version_id") or "")
        out = delete_suite_version(head, role, version_id)
        if not out.get("success"):
            raise HTTPException(status_code=400, detail=out.get("error") or "delete failed")
        return out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/model-versions/purge-incomplete")
def quant_model_versions_purge_incomplete(
    body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """清理版本库里的残缺包（样本/特征过少）。"""
    try:
        from core.research.model_versions import purge_incomplete_versions

        head = str((body or {}).get("head") or "")
        role = str((body or {}).get("role") or "research")
        return purge_incomplete_versions(head, role)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/roll-gate")
def quant_roll_gate(
    body: RollGateRequest = Body(default_factory=RollGateRequest),
) -> Dict[str, Any]:
    """滚动回测：沪深300 walk-forward，Lookback 100–1000、Holdout 1–10、验证轮数 1–30；后台 Job。

    轮询 ``GET /api/jobs/roll-gate?progress=1``；折表读 ``GET /api/quant/roll-gate/last``。
    """
    from core.research.roll_gate import start_roll_gate_job

    try:
        return start_roll_gate_job(
            lookback=body.lookback,
            holdout=body.holdout,
            folds=body.folds,
            ensembles=body.ensembles,
            arms=body.arms,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/roll-gate/progress")
def quant_roll_gate_progress() -> Dict[str, Any]:
    """滚动回测进度（内存快照 + Job 槽）。"""
    from core.platform.job_progress import roll_gate_job
    from core.research.roll_gate import progress_snapshot

    try:
        roll_gate_job.reclaim_if_stale()
    except Exception:  # noqa: BLE001
        pass
    job = roll_gate_job.get()
    snap = progress_snapshot()
    # 进度轮询不附逐日明细，避免大 JSON
    slim = {
        "status": snap.get("status"),
        "message": snap.get("message"),
        "fold": snap.get("fold"),
        "folds": snap.get("folds"),
        "job_id": snap.get("job_id"),
    }
    partial = snap.get("partial")
    if isinstance(partial, dict):
        slim["partial"] = {
            "success": partial.get("success"),
            "partial": partial.get("partial"),
            "job_id": partial.get("job_id") or snap.get("job_id"),
            "params": partial.get("params"),
            "window": partial.get("window"),
            "summary": partial.get("summary"),
            "finished_at": partial.get("finished_at"),
            "updated_at": partial.get("updated_at"),
            "folds": [
                {
                    "fold": f.get("fold"),
                    "eval_start": f.get("eval_start"),
                    "eval_end": f.get("eval_end"),
                    "fit_end": f.get("fit_end"),
                    "ok": f.get("ok"),
                    "error": f.get("error"),
                    "elapsed_s": f.get("elapsed_s"),
                    "oo": {
                        k: v
                        for k, v in (f.get("oo") or {}).items()
                        if k != "days"
                    }
                    if isinstance(f.get("oo"), dict)
                    else f.get("oo"),
                    "tc": {
                        k: v
                        for k, v in (f.get("tc") or {}).items()
                        if k != "days"
                    }
                    if isinstance(f.get("tc"), dict)
                    else f.get("tc"),
                    "oo_rank": {
                        k: v
                        for k, v in (f.get("oo_rank") or {}).items()
                        if k != "days"
                    }
                    if isinstance(f.get("oo_rank"), dict)
                    else f.get("oo_rank"),
                    "tc_rank": {
                        k: v
                        for k, v in (f.get("tc_rank") or {}).items()
                        if k != "days"
                    }
                    if isinstance(f.get("tc_rank"), dict)
                    else f.get("tc_rank"),
                }
                for f in (partial.get("folds") or [])
                if isinstance(f, dict)
            ],
        }
    return {"ok": True, "progress": slim, "job": job}


@router.get("/api/quant/roll-gate/last")
def quant_roll_gate_last() -> Dict[str, Any]:
    """读取上次滚动回测结果（含逐日明细）。"""
    from core.research.roll_gate import last_path, load_last, prepare_roll_gate_doc

    try:
        last = load_last()
        path = last_path()
        if not last:
            return {
                "success": False,
                "exists": False,
                "path": path,
                "note": "尚无滚动回测结果；请点「滚动回测」",
            }
        out = prepare_roll_gate_doc(last, path)
        out["exists"] = True
        out["path"] = path
        return out
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/roll-gate/history")
def quant_roll_gate_history() -> Dict[str, Any]:
    """滚动回测历史执行记录（近 30 次，新→旧，仅元数据）。"""
    from core.research.roll_gate import (
        HISTORY_LIMIT,
        attach_saved_at,
        last_path,
        list_history,
        load_last,
        run_meta,
    )

    try:
        runs = list_history(limit=HISTORY_LIMIT)
        if not runs:
            # 兼容本功能上线前已存在的 last：作为唯一可选记录
            last = load_last()
            if last:
                doc = attach_saved_at(dict(last), last_path())
                runs = [run_meta(doc, "last")]
        return {"ok": True, "limit": HISTORY_LIMIT, "runs": runs}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/roll-gate/history/{run_id}")
def quant_roll_gate_history_one(run_id: str) -> Dict[str, Any]:
    """按 run_id 读取某次历史结果（含逐日明细）；``last`` 表示当前 last。"""
    from core.research.roll_gate import (
        history_path,
        last_path,
        load_history,
        prepare_roll_gate_doc,
    )

    rid = str(run_id or "").strip()
    try:
        doc = load_history(rid)
        if not doc:
            raise HTTPException(status_code=404, detail="无此滚动回测历史记录")
        path = last_path() if rid == "last" else history_path(rid)
        out = prepare_roll_gate_doc(doc, path)
        out["exists"] = True
        out["path"] = path
        out["run_id"] = rid
        return out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/research-universe")

def quant_research_universe_get(coverage: bool = False) -> Dict[str, Any]:
    """日线研究宇宙看板：名单 KPI · ∩观察池 · 可选日线覆盖。分钟暖仓不读此名单。"""
    from core.research_universe import build_research_universe_board

    try:
        return build_research_universe_board(include_coverage=bool(coverage))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.put("/api/quant/research-universe")

def quant_research_universe_put(body: Dict[str, Any]) -> Dict[str, Any]:
    """写入研究宇宙 codes（默认可交易严筛，上限 2000）。不改观察池、不暖仓。"""
    from core.research_universe import save_research_universe

    try:
        saved = save_research_universe(body if isinstance(body, dict) else {})
        return _with_research_universe_board(saved)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/research-universe/rebuild-tradable")

def quant_research_universe_rebuild_tradable() -> Dict[str, Any]:
    """可交易严筛重建研究宇宙（日 K ∪ 现货）；不改观察池、不暖仓。运维分步用。"""
    from core.universe.tradable_screen import rebuild_tradable_research_universe

    try:
        saved = rebuild_tradable_research_universe()
        return _with_research_universe_board(saved)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/research-universe/reconcile-watching")

def quant_research_universe_reconcile_watching() -> Dict[str, Any]:
    """观察池裁成研究宇宙子集（``QUANTLAB_WATCHING_SUBSET_OF_RESEARCH``）。运维分步用。"""
    from core.watching.repository import reconcile_watching_to_research

    try:
        out = reconcile_watching_to_research()
        return _with_research_universe_board(out)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/research-universe/rebuild-and-reconcile")

def quant_research_universe_rebuild_and_reconcile() -> Dict[str, Any]:
    """重建研究宇宙并立刻对齐观察池（Web 单按钮主入口）。"""
    from core.universe.tradable_screen import rebuild_tradable_research_universe
    from core.watching.repository import reconcile_watching_to_research

    try:
        saved = rebuild_tradable_research_universe()
        rec = reconcile_watching_to_research()
        return _with_research_universe_board(
            {**saved, "reconcile": rec}, include_subset_ok=True
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/t30-lgb")

def quant_t30_lgb(body: T30LgbRequest) -> Dict[str, Any]:
    """ŷ_τ30：alpha_τh → P(窗相对收益>0) + 时间 OOS；可选 persist。

    ``persist=true`` / ``sync=true`` 同步；否则入队 ``GET /api/jobs/t30-lgb``。
    """
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=body.feature_set,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        persist=body.persist,
        force_promote=body.force_promote,
        note=body.note,
        persist_role=body.persist_role,
        holdout_trading_days=body.holdout_trading_days,
        cross_section_zscore=bool(body.cross_section_zscore),
    )
    try:
        if body.persist or body.sync:
            return deps.quant.run_t30_lgb_experiment(**kwargs)
        return deps.quant.start_t30_lgb_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/t30-lgb/model")

def quant_t30_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τ30 模型（若有）。"""
    try:
        return deps.quant.get_t30_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/t45-lgb")

def quant_t45_lgb(body: T45LgbRequest) -> Dict[str, Any]:
    """ŷ_τ45：alpha_τh → P(窗相对收益>0) + 时间 OOS；可选 persist。

    ``persist=true`` / ``sync=true`` 同步；否则入队 ``GET /api/jobs/t45-lgb``。
    """
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=body.feature_set,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        persist=body.persist,
        force_promote=body.force_promote,
        note=body.note,
        persist_role=body.persist_role,
        holdout_trading_days=body.holdout_trading_days,
        cross_section_zscore=bool(body.cross_section_zscore),
    )
    try:
        if body.persist or body.sync:
            return deps.quant.run_t45_lgb_experiment(**kwargs)
        return deps.quant.start_t45_lgb_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/t45-lgb/model")

def quant_t45_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τ45 模型（若有）。"""
    try:
        return deps.quant.get_t45_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/t60-lgb")

def quant_t60_lgb(body: T60LgbRequest) -> Dict[str, Any]:
    """ŷ_τ60：alpha_τh → P(窗相对收益>0) + 时间 OOS；可选 persist。

    ``persist=true`` / ``sync=true`` 同步；否则入队 ``GET /api/jobs/t60-lgb``。
    """
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=body.feature_set,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        persist=body.persist,
        force_promote=body.force_promote,
        note=body.note,
        persist_role=body.persist_role,
        holdout_trading_days=body.holdout_trading_days,
        cross_section_zscore=bool(body.cross_section_zscore),
    )
    try:
        if body.persist or body.sync:
            return deps.quant.run_t60_lgb_experiment(**kwargs)
        return deps.quant.start_t60_lgb_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/t60-lgb/model")

def quant_t60_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τ60 模型（若有）。"""
    try:
        return deps.quant.get_t60_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/t75-lgb")

def quant_t75_lgb(body: T75LgbRequest) -> Dict[str, Any]:
    """ŷ_τ75：alpha_τh → P(窗相对收益>0) + 时间 OOS；可选 persist。

    ``persist=true`` / ``sync=true`` 同步；否则入队 ``GET /api/jobs/t75-lgb``。
    """
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=body.feature_set,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        persist=body.persist,
        force_promote=body.force_promote,
        note=body.note,
        persist_role=body.persist_role,
        holdout_trading_days=body.holdout_trading_days,
        cross_section_zscore=bool(body.cross_section_zscore),
    )
    try:
        if body.persist or body.sync:
            return deps.quant.run_t75_lgb_experiment(**kwargs)
        return deps.quant.start_t75_lgb_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/t75-lgb/model")

def quant_t75_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τ75 模型（若有）。"""
    try:
        return deps.quant.get_t75_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/t90-lgb")

def quant_t90_lgb(body: T90LgbRequest) -> Dict[str, Any]:
    """ŷ_τ90：alpha_τh → P(窗相对收益>0) + 时间 OOS；可选 persist。

    ``persist=true`` / ``sync=true`` 同步；否则入队 ``GET /api/jobs/t90-lgb``。
    """
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=body.feature_set,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        persist=body.persist,
        force_promote=body.force_promote,
        note=body.note,
        persist_role=body.persist_role,
        holdout_trading_days=body.holdout_trading_days,
        cross_section_zscore=bool(body.cross_section_zscore),
    )
    try:
        if body.persist or body.sync:
            return deps.quant.run_t90_lgb_experiment(**kwargs)
        return deps.quant.start_t90_lgb_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/t90-lgb/model")

def quant_t90_lgb_model() -> Dict[str, Any]:
    """读取已 promote 的 ŷ_τ90 模型（若有）。"""
    try:
        return deps.quant.get_t90_lgb_model()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


_YHATH_HT_HEADS = frozenset({"t30", "t45", "t60", "t75", "t90"})


@router.post("/api/quant/yhat-ht/{head}/fit")
def quant_yhat_ht_fit(head: str, body: YhatHtFitRequest) -> Dict[str, Any]:
    """Horizon·T：序列 Transformer · BCE；入队 ``GET /api/jobs/yhat-ht-{head}``。"""
    from core.research.horizon_ht_desk import normalize_ht_train_stage

    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    suite = str(body.suite or "research").strip().lower()
    if suite not in ("research", "live"):
        suite = "research"
    holdout = 0 if suite == "live" else body.holdout_trading_days
    fs, stage = normalize_ht_train_stage(body.feature_set, body.train_stage)
    kwargs = dict(
        lookback=body.lookback,
        watching_limit=body.watching_limit,
        feature_set=fs,
        train_stage=stage,
        gap_trigger_pct=body.gap_trigger_pct,
        minute_period=body.minute_period,
        tau_hm=body.tau_hm,
        tau_end_hm=body.tau_end_hm,
        note=body.note,
        holdout_trading_days=holdout,
        suite=suite,
        cross_section_zscore=bool(body.cross_section_zscore),
        seq_len=body.seq_len,
        d_model=body.d_model,
        nlayers=body.nlayers,
        epochs=body.epochs,
        batch_size=body.batch_size,
        t_sample_pct=body.t_sample_pct,
    )
    try:
        if body.sync:
            return deps.quant.run_yhat_ht_experiment(h, **kwargs)
        return deps.quant.start_yhat_ht_job(h, **kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/yhat-ht/{head}/model")
def quant_yhat_ht_model(head: str) -> Dict[str, Any]:
    """读取 Horizon·T 最近一次工作态（``live/yhat_ht/{head}/last.json``）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    try:
        return deps.quant.get_yhat_ht_model(h)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/yhat-ht/versions")
def quant_yhat_ht_versions(
    head: str,
    suite: str = "research",
) -> Dict[str, Any]:
    """列出 Horizon·T 归档版本（``suite=research|live``）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    try:
        return deps.quant.list_yhat_ht_versions(h, suite=suite)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/yhat-ht/versions/preview")
def quant_yhat_ht_versions_preview(head: str, run_id: str) -> Dict[str, Any]:
    """回看一条 Horizon·T 归档（参数 / 指标 / 日志 / 曲线）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    try:
        return deps.quant.preview_yhat_ht_version(h, run_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/yhat-ht/versions/enable")
def quant_yhat_ht_versions_enable(body: YhatHtEnableRequest) -> Dict[str, Any]:
    """启用 Horizon·T 某一版本为研究套或执行套当前指针。"""
    h = str(body.head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {body.head}")
    try:
        return deps.quant.enable_yhat_ht_version(h, body.run_id, suite=body.suite)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/api/quant/yhat-ht/versions")
def quant_yhat_ht_delete_version(
    head: str,
    run_id: str,
    suite: str = "",
) -> Dict[str, Any]:
    """删一条 Horizon·T 归档（须 ``run_id``）；不改 last / 进行中 job。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    rid = str(run_id or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="run_id required")
    try:
        return deps.quant.delete_yhat_ht_version(h, rid, suite=suite or None)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/yhat-hl/{head}/versions")
def quant_yhat_hl_versions(head: str) -> Dict[str, Any]:
    """列出 Horizon·L 研究草稿归档（``live/yhat_hl/versions/{head}/``）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    try:
        return deps.quant.list_yhat_hl_versions(h)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/quant/yhat-hl/versions/preview")
def quant_yhat_hl_versions_preview(head: str, run_id: str) -> Dict[str, Any]:
    """回看一条 Horizon·L 归档（指标 / 超参 / 日志）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    try:
        return deps.quant.preview_yhat_hl_version(h, run_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/api/quant/yhat-hl/{head}/versions")
def quant_yhat_hl_delete_version(head: str, run_id: str = "") -> Dict[str, Any]:
    """删一条 Horizon·L 归档；不传 ``run_id`` 时删当前研究草稿（旧语义）。"""
    h = str(head or "").strip().lower()
    if h not in _YHATH_HT_HEADS:
        raise HTTPException(status_code=404, detail=f"unknown head: {head}")
    rid = str(run_id or "").strip()
    if not rid:
        try:
            return deps.quant.delete_horizon_lgb_last(h)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e)) from e
    try:
        return deps.quant.delete_yhat_hl_version(h, rid)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/quant/factor-cs-ic")

def quant_factor_cs_ic(body: FactorCsIcRequest) -> Dict[str, Any]:
    """S1 · 研究池逐因子日频截面 IC（Pearson + Spearman）；不写 config。"""
    try:
        return deps.quant.run_factor_cs_ic_experiment(
            lookback=body.lookback,
            horizon_days=body.horizon_days,
            watching_limit=body.watching_limit,
            min_names=body.min_names,
            pit_fundamentals=body.pit_fundamentals,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/weight-suggest")

def quant_weight_suggest(body: WeightSuggestRequest) -> Dict[str, Any]:
    try:
        return deps.quant.suggest_weights(
            body.code,
            lookback=body.lookback,
            horizon_days=body.horizon_days,
            use_cs_ic=body.use_cs_ic,
            watching_limit=body.watching_limit,
            run_oos_gate=body.run_oos_gate,
            oos_tol_pp=body.oos_tol_pp,
            ridge_lambda=body.ridge_lambda,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/threshold-suggest")

def quant_threshold_suggest(body: ThresholdSuggestRequest) -> Dict[str, Any]:
    try:
        return deps.quant.suggest_thresholds(
            body.code,
            lookback=body.lookback,
            use_watching=body.use_watching,
            watching_limit=body.watching_limit,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

_CORR_UNIVERSE = 40


def _watching_factor_items(limit: int = _CORR_UNIVERSE):
    """观察池前 N 只的日线截面因子分。

    只读 sub_scores，不走观察摘要（整池打分会超时，超时行没有 sub_scores）。
    """
    from core.data.service import get_research_service
    from core.signal.scorer import score_bars
    from core.watching.store import read_watching

    uni = read_watching()
    codes = [str(c).strip() for c in (uni.get("watchlist") or []) if str(c).strip()]
    cap = max(8, min(int(limit or _CORR_UNIVERSE), _CORR_UNIVERSE))
    codes = codes[:cap]
    if not codes:
        return [], "watching_bars", "观察池为空"
    packs = get_research_service().get_bars_batch(codes, limit=120)
    items: list = []
    for code, pack in zip(codes, packs):
        bars = pack.get("bars") if isinstance(pack, dict) else None
        if not isinstance(bars, list) or len(bars) < 20:
            continue
        scored = score_bars(bars, stock_code=code, mom3_hard_reject=False)
        subs = scored.get("sub_scores") if isinstance(scored, dict) else None
        if isinstance(subs, dict) and subs:
            items.append({"stock_code": code, "sub_scores": subs})
    note = "" if items else "观察池日线不足，没有截面因子分"
    return items, "watching_bars", note

@router.get("/api/quant/factor-ir")

def quant_factor_ir() -> Dict[str, Any]:
    """观察池当前截面因子分数的均值和离散。不是日频 Rank IC，不做年化。"""
    try:
        items, _source, empty_note = _watching_factor_items()
        if not items:
            return {"ok": True, "factors": [], "note": empty_note or "观察池还没有截面因子分"}

        factor_scores: Dict[str, List[float]] = {}
        for item in items:
            sub_scores = item.get("sub_scores") or {}
            for factor, score in sub_scores.items():
                factor_scores.setdefault(factor, []).append(float(score))

        factor_rows: List[Dict[str, Any]] = []
        for factor, scores in factor_scores.items():
            if len(scores) < 3:
                continue
            import statistics as _stats
            mean_score = _stats.mean(scores)
            std_score = _stats.stdev(scores) if len(scores) > 1 else 0.0
            factor_rows.append({
                "factor": factor,
                "mean_score": round(mean_score, 4),
                "std_score": round(std_score, 4),
                "sample_count": len(scores),
                "positive_rate": round(sum(1 for s in scores if s > 0) / len(scores) * 100, 1),
            })

        factor_rows.sort(key=lambda x: abs(x["mean_score"]), reverse=True)

        return {
            "ok": True,
            "factors": factor_rows,
            "note": f"基于 {len(items)} 只观察池票的截面因子分数，不是 IC",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/expr-eval")

def quant_expr_eval(body: ExprEvalRequest) -> Dict[str, Any]:
    """DSL 表达式因子求值：本票时序值与 IC，以及观察池截面 Rank IC。"""
    try:
        return deps.quant.eval_factor_expr(
            code=body.code,
            expr=body.expr,
            lookback=body.lookback,
            horizon_days=body.horizon_days,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/research-task")

def quant_research_task(body: ResearchTaskRequest) -> Dict[str, Any]:
    """按注册表跑一个研究头，并写入实验记录。"""
    try:
        return deps.quant.run_research_task(body.head, **(body.params or {}))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
