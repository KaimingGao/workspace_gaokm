# Feature Lake（L1）与 DayCube（L2）方案说明

[← 文档索引](../README.md) · 行情缓存见 [bars-update-cache.md](./bars-update-cache.md) · 因果主轴见 [design-spine.md](../design-spine.md) · ŷ 链路见 [quant.md](../quant.md)

> 状态：**已落地（现行实现）**  
> 范围：训练 / 历史回测 / live 调仓 / T0 共用的截面特征物化层  
> 不覆盖：全市场数仓、Tick、财务完整 PIT、分布式集群

---

## 1. 问题与目标

### 1.1 根因

模型训练、历史回测、live 调仓曾在「构建截面数据」上耗时过大。根因不是单点算力，而是：

| 路径 | 旧行为 | 代价 |
|------|--------|------|
| 训练 | 按票 `collect_*` → 堆叠 → 日截面 z / breadth | 一根新 bar → 整票全窗 fingerprint miss → 全历史重算 |
| 回测 | 每日切窗 `score_window_as_item` → 池内 rescore | O(天 × 票) 重复建特征；冷路径不读 L1 |
| Live | 单票 `score_stock` 现算 → `rescore_fitted_cross_section` | 单票看不到同伴 → **双遍** predict；τ 池进程内临时拼 |

三套语义相近，**物化形态不同**，「临时构建大规模截面」在三条链路上反复出现。

### 1.2 目标

1. **一次物化、三处消费**：训练 / 回测 / live 读同一套 L1 特征行与 L2 日截面统计。  
2. **增量优先**：日线 topup 只追加末几根时只重算尾窗；lookback 变长且旧窗是新 bars 后缀时只补更早日期；禁止常态「整票推倒」。  
3. **单遍截面 ŷ**：池齐后用 DayCube μ/σ 打 z 再 predict；调仓扫池可先只抽特征。  
4. **口径可审计**：截面宇宙绑 `universe_hash`；主头与排序头截面 z **与排序头损失**都用整观察池（L2 μ/σ，**均不进批现算**）。缺 Cube：ŷ_τ* 丢掉该 `日期|钟` 的行，训练行全部没有才 `materialize_required`；其余主头拟合/OOS 任一日 miss → `materialize_required`；排序头跳过该日/不写分（消费只读同报物化）。`score_codes` 只挡写分，不改截面 z 宇宙。产品拟合拒 `train_tiers`（旧落盘 `train_universe=tier_*` 仅审计，新戳强制 `pool`）。  
5. **缺覆盖可审计**：拟合、做 T、分钟网格缺 L1/L2 → ``materialize_required``（须先物化）。四头因子面板 L1 未命中只在内存重算，缺 open 立方仍 ``materialize_required``。产品入口用 ``materialized_consumer()`` / ``@consume_materialized``（contextvar，**不是**进程级 env）；未进该上下文时单测/脚本仍可走旧现算，产品路径不回退矩阵 CS-z。

### 1.3 非目标

- 不上 Spark / Ray 全市场重算  
- 不改 OMS、不接实盘下单  
- 不在本层完成财务完整 PIT  

---

## 2. 总体架构

```text
L0  Bars Store（bars.db / 增量拉取）          ← 已有
        │ bars topup / 复权改写
        ▼
L1  Feature Lake     code × date → raw 特征行（无同伴）
        │ 按日 group + universe
        ▼
L2  DayCube          date × universe_id × clock
                     → μ/σ、breadth、gap slim、可选 X_raw
        │
        ├─ Fit Job           stack 多日 / 读 L1 写穿 → Ridge / rank
        ├─ paper_replay      09:30 按回测日期切片 L1 → 批量 ŷ；其余钟 prefetch
        ├─ watching_matrix   defer 特征 → DayCube 单遍 ŷ
        └─ T0 / run_daily    读当日 cube slim（τ 截面池）
```

### 2.1 分层职责

| 层 | 存什么 | 不存什么 | 谁写 | 谁读 |
|----|--------|----------|------|------|
| **L0** | OHLCV 日线/分钟 | 因子 | bars refresh | 一切上游 |
| **L1** | 单票因果特征行 + 可选 y | 同伴统计（z/breadth） | collect / panel 写穿 | fit、replay hydrate |
| **L2** | 日截面 μ/σ、slim、宇宙指纹 | 长期全历史堆叠矩阵 | fit assemble、batch_score、tau pool | rescore、T0 seed、live |

### 2.2 不变式（契约）

1. **CS μ/σ 宇宙** = 拟合观察池 watching（`universe_hash` 键）；上限 `WATCHING_MAX_SIZE`；`score_codes` / tier **不缩小 z 池**。live/T0 产品目标仍是 watching∪holdings，**现行读立方仍用拟合观察池 hash**（持仓已出池时可能不在 μ/σ 内；另 PR 对齐）。  
2. L1 行必须 **因果**：决策日 t 的特征不得含 t 收盘后信息（沿用 oo / τ 定义）。  
3. Cube 键 = `(FEATURE_SCHEMA, universe_hash, clock, date)`；宇宙不一致 → miss。  
4. HTTP / 调仓请求路径 **禁止** 全宇宙 `collect_*`；只允许 hydrate miss 的少量票。  
5. Cache 是加速，Store 是契约：fingerprint miss 应尽量「修尾」，不是无脑推倒。

---

## 3. 数据契约

### 3.1 Feature Registry

模块：`core/research/feature_registry.py`

| 项 | 说明 |
|----|------|
| `FEATURE_SCHEMA` | 特征语义不兼容时人工 +1 → L1/L2 全量 miss |
| `registry_fingerprint(names, family)` | 列名表指纹 |
| `universe_hash(codes)` | 排序去重后的宇宙短哈希 |

### 3.2 L1 Feature Lake

模块：`core/research/feature_lake.py`  
目录：`FEATURE_LAKE_DIR`（默认 `data/cache/feature_lake`）

```text
{FEATURE_LAKE_DIR}/v{FEATURE_SCHEMA}/{family}/{code}.npz
{FEATURE_LAKE_DIR}/v{FEATURE_SCHEMA}/{family}/{code}.meta.json
```

| Family | 来源 |
|--------|------|
| `oo` | ŷ_oo compact collect |
| `tc` / `tc_rank` | ŷ_τc 开盘（`tau_hm=open`） |
| `tc_HHMM` / `tc_rank_HHMM` | ŷ_τc / ŷ_τ* 分钟钟（如 `tc_1030`）；与开盘分目录，互不覆盖 |
| `hz_t30`…`hz_t90` | ŷ_τ* 整头训练板（relabel 后 y；拟合 write-through） |
| `oo_rank` | ŷ_oo_rank 面板 |

`family_for_tc(tau_hm=, rank=)` / `family_for_horizon(head)`（`lake_bridge`）生成上表名字；bars 失效时 `invalidate_l1_for_code` 会扫盘上全部 `tc*` 与固定 `hz_*` family。

