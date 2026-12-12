"""研究台因子 / ŷ_τ / 排序头请求模型。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from core.data.policy import BARS_DAILY_LOOKBACK
from core.watching.store import MODEL_FIT_MAX_SIZE

FIT_LOOKBACK_MIN = 100
# 与日 K / 日线物化窗对齐（core.data.policy.BARS_DAILY_LOOKBACK）
FIT_LOOKBACK_MAX = BARS_DAILY_LOOKBACK


class _CrossSectionZscore(BaseModel):
    """日截面 Z（产品固定开；False 拒）。"""

    cross_section_zscore: bool = Field(
        default=True,
        description="产品固定 True=日截面 z；False 已下线（训练窗全局 μ/σ）",
    )

    @field_validator("cross_section_zscore")
    @classmethod
    def _cs_z_only(cls, value: bool) -> bool:
        from core.research.feature_standardize import reject_global_zscore

        err = reject_global_zscore(value)
        if err:
            raise ValueError(err)
        return True


class RollGateRequest(BaseModel):
    """回测中心滚动回测参数。"""

    lookback: int = Field(default=300, ge=300, le=1000, description="训练回看窗交易日，300～1000")
    holdout: int = Field(default=1, ge=1, le=10, description="每折 Holdout 交易日，1～10")
    folds: int = Field(default=10, ge=1, le=30, description="连续验证轮数，1～30")
    ensembles: int = Field(default=1, ge=1, le=3, description="Ensemble 模型数，1～3；模型 k 用最近 k 段累积窗口训练，预测等权平均")
    arms: Optional[Dict[str, Literal["R", "L"]]] = Field(
        default=None, description="本次滚动回测四头臂；缺省读取研究枢纽当前臂"
    )

    @field_validator("arms")
    @classmethod
    def _arms_complete(cls, value):
        expected = {"oo", "tc", "oo_rank", "tc_rank"}
        if value is not None and set(value) != expected:
            raise ValueError("arms 必须且只能包含 oo、tc、oo_rank、tc_rank")
        return value


class CrossSectionRequest(BaseModel):
    codes: Optional[list] = None
    limit: int = Field(default=10, ge=1, le=30)
    min_score: Optional[float] = None
    horizon_days: int = Field(default=3, ge=1, le=3)


class ExprEvalRequest(BaseModel):
    """DSL 表达式因子求值请求。"""
    code: str = "茅台"
    expr: str = Field(default="ROC($close, 5)", min_length=1, description="DSL 表达式，如 ROC($close, 5)")
    lookback: int = Field(default=120, ge=40, le=500)
    horizon_days: int = Field(default=5, ge=1, le=20)


class FactorExperimentRequest(BaseModel):
    code: str = "茅台"
    lookback: int = Field(default=120, ge=40, le=500)
    horizon_days: int = Field(default=3, ge=1, le=10)
    ridge_lambda: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Ridge λ；0=普通 OLS（QR），>0 收缩斜率系数",
    )


class FactorOlsPoolRequest(BaseModel):
    lookback: int = Field(default=120, ge=40, le=500)
    horizon_days: int = Field(default=3, ge=1, le=10)
    watching_limit: int = Field(default=8, ge=2, le=20)
    ridge_lambda: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Ridge λ；0=普通 OLS（QR），>0 收缩斜率系数",
    )


class TcLgbRequest(_CrossSectionZscore):
    """τ→close ŷ_τc LightGBM 研究拟合（不写 ŷ_oo）。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    theme_boost: float = Field(default=1.5, ge=0.5, le=5.0)
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    deploy_full_sample: bool = Field(
        default=False,
        description=(
            "仅 persist_role=live：True=用上次 Holdout=0 全样本报告写入执行槽，"
            "研究套不动；因子表 OOS 仍溯源研究套"
        ),
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套模型；0=全样本",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（确认后强制启用）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="open | 09:45 | 10:30；缺省跟随 dual_score.enable_minute_tau（开则训 09:30…11:00 网格）",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:30…11:00（每 5m）；"
            "09:30=0 前缀（标签 open→close）；缺省跟随 enable_minute_tau / tau_hm"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/tau-lgb",
    )









