"""量化研究台 API — backtesting。"""

from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from web import deps
from web.schemas import (
    AbCompareRequest,
    PaperReplayBacktestRequest,
    ReturnModelFitRequest,
    ReturnModelPromoteRequest,
    T0BacktestRequest,
)

router = APIRouter(tags=["quant"])


def _normalize_score_backend(raw: Any) -> str:
    from core.research.return_tree import normalize_rebalance_score_backend

    return normalize_rebalance_score_backend(raw)


_T0_RULE_KEYS = (
    "fill_mode_sell_then_buy",
    "fill_mode_buy_then_sell",
    "y_tw_enter",
    "y_tw_strong",
    "y_tw_enter_amount",
    "y_tw_strong_amount",
    "y_tw_vote_margin",
    "y_tw_midpoint",
    "t0_last_leg1_hm",
    "t0_price_space_gate",
    "t0_price_space_max_dev_pct",
    "t0_price_space_prev_dev_pct",
    "t0_round_ratio",
    "t0_max_position_pct",
    "t0_slots_max_rounds",
    "t0_slots_enabled",
    "y_tau_exit_price_skip_buy_then_sell",
    "y_tau_exit_price_mult_buy_then_sell",
    "y_tau_exit_price_skip_sell_then_buy",
    "y_tau_exit_price_mult_sell_then_buy",
    "y_tau_exit_price_bias_buy_then_sell",
    "y_tau_exit_price_move_min_buy_then_sell",
    "y_tau_exit_price_move_max_buy_then_sell",
    "y_tau_exit_price_bias_sell_then_buy",
    "y_tau_exit_price_move_min_sell_then_buy",
    "y_tau_exit_price_move_max_sell_then_buy",
    "must_cover_same_day_sell_then_buy",
    "must_cover_same_day_buy_then_sell",
    "t0_pm_degrade_sell_then_buy",
    "t0_pm_degrade_buy_then_sell",
    "t0_pm_chase_interval_min_sell_then_buy",
    "t0_pm_chase_interval_min_buy_then_sell",
    "t0_stop_pct_buy_then_sell",
    "t0_stop_pct_sell_then_buy",
    "t0_stop_arm_bars",
    "t0_lock_win_arm_bars",
    "t0_lock_win_pct_buy_then_sell",
    "t0_lock_win_pct_sell_then_buy",
)


def _t0_backtest_kwargs(body: T0BacktestRequest) -> Dict[str, Any]:
    rules = {
        "t0_ratio": body.t0_ratio,
    }
    if body.fill_mode:
        rules["fill_mode"] = body.fill_mode
    if body.direction:
        rules["direction"] = body.direction
    rules["path_mode"] = "first_touch"
    for yk in _T0_RULE_KEYS:
        val = getattr(body, yk, None)
        if val is not None:
            rules[yk] = val
    rules["t0_stop_on_close"] = True

    code = (body.code or "").strip()
    from_paper = bool(body.from_paper)
    # 旧前端写死 code=茅台 且未声明 from_paper：视为「测全部模拟持仓」，勿当成单票研究
    legacy_default = code in {"茅台", "贵州茅台"} and body.codes is None
    if from_paper and legacy_default:
        code = ""
    from core.t0.config import t0_backtest_virtual_shares

    return {
        "code": code,
        "lookback": body.lookback,
        "initial_shares": t0_backtest_virtual_shares(rules, body.initial_shares),
        "initial_cash": body.initial_cash,
        "rules": rules,
        "from_paper": from_paper,
        "codes": body.codes,
        "score_model_role": body.score_model_role,
        "feature_set": body.feature_set,
    }

@router.post("/api/quant/t0-backtest")