载荷：`X[n,p]`、`dates[n]`、可选 `y[n]`；可选 `M[n,m]`（`price_tau*` 等行级 meta，不进 L2）；meta 含 `fingerprint`、`names`、`m_names`。

**ŷ_τ* 拟合与 L1（H6）**：建面板优先 `hz_*` → 按钟 stitch `tc_HHMM`（日线 `bars_fp`，不吃 5m）→ 未命中再读本地分钟现算。拟合窗与物化窗末日不同时，只留双方都有、且仍是湖序列真后缀的日期（含 `M`/`price_tau*`）：湖更长走 `try_slice_shorter_lookback(allow_end_lag)`；湖更短（分钟够格窗）走 `_pack_lake_bars_suffix`，日线新于湖时先裁到湖末日再验后缀。单钟损坏或列序不同则跳过该钟，命中钟数过半才算这只股票的 L1。进度文案：`L1命中… · 5m回退…`。入模列留在 float64 矩阵里；matrix meta 保留 `stock_code` 供 Horizon·T 拼日序。面板数据超过 3GB，或进程当前占用超过机器内存约六成时，任务停在「内存保护」并放掉已建面板。产品消费路径 **fail-closed**：`l1_tau_coverage` cold / 探测失败 / 湖关闭 → `materialize_required`；建面板实际 L1 命中 ≤50%（含指纹 miss 导致大面积 5m）提前或收尾阻断，避免热探测误放行后整池啃 5m。脚本/单测未开只读仍可回退。旧含分钟指纹、或无 `M` 的 τ 网格 L1 会 miss，须重跑「分钟线物化特征（L1/L2）」。

API 要点：

- `write_stock_panel` / `load_stock_panel` / `sync_from_matrix`：整票覆盖写穿（热路径先内存 `merge_matrix_rows`）  
- `load_day_rows(family, codes, date)`：多票同日特征 dict  
- `invalidate_code`：bars 变更后强制 miss  

开关：`QUANTLAB_FEATURE_LAKE=0` 绕过。

### 3.3 L2 DayCube

模块：`core/research/day_cube.py`  
目录：`DAY_CUBE_DIR`（默认 `data/cache/day_cubes`）

```text
{DAY_CUBE_DIR}/v{FEATURE_SCHEMA}/{universe_hash}/universe.json
{DAY_CUBE_DIR}/v{FEATURE_SCHEMA}/{universe_hash}/{clock}/{date}.npz
{DAY_CUBE_DIR}/v{FEATURE_SCHEMA}/{universe_hash}/{clock}/{date}.meta.json
```

`universe.json` 写在哈希目录下，不是按日一份。`plaintext` 是排序去重后的代码用英文逗号拼接的原文字符串，目录名是它的 SHA1 前 12 位。某一天立方里的代码可以少于此名单。

| 字段 | 含义 |
|------|------|
| `codes` / `names` / `X_raw` | 当日对齐矩阵 |
| `z_mean` / `z_std` | 列向截面 μ/σ（与 `cross_section_zscore_matrix` 单组语义对齐） |
| `slim` | τ 池字段：`pool_gaps`、`sector_gap_breadth`、`gaps_by_code`、`ref_by_code` 等 |
| `clock` | `open` / `eod` / `tau_HHMM` |

进程内 `_MEMORY` 缓存当日 cube。open 的 τ 池字段由物化 `attach_slim` 并进已有立方的 `slim`（不改 μ/σ）。组 Cube 时 `enrich_day_matrix_cross_section` 用当日 `gap_pct` / `ret_open_to_tau` 补截面列（`sector_gap_breadth` / `theme_day` / `gap_vs_sector` 等）进 `X_raw` 与 μ/σ，并镜像 `z_τh_*` / `z_τc_*`。列数不足 2 的旧文件在覆盖检查里算缺失。

`cubes_from_stacked_panel`（Arm·T / 脚本的 `assemble_oo_panels`）带来的是 oo 面板，只有 `z_oo_*` / `raw_aoo_*`。当天还没有 open 立方时可以落一份；已经有立方（含缺 τc 的薄文件）不再覆盖。带齐开盘 τc 列的面板仍可覆盖。日线物化的 `release_rows` 路径本来就不写这份薄立方。

**宇宙键**：`universe_hash` 用本次请求的完整代码名单（观察池），不用「当天有特征行的子集」。缺行代码不进 `X_raw` / μ/σ。读写不一致时立方 miss。说明与 2026-10-19 的 800/798 分叉见 [daycube-universe-key.md](./daycube-universe-key.md)。

开关：`QUANTLAB_DAY_CUBE=0` 不落盘（内存构建仍可用）。

### 3.4 指纹

| 模块 | 职责 |
|------|------|
| `panel_fingerprint.py` | `bars_fingerprint` / `make_fingerprint`（L1 与增量共用；旧 `head_key` 已删） |
| Feature Lake | 训练矩阵与按日特征的唯一写穿 / 主读 |

桥接：`lake_bridge.load_training_matrix` / `sync_panel_to_lake` / `invalidate_l1_many`。

---

## 4. 增量与失效

### 4.1 尾窗增量与历史前缀（`incremental_panel.py`）

panel meta 额外写入：

- `bars_fp`：当前全窗 bars 指纹  
- `stem_fp`：去掉末根后的指纹  
- `end_date`：末根日期  
- `panel_end` / `scored_through`：仅真实 collect 写穿时写入（`stem_extra_meta(..., panel_dates=)`）；`scored_through`=bar 末日，`panel_end`=面板最大决策日。无 `panel_end` 的旧 meta 不做 cover 命中（升级首轮会全量重算；可用 `scripts/backfill_l1_panel_end.py` 只读 npz 回填，避免白跑 collect）  
- `n_bars`：写入时 bars 根数（后缀匹配提示）

判定顺序：`tail_append_days` → 不成再 `history_extend_prefix_bars`：

| 情况 | 返回 | 行为 |
|------|------|------|
| `fingerprint(bars[:-k]) == meta.bars_fp` | k≤16 | 尾窗 `keep_dates` 重算 + merge |
| `fingerprint(bars[:-1]) == meta.stem_fp` | 0 | 仅改末根，同样修尾 |
| `fingerprint(bars[i:]) == meta.bars_fp` 且 `i>0` | 前缀根数 | 只算更早决策日（+接合 pad）再 overlay merge |
| 中间根变化 / 复权 / 口径变 | `None` | 全量 collect |

已接线：**oo / τc(open) / oo_rank**。  
`collect_*` 支持 `keep_dates`（oo 原有；τc open 已补）。

`write_stock_panel`：若盘上已有更长且同末日的真后缀面板（含新面板 0 行），拒绝用短窗/空面板覆盖（防 lookback 误缩或次新空写穿冲掉长窗）。