class OoRankRequest(_CrossSectionZscore):
    """ŷ_oo_rank：单头 LambdaMART；成交 oo_rank=1..n；进合成 rank_score（买序/阈值）。"""

    lookback: int = Field(default=700, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=8,
        le=MODEL_FIT_MAX_SIZE,
        description=(
            f"观察池截断（默认满池 {MODEL_FIT_MAX_SIZE}）。"
            "截面 z 与损失宇宙均用该池（训练档已下线）。"
        ),
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="OOS holdout 交易日。默认 20，允许 1～60；拟合按请求值切分",
    )
    topk_track: int = Field(
        default=10, ge=2, le=40, description="OOS TopK 跑路对照宽度"
    )
    ndcg_k: int = Field(
        default=30, ge=2, le=40, description="OOS NDCG@K 的 K（与训练 truncation/早停对齐）"
    )
    l2: float = Field(
        default=2.0,
        ge=0.0,
        le=100.0,
        description="LambdaMART L2；默认 2（与 LAMBDARANK_L2 一致）",
    )
    backend: str = Field(
        default="auto",
        description="auto / lambdarank（同义）；ridge 拒",
        max_length=24,
    )
    persist: bool = Field(
        default=False,
        description="True=写入 LambdaMART 到模型文件（路径由 persist_role 决定；不重训）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    deploy_full_sample: bool = Field(
        default=False,
        description=(
            "仅 persist_role=live：True=用上次 Holdout=0 全样本报告写入执行槽，"
            "研究套不动；因子表 OOS 仍溯源研究套"
        ),
    )
    note: str = Field(default="", max_length=200)
    commit_research: bool = Field(
        default=False,
        description="后台拟合成功后在同一任务写入研究槽；persist=true 时忽略",
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/oo-rank",
    )

    @field_validator("backend")
    @classmethod
    def _rank_backend(cls, value: str) -> str:
        raw = str(value or "auto").strip().lower() or "auto"
        if raw in ("auto", "lambdarank", "lightgbm", "lgbm"):
            return "lambdarank" if raw != "auto" else "auto"
        raise ValueError("排序头仅支持 auto / lambdarank")


class TcRankRequest(OoRankRequest):
    """ŷ_τc_rank：单头 LambdaMART；标签 price[τ]→close[T]。启用只落盘；不进 fuse；进合成 rank_score（买序/阈值）。"""

    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/tc-rank",
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:30…11:00（与 ŷ_τc 同组滑条；09:30=0 前缀 open→close；"
            "省略默认 09:30）"
        ),
        max_length=5,
    )


class T30LgbRequest(_CrossSectionZscore):
    """ŷ_τ30 LightGBM：开盘 Z+≤τ 分钟特征（alpha_τh）→ P(窗相对收益>0)。进 ŷ_τw。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）；拟合只读本地 5m 缓存、不拉远端",
    )
    feature_set: str = Field(
        default="pool",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(
        default="5",
        max_length=4,
        description="分钟周期；默认 5m，与做 T 回测一致",
    )
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（仅调试）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="兼容旧字段；优先用 tau_end_hm",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:35…11:00（每 5m）；"
            "网格自 09:35 至该钟共用一套模型（仅分钟；09:30 上抬）；缺省满格至 11:00"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/t30-lgb",
    )


class T45LgbRequest(_CrossSectionZscore):
    """ŷ_τ45 LightGBM：开盘 Z+≤τ 分钟特征（alpha_τh）→ P(窗相对收益>0)。进 ŷ_τw。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）；拟合只读本地 5m 缓存、不拉远端",
    )
    feature_set: str = Field(
        default="pool",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(
        default="5",
        max_length=4,
        description="分钟周期；默认 5m，与做 T 回测一致",
    )
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（仅调试）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="兼容旧字段；优先用 tau_end_hm",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:35…11:00（每 5m）；"
            "网格自 09:35 至该钟共用一套模型（仅分钟；09:30 上抬）；缺省满格至 11:00"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/t45-lgb",
    )


