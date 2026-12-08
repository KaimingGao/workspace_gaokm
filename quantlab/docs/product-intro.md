# 量化交易工作台 · 产品介绍

> A 股短线量化研究 + 模拟交易平台。核心链路：**选股 → 调仓 → 做T**，覆盖因子研发、ŷ 打分、横截面排序、组合再平衡、日内做T 全流程。

---

## 一、产品概述

本系统是一个面向 A 股短线交易的量化研究与模拟交易平台，采用"单进程 Python 后端 + FastAPI Web 前端"架构，核心能力包括：

| 模块 | 定位 | 核心产出 |
|------|------|----------|
| **选股（Signal）** | 横截面因子打分 + 双预测头（ŷ_oo / ŷ_τc） | 观察池打分 · ŷ / rank |
| **调仓（Rebalance）** | **rank_lots**：fuse 入场 + 入场/强档金额换手 | 开/加/清仓交易单（无目标权重再平衡） |
| **做T（T0）** | 底仓日内高抛低吸 | 正向/反向做T 建议与盈亏 |
| **模拟盘（Paper）** | 撮合 + 持仓 + 现金 + 手续费 | 净值曲线、交易记录、做T 盈亏 |
| **Web 工作台** | 可视化研究 + 操作 + 复盘 | 因子 IC、ŷ 曲线、调仓报告、做T 分析 |

技术栈：Python 3.11+ / FastAPI / 自研数据层（AkShare + 本地缓存）/ 原生 JS 前端（无构建工具）。

---

## 二、Web 前端说明

前端采用 **服务端渲染 HTML 面板 + 原生 JS 模块** 的轻量架构，无前端构建工具。入口 `web/app.py`，面板 HTML 在 `web/static/partials/`，JS 按功能域拆分于 `web/static/js/`。

| 面板 | 主要功能 |
|------|----------|
| 仪表盘（Dashboard） | 净值曲线、KPI、风险指标 |
| 市场先验（Prior） | 盘前可信度 · 跨市场/事件/暴露 · Regime |
| 观察台（Watching） | 观察名单、打分展示、建仓入口 |
| 数据中心（Data） | 观察池只数、日 K、5 分钟线、新闻舆情、物化特征 |
| 交易执行（Paper/Follow） | 持仓、调仓、做T、规则、日志、北极星 |
| 历史回测（Replay） | rank_lots 指标、分票贡献、成交账 |
| 研究枢纽（Quant） | 因子、ŷ、日报 |
| 平台 API（无独立页） | 调度、审计；旧 `/platform` 302 → `/follow` |
| AI 抽屉（⌘K） | LLM 模型 + 自然语言命令 |

实时通信：WebSocket `/ws/live`（行情 / ŷ / 做T / 持仓推送）+ `job_poll.js` 轮询长任务。

> 各面板详细功能与 UI 契约见 [quant-ui.md](quant-ui.md)。

---

## 三、选股策略说明

选股采用 **多因子横截面打分 + 双预测头**。核心流程：观察池 → 会话日开盘 L2 出分（缺则 `ensure_session_open_l2` 物化）→ 调仓侧 **y_oo_fuse + y_oo_rank（rank_lots）**。

- **因子库**：`core/signal/factors/`；元数据 `factors/meta/`。
- **生产打分**：ŷ_oo / ŷ_τc = LightGBM（`OoLightgbmScorer` / `oo_lgb` · `tc_lgb`）。
- **双预测头**：`dual_score/` — ŷ_oo（入池地板 / fuse 成分）、ŷ_τc（fuse 的 τc 项）；买序看 **oo_rank**（缺则回退 fuse）。
- **质量门禁**：`production_ok`；缺分 / hard_reject 不进生产开加。

> 因子清单、双预测头公式、买入闸 / EOD gate 等细节见 [quant.md · ŷ 全链路](quant.md#predicted_scoreŷ全链路) 与 [quant.md · 双层 ŷ](quant.md#25-双层-predicted_scoreŷ_oo-ŷ_τ)。

---

## 四、调仓策略说明

> 详细数学推导与参数见 [rebalance-logic.md](./rebalance-logic.md)。

调仓按 **y_oo_fuse**（配置键 `fusion_w_oo` / `fusion_w_oc`；开盘 rot=0 时即加权 ŷ_oo 与 ŷ_τc）决定买卖：fuse 过入场则开/加，未过则清仓；过线后按 **y_oo_rank** 买序。金额按 `lot_base_amount` / `lot_strong_amount`（缺省 5 万 / 6 万）换算整手；单票市值≤强档×120%；现金不够缩到整百。强档优先验 fuse+名次，不过退入场。

- **实现**：`core/paper/rebalance/rank_lots.py`。live 打观察池，历史回测打所选股票池（默认沪深300）。
- **风控**：T+1（当日买入不可卖）、单票市值≤强档×120%、组合持仓市值上限（live 默认 15 万）、OOS 失败组禁新开、手续费/滑点按成本模型扣除。
- **模式**：预演（dry-run，只出清单）/ 确认落账 / 历史回测。

---

## 五、做T 策略说明

> 现行配方 **纯 ŷ_τw**；规则、参数与盈亏计算见 [t0-logic.md](./t0-logic.md)。

做 T 是在**已持底仓**上的日内 timing overlay，不改变选股结构。正 T = 先买后卖，反 T = 先卖后买。

- **选向**：每 5 分钟用前缀估 ŷ_τ* → ŷ_τw；≥入场正 T、≤−入场反 T；金额看 \|ŷ_τw\|。
- **执行**：leg1 = 触发根收盘价；leg2 无预设目标价，靠止损 / 锁赢 / 追价 / 收盘强平。截止钟后不开新腿（live 11:00；回测前缀默认可缩）。
- **盈亏**：已实现 round-trip 价差（手续费后），与调仓 PnL 分开归因。
- **与调仓关系**：ŷ_τ 模型共用但决策不重复（调仓是买入闸，做 T 是纯 ŷ_τw 选向）；未平腿时调仓跳过该票卖出。

实现：`core/t0/`（`close_band.py` · `score_policy.py` · `slots.py`）· Follow Worker 5 分钟盯盘；缺分钟跳过该日。

---

## 六、关键代码索引

| 功能 | 位置 |
|------|------|
| 选股打分 | `core/signal/score_stock.py`, `core/signal/scorer.py` |
| 因子库 | `core/signal/factors/` |
| 双预测头 | `core/signal/dual_score/` |
| 横截面排序 | `core/signal/cross_section.py` |
| 调仓引擎 | `core/paper/rebalance/rank_lots.py`, `watching_matrix.py` |
| 做T 引擎 | `core/t0/`（`close_band.py` · `score_policy.py` · `slots.py`） |
| 模拟盘撮合 | `core/execution.py`, `core/paper/` |
| Web 后端 | `web/app.py`, `web/routers/` |
| Web 前端 | `web/static/partials/`, `web/static/js/` |
| 数据层 | `core/data/`, `core/ports/market.py` |

---

## 七、相关文档

- [量化研究指南](./quant-ui.md) — Web 量化研究台使用说明
- [调仓数学说明](./rebalance-logic.md) — 调仓策略的完整推导
- [做T 策略说明](./t0-logic.md) — 做T 规则与盈亏计算详解
- [ŷ 全链路规范](./quant.md) — 双预测头与打分链路
- [量化运维](./quant-ops.md) — preset · cron · 归档
- [文档索引](./README.md)