**物化写入 vs 拟合切片**：`try_slice_shorter_lookback(allow_end_lag=True)` 在 bars 末日与湖不一致时可只切双方交集、不重算；湖短后缀旁路在 `allow_l1_end_lag` 下同样先裁到湖末日。拟合 / 回测消费可以这样省算力。**物化写入**（`materialize_writer` → `allow_l1_end_lag()=False`）禁止这些短路：日线新于湖时必须重算写穿，否则 Job 仍报 ok、L1 却停在旧日，下游会出现「oo 缺 1 日」。τ L1 stitch / `horizon_l1` 同样走 `allow_l1_end_lag()`。写入路径尾窗 `collect_tail` 空行不得回旧矩阵（`try_incremental_merge`）。实现：`consumer.py` · `incremental_panel.py` · `horizon_l1.py` · `tests/test_l1_release.py` · `tests/test_incremental_panel.py` · `tests/test_materialize_l1l2.py`。

**ŷ_τ* stitch 双向旁路**（`horizon_l1._pack_fingerprint_miss`）：精确指纹 miss 时先试「湖短窗是拟合日线真后缀 → 整包复用」（5m 够格窗常短于日线 lookback），再试「湖长 / 拟合短 → `try_slice_shorter_lookback`」。两侧都要求口径（`spec_fp`）与湖一致且带 `M`/`price_tau*`。测试：`HorizonL1StitchTests.test_stitch_slices_shorter_fit_lookback` · `test_stitch_reuses_shorter_lake_when_fit_longer`。

**分钟 τ 网格尾窗增量**（`panel_matrix._tau_clock_incremental_plan`）：`tc_HHMM` 等分钟钟未命中指纹时先试尾窗合并——旧面板末日仍在新日线窗内、口径指纹（钟/特征开关/列）与旧 meta 一致、日线只是尾部追加（固定长窗时头部等量滚出）时，只按 `keep_dates` 重算末根与新增日（overlap=1），旧行连同 `M`/`price_tau*` 按日合并后整票写穿；口径变化、中间根修订、旧末日滚出窗口或 5m 缺该日时回退全量。这样日常「日线加一根」不再触发 18 钟 × 60 日全窗重算。测试：`tests/test_tau_grid_incremental.py`。

### 4.2 bars topup 失效与 L2 回收

`quant/research/bars_status.py` · `refresh_bars_only`：只对价量指纹变了的票调用 `invalidate_l1_many`。指纹未变不删 L1，也不动 L2。无 oo meta 但盘上仍有 tc*/hz_* 等 family 时，日线已动也失效。

删 L1 之前先读出该票各 family 的日期。这些日期在当前 schema 的每个宇宙、每个钟上的立方一并删除（`.npz` 与 `.meta.json`），并清掉进程内立方缓存。某个 family 读失败时，已经读到的日期照样作废；一个日期都读不到时，当前 schema 下的立方全部作废。schema 不符或缺少 meta 时仍从 ``.npz`` 读日期。删除只碰立方根目录里面的 `YYYY-MM-DD` 文件，符号链接只摘掉链接本身。

只有物化写入里的 L1 写穿（`write_stock_panel`）会在 `fingerprint` 或 `bars_fp` 相对旧 meta 有变化时，把特征行变了的日期交给同一套作废。两者都没变则不碰 L2。回测和拟合不写生产湖，也不拆立方。物化整段 L1 用 `l2_invalidation_batch` 把日期攒起来，结束时只删本任务会重建的钟：日线只删 open，分钟 τ 只删本次分钟钟，接着的 L2 把这些钟建回来。K 线失效不传钟，仍删每个钟。

**并行与作废**：日线 `tc`/`oo` 与 τ 网格冷路径走 **ProcessPool**（绕过 GIL）。spawn 不复制 contextvar。外层 `l2_invalidation_batch` 用 `_BATCH` 攒批，进入时关掉本进程 defer。进程工人 stale **defer**：正常返回 `(pack, stale)`；`MaterializeRequired` 则挂到 `payload['_deferred_l2_stale']`，父进程 `apply_stale_from_exc` 再 `note`。`drop_dates` 对大批日期先 `listdir` 再 `unlink`。

**τ 网格并行细节**：整轮复用同一个进程池（不再每 `_TAU_POOL_BATCH` 票重建一次）；5m 由工人在子进程里按票挂载（父进程不串行 attach，也不把整批分钟 pickle 给子进程）。工人数默认 `min(cpu-1, 6)`，不继承模型拟合的 `OO_RIDGE_WORKERS` 限流，可用 `QUANTLAB_TAU_GRID_WORKERS` 覆盖。工人把「本票新挂 5m 数」放在 `pack['_minute_attached']`，父进程 `_fold` 取走后丢弃；旧版父进程遇到该键按未知 clock 跳过，父子代码版本不齐也不会炸。

冷目录回收 `prune_cold` 发生在 `invalidate_l1_many` 之后，以及 `materialize_l2` 成功结束之后。保留观察池读取名单和拟合名单的 `universe_hash`；这次物化若用了另一份不少于 2 只的 `codes`，该哈希也保留到本轮结束。其余宇宙目录，以及 `v{FEATURE_SCHEMA}` 以外的版本目录，整棵删除。观察池或拟合名单读取抛错、或两边都不足 2 只时，不回收冷目录。任务取消或 L2 未成功时不回收。作废指定日期只丢掉这些日期的进程内立方。

开关：`QUANTLAB_DAY_CUBE_GC=0` 关闭日期作废和冷目录回收。`QUANTLAB_DAY_CUBE=0` 时本来不落盘，回收也不做。`python -m unittest` / pytest 未设置该变量时不扫本机立方。

---

## 4.5 物化管道 vs 消费管道（独立 L1/L2）

**定位**：L1 = 票级 raw（+y）；L2 = 日截面增广（μ/σ、slim），**不取代 L1**。

```text
日线更新 → 日线「物化特征（L1/L2）」
    oo 222（16 z_oo + 206 raw_aoo）
    开盘 τc 218（8 z_τc + 210 raw_atc；oo_rank / tc_rank 同列）
    open Cube + slim
分钟 Ready → 分钟线「物化特征（L1/L2）」
    tc_HHMM 322（23 z_τc + 12 z_τh + 63 raw_ath + 224 raw_atc）
    按钟 Cube；oo 可空
  → Arm·L / Arm·R / Arm·T 四头：日线 oo 或开盘 tc + open L2
  → 调仓回测 / 出分：open 立方；四头 L1 未命中则内存重算
  → ŷ_τ* / 做 T（≥09:35）：tc_HHMM + 同钟 Cube
```

| 入口 | 覆盖硬依赖 | 缺覆盖提示 |
|------|------------|------------|
| Arm·L / Arm·R / Arm·T 四头 | 日线 oo 或开盘 tc + open L2 | 日线物化 |
| 做 T 回测 / ŷ_τ* | `tc_HHMM` + 分钟钟 L2 | 分钟线物化 |
| 调仓回测 / 出分 | open L2。四头 L1 未命中则与回测中心一样内存重算 | 缺立方才是日线物化 |