class T60LgbRequest(_CrossSectionZscore):
    """ŷ_τ60 LightGBM：开盘 Z+≤τ 分钟特征（alpha_τh）→ P(窗相对收益>0)。进 ŷ_τw。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）；拟合只读本地 5m 缓存、不拉远端",
    )
    feature_set: str = Field(
        default="pool",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(
        default="5",
        max_length=4,
        description="分钟周期；默认 5m，与做 T 回测一致",
    )
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（仅调试）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="兼容旧字段；优先用 tau_end_hm",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:35…11:00（每 5m）；"
            "网格自 09:35 至该钟共用一套模型（仅分钟；09:30 上抬）；缺省满格至 11:00"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/t60-lgb",
    )


class T75LgbRequest(_CrossSectionZscore):
    """ŷ_τ75 LightGBM：开盘 Z+≤τ 分钟特征（alpha_τh）→ P(窗相对收益>0)。进 ŷ_τw。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）；拟合只读本地 5m 缓存、不拉远端",
    )
    feature_set: str = Field(
        default="pool",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(
        default="5",
        max_length=4,
        description="分钟周期；默认 5m，与做 T 回测一致",
    )
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（仅调试）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="兼容旧字段；优先用 tau_end_hm",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:35…11:00（每 5m）；"
            "网格自 09:35 至该钟共用一套模型（仅分钟；09:30 上抬）；缺省满格至 11:00"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/t75-lgb",
    )


class BarsRefreshRequest(BaseModel):
    """观察池日线更新（不跑 OLS 分组）。"""

    lookback: int = Field(
        default=BARS_DAILY_LOOKBACK,
        ge=FIT_LOOKBACK_MIN,
        le=FIT_LOOKBACK_MAX,
    )
    watching_limit: int = Field(default=MODEL_FIT_MAX_SIZE, ge=3, le=MODEL_FIT_MAX_SIZE)
    mode: str = Field(
        default="topup",
        description="topup=只补缺日（短仓/前复权重锚才整窗替换）；full=整窗覆盖存量（仓坏/复权兜底）",
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认入队 Job，轮询 GET /api/jobs/bars-refresh",
    )


class MaterializeRequest(BaseModel):
    """独立物化 L1 Feature Lake / L2 DayCube（不训模型、不出 ŷ）。"""

    families: List[str] = Field(
        default_factory=lambda: ["oo", "tc"],
        description="L1 family：oo / tc / oo_rank",
    )
    clocks: List[str] = Field(
        default_factory=lambda: ["open"],
        description="L2 clock：open 或 tau_HHMM",
    )
    do_l1: bool = True
    do_l1_tau_grid: bool = Field(
        default=False,
        description="物化训练网格 tc_HHMM L1（τc∪窗头；须本地 5m）",
    )
    do_l2: bool = True
    do_session_open_l2: bool = Field(
        default=False,
        description="盘中补齐会话日官方 open L2（今开行情 + ≤T−1 日线落盘）",
    )
    cycle_day: Optional[str] = Field(
        default=None,
        description="会话日 YYYY-MM-DD；do_session_open_l2 时默认 oo_cycle_date()",
    )
    lookback: int = Field(
        default=BARS_DAILY_LOOKBACK,
        ge=FIT_LOOKBACK_MIN,
        le=FIT_LOOKBACK_MAX,
        description="日线 L1 与 open L2 共用回看交易日；分钟钟 L2 用内部近端短窗",
    )
    watching_limit: int = Field(default=MODEL_FIT_MAX_SIZE, ge=3, le=MODEL_FIT_MAX_SIZE)
    sync: bool = Field(
        default=False,
        description="true=同步；默认 Job，轮询 GET /api/jobs/materialize-l1l2",
    )


class MinuteRefreshRequest(BaseModel):
    """观察池 5m 分钟线预热（ŷ_τc / T0 回测）。"""

    period: str = Field(default="5", description="分钟周期；默认 5m")
    watching_limit: int = Field(default=MODEL_FIT_MAX_SIZE, ge=3, le=MODEL_FIT_MAX_SIZE)
    mode: str = Field(
        default="full",
        description="full=强更（已 Ready 跳过）；topup=增量补齐（近窗缺根会再拉）",
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认入队 Job，轮询 GET /api/jobs/minute-refresh",
    )


