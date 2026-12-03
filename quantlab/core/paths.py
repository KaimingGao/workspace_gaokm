"""项目路径常量（单一事实源）。"""


import os

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT_DIR, "data")
SKILLS_DIR = os.path.join(ROOT_DIR, "skills")
STORE_DIR = os.environ.get(
    "QUANTLAB_STORE_DIR",
    os.path.join(DATA_DIR, "store"),
)
# L1 Feature Lake（按股×日特征行）；可用 QUANTLAB_FEATURE_LAKE_DIR 覆盖
FEATURE_LAKE_DIR = os.environ.get(
    "QUANTLAB_FEATURE_LAKE_DIR",
    os.path.join(DATA_DIR, "cache", "feature_lake"),
)
# L2 CrossSection DayCube（按日截面 μ/σ / breadth）；可用 QUANTLAB_DAY_CUBE_DIR 覆盖
DAY_CUBE_DIR = os.environ.get(
    "QUANTLAB_DAY_CUBE_DIR",
    os.path.join(DATA_DIR, "cache", "day_cubes"),
)
# 调仓回测开盘日打分缓存；可用 QUANTLAB_REPLAY_SCORE_CACHE_DIR 覆盖
REPLAY_SCORE_CACHE_DIR = os.environ.get(
    "QUANTLAB_REPLAY_SCORE_CACHE_DIR",
    os.path.join(DATA_DIR, "cache", "replay_scores"),
)
PAPER_PATH = os.environ.get(
    "QUANTLAB_PAPER_PATH",
    os.path.join(DATA_DIR, "paper.json"),
)
PAPER_EXAMPLE_PATH = os.path.join(DATA_DIR, "paper.example.json")
POSITION_RULES_PATH = os.path.join(DATA_DIR, "position_rules.json")
EVALS_LAST_RUN_PATH = os.path.join(DATA_DIR, "evals_last_run.json")
EVALS_JOB_PATH = os.path.join(DATA_DIR, "evals_job.json")
QUANT_DAILY_PATH = os.path.join(DATA_DIR, "quant_daily.json")
QUANT_REPORTS_DIR = os.path.join(DATA_DIR, "reports")
LIVE_DIR = os.path.join(DATA_DIR, "live")
# 分组权重/簿指针已删除。下面两个只读历史报告，不再写入。
# P1：分组全量报告缓存（历史；分组 OLS 已退役）
CLUSTER_REPORT_CACHE_PATH = os.path.join(LIVE_DIR, "cluster_report_cache.json")
# 最近一次成功分组（历史；分组 OLS 已退役）
CLUSTER_LAST_REPORT_PATH = os.path.join(LIVE_DIR, "cluster_last_report.json")
# 本会话日日线整批成功过的标记。只给界面看，拉取前不读。
BARS_FORCED_SESSION_PATH = os.path.join(
    LIVE_DIR, "bars_forced_session.json"
)
# 最近一次日线写入相对上一份仓的差异（数据中心日线区）
BARS_REFRESH_DIFF_PATH = os.path.join(LIVE_DIR, "bars_refresh_diff.json")
# H3：promote / 改 mode 后的 live 配置指纹；读写须按当时的 LIVE_DIR 拼接
LIVE_CONFIG_MANIFEST_PATH = os.path.join(LIVE_DIR, "live_config_manifest.json")
# 调仓 10:00 板块截面：T 开→T+1 开周期内只写一次，下午补仓不得改 10:00 中位
REBALANCE_CS_10_PATH = os.path.join(LIVE_DIR, "rebalance_cs_10.json")
RETURN_SCORE_MODEL_DRAFT_PATH = os.path.join(QUANT_REPORTS_DIR, "last_return_score_model.json")
RETURN_SCORE_MODEL_ACTIVE_PATH = os.path.join(LIVE_DIR, "return_score_model_active.json")
# 滚动验证 last
ROLL_GATE_LAST_PATH = os.path.join(LIVE_DIR, "roll_gate_last.json")
# 滚动验证历史（近 30 次成功执行，index.json + 每次一份结果）
ROLL_GATE_HISTORY_DIR = os.path.join(LIVE_DIR, "roll_gate_history")
# 研究套：供历史回测；与 active（执行套）分离，对齐 τ 的 *_research.json
RETURN_SCORE_MODEL_RESEARCH_PATH = os.path.join(LIVE_DIR, "return_score_model_research.json")
DAILY_LAST_RUN_PATH = os.path.join(DATA_DIR, "daily_last_run.json")
SIGNAL_CONFIG_PATH = os.path.join(DATA_DIR, "signal_config.json")
WATCHING_PATH = os.environ.get(
    "QUANTLAB_WATCHING_PATH",
    os.path.join(DATA_DIR, "watching.json"),
)
WATCHING_EXAMPLE_PATH = os.path.join(DATA_DIR, "watching.example.json")
MEMORY_PATH = os.environ.get(
    "QUANTLAB_MEMORY_PATH",
    os.path.join(DATA_DIR, "memory.json"),
)
DECISIONS_PATH = os.environ.get(
    "QUANTLAB_DECISIONS_PATH",
    os.path.join(DATA_DIR, "decisions.jsonl"),
)
SCHEDULE_LAST_RUN_PATH = os.path.join(DATA_DIR, "schedule_last_run.json")
T0_AUTO_WORKER_PATH = os.path.join(DATA_DIR, "t0_auto_worker.json")
REBALANCE_AUTO_WORKER_PATH = os.path.join(DATA_DIR, "rebalance_auto_worker.json")
T0_INTRADAY_STATE_PATH = os.path.join(DATA_DIR, "t0_intraday_state.json")
NORTH_STAR_LAST_BACKTEST_PATH = os.path.join(DATA_DIR, "north_star_last_backtest.json")
# 最近一次产品回测（/replay 刷新恢复 KPI / 净值 / 成交账；不重跑）
LAST_PORTFOLIO_BACKTEST_PATH = os.path.join(DATA_DIR, "last_portfolio_backtest.json")
# 最近一次做 T 研究回测（/follow 刷新恢复指标 / 图 / 成交明细；不重跑）
LAST_T0_BACKTEST_PATH = os.path.join(DATA_DIR, "last_t0_backtest.json")
TTM_EVENTS_PATH = os.path.join(DATA_DIR, "ttm_events.jsonl")
# 标题仓 SSOT 是 STORE_DIR/news.db；NEWS_STORE_DIR 仅留 llm 与一次性迁移脚本读旧 history。
NEWS_STORE_DIR = os.path.join(STORE_DIR, "news")
NEWS_HISTORY_DIR = os.path.join(NEWS_STORE_DIR, "history")  # 旧 jsonl；迁移后可空
LLM_SENTIMENT_DIR = os.path.join(NEWS_STORE_DIR, "llm")
SENTIMENT_LEXICON_PATH = os.path.join(DATA_DIR, "sentiment_lexicon.json")
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
PAPER_JOB_PATH = os.path.join(JOBS_DIR, "paper.json")
T0_BACKTEST_JOB_PATH = os.path.join(JOBS_DIR, "t0_backtest.json")
PORTFOLIO_BACKTEST_JOB_PATH = os.path.join(JOBS_DIR, "portfolio_backtest.json")
BARS_REFRESH_JOB_PATH = os.path.join(JOBS_DIR, "bars_refresh.json")
MATERIALIZE_JOB_PATH = os.path.join(JOBS_DIR, "materialize_l1l2.json")
MINUTE_REFRESH_JOB_PATH = os.path.join(JOBS_DIR, "minute_refresh.json")
CHAT_JOB_PATH = os.path.join(JOBS_DIR, "chat.json")
T30_LGB_JOB_PATH = os.path.join(JOBS_DIR, "t30_lgb.json")
T45_LGB_JOB_PATH = os.path.join(JOBS_DIR, "t45_lgb.json")
T60_LGB_JOB_PATH = os.path.join(JOBS_DIR, "t60_lgb.json")
T75_LGB_JOB_PATH = os.path.join(JOBS_DIR, "t75_lgb.json")
T90_LGB_JOB_PATH = os.path.join(JOBS_DIR, "t90_lgb.json")
T30_RIDGE_JOB_PATH = T30_LGB_JOB_PATH
T45_RIDGE_JOB_PATH = T45_LGB_JOB_PATH
T60_RIDGE_JOB_PATH = T60_LGB_JOB_PATH
T75_RIDGE_JOB_PATH = T75_LGB_JOB_PATH
T90_RIDGE_JOB_PATH = T90_LGB_JOB_PATH
TAU_LGB_JOB_PATH = os.path.join(JOBS_DIR, "tau_lgb.json")
OO_LGB_JOB_PATH = os.path.join(JOBS_DIR, "oo_lgb.json")
OO_RANK_JOB_PATH = os.path.join(JOBS_DIR, "oo_rank.json")
TC_RANK_JOB_PATH = os.path.join(JOBS_DIR, "tc_rank.json")
ROLL_GATE_JOB_PATH = os.path.join(JOBS_DIR, "roll_gate.json")
# 模型工厂（⌘⇧K）：按臂分目录；不写 live score
# L = LightGBM /yhat-l；T = Transformer /yhat-t；R = Ridge /yhat-r（旧 yhat_tf 别名落 T）
YHAT_L_DIR = os.path.join(LIVE_DIR, "yhat_l")
YHAT_T_DIR = os.path.join(LIVE_DIR, "yhat_t")
YHAT_R_DIR = os.path.join(LIVE_DIR, "yhat_r")
YHAT_HT_DIR = os.path.join(LIVE_DIR, "yhat_ht")  # Horizon·T 工厂（versions + last）
YHAT_TF_DIR = YHAT_T_DIR  # 兼容旧导入名 → Arm·T
YHAT_L_LAST_PATH = os.path.join(YHAT_L_DIR, "last_status.json")
YHAT_T_LAST_PATH = os.path.join(YHAT_T_DIR, "last_status.json")
YHAT_R_LAST_PATH = os.path.join(YHAT_R_DIR, "last_status.json")
YHAT_TF_LAST_PATH = YHAT_T_LAST_PATH
YHAT_HT_T30_JOB_PATH = os.path.join(JOBS_DIR, "yhat_ht_t30.json")
YHAT_HT_T45_JOB_PATH = os.path.join(JOBS_DIR, "yhat_ht_t45.json")
YHAT_HT_T60_JOB_PATH = os.path.join(JOBS_DIR, "yhat_ht_t60.json")
YHAT_HT_T75_JOB_PATH = os.path.join(JOBS_DIR, "yhat_ht_t75.json")
YHAT_HT_T90_JOB_PATH = os.path.join(JOBS_DIR, "yhat_ht_t90.json")