产品入口经 ``materialized_consumer()`` / ``@consume_materialized`` 打开只读。缺 open 立方返回 ``materialize_required``；``request`` 按缺口分流（仅 τ → ``do_l1_tau_grid``；仅 open → ``do_session_open_l2``，盘中补齐会话日官方 open L2）。截面 μ/σ **只读**已写好的 L2。四头因子面板（历史回测、回测中心、以及走同一条的 live 出分）L1 指纹未命中只在内存重算，不写湖。拟合仍是 L1 未命中即 ``materialize_required``。**禁止**消费侧临时补 open 立方。分钟 L2 生产允许空 oo panel（空 dict ≠ 取消）。调仓出分优先会话日同钟 L2。

L1 存的是特征行和拟合标签 y，不存可成交价格。消费方仍读日线或分钟线的只有这三件事：

| 用途 | 读什么 |
|------|--------|
| 调仓回测成交 | 日 K 开盘价、指定钟的分钟价、涨跌停 |
| 拟合核对 | 用当前 K 线指纹对比 L1 meta 的 ``bars_fp``；对得上则用湖里的 X 和 y |
| 调仓出分下单 | 现价或开盘价，用来算股数 |

| 入口 | 说明 |
|------|------|
| `POST /api/quant/materialize` | 后台 Job；`do_l1_tau_grid` 写 τ 网格 L1；`do_session_open_l2`（可选 `cycle_day`）经 `ensure_session_open_l2` 补齐会话日 open L2（日线齐→lake 终态，否则行情临时立方；配 `do_l1=false` / `do_l2=true` / `clocks=["open"]`）。轮询 `GET /api/jobs/materialize-l1l2`。**`lookback`**（默认 1060，`BARS_DAILY_LOOKBACK`）：日线 L1 与 open L2 共用；**分钟 τ L1 与分钟 L2 同钳**到内部近端短窗（`L2_MINUTE_LOOKBACK=60`） |
| `GET /api/quant/materialize/catalog` | family / clock / `suggested_tau_clocks` / `tau_grid` |
| `core/research/materialize/run_materialize` | 同步编排（L1 → τ 网格 L1 → L2） |

| 开关 | 默认 | 含义 |
|------|------|------|
| `materialized_consumer()` / `@consume_materialized` | 关（contextvar） | 产品入口打开。拟合 / 做 T / 分钟网格缺 L1/L2 返回 ``materialize_required``，不现算、不冷建立方。四头因子面板 L1 未命中只在内存重算；缺立方仍中断 |
| `QUANTLAB_MATERIALIZE_REQUIRE_CUBE` | 关 | 窄开关：出分/warmup 的 Cube miss 不 ensure。产品路径以消费 contextvar 为准 |

**PIT（ŷ_τ*）**：拟合 CS 分组键为 ``date|τ``（`feature_standardize.normalize_cs_group_key`），同日多钟不混组；LGB / Ridge / live `_cs_z_horizon_feats` 均走该键。`apply_day_cube_mu_sigma_matrix` 按组钟读 L2。改完须**重拟合**窗头五头。

**轻量前缀**：`rescore_scores_at_fixed_prefix` 在 `open_snap` 已有分时跳过整票 `resolve_scores_for_code`（`_score_source=prefix_light`），只注入分钟包并重算辅头。开轮与 `close_band_scan` 经 `prefix_snaps_by_hm` 复用同 hm 前缀，避免二算。

**按钟 L2 / τ 网格 L1**：分钟线 Ready 后点「物化特征（L1/L2）」；`do_l1_tau_grid` + `suggested_tau_clocks`；无对应 L1 则跳过该日。

**OOS 口径**：`predict_tc_ridge_matrix` / `predict_p_up_rows` 经 `cs_z_*_prefer_cube` 与训练同读 L2（只用 Cube）。

模块：`core/research/materialize/`（`catalog` / `l1_jobs` / `l2_jobs` / `cube_z` / `orchestrate`）。

---

## 5. 三条消费链路

### 5.1 训练（Fit）

产品拟合打开消费开关后：L1 指纹命中则用湖里的 X 和 y；未命中返回 ``materialize_required``，不 collect、不写湖、不冷建立方。截面 z 只用 L2。ŷ_τ* 缺的 ``日期|钟`` 整行丢掉，训练行全部没有才 ``materialize_required``；其余主头缺 Cube → ``materialize_required``。覆盖检查用 ``scorable_bar_dates``：跳过特征垫窗（``min_history``≈``ALPHA_OO_PANEL_WINDOW``）和凑不满截面人数的早期日，避免把 lookback 之前的垫根误报成缺日。

不设该开关时（单测、脚本）仍走下面的旧路径：指纹命中返回；尾窗 ``keep_dates`` merge；全量 collect 后写 L1。oo 组装只有在当天还没有 open 立方时才落盘；已有立方不被没有 τc 列的 oo 面板覆盖。

### 5.2 历史回测（paper_replay）

产品回测先按评分窗做 L2 覆盖检查，不够则整次回测返回 ``materialize_required``。四头因子面板与回测中心同一条：``fac_*.npz`` 按价量指纹命中就直接用；未命中时单票在内存里用日线重算，不写湖，也不把 L1 指纹不一致收成「请先日线物化」。μ/σ 只加载已有 open 立方。单票缺行（停牌、次新）跳过，不把整窗打成失败。成交价、涨跌停仍用已经载入的日 K / 分钟 K。不把 τ 池缺口写回立方。

不设消费开关时，L1 未命中才 ``score_window_as_item``，立方缺失才在内存里建 μ/σ。

### 5.3 Live 调仓（watching_matrix）

产品调仓（``PaperService.rebalance``）、观察台打分摘要、持仓表 ŷ 打开消费开关：

1. **会话日同钟官方立方**命中 → 读 L2 ``X_raw`` / μ/σ 出 ŷ 与 rank。  
2. 会话日立方缺失 → ``materialize_required``（手动预演 / 落账 / 持仓与观察摘要同口径）；**禁止**昨收回退与临时拼截面。开盘钟经 ``do_session_open_l2`` → ``ensure_session_open_l2`` 补齐后重试。   

报价和落账价格另读行情或日线。观察摘要按整池宇宙哈希读立方。细节见 [live-open-pit-rebalance.md](./live-open-pit-rebalance.md)。

不设消费开关时仍 ``score_one`` 抽特征，再 ``rescore_fitted_cross_section_batched``。``QUANTLAB_BATCH_SCORE=1``（默认）时 ``defer_cs_predict`` 自动开启。

### 5.4 T0 / 日循环

- `build_tau_pool_watching_holdings`：当日 cube slim 命中则跳过扫 bars  
- `run_daily_cycle`：启动时 `_try_hydrate_tau_xs_from_day_cube` 预热进程缓存  
- **开盘截面 ŷ**（`_align_item_to_watching_pool`）：`load_day_cube` 命中则单票 rescore，μ/σ 只信立方。消费只读打开时立方 miss → ``materialize_required``（不灌同伴、不 ensure、不 leave-one-in）。未进消费上下文时，miss 才用 L1 再 bars 建立方  