def quant_t0_backtest(body: T0BacktestRequest) -> Dict[str, Any]:
    """做 T 回测。默认入队 ``GET /api/jobs/t0-backtest``；``sync=true`` 同步（单测）。"""
    try:
        kwargs = _t0_backtest_kwargs(body)
        if body.sync:
            return deps.quant.run_t0_backtest(**kwargs)
        return deps.quant.start_t0_backtest_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _portfolio_backtest_kwargs(body: PaperReplayBacktestRequest) -> Dict[str, Any]:
    return {
        "codes": body.codes,
        "lookback": body.lookback,
        "apply_costs": body.apply_costs,
        "fetch_fundamentals": body.fetch_fundamentals,
        "exclude_st": body.exclude_st,
        "min_avg_amount_pctile": body.min_avg_amount_pctile,
        "include_benchmark": body.include_benchmark,
        "benchmark_code": body.benchmark_code,
        "fusion_w_oo": body.fusion_w_oo,
        "fusion_w_oc": body.fusion_w_oc,
        "fuse_enter": body.fuse_enter,
        "fuse_strong": body.fuse_strong,
        # y_*>0；旧 y_τc_gt0 并入后不转发
        "y_oo_gt0": bool(body.y_oo_gt0) or bool(body.y_τc_gt0),
        "morph_gate_enabled": bool(body.morph_gate_enabled),
        "sentiment_gate_enabled": False,
        "oo_rank_max": body.oo_rank_max,
        "oo_rank_strong_max": body.oo_rank_strong_max,
        # 旧高阈 / 绝对名次闸已从 schema 删除；Pydantic 默认忽略 extras。y_τc_gt0 仅上方并入。
        "initial_cash": body.initial_cash,
        "fill_clock": body.fill_clock,
        "lot_base_amount": body.lot_base_amount,
        "lot_strong_amount": body.lot_strong_amount,
        "price_space_gate": body.price_space_gate,
        "score_model_role": body.score_model_role,
        "score_backend": _normalize_score_backend(body.score_backend),
        "feature_set": body.feature_set,
    }

@router.post("/api/quant/portfolio-backtest")

def quant_portfolio_backtest(body: PaperReplayBacktestRequest) -> Dict[str, Any]:
    """调仓回测。默认入队 ``GET /api/jobs/portfolio-backtest``；``sync=true`` 同步（单测）。"""
    try:
        kwargs = _portfolio_backtest_kwargs(body)
        if body.sync:
            return deps.quant.run_portfolio_backtest(**kwargs)
        return deps.quant.start_portfolio_backtest_job(**kwargs)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/last-portfolio-backtest")

def quant_last_portfolio_backtest() -> Dict[str, Any]:
    """最近一次成功产品回测（``/replay`` 刷新恢复，不重跑）。"""
    try:
        from core.signal.score_display import json_safe

        return json_safe(deps.quant.load_last_portfolio_backtest())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.get("/api/quant/last-t0-backtest")

def quant_last_t0_backtest() -> Dict[str, Any]:
    """最近一次成功做 T 回测（``/follow`` 刷新恢复，不重跑）。"""
    try:
        from core.signal.score_display import json_safe

        return json_safe(deps.quant.load_last_t0_backtest())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/param-grid")

def quant_param_grid() -> Dict[str, Any]:
    """参数网格已下线（lookback×K 属 TopK 研究探针；产品回测只认 paper_replay）。"""
    raise HTTPException(
        status_code=410,
        detail="参数网格已下线；产品回测只认 paper_replay / rank_lots",
    )

@router.post("/api/quant/portfolio-neutral-compare")

def quant_portfolio_neutral_compare() -> Dict[str, Any]:
    """中性化对照研究口已下线（ŷ 路径开关空转；日报也不再嵌入）。"""
    raise HTTPException(
        status_code=410,
        detail="中性化对照研究口已下线；产品回测只认 paper_replay / rank_lots",
    )

@router.post("/api/quant/ab-compare")

def quant_ab_compare(body: AbCompareRequest) -> Dict[str, Any]:
    """S2 · A/B 对照指纹。"""
    try:
        from core.ab_compare import build_ab_compare

        return build_ab_compare(
            label_a=body.label_a,
            label_b=body.label_b,
            result_a=body.result_a,
            result_b=body.result_b,
            config_a=body.config_a,
            config_b=body.config_b,
            note=body.note,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

@router.post("/api/quant/return-model/fit")

def quant_return_model_fit(body: ReturnModelFitRequest) -> Dict[str, Any]:
    """ŷ_oo 套槽拟合已下线。研究枢纽按所选臂走工厂拟合。"""
    del body
    raise HTTPException(
        status_code=410,
        detail="ŷ_oo 套槽拟合已下线。请在研究枢纽选择 Arm·R / L / T 后拟合。",
    )

@router.post("/api/quant/return-model/promote")

def quant_return_model_promote(body: ReturnModelPromoteRequest) -> Dict[str, Any]:
    """ŷ_oo 套槽晋级已下线。执行权重用工厂 enabled.live。"""
    del body
    raise HTTPException(
        status_code=410,
        detail="ŷ_oo 套槽晋级已下线。请在研究枢纽启用所选臂的执行版本。",
    )

@router.get("/api/quant/return-model/status")

def quant_return_model_status() -> Dict[str, Any]:
    try:
        return deps.quant.return_score_model_status()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