class T90LgbRequest(_CrossSectionZscore):
    """ŷ_τ90 LightGBM：开盘 Z+≤τ 分钟特征（alpha_τh）→ P(窗相对收益>0)。进 ŷ_τw。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）；拟合只读本地 5m 缓存、不拉远端",
    )
    feature_set: str = Field(
        default="pool",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(
        default="5",
        max_length=4,
        description="分钟周期；默认 5m，与做 T 回测一致",
    )
    persist: bool = Field(
        default=False,
        description="True=人审写入模型文件（路径由 persist_role 决定）",
    )
    persist_role: str = Field(
        default="live",
        description="research=报告→研究槽；live=研究槽→执行槽（晋级）",
    )
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description="近 N 个交易日不进训练（Holdout）；只训前段一套",
    )
    force_promote: bool = Field(
        default=False,
        description="True=跳过 OOS promote 闸（仅调试）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(
        default=None,
        description="兼容旧字段；优先用 tau_end_hm",
        max_length=8,
    )
    tau_end_hm: Optional[str] = Field(
        default=None,
        description=(
            "训练前缀终点 09:35…11:00（每 5m）；"
            "网格自 09:35 至该钟共用一套模型（仅分钟；09:30 上抬）；缺省满格至 11:00"
        ),
        max_length=8,
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认 persist=false 时入队 Job，轮询 GET /api/jobs/t90-lgb",
    )


class YhatHtFitRequest(_CrossSectionZscore):
    """Horizon·T：盘中 α_τh 钟点近端序列 Transformer · BCE → P(窗相对收益>0)。"""

    lookback: int = Field(default=120, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    watching_limit: int = Field(
        default=MODEL_FIT_MAX_SIZE,
        ge=2,
        le=MODEL_FIT_MAX_SIZE,
        description=f"观察池上限（默认满池 {MODEL_FIT_MAX_SIZE}）",
    )
    feature_set: str = Field(
        default="hs300",
        max_length=16,
        description="拟合宇宙：pool=观察池；hs300=沪深300成分",
    )
    train_stage: str = Field(
        default="",
        max_length=16,
        description="空=单段；pretrain=大池预训练；chain=大池→沪深300；finetune 单独发视为沪深300从头",
    )
    gap_trigger_pct: float = Field(default=2.0, ge=0.5, le=10.0)
    minute_period: str = Field(default="5", max_length=4)
    holdout_trading_days: int = Field(default=10, ge=0, le=60)
    suite: str = Field(
        default="research",
        max_length=16,
        description="research=研究套；live=执行套（强制 Holdout=0）",
    )
    note: str = Field(default="", max_length=200)
    tau_hm: Optional[str] = Field(default=None, max_length=8)
    tau_end_hm: Optional[str] = Field(
        default=None,
        description="训练前缀终点 09:35…11:00；缺省满格至 11:00",
        max_length=8,
    )
    seq_len: int = Field(
        default=10,
        ge=2,
        le=48,
        description="盘中近端钟点数：决策日 open→τ 路径上保留最近 L 步 α_τh（含 τ）",
    )
    d_model: int = Field(default=128, ge=16, le=256)
    nlayers: int = Field(default=2, ge=1, le=4)
    epochs: int = Field(default=10, ge=1, le=40)
    batch_size: int = Field(default=1024, ge=16, le=4096)
    t_sample_pct: float = Field(
        default=100.0,
        ge=0.1,
        le=100.0,
        description="相对 Holdout 训练段采样 %；100=不截断",
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认入队 GET /api/jobs/yhat-ht-{head}",
    )


class YhatHtEnableRequest(BaseModel):
    """启用 Horizon·T 某一版本为研究套或执行套当前指针。"""

    head: str = Field(..., max_length=8)
    run_id: str = Field(..., max_length=160)
    suite: str = Field(default="research", max_length=16)


class FactorCsIcRequest(BaseModel):
    """S1 · 研究池逐因子日频截面 IC。"""

    lookback: int = Field(default=120, ge=40, le=500)
    horizon_days: int = Field(default=3, ge=1, le=10)
    watching_limit: int = Field(default=12, ge=3, le=30)
    min_names: int = Field(default=5, ge=3, le=20)
    pit_fundamentals: bool = True


class AbCompareRequest(BaseModel):
    """S2 · A/B 对照指纹。"""

    label_a: str = "A"
    label_b: str = "B"
    result_a: Optional[dict] = None
    result_b: Optional[dict] = None
    config_a: Optional[dict] = None
    config_b: Optional[dict] = None
    note: str = ""


class ReturnModelFitRequest(_CrossSectionZscore):
    """拟合 ŷ_oo LightGBM 并可选落研究草稿。"""

    codes: Optional[list] = None
    lookback: int = Field(default=600, ge=FIT_LOOKBACK_MIN, le=FIT_LOOKBACK_MAX)
    horizon_days: int = Field(default=1, ge=1, le=10)
    watching_limit: int = Field(default=MODEL_FIT_MAX_SIZE, ge=3, le=MODEL_FIT_MAX_SIZE)
    ridge_lambda: float = Field(
        default=1.0,
        ge=0.0,
        le=100.0,
        description="兼容旧请求体；ŷ_oo 已切 LightGBM，不参与拟合",
    )
    min_samples: int = Field(default=24, ge=8, le=500)
    save_draft: bool = True
    holdout_trading_days: int = Field(
        default=20,
        ge=0,
        le=60,
        description=(
            "近 N 个交易日 Holdout，只测不训（与 ŷ_oo 卡片 Holdout 共用）；"
            "允许 0～60；0=全样本训练（晋级执行重训）"
        ),
    )
    sync: bool = Field(
        default=False,
        description="true=同步跑（单测）；默认入队 Job，轮询 GET /api/jobs/oo-lgb",
    )


class ReturnModelPromoteRequest(BaseModel):
    note: str = ""
    persist_role: str = Field(
        default="live",
        description="research=草稿→研究槽（回测）；live=研究槽→执行槽（晋级）",
    )
    refit_full_sample: bool = Field(
        default=False,
        description=(
            "仅 persist_role=live：True=用当前草稿（Holdout=0 全样本重训）写入执行槽，"
            "研究套不动；门禁 OOS 仍溯源研究套"
        ),
    )


class WeightSuggestRequest(BaseModel):
    code: str = "茅台"
    lookback: int = Field(default=120, ge=40, le=500)
    horizon_days: int = Field(default=3, ge=1, le=10)
    use_cs_ic: bool = Field(
        default=True,
        description="优先用研究池截面 IC/ICIR 驱动建议；池不足回退单票",
    )
    watching_limit: int = Field(default=12, ge=3, le=30)
    run_oos_gate: bool = Field(
        default=True,
        description=(
            "兼容旧开关；ŷ_oo 已切 LightGBM 后 weights 不进打分，"
            "门禁固定解耦跳过（看 IC/健康后人审）"
        ),
    )
    oos_tol_pp: float = Field(default=1.0, ge=0.0, le=10.0)
    ridge_lambda: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="嵌入 OLS 回退时的 Ridge λ；0=普通 OLS",
    )


class ThresholdSuggestRequest(BaseModel):
    code: str = "茅台"
    lookback: int = Field(default=120, ge=40, le=500)
    use_watching: bool = False
    watching_limit: int = Field(default=5, ge=2, le=10)


class ResearchTaskRequest(BaseModel):
    """已登记研究头的统一入口。params 传给对应 run_*_experiment。"""

    head: str = Field(min_length=1)
    params: Dict[str, Any] = Field(default_factory=dict)


class YhatResidualShadowRequest(BaseModel):
    """ŷ 行业残差 on/off 影子对照（不写盘）。"""

    watching_limit: int = Field(default=36, ge=3, le=80)
    top_k: int = Field(default=10, ge=3, le=40)