- **做 T 持仓回测**：产品入口先做覆盖检查，不够则 ``materialize_required``。开关关闭时，``run_t0_backtest_for_holdings`` 在逐票 walk 前 ``warmup_watching_day_cubes``（prefetch L1 + 评估窗 ensure/persist DayCube）。分钟成交路径仍读 5m  
- 前缀 ŷ_τc / ŷ_τ*：优先同一 DayCube `apply_cube_z_to_dicts`（须覆盖窗头特征，拒 slim gap-only）；cube miss 时池内 leave-one-in：剥开盘同伴分钟占位，稀疏列保留 stamped（池外不把持仓并进 μ/σ）  
- `rescore_fitted_cross_section`：`day_cube` 宇宙 ≥2 时允许 `len(items) >= 1`

---

## 6. 单遍截面打分

模块：`core/research/batch_score.py` + `cross_section_rescore.py` + `return_score.py`

1. `features_by_code_from_items`：合并 `sub_scores`、`features_tau`、`raw_*`  
2. `ensure_day_cube_for_items` → 落盘 + 内存  
3. `rescore_fitted_cross_section(..., day_cube=)`：  
   - ŷ_oo：`apply_predicted_scores(..., day_cube=)`  
   - ŷ_τ：`apply_cube_z_to_dicts` 后 predict  
   - 有可用 DayCube 时允许单票 items（T0 对齐快路径）

与 `cross_section_zscore_dicts` 在同批 raw 上应对齐（单测覆盖）。

---

## 7. 环境变量与路径

| 变量 | 默认 | 含义 |
|------|------|------|
| `QUANTLAB_FEATURE_LAKE` | 开 | `0` 关闭 L1 |
| `QUANTLAB_FEATURE_LAKE_DIR` | `paths.FEATURE_LAKE_DIR` | L1 根 |
| `QUANTLAB_DAY_CUBE` | 开 | `0` 关闭 L2 落盘 |
| `QUANTLAB_DAY_CUBE_DIR` | `paths.DAY_CUBE_DIR` | L2 根 |
| `QUANTLAB_DAY_CUBE_GC` | 开 | `0` 关闭 L2 日期作废与冷目录回收 |
| `QUANTLAB_BATCH_SCORE` | 开 | `0`：不建 cube、调仓不 defer，走旧双遍 |
| `materialized_consumer()` / `@consume_materialized` | 关 | contextvar：拟合 / 做 T / 分钟网格缺 L1/L2 返回 ``materialize_required``。四头因子面板 L1 未命中只在内存重算（无进程级 env） |
| `QUANTLAB_MATERIALIZE_REQUIRE_CUBE` | 关 | 窄开关：Cube miss 不 ensure。产品路径以消费 contextvar 为准 |

路径常量：`core/paths.py` → `FEATURE_LAKE_DIR` / `DAY_CUBE_DIR`。

---

## 8. 模块与测试索引

### 8.1 核心模块

| 模块 | 职责 |
|------|------|
| `core/research/feature_registry.py` | schema / universe_hash |
| `core/research/feature_lake.py` | L1 读写 |
| `core/research/day_cube.py` | L2 构建/落盘/z |
| `core/research/day_cube_gc.py` | L2 过期日期作废、冷宇宙与旧 schema 回收 |
| `core/research/lake_bridge.py` | 训练读 L1、写穿、失效 |
| `core/research/panel_fingerprint.py` | bars / make 指纹 |
| `core/research/incremental_panel.py` | 尾窗判定与 merge |
| `core/research/batch_score.py` | 池级 cube + batched rescore |
| `core/research/lake_replay.py` | 回测 L1 hydrate + coverage 预热；盘中前缀 `tc_HHMM` |
| `core/research/materialize/` | 独立 L1/L2 Job；`cover_policy`（含 `L2_MINUTE_LOOKBACK`）/ `horizon_names` / `cube_z` / flags / catalog / `l1_jobs.materialize_l1_tau_grid` |
| `core/signal/score_stock.py` | `defer_cs_predict` |
| `core/signal/cross_section_rescore.py` | day_cube 版 z |
| `core/signal/return_score.py` | OO predict 吃 day_cube |

### 8.2 接线点

| 路径 | 文件 |
|------|------|
| oo collect | `oo_model_compact.py` |
| τc collect | `panel_matrix.py` |
| oo_rank | `oo_rank_panel.py` |
| ŷ_τ* / LGB | `horizon_lgb_desk.py` · `horizon_prob.py` · `horizon_lgb.py` |
| 回测 | `paper_replay.py` · `replay_scoring.py` |
| 调仓 | `watching_matrix.py` |
| T0 | `t0/score_policy.py` · `t0/slots.py`（扫槽复用） |
| 日循环 | `paper/cycle.py` |
| bars 失效 | `quant/research/bars_status.py` |
| 物化 API | `quant_service_factors.py` · `web/routers/quant_cluster.py` |

### 8.3 测试

| 文件 | 覆盖 |
|------|------|
| `tests/test_feature_lake.py` | L1 写读 / miss / merge / 短窗·空面板拒覆盖 |
| `tests/test_backfill_l1_panel_end.py` | 旧 meta `panel_end` 只读回填 |
| `scripts/backfill_l1_panel_end.py` | 运维：npz 日期回填 `panel_end`/`scored_through` |
| `tests/test_day_cube.py` | L2 z 对齐 / tau slim / 宇宙 miss |
| `tests/test_incremental_panel.py` | stem / 多日追加 / oo 增量 / lake hydrate |
| `tests/test_batch_score_cube_oo.py` | OO cube z ≡ standardize |
| `tests/test_defer_cs_predict.py` | defer 不写 ŷ、保留特征 |
| `tests/test_materialize_l1l2.py` | catalog / flags / orchestrate / 按钟 cube_z |
| `tests/test_cs_group_pit.py` | `date|τ` PIT · prefix_light |

---

## 9. 落地阶段回顾

