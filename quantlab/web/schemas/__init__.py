"""FastAPI 请求体模型（按域拆分；``from web.schemas import X`` 仍可用）。"""

from __future__ import annotations

from web.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ChatAsyncResponse,
)

from web.schemas.paper import (
    PaperRunRequest,
    PaperRebalanceRequest,
    PaperBuyRequest,
    PaperDepositRequest,
    PaperCostModelRequest,
    PaperSellRequest,
    T0BacktestRequest,
    PaperT0Request,
    PaperT0AutoRequest,
    PaperT0WorkerRequest,
    PaperT0DeleteRequest,
    PaperT0IntradayClearRequest,
    PaperExecutionPatchRequest,
)

from web.schemas.strategy_ops import (
    StrategyPromoteRequest,
    EvalRunRequest,
    DailyRunRequest,
)

from web.schemas.watching import (
    WatchingWatchAdd,
    WatchingWatchRemove,
    WatchingSyncPaper,
    WatchingFile,
    WatchingMaxSize,
)

from web.schemas.research import (
    RollGateRequest,
    CrossSectionRequest,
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
    BarsRefreshRequest,
    MaterializeRequest,
    MinuteRefreshRequest,
    FactorCsIcRequest,
    AbCompareRequest,
    ReturnModelFitRequest,
    ReturnModelPromoteRequest,
    WeightSuggestRequest,
    ThresholdSuggestRequest,
    YhatResidualShadowRequest,
    ResearchTaskRequest,
)

from web.schemas.config import (
    ScoringFloorsRequest,
    StanceThresholdsRequest,
    SentimentPriorRequest,
    MarketPriorRequest,
    DualScoreRequest,
)

from web.schemas.backtest import (
    PaperReplayBacktestRequest,
)

from web.schemas.quant_misc import (
    QuantReportRequest,
    QuantInterpretRequest,
    QuantReportDeleteRequest,
)

__all__ = [
    "ChatRequest",
    "ChatResponse",
    "ChatAsyncResponse",
    "PaperRunRequest",
    "PaperRebalanceRequest",
    "PaperBuyRequest",
    "PaperDepositRequest",
    "PaperCostModelRequest",
    "PaperSellRequest",
    "T0BacktestRequest",
    "PaperT0Request",
    "PaperT0AutoRequest",
    "PaperT0WorkerRequest",
    "PaperT0DeleteRequest",
    "PaperT0IntradayClearRequest",
    "PaperExecutionPatchRequest",
    "StrategyPromoteRequest",
    "EvalRunRequest",
    "DailyRunRequest",
    "WatchingWatchAdd",
    "WatchingWatchRemove",
    "WatchingSyncPaper",
    "WatchingFile",
    "WatchingMaxSize",
    "RollGateRequest",
    "CrossSectionRequest",
    "ExprEvalRequest",
    "FactorExperimentRequest",
    "FactorOlsPoolRequest",
    "OoRankRequest",
    "TcRankRequest",
    "T30LgbRequest",
    "T45LgbRequest",
    "T60LgbRequest",
    "T75LgbRequest",
    "T90LgbRequest",
    "YhatHtEnableRequest",
    "YhatHtFitRequest",
    "TcLgbRequest",
    "BarsRefreshRequest",
    "MaterializeRequest",
    "MinuteRefreshRequest",
    "FactorCsIcRequest",
    "AbCompareRequest",
    "ReturnModelFitRequest",
    "ReturnModelPromoteRequest",
    "WeightSuggestRequest",
    "ThresholdSuggestRequest",
    "YhatResidualShadowRequest",
    "ResearchTaskRequest",
    "ScoringFloorsRequest",
    "StanceThresholdsRequest",
    "SentimentPriorRequest",
    "MarketPriorRequest",
    "DualScoreRequest",
    "PaperReplayBacktestRequest",
    "QuantReportRequest",
    "QuantInterpretRequest",
    "QuantReportDeleteRequest",
]