| 阶段 | 内容 | 状态 |
|------|------|------|
| P0 | 契约：registry / lake / cube / paths / 开关 | ✅ |
| P1 | L1 双写（oo/τc/oo_rank） | ✅ |
| P2 | 训练物化 DayCube；CS z 可吃 cube | ✅ |
| P3 | paper_replay：tau cube + L1 hydrate + batch rescore | ✅ |
| P4 | watching_matrix batch + defer_cs_predict | ✅ |
| P5 | T0 / daily_cycle 读 cube slim | ✅ |
| 加深 | 尾窗增量（含多日）、OO 单遍 z、L1 prefetch、defer 调仓 | ✅ |
| 扫尾 | 去掉未用 API / 合并 oo 增量入口 / 静默 except→debug | ✅ |
| P6 | replay 暖路径：L1 进程缓存按日切片；**须 oo 行**才跳过 score_window | ✅ |
| P7 | 分钟 τ L1 clock 分族（`tc_HHMM`）；命中路径省昨收窗 | ✅ |
| P8 | replay `fill_clock≠09:30`：预热 `tc_HHMM`，前缀 ŷ_τc 优先 L1 hydrate | ✅ |
| P9 | panel → L1：miss 同指纹回退；panel 磁盘缓存已删 | ✅ |
| P10 | 训练读 `load_training_matrix`：只读 L1 | ✅ |
| P11 | 停 panel 双写；stem meta 进 L1；增量只读 L1 | ✅ |
| P12 | 抽出 `panel_fingerprint`；panel 磁盘 IO 停用 | ✅ |
| 扫尾 | 删除 `panel_disk_cache` / `PANEL_CACHE_DIR`；去掉无用 `head_key` | ✅ |
| M0 | 独立物化 Job + UI；`REQUIRE_CUBE` | ✅ |
| M1 | PIT `date|τ`；prefix_light；扫槽 `prefix_snaps_by_hm` | ✅ |
| M2 | oo/τc/ŷ_τ* 拟合读 L2；按钟 Cube（`date|τ`→clock；H3 起禁静默 open） | ✅ |
| M3 | 按钟 L2 / OOS 与训练同吃 L2；τ UI 已迁分钟线 | ✅ |
| M4 | 拟合主路径统一 `cs_z_*_prefer_cube`（oo/τc/ŷ_τ*/LGB） | ✅ |
| H0 | 契约：`horizon_names` / catalog `tau_grid` | ✅ |
| H1 | `materialize_l1_tau_grid`；分钟线「物化特征（L1/L2）」 | ✅ |
| H2 | L2 按钟 `require_horizon_names` + UI 联动 | ✅ |
| H3 | 禁静默 open + 窗头 stitch L1（`horizon_l1.try_stitch_horizon_l1_panel`） | ✅ |
| H4 | live `_cs_z_horizon_feats`：τ Cube 有列先套 μ/σ，缺列再 leave-one-in | ✅ |
| H5 | 测试 / §10.1b 窗头分支 / ASSET_V | ✅ |
| H6 | ŷ_τ* 拟合 L1-first（进度 L1/5m + 日线 fp + `M`/price_tau*；产品 cold/低命中 fail-closed） | ✅ |
| H7 | `hz_*` 整头板 load/sync + invalidate 覆盖 | ✅ |

---

## 10. 运维与排障

### 10.1 冷启动

拟合优先读日线物化已经写好的 L1。工厂不在物化写入上下文里：单票未命中时可以在内存里用日线重算，不写回生产湖。截面 z 只读 open 立方，缺则 `MaterializeRequired`。
历史回测和回测中心的四头因子面板是同一条：价量指纹命中 `fac_*.npz` 就直接用；未命中时单票在内存里用日线重算，不写湖，也不因 L1 指纹不一致中断。截面 z 缺 open 立方仍是 `materialize_required`。

升级后 meta 缺 ``panel_end`` 会首轮全量 miss。本机湖已回填过时可跳过；迁入旧仓时再只读回填：

```bash
python3 scripts/backfill_l1_panel_end.py          # dry-run
python3 scripts/backfill_l1_panel_end.py --apply
```

### 10.1b L2 拟合口径（推荐顺序）

拟合/OOS 截面 z **只用 L2**。按序做，避免旧 β 混新 z：

1. **日线**：数据中心增量补齐（或强更）。  
2. **分钟**：做 T / ŷ_τ* 须 5m Ready（数据中心增量或强更）。  
3. **物化**（手动）  
   - **日线**「物化特征（L1/L2）」：oo/tc + open L2；  
   - **分钟线** Ready 后「物化特征（L1/L2）」：τ 网格 `tc_HHMM` + 按钟 Cube（Ready 不足禁用）。  
4. **产品消费**：入口 ``materialized_consumer()`` / ``@consume_materialized``。拟合与做 T 缺 L1/L2 → `materialize_required`。四头因子面板 L1 未命中只在内存重算，缺 open 立方仍中断。窄开关 ``QUANTLAB_MATERIALIZE_REQUIRE_CUBE=1`` 仅在未进消费上下文时限制 Cube 冷建，一般不必再设。  
5. **重拟合**：ŷ_oo → ŷ_τc → 窗头 ŷ_τ30…τ90（及排序头）。  
6. **回测**：做 T / 调仓 replay；tip 各钟不应塌常数；日志 `horizon cs-z cube hit … clock=τ`（非一律 open）。

### 10.2 强制全量重算

```bash
# 关 L1/L2 临时回旧路径
export QUANTLAB_FEATURE_LAKE=0
export QUANTLAB_DAY_CUBE=0
export QUANTLAB_BATCH_SCORE=0

# 或抬 FEATURE_SCHEMA / 删对应 cache 目录
rm -rf data/cache/feature_lake data/cache/day_cubes
```

### 10.3 口径漂移

- 调仓与训练 ŷ 不一致：检查是否同 `universe_hash`、是否 `cross_section` 模型、是否误关 `BATCH_SCORE`、是否物化后未重拟合。  
- 回测未命中 L1：看日志 `replay open day lake hits=… miss=…`；确认 family 与决策日对齐。  
- 增量未触发：中间 bar 被复权改写 → 预期全量；看 meta 是否有 `bars_fp`/`stem_fp`/`n_bars`（旧分片无 stem 时需先全量写一次）。短窗→长窗应走历史前缀；若仍全量，核对末日是否一致、旧 `bars_fp` 是否为新 bars 后缀。
- 物化仍每票扫盘作废：确认在 `l2_invalidation_batch` 内，且进程工人 defer→父进程 `apply_deferred_stale` / `apply_stale_from_exc`（`MaterializeRequired` 挂 `_deferred_l2_stale`）。  
- 拟合 Cube miss 全回退矩阵：先物化 open（及所需 τ 钟）；确认 `QUANTLAB_DAY_CUBE` 未关、宇宙 hash 与 watching 一致。
- open 立方缺 `z_τc_*`：早于第一份带齐 τc 列的日子写成 0（这段多半是 oo 面板留下的薄立方，ŷ_oo 仍用这些列）。齐全日之后再缺列，整单失败，报错写「其中有日期缺这些列」，按那些日子重跑日线物化。

### 10.4 磁盘

L1/L2 按 schema 分目录。观察池名单变化后，旧 `universe_hash` 目录不再被读取。`prune_cold` 会在日线失效和成功的 L2 物化结束时删掉这些冷目录，以及旧 schema 目录。当前观察池（读取键与拟合键）下的立方只按过期日期删除，不整目录清掉。

删掉的日期会使覆盖检查返回 `materialize_required`。用当前观察池再跑一次对应钟的 L2，快路径才会回来。整库作废仍是删 `data/cache/day_cubes`。临时停掉自动回收：`QUANTLAB_DAY_CUBE_GC=0`。

---

## 11. 设计取舍说明

| 决策 | 选择 | 理由 |
|------|------|------|
| L1 存储 | npy/npz 按 code（非先上 Parquet） | 与现 panel 栈一致、迁移成本低；接口已抽象 |
| 双宇宙 | live=`watching∪holdings`，训练=watching；cube 键含 hash | 避免小池偷用大池 μ/σ，也避免 live 为对齐扫 1000 票 |
| panel 磁盘缓存 | 已删除；指纹在 `panel_fingerprint` | 只留 L1 Feature Lake，避免双仓 |
| defer 仅调仓池 | 单票 tip/持仓仍即时 ŷ | 单票无同伴，即时分仍有展示价值 |
| 增量上限 16 根 | `tail_append_days(max_new=16)` | 覆盖常见 topup；更长缺口走全量更安全 |

---

## 12. 相关文档

- [行情更新、缓存与预处理](./bars-update-cache.md) §5.4–5.5、§10 环境变量  
- [design-spine.md](../design-spine.md) — 事实输入层含 L1/L2  
- [quant.md](../quant.md) — 日截面 Z 与物化层说明  
- [rebalance-logic.md](../rebalance-logic.md) — 横截面调仓消费方  
- [t0-logic.md](../t0-logic.md) — τ 截面宇宙与做 T  

---

## 13. ŷ_τ\* 按钟 L1/L2 完整落地方案（H 轨）

> **目标**：ŷ_τ30…τ90 的截面 z **按决策钟 τ**（同日同伴、同一信息集），主路径吃 **分钟钟 L2**，不再依赖「整日 open Cube」或仅矩阵现算。  
> **非目标**：单票沿分钟时序做 z；把五头标签塞进 open 日 Cube。

### 13.1 现状（H0–H5 已落地）

| 层 | 现状 |
|----|------|
| 拟合分组 | `date|τ` PIT；窗头优先 stitch L1，miss 才全量 5m |
| L1 | open `tc` + 分钟线「物化特征（L1/L2）」写 `tc_HHMM`（τc∪窗头列） |
| L2 | 日线物化 open；分钟线物化按钟（`require_horizon_names`，**不含 open**）；窗头网格自 09:35；`date|τ` 禁静默 open |
| live | `_cs_z_horizon_feats`：τ Cube 有的列先套 μ/σ，缺列再同钟 L1 / leave-one-in（不读 open）。键协议见 [daycube-universe-key.md](./daycube-universe-key.md) |
| 物化 UI | 日线 open · 分钟线 τ（Ready 门控；仅手动） |

### 13.2 口径契约（冻结）

1. **CS 组** = `(trade_date, τ)`，键 `YYYY-MM-DD|HH:MM`（开盘→仅日期 / `open`）。  
2. **μ/σ 宇宙** = 训练 watching / live `watching∪holdings`（与现 DayCube `universe_hash` 一致）。  
3. **禁止**同日跨 τ 混组；禁止用「未来钟」同伴分钟占位进 μ/σ（已有 strip / leave-one-in 纪律保留）。  
4. **L2 主键** = `(date, universe_hash, clock)`，`clock∈{open}∪{HHMM}`；窗头 **主读 `clock=τ`（≥09:35）**，禁止把 open 当主口径；产品消费下 miss → `materialize_required`（做 T 提示分钟线物化；调仓提示日线物化）。  
5. **五头共享特征行、分头标签**：同一 `(code, date, τ)` 特征只存一份；`y_t30…y_t90` 为可选多标签列（或拟合时现算标签、湖只存 X）。

### 13.3 存储设计

#### L1（票级）

**推荐（少分叉）**：扩展现有按钟族，不新建五套 family。

| 项 | 约定 |
|----|------|
| Family | 复用 `tc_HHMM`（`family_for_tc(tau_hm=τ)`）；开盘仍 `tc` |
| 行键 | `code × date`（每钟一个 family 目录，与现网一致） |
| `names` | ŷ_τc 列 ∪ 窗头列（`Z_TH_FIT_FEATURES` + `raw_ath_*` 等，去重） |
| `y` | **可选**：不强制五头 y 进湖；标签仍可由分钟在拟合时算（降体积）。若进湖：并列 `y_t30…y_t90` 或 meta 多 y |
| 指纹 | 日线 stem + **该日≤τ 分钟前缀**指纹（分钟变更 → 该钟 L1 miss） |
| 写穿点 | `collect_tau_compact(..., tau_hm=τ)` / 窗头 panel enrich 成功后 `sync L1`；物化 Job 新阶段 `materialize_l1_tau_grid` |

**备选（仅当 τc 与窗头列冲突严重）**：`th_HHMM` 专用族；live 组装时 merge `tc_*`+`th_*`。默认不走这条。

#### L2（截面）

| 项 | 约定 |
|----|------|
| 构建输入 | 该日该钟 L1 行 → `ensure_day_cube_for_items(..., clock=τ, universe_codes=请求的完整名单)`。哈希不随缺行缩小 |
| `names` | 必须覆盖窗头入模列（拒 slim gap-only；与现 prefix CS-z 拒 slim 一致） |
| 物化 | `clocks = ["open"] + suggested_tau_clocks`；缺 L1 跳过并计数 `days_skipped`；`align` 后矩阵 CS enrich 再算 μ/σ |
| 拟合读 | `ŷ_τ*` 先按 `日期\|钟` 丢掉无立方行，再 `cs_z_*_prefer_cube`。一行都不剩才 `materialize_required`。`cs_z_*` 本身仍是任一组 miss 即失败（不进批现算）；缺列填 0。`raw_ath_H_LAG1` / `raw_ath_H_MA5` 拟合时才由本头标签算出，立方里没有，缺列时按当日该钟点截面现算 z |

> 窗头与 ŷ_τc(open) 分流：open Cube 继续服务 oo/τc(open)；**τ≠open 的窗头以按钟 Cube 为准。** 每头拟合结束调用 `release_allocator_cache`：卸掉进程内日立方，再把空闲页还给系统，下一头不会被上一头的水位停掉。

### 13.4 管道改造

```text
日线齐 → 分钟齐（5m Ready）
  → H1 物化 L1 τ 网格（观察池 × 训练钟 × tc_HHMM，列=τc∪窗头）
  → H2 物化 L2 按钟（读 L1 → align → CS enrich → Cube，拒 slim）
  → H3 窗头拟合：L1 hit 则 stack(date|τ) → prefer_cube(z) → dual fit → promote
         miss 行 → 5m 现算 + 写穿 L1（增量）
  → H4 live/T0/BT：前缀特征 → Cube(clock=τ) z → load t30…t90 模型
  → H5 护栏：REQUIRE_CUBE 可选；单测 PIT+列覆盖
```

| 阶段 | 内容 | 状态 |
|------|------|------|
| **H0** | 契约：`horizon_l1_feature_names` / catalog `tau_grid` | ✅ |
| **H1** | `materialize_l1_tau_grid` + API `do_l1_tau_grid`；分钟线「物化特征（L1/L2）」 | ✅ |
| **H2** | L2 `require_horizon_names`；按钟 Cube + 矩阵 CS enrich（open/分钟） | ✅ |
| **H3** | `date\|τ` 禁静默 open；窗头 `build_tau` 优先 stitch L1，relabel 分钟补标签 | ✅ |
| **H4** | live `_cs_z_horizon_feats`：τ 不静默 open；有列先套 μ/σ，缺列 leave-one-in | ✅ |
| **H5** | §10.1b 窗头分支；`test_materialize_l1l2` / JS guards；UI 色调；Job 槽 stale/stuck **5400s**（前端 wait open 90min / τ 150min） | ✅ |

### 13.5 API / UI

| 入口 | 行为 |
|------|------|
| `POST /api/quant/materialize` | 增 `do_l1_tau_grid: bool`；`clocks` 已支持；families 不变 |
| catalog | `suggested_tau_clocks`；`flags`；说明「τ 网格 L1 须分钟 Ready」 |
| Job 槽 `materialize-l1l2` | stale/stuck **5400s**；`allow_zero_progress`（宏步钉 current=0 不按零进展误杀）；`try_start` 原子开槽；L2 跳过整池 Feature Lake prefetch |
| 日线卡 | 两块：L0 日 K 仓 + 物化卡「物化特征（L1/L2）」= open L1（oo/tc）+ open Cube |
| 分钟线卡 | 两块：L0 5m 仓 + 物化卡 Ready 后「物化特征（L1/L2）」= τ 网格 L1 + 按钟 Cube |
| τ 网格进度 | 文案 `L1 τ 网格 HH:MM（k/N）`：`N`=`suggested_tau_clocks` 钟数（默认 **18**=09:35…11:00 每 5m，不含 open/09:30）；Job `current/total` 仍钉宏步（如 0/2） |
| 状态条 | L0 与物化各有 chip+msg+progress；**蓝**=增量/强更，**黄**=物化（对齐按钮 primary/warn）；日线 / 分钟线 L0 进度框刷新后常显，空闲也留覆盖，不隐藏；完成后卡头回到覆盖摘要，只留阶段、进度、冻结耗时和短提示，不再回放任务原文里的完成计数，也不再显示结束后的心跳年龄；日线事实行附新浪单次耗时（接口中位、95%、排队中位、超时/样本数），最近 60 次在 `data/run/sina_daily_latency.json`；日线与分钟线的增量补齐、强更、物化特征进行中不在按钮后加转圈；物化终态 msg「上次更新」仍用 `job.updated_at`；空闲覆盖条仍可显示仓写入时刻 |
| 刷新接管 | 页加载 **先** `resumeIfRunning`（物化条）**再** `refreshStatus`（L0 覆盖），未接管再 `syncJobSlot`；**running** 后台挂 wait；**7 天内 done**（按 open/τ kind）与 **6h 内 failed** 重画状态条；`clearJobPanels` 清 sticky |
| waitJob | 见过本 id 后槽位被换 →「已被新任务替换」；前端等待 open **90min** / τ **150min**；**终态看 `result.ok/success`**（勿只信 `status=done`）；等满且槽仍 running → 提示刷新接管（勿标 FAIL）；编排 `ok=false` 进度句为「物化失败」 |
| waitMinuteJob | 增量 **60min** / 强更 5m **120min** 为软上限（勿再用 30min）；心跳不足 90s 则继续轮询，硬上限 **8h**；心跳停了且已过软上限 → WAIT + 刷新接管（勿标 FAIL）；页加载 `syncJobSlot` 可挂接 |
| open↔τ 同槽 | 对侧 running 时 POST 返回 `conflict`；UI **等待对侧结束再自动重试一次**（勿硬 FAIL） |
| 进度 | 宏步骤钉 `step/tot_steps`；子阶段只改 message；UI 隐藏 total>8 的票级微进度；失败文案用 `--danger` |
| **Track** | `result.track`（`build_materialize_track`）：`id`/`label`/`ok`/`elapsed_s`/`steps_ok`/`schema`/`headline` + `stages[]`；大结果落盘截断时仍保留 `track` / `do_l1_tau_grid` / L2 摘要（供刷新重画），丢 `by_family` 等明细 |
| 失败配色 | 增量/强更失败：蓝族 + 红字；物化失败：黄族 + 红字 |
| 耗时参考 | 日线 open L1+L2 · 池≈800：约 **5–8 min**；τ 网格首轮（18 钟 L1+L2）可到 **数小时**；L1 指纹增量后会快很多；L2 宇宙键对齐后同池再跑可命中跳过（见 [daycube-universe-key.md](./daycube-universe-key.md)）；强更 5m · 800 票约 **30 min**（2 并发 · 开工间隔 2s；已 Ready 跳过） |
| 无自动物化 | 日线/分钟线均手动；无 auto-materialize 勾选 |
| 前缀滑条 | **ŷ_τc** 独立（默认 09:30）；**ŷ_τ30…90** 共用（默认 11:00）；localStorage / 拟合恢复按组隔离 |
| ŷ_τc 拟合进度 | `解析宇宙` → `拉日线` →（可选）`读5m` → `面板 k/N` → `截面广度` → `LightGBM`；槽 `allow_zero_progress` |
| 窗头拟合 Job | 进度区分 `L1 hit / 5m miss / Cube hit`；CS-z 只用 L2；产品路径 `l1_tau_coverage` cold / 命中过低 → `materialize_required` |

### 13.6 运维顺序（窗头专用）

1. 日线齐 → **分钟齐**（必须）。  
2. 物化：open L1/L2（主头）→ **τ 网格 L1** → **τ 钟 L2**。  
3. 重拟合 t30…t90（及 LGB / 排序头）并 promote。  
4. 做 T / 回测；日志确认 `clock=τ` Cube hit，而非一律 open_fallback。

### 13.7 风险与回滚

| 风险 | 缓解 |
|------|------|
| 磁盘：票×日×钟 | 只物化训练网格钟；保留上限与冷 hash 清理同 §10.4 |
| 分钟变更失效面大 | 指纹含分钟前缀；topup 分钟后 `invalidate` 对应 `tc_HHMM` |
| 列膨胀拖慢 Cube | `names` 白名单；slim 禁止用于窗头 z |
| 口径漂移 | 窗头默认不 open_fallback；或报告 `zscore_clock_source` |
| 回滚 | 缺 L2 不进批现算。ŷ_τ* 丢掉该日期\|钟；τ 网格 L1 cold/低命中与其余主头一样整单 ``materialize_required``。须先物化再拟合 |

### 13.8 明确不做（本轨）

- 不为 t30/t45/… 各建独立 L1 family（避免五倍目录）。  
- 不把窗头 μ/σ 写进 open Cube 冒充按钟。  
- 不在无 5m Ready 时假装 τ 网格物化成功。

---

**一句话**：用 **L1 单票增量特征仓 + L2 截面 Cube** 取代「每次临时拼截面」——开盘头吃 **open**；ŷ_τ\* / 做 T 前缀吃 **按钟（分钟）L2**；训练写穿，回测/live 复用；缺 L2 报物化，不回退矩阵 CS-z。
