import {
  escapeHtml,
  formatApiDetail,
  renderReadmeLinksHtml,
  attachReadmeLinkHandler,
  downloadBlob,
  downloadJson,
  setUiBusy,
} from "./shared.js";
import { apiFetch } from "./api_client.js";
import { renderLineChart } from "./lw_charts.js";
import { mountVirtualTable, colStyle } from "./virtual_table.js";
import { createScoreTooltipController } from "./score_tooltip.js";
import { fmtScore, scoreCls } from "./paper/fmt.js";
import {
  defaultScoringFloors,
  mergeScoringFloors,
  portfolioBtScoreFloorPayload as buildBtScoreFloorPayload,
} from "./quant/scoring.js";
import {
  truncateStockName,
  watchingNameSpanHtml,
  watchingNameFromEl,
  applyWatchingNameEl,
} from "./quant/names.js";
import { createResearchParams, watchingPoolLimitReady } from "./quant/params.js";
import { tryMaterializeFailFromJob } from "./quant/horizon_job_fail.js";
const _V = (typeof window !== "undefined" && window.__ASSET_V__) || "dev";
const { createFactorMetaCache } = await import(
  `./quant/factor_meta.js?v=${encodeURIComponent(_V)}`
);
import { researchGridHtml, metricCell } from "./quant/research_grid.js";
import { createBtTablesUi } from "./quant/bt_tables.js";
import { installClusterProbe } from "./quant/domain_cluster.js";
import { installSuggest } from "./quant/domain_suggest.js";
import { installExportInterpret } from "./quant/domain_export.js";
import {
  loadAndRenderFactorIR,
  setProStatusChip,
  renderFactorSummaryCards,
} from "./quant/factor_corr_ui.js";

const _QV =
  (typeof window !== "undefined" && window.__ASSET_V__) || "dev";

/**
 * 统一格式化树/排序后端名（旧 solver 名 lightgbm_lambda 仅展示为 LambdaMART）。
 * 落盘键仍是 lambdarank；LightGBM 目标参数也是这个字符串。
 */
function formatTreeBackend(backend) {
  const s = String(backend || "").toLowerCase().trim();
  if (s === "lightgbm" || s === "lgb" || s === "") return "LightGBM";
  if (s === "lambdarank" || s === "lightgbm_lambda") return "LambdaMART";
  return s;
}

/** persist 失败 chip：仅真实闸门文案标「未过闸」，其它（如 return_model missing）标「失败」。 */
function persistFailChip(err) {
  return String(err || "").includes("未过闸") ? "未过闸" : "失败";
}

window.formatTreeBackend = formatTreeBackend;
const {
  createBtResultRenderers,
  fmtPct,
  metricClass,
  buildResearchCurves,
  buildPortfolioBacktestSummaryText,
  buildPortfolioBacktestFailText,
  applyReplayOverviewKpis,
} = await import(`./quant/bt_result.js?v=${encodeURIComponent(_QV)}`);
const { createOlsUi } = await import(
  `./quant/ols_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installWatching } = await import(
  `./quant/domain_watching.js?v=${encodeURIComponent(_QV)}`
);
const { installNewsArchivePanel } = await import(
  `./quant/news_archive_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installBacktest } = await import(
  `./quant/domain_backtest.js?v=${encodeURIComponent(_QV)}`
);
const { installStrategy } = await import(
  `./quant/domain_strategy.js?v=${encodeURIComponent(_QV)}`
);
const { installBarsUi } = await import(
  `./quant/bars_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installMaterializeUi, installMinuteMaterializeUi } = await import(
  `./quant/materialize_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installMinuteUi } = await import(
  `./quant/minute_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installBarsIntegrityUi } = await import(
  `./quant/bars_integrity_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installResearchUniverseUi } = await import(
  `./quant/research_universe_ui.js?v=${encodeURIComponent(_QV)}`
);
const { createFactorIcUi } = await import(
  `./quant/factor_ic_ui.js?v=${encodeURIComponent(_QV)}`
);
const { installHubArmT } = await import(
  `./quant/hub_arm_t.js?v=${encodeURIComponent(_QV)}`
);
const { paintConsoleLog } = await import(
  `./quant/console_log.js?v=${encodeURIComponent(_QV)}`
);

/** Quant research panel — shell + domain installs.
 * A4: 禁止再往根文件堆域逻辑；新能力进 quant/domain_* 或子模块，按页懒加载。
 */
export function initQuant(ctx) {
  const researchParams = createResearchParams();
  const {
    clampHorizonDays,
    syncHorizonInputs,
    readHorizonDays,
    readRidgeLambda,
    readClusterK,
    readWatchingLimit,
    readHoldoutTradingDays,
    hydrateHoldoutTradingDays,
    readFitLookbackDays,
    hydrateFitLookbackDays,
    readCrossSectionFitParams,
    formatTrainTiersBit,
    hydrateCrossSectionZParams,
    readTauEndFitParams,
    formatTauEndBit,
    restoreTauEndFromFitReport,
    hydrateTauEndParams,
    setPrefsHorizonDays,
    getPrefsHorizonDays,
  } = researchParams;
  hydrateHoldoutTradingDays();
  hydrateFitLookbackDays();
  hydrateCrossSectionZParams();
  hydrateTauEndParams();
  const factorMeta = createFactorMetaCache();
  const {
    factorMetaByName,
    factorMetaByLabel,
    rememberFactorMeta,
    ensureFactorMeta,
    factorDescription,
    factorNameCellHtml,
    factorTaxonomyCellHtml,
  } = factorMeta;

  const BT_SCOPE_LIVE =
            "口径：每个交易日 09:30 rank_lots（本金默认 20 万 · 开盘 rot=0，fuse＝w_oo·ŷ_oo + w_τc·ŷ_τc · 入场/强档金额）。" +
    "净值起点 100；成本按纸面成本模型。有效≠正确：先看超额/回撤，再解读累计收益。";
  const BT_SCOPE_FROZEN =
    "以下为 quant_daily 冻结摘要，不是刚才点的回测；点「跑回测」刷新当次结果。";
  const quantBtBusyIds = [
    "quant-portfolio-run",
    "quant-return-model-fit",
  ];
  function on(id, type, handler) {
    const el = typeof id === "string" ? document.getElementById(id) : id;
    if (!el) return null;
    el.addEventListener(type, handler);
    return el;
  }
  function setQuantMeta(text, { busy = false, error = false } = {}) {
    setUiBusy(els.quantMeta, text, { busy, error });
  }
  function setBusyText(el, text, { busy = true, html = false } = {}) {
    setUiBusy(el, text, { busy, html });
  }

  const els = {
    quantDialog: document.getElementById("quant-dialog"),
    quantMeta: document.getElementById("quant-meta"),
    quantWatchingMeta: document.getElementById("quant-watching-meta"),
    quantWatchingList: document.getElementById("quant-watching-list"),
    quantFactorList: document.getElementById("quant-factor-list"),
    quantWeightSuggest: document.getElementById("quant-weight-suggest"),
    quantWeightTable: document.getElementById("quant-weight-table"),
    quantOlsSummary: document.getElementById("quant-ols-summary"),
    quantPortfolioSummary: document.getElementById("quant-portfolio-summary"),
    quantBtProgress: document.getElementById("quant-bt-progress"),
    quantBtProgressText: document.getElementById("quant-bt-progress-text"),
    quantBtMetrics: document.getElementById("quant-bt-metrics"),
    quantBtTrades: document.getElementById("quant-bt-trades"),
    quantPortfolioChart: document.getElementById("quant-portfolio-chart"),
    quantT0Metrics: document.getElementById("paper-t0-metrics"),
    quantT0Viz: document.getElementById("paper-t0-viz"),
    quantT0Days: document.getElementById("paper-t0-days"),
    readmeDialog: document.getElementById("readme-dialog"),
    readmeTitle: document.getElementById("readme-title"),
    readmeMeta: document.getElementById("readme-meta"),
    readmeBody: document.getElementById("readme-body"),
    readmeDocLinks: document.getElementById("readme-doc-links"),
  };

  const state = {
    lastBacktestPack: null,
    quantScoringFloors: defaultScoringFloors(),
    prefsHorizonDays: getPrefsHorizonDays(),
    btTradesTableApi: null,
    watchingNameByCode: {},
    watchingFocusCode: null,
    watchingFocusName: "",
    quantLastWeightDiff: null,
    quantLastOlsClusters: null,
    dailyPresetsCache: [],
    watchingSearchTimer: null,
    watchingSearchSeq: 0,
    watchingSortKey: null,
    watchingSortDir: "desc",
    watchingGrid: null,
    watchingGridReady: false,
    watchingBuildMode: "amount",
    watchingBuildSharesByCode: {},
    watchingBuildAmountByCode: {},
    watchingBuildPreviewTimer: null,
    lastSimTrades: null,
    lastFactorPanelForMerge: null,
    lastWeightSuggestForMerge: null,
    lastOlsForMerge: null,
    dailyPreviewRequested: false,
  };

  const watchingScoreTips = createScoreTooltipController();
  const btSimScoreTips = createScoreTooltipController();

  const q = {
    ctx, on, els, state, escapeHtml, apiFetch, downloadBlob, downloadJson,
    fmtPct, metricClass, researchGridHtml, metricCell,
    clampHorizonDays, syncHorizonInputs, readHorizonDays, readRidgeLambda, readClusterK,
    readWatchingLimit, readHoldoutTradingDays, readFitLookbackDays,
    readCrossSectionFitParams, formatTrainTiersBit,
    readTauEndFitParams, formatTauEndBit,
    setPrefsHorizonDays, getPrefsHorizonDays,
    factorMetaByName, factorMetaByLabel, rememberFactorMeta, ensureFactorMeta,
    factorDescription, factorNameCellHtml, factorTaxonomyCellHtml,
    BT_SCOPE_LIVE, BT_SCOPE_FROZEN, quantBtBusyIds,
    setQuantMeta, setBusyText, watchingScoreTips, btSimScoreTips,
    buildResearchCurves,
    truncateStockName, watchingNameSpanHtml, watchingNameFromEl, applyWatchingNameEl,
    fmtScore, scoreCls, mountVirtualTable, colStyle,
    renderLineChart,
    buildPortfolioBacktestSummaryText, buildPortfolioBacktestFailText,
    buildBtScoreFloorPayload, defaultScoringFloors, mergeScoringFloors,
    attachReadmeLinkHandler, renderReadmeLinksHtml,
  };

  Object.assign(q, createBtResultRenderers({ escapeHtml, fmtPct, metricClass }));
  Object.assign(q, createFactorIcUi({ escapeHtml, researchGridHtml, metricCell, metricClass, factorMetaByName, factorMetaByLabel, factorNameCellHtml, factorTaxonomyCellHtml }));
  Object.assign(q, createOlsUi({ escapeHtml }));
  Object.assign(q, createBtTablesUi({
    escapeHtml, researchGridHtml, metricCell, fmtPct, metricClass,
    getWatchingNameByCode: () => state.watchingNameByCode,
  }));

  const watching = installWatching(q);
  const backtest = installBacktest(q);
  const cluster = installClusterProbe(q);
  const suggest = installSuggest(q);
  // 先 hydrate 观察池只数，日线/5m Coverage 首刷 await watchingPoolLimitReady
  installResearchUniverseUi(q);
  q.installMaterializeUi = installMaterializeUi;
  q.installMinuteMaterializeUi = installMinuteMaterializeUi;
  const barsUi = installBarsUi(q);
  const minuteUi = installMinuteUi(q);
  installBarsIntegrityUi(q);
  const strategy = installStrategy(q);
  const exportDomain = installExportInterpret(q);
  q.watching = watching;
  q.backtest = backtest;
  q.cluster = cluster;
  q.suggest = suggest;
  q.barsUi = barsUi;
  q.minuteUi = minuteUi;
  q.strategy = strategy;
  q.exportDomain = exportDomain;

  // 四头同页研究|执行：切换 + 当前套时间 + 视图主按钮（两侧按钮文案均为「拟合」）
  const _suiteViewByHead = {
    oo: "research",
    tau: "research",
    oo_rank: "research",
    tc_rank: "research",
  };
  const _suitePackByHead = {
    oo: { research: null, live: null },
    tau: { research: null, live: null },
    oo_rank: { research: null, live: null },
    tc_rank: { research: null, live: null },
  };
  const _suiteStampByHead = {
    oo: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    tau: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    oo_rank: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    tc_rank: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    t30: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    t45: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    t60: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    t75: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
    t90: { researchOn: false, liveOn: false, researchAt: null, liveAt: null },
  };
  /** 卡头状态按套隔离：研究拟合文案不得串到执行视图 */
  const _suiteStatusByHead = {
    oo: { research: null, live: null },
    tau: { research: null, live: null },
    oo_rank: { research: null, live: null },
    tc_rank: { research: null, live: null },
  };
  /** 按头隔离 busy：oo_rank / tc_rank 互不掐对方计时；须早于 bindSuiteToggles */
  const _rankFitBusyByHead = {
    oo_rank: { timer: null, gen: 0, inflight: false, btnId: "quant-oo-rank-run" },
    tc_rank: { timer: null, gen: 0, inflight: false, btnId: "quant-tc-rank-run" },
  };
  const SUITE_HEAD_UI = {
    oo: {
      fitId: "quant-return-model-fit",
      promoteId: "quant-return-model-promote",
      headStatusId: "quant-ols-summary",
    },
    tau: {
      fitId: "quant-tau-lgb-run",
      promoteId: "quant-tau-lgb-persist",
      headStatusId: "quant-tau-summary",
    },
    oo_rank: {
      fitId: "quant-oo-rank-run",
      promoteId: "quant-oo-rank-persist",
      headStatusId: "quant-oo-rank-summary",
    },
    tc_rank: {
      fitId: "quant-tc-rank-run",
      promoteId: "quant-tc-rank-persist",
      headStatusId: "quant-tc-rank-summary",
    },
  };

  function normalizeSuiteView(view) {
    return String(view || "").trim().toLowerCase() === "live" ? "live" : "research";
  }

  function suiteSwitchEl(head) {
    return document.querySelector(`.quant-suite-switch[data-suite-head="${head}"]`);
  }

  function suiteFitSelect(head, role) {
    const all = document.querySelectorAll(
      `.quant-suite-fit-id[data-suite-fit-head="${head}"]`
    );
    if (!all.length) return null;
    const want = role ? normalizeSuiteView(role) : "";
    if (want) {
      for (const el of all) {
        if (el.getAttribute("data-suite-fit-role") === want) return el;
      }
    }
    if (all.length === 1) return all[0];
    const view = normalizeSuiteView(_suiteViewByHead[head] || "research");
    for (const el of all) {
      if ((el.getAttribute("data-suite-fit-role") || view) === view) return el;
    }
    return all[0];
  }

  function rememberSuiteStamps(head, data, extra = {}) {
    if (!head || !_suiteStampByHead[head] || !data || typeof data !== "object") {
      return;
    }
    const flags = ridgeDiskFlags(data, extra);
    const stamp = _suiteStampByHead[head];
    const pack = _suitePackByHead[head] || {};
    const resPack = pack.research;
    const livePack = pack.live;
    // 仅当 payload 带该套信号时才改 on 标志，避免「只刷研究」把执行套抹成尚无
    const hasResearchSignal =
      data.research_exists != null ||
      !!data.suite_research ||
      (data.research && typeof data.research === "object") ||
      (extra.persistOk && extra.persistRole === "research") ||
      extra.researchOn != null ||
      extra.researchAt !== undefined;
    const hasLiveSignal =
      data.live_model_present != null ||
      !!data.suite_live ||
      (data.active && typeof data.active === "object") ||
      (extra.persistOk && extra.persistRole === "live") ||
      extra.liveOn != null ||
      extra.liveAt !== undefined;
    if (hasResearchSignal) stamp.researchOn = !!flags.researchOn;
    if (hasLiveSignal) stamp.liveOn = !!flags.liveOn;
    // 包缓存里已有模型也视为已写盘（partial 刷新不得清掉）
    if (resPack && resPack.return_model) stamp.researchOn = true;
    if (livePack && livePack.return_model) stamp.liveOn = true;
    if (extra.researchAt !== undefined || hasResearchSignal) {
      stamp.researchAt =
        extra.researchAt !== undefined
          ? extra.researchAt
          : data.research_fitted_at ||
            data.research_promoted_at ||
            (data.research &&
              (data.research.fitted_at || data.research.promoted_at)) ||
            (resPack && (resPack.fitted_at || resPack.promoted_at)) ||
            stamp.researchAt ||
            null;
    } else if (resPack && (resPack.fitted_at || resPack.promoted_at)) {
      stamp.researchAt =
        stamp.researchAt || resPack.fitted_at || resPack.promoted_at || null;
    }
    if (extra.liveAt !== undefined || hasLiveSignal) {
      stamp.liveAt =
        extra.liveAt !== undefined
          ? extra.liveAt
          : data.live_fitted_at ||
            data.live_promoted_at ||
            (data.active && (data.active.fitted_at || data.active.promoted_at)) ||
            (livePack && (livePack.fitted_at || livePack.promoted_at)) ||
            stamp.liveAt ||
            null;
    } else if (livePack && (livePack.fitted_at || livePack.promoted_at)) {
      stamp.liveAt =
        stamp.liveAt || livePack.fitted_at || livePack.promoted_at || null;
    }
    if (extra.persistOk && extra.persistRole === "research") {
      stamp.researchOn = true;
      // 落盘后优先新 fitted_at，勿被旧 stamp.researchAt 钉死
      stamp.researchAt =
        data.research_fitted_at ||
        (data.persisted && data.persisted.fitted_at) ||
        data.fitted_at ||
        data.research_promoted_at ||
        data.promoted_at ||
        (data.persisted && data.persisted.promoted_at) ||
        stamp.researchAt ||
        null;
    }
    if (extra.persistOk && extra.persistRole === "live") {
      stamp.liveOn = true;
      // 落盘后优先新 fitted_at，勿被旧 stamp.liveAt 钉死
      stamp.liveAt =
        data.live_fitted_at ||
        (data.persisted && data.persisted.fitted_at) ||
        data.fitted_at ||
        data.live_promoted_at ||
        data.promoted_at ||
        (data.persisted && data.persisted.promoted_at) ||
        stamp.liveAt ||
        null;
    }
    if (typeof syncDeskHeadMatrix === "function") syncDeskHeadMatrix();
  }

  const _suiteVersionsByHead = {
    oo: { research: null, live: null },
    tau: { research: null, live: null },
    oo_rank: { research: null, live: null },
    tc_rank: { research: null, live: null },
  };
  /** 下拉预览：选中未启用版本时只刷面板，不写槽 */
  const _suitePreviewByHead = {
    oo: null,
    tau: null,
    oo_rank: null,
    tc_rank: null,
  };
  /** 刚拟合、列表尚未返回时钉住这次 fitted_at，避免弹回已启用旧槽 */
  const _suiteFitPinByHead = {
    oo: null,
    tau: null,
    oo_rank: null,
    tc_rank: null,
  };
  let _suiteFitSelectBusy = false;
  let _suitePreviewSeq = 0;
  const _suiteFitSelectSeqByHead = {
    oo: 0,
    tau: 0,
    oo_rank: 0,
    tc_rank: 0,
  };

  function fmtVerLab(it) {
    if (!it) return "—";
    if (it.fitted_at) return fmtRemTs(it.fitted_at) || "—";
    if (it.id) return String(it.id).slice(0, 19).replace("T", " ");
    return "—";
  }

  function ensureSuiteFitDropdown(el) {
    if (!el || el.tagName !== "SELECT") return null;
    if (el.dataset.fitDd === "1") return el.closest(".quant-suite-fit-dd");
    const pick = el.closest(".quant-suite-fit-pick");
    if (!pick) return null;
    const dd = document.createElement("div");
    dd.className = "quant-suite-fit-dd";
    el.parentNode.insertBefore(dd, el);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "quant-suite-fit-dd-btn";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    const menu = document.createElement("ul");
    menu.className = "quant-suite-fit-dd-menu";
    menu.hidden = true;
    menu.setAttribute("role", "listbox");
    dd.appendChild(btn);
    dd.appendChild(menu);
    dd.appendChild(el);
    el.classList.add("quant-suite-fit-id--native");
    el.dataset.fitDd = "1";
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (el.disabled) return;
      const open = menu.hidden;
      closeAllSuiteFitMenus();
      if (open) {
        menu.hidden = false;
        btn.setAttribute("aria-expanded", "true");
        dd.classList.add("is-open");
      }
    });
    menu.addEventListener("click", (e) => {
      const delBtn =
        e.target && e.target.closest
          ? e.target.closest(".quant-suite-fit-dd-del")
          : null;
      if (delBtn && menu.contains(delBtn)) {
        e.preventDefault();
        e.stopPropagation();
        const head = el.getAttribute("data-suite-fit-head");
        const id = delBtn.getAttribute("data-id") || "";
        if (!head || !id || el.disabled || delBtn.disabled) return;
        void deleteSuiteFitVersion(head, id, el.getAttribute("data-suite-fit-role"));
        return;
      }
      const li =
        e.target && e.target.closest
          ? e.target.closest(".quant-suite-fit-dd-item[data-id]")
          : null;
      if (!li || !menu.contains(li)) return;
      e.preventDefault();
      e.stopPropagation();
      const id = li.getAttribute("data-id") || "";
      if (!id || el.disabled) return;
      el.value = id;
      el.dispatchEvent(new Event("change", { bubbles: true }));
      closeAllSuiteFitMenus();
      const head = el.getAttribute("data-suite-fit-head");
      if (head) {
        syncSuiteFitEnableBtn(head);
        const labEl = li.querySelector(".quant-suite-fit-dd-lab");
        btn.textContent =
          (labEl && labEl.textContent) ||
          ([...el.options].find((o) => o.value === id) || {}).textContent ||
          id;
        btn.classList.toggle("is-enabled-ver", el.classList.contains("is-enabled-ver"));
        menu.querySelectorAll(".quant-suite-fit-dd-item[data-id]").forEach((row) => {
          const on = row.getAttribute("data-id") === id;
          row.classList.toggle("is-on", on);
          row.setAttribute("aria-selected", on ? "true" : "false");
        });
      }
    });
    return dd;
  }

  function closeAllSuiteFitMenus() {
    document.querySelectorAll(".quant-suite-fit-dd").forEach((dd) => {
      const menu = dd.querySelector(".quant-suite-fit-dd-menu");
      const btn = dd.querySelector(".quant-suite-fit-dd-btn");
      if (menu) menu.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
      dd.classList.remove("is-open");
    });
  }

  function paintSuiteFitDropdown(el, items, { pick = "", currentId = "", emptyLabel = "暂无版本" } = {}) {
    const dd = ensureSuiteFitDropdown(el);
    if (!dd) return;
    const btn = dd.querySelector(".quant-suite-fit-dd-btn");
    const menu = dd.querySelector(".quant-suite-fit-dd-menu");
    if (!btn || !menu) return;
    const rows = [];
    if (!items.length) {
      rows.push(
        `<li class="quant-suite-fit-dd-item is-empty" role="option" aria-disabled="true">${escapeHtml(
          emptyLabel
        )}</li>`
      );
    } else {
      const canDeleteAny = items.length > 1;
      items.forEach((it) => {
        if (!it || !it.id) return;
        const id = String(it.id);
        const lab = fmtVerLab(it);
        const on = id === pick;
        const cur = id === currentId;
        const blocked = cur || !canDeleteAny;
        const trail = cur
          ? `<span class="quant-suite-fit-dd-on" title="当前槽已启用" aria-label="当前槽已启用">●</span>`
          : (() => {
              const delTitle = !canDeleteAny
                ? "至少保留一个版本"
                : `删除版本 ${lab}`;
              return `<button type="button" class="quant-suite-fit-dd-del" data-id="${escapeHtml(
                id
              )}" title="${escapeHtml(delTitle)}" aria-label="${escapeHtml(
                delTitle
              )}"${blocked ? " disabled" : ""}>×</button>`;
            })();
        rows.push(
          `<li class="quant-suite-fit-dd-item${on ? " is-on" : ""}${
            cur ? " is-current" : ""
          }" role="option" data-id="${escapeHtml(id)}" aria-selected="${
            on ? "true" : "false"
          }"><span class="quant-suite-fit-dd-lab">${escapeHtml(
            lab
          )}</span>${trail}</li>`
        );
      });
    }
    menu.innerHTML = rows.join("");
    const chosen = items.find((it) => it && String(it.id) === String(pick));
    const btnLab = chosen
      ? fmtVerLab(chosen)
      : emptyLabel;
    btn.textContent = btnLab;
    btn.disabled = !!el.disabled;
    btn.classList.toggle("is-enabled-ver", el.classList.contains("is-enabled-ver"));
    btn.classList.toggle("is-empty", !items.length);
  }

  function syncSuiteFitId(head, opts = {}) {
    void refreshSuiteFitSelect(head, opts);
  }

  function paintSuiteFitSelectPack(head, el, v, pack, { keepPrev = true } = {}) {
    if (!el || el.tagName !== "SELECT") return;
    const stamp = _suiteStampByHead[head] || {};
    const iso = v === "live" ? stamp.liveAt : stamp.researchAt;
    const on = v === "live" ? !!stamp.liveOn : !!stamp.researchOn;
    const role = v === "live" ? "执行" : "研究";
    const items = (pack && Array.isArray(pack.items) ? pack.items : []) || [];
    const currentId =
      (pack && pack.current_id) ||
      (items.find((it) => it && it.fitted_at && iso && it.fitted_at === iso) || {})
        .id ||
      "";
    const prev = keepPrev ? el.value : "";
    const opts = [];
    const emptyLabel = iso ? fmtRemTs(iso) : on ? "已写盘" : "暂无版本";
    if (!items.length) {
      opts.push(`<option value="">${escapeHtml(emptyLabel)}</option>`);
    } else {
      items.forEach((it) => {
        if (!it || !it.id) return;
        opts.push(
          `<option value="${escapeHtml(String(it.id))}">${escapeHtml(
            fmtVerLab(it)
          )}</option>`
        );
      });
    }
    el.innerHTML = opts.join("") || `<option value="">暂无版本</option>`;
    // 预览选中时勿强制弹回 current_id（paint → syncChrome 会反复 refresh）
    const preview = _suitePreviewByHead[head];
    const previewVid =
      preview &&
      preview.view === v &&
      preview.versionId &&
      [...el.options].some((o) => o.value === String(preview.versionId))
        ? String(preview.versionId)
        : "";
    // keepPrev=false（刚拟合/落盘）：选列表最新一条，新拟合不必已启用
    // 日常刷新：预览中仍由 previewVid 保住所选
    const currentMatch =
      currentId && [...el.options].some((o) => o.value === currentId)
        ? currentId
        : "";
    const prevMatch =
      prev && [...el.options].some((o) => o.value === prev) ? prev : "";
    const newestId = items[0] && items[0].id ? String(items[0].id) : "";
    const newestMatch =
      newestId && [...el.options].some((o) => o.value === newestId)
        ? newestId
        : "";
    const pin = _suiteFitPinByHead[head];
    let pinMatch = "";
    if (!keepPrev && pin && pin.view === v) {
      if (
        pin.versionId &&
        [...el.options].some((o) => o.value === String(pin.versionId))
      ) {
        pinMatch = String(pin.versionId);
      } else if (pin.fittedAt) {
        const hit = items.find((it) => it && it.fitted_at === pin.fittedAt);
        if (
          hit &&
          hit.id &&
          [...el.options].some((o) => o.value === String(hit.id))
        ) {
          pinMatch = String(hit.id);
        }
      }
    }
    const first = el.options[0] ? el.options[0].value : "";
    const pick = !keepPrev
      ? pinMatch || newestMatch || currentMatch || first
      : previewVid || currentMatch || prevMatch || first;
    el.value = pick;
    if (!keepPrev && _suitePreviewByHead[head] !== undefined) {
      if (pin && pin.view === v && !pinMatch) {
        /* 列表还没带回这次拟合，保留已挂上的面板包 */
      } else if (pinMatch && pin && pin.pack) {
        _suitePreviewByHead[head] = {
          view: v,
          versionId: pinMatch,
          pack: pin.pack,
        };
        _suiteFitPinByHead[head] = null;
      } else if (pick && currentId && pick !== String(currentId)) {
        const prevPv = _suitePreviewByHead[head];
        _suitePreviewByHead[head] = {
          view: v,
          versionId: pick,
          pack:
            prevPv &&
            prevPv.view === v &&
            String(prevPv.versionId) === pick
              ? prevPv.pack
              : null,
        };
      } else if (pick && String(pick) === String(currentId || "")) {
        _suitePreviewByHead[head] = null;
      }
    }
    el.disabled = !items.length && !on;
    el.setAttribute("data-empty", items.length || iso || on ? "0" : "1");
    el.dataset.currentId = currentId || "";
    el.dataset.suiteRole = v;
    const wrap = el.closest(".quant-suite-fit-pick");
    if (wrap) wrap.setAttribute("data-empty", el.getAttribute("data-empty"));
    const slotInc =
      pack && pack.slot_incomplete ? String(pack.slot_incomplete) : "";
    el.title = slotInc
      ? `${role}套当前槽残缺（${slotInc}）· 请重新拟合或启用其它版本`
      : items.length
        ? `${role}套模型版本 · 选好后点「启用」写回当前槽`
        : iso
          ? `${role}套版本 ${fmtRemTs(iso)}`
          : on
            ? `${role}套已写盘 · 尚无版本列表`
            : `尚无${role}套模型`;
    syncSuiteFitEnableBtn(head);
    paintSuiteFitDropdown(el, items, {
      pick,
      currentId,
      emptyLabel,
    });
  }

  async function refreshSuiteFitSelect(head, opts = {}) {
    const marked = [
      ...document.querySelectorAll(
        `.quant-suite-fit-id[data-suite-fit-head="${head}"][data-suite-fit-role]`
      ),
    ];
    if (marked.length && !opts.role) {
      await Promise.all(
        marked.map((el) =>
          refreshSuiteFitSelect(head, {
            ...opts,
            role: el.getAttribute("data-suite-fit-role"),
          })
        )
      );
      return;
    }
    const el = suiteFitSelect(head, opts.role);
    if (!el || el.tagName !== "SELECT") return;
    ensureSuiteFitDropdown(el);
    const v = normalizeSuiteView(opts.role || _suiteViewByHead[head] || "research");
    const roleChanged = !!(el.dataset.suiteRole && el.dataset.suiteRole !== v);
    const forceCurrent = opts.keepPrev === false;
    const keepPrev = forceCurrent ? false : !roleChanged;
    const cached = (_suiteVersionsByHead[head] || {})[v] || null;
    // 切套立刻换成目标套缓存（或空），避免仍显示另一套版本列表
    paintSuiteFitSelectPack(head, el, v, cached, { keepPrev });
    const seqKey = `${head}:${v}`;
    const seq = (_suiteFitSelectSeqByHead[seqKey] =
      (_suiteFitSelectSeqByHead[seqKey] || 0) + 1);
    let pack = cached;
    let fetched = null;
    try {
      const res = await fetch(
        `/api/quant/model-versions?head=${encodeURIComponent(head)}&role=${encodeURIComponent(v)}`
      );
      const data = await res.json().catch(() => null);
      if (res.ok && data && data.success) {
        pack = data;
        fetched = data;
      }
    } catch (_) {
      /* keep cache */
    }
    if (seq !== _suiteFitSelectSeqByHead[`${head}:${v}`]) return;
    if (
      !opts.role &&
      normalizeSuiteView(_suiteViewByHead[head] || "research") !== v
    ) {
      return;
    }
    // 仅最新请求写缓存，避免慢响应把拟合后的新版本列表盖回旧快照
    if (fetched && _suiteVersionsByHead[head]) {
      _suiteVersionsByHead[head][v] = fetched;
    }
    paintSuiteFitSelectPack(head, el, v, pack, {
      keepPrev: forceCurrent ? false : el.dataset.suiteRole === v,
    });
  }

  function syncSuiteFitEnableBtn(head) {
    const buttons = [
      ...document.querySelectorAll(
        `.quant-suite-fit-enable[data-suite-fit-enable="${head}"]`
      ),
    ];
    if (!buttons.length) return;
    for (const btn of buttons) {
      syncOneSuiteFitEnableBtn(head, btn);
    }
  }

  function syncOneSuiteFitEnableBtn(head, btn) {
    const role = btn && btn.getAttribute("data-suite-fit-role");
    const el = suiteFitSelect(head, role);
    const wrap = el && el.closest(".quant-suite-fit-pick");
    const ddBtn = el && el.closest(".quant-suite-fit-dd")
      ? el.closest(".quant-suite-fit-dd").querySelector(".quant-suite-fit-dd-btn")
      : null;
    const vid = el && el.value ? String(el.value) : "";
    const cur = el && el.dataset.currentId ? String(el.dataset.currentId) : "";
    const isEnabled = !!(vid && cur && vid === cur);
    if (el) el.classList.toggle("is-enabled-ver", isEnabled);
    if (wrap) {
      wrap.classList.toggle("is-enabled-ver", isEnabled);
      wrap.classList.toggle("is-preview-ver", !!(vid && !isEnabled));
    }
    if (ddBtn) {
      ddBtn.classList.toggle("is-enabled-ver", isEnabled);
      ddBtn.classList.toggle("is-preview-ver", !!(vid && !isEnabled));
    }
    if (!btn) return;
    // 研究套启用 ↔ 研究拟合(primary)；执行套启用 ↔ 执行拟合(warn)
    const liveOn = role
      ? normalizeSuiteView(role) === "live"
      : normalizeSuiteView(_suiteViewByHead[head] || "research") === "live";
    btn.classList.toggle("primary", !liveOn);
    btn.classList.toggle("warn", liveOn);
    const can = !!vid && vid !== cur && !_suiteFitSelectBusy;
    btn.disabled = !can;
    btn.title = !vid
      ? "请先选择模型版本"
      : vid === cur
        ? "所选已是当前槽版本"
        : "把所选版本写回当前套";
  }

  function clearSuiteFitPreview(head) {
    if (head && _suitePreviewByHead[head] !== undefined) {
      _suitePreviewByHead[head] = null;
    }
  }

  function suitePackFromPreviewData(data) {
    if (!data || typeof data !== "object") return null;
    const rm = data.return_model || null;
    if (!rm || typeof rm !== "object") return null;
    const ySpec =
      (data.y_spec && typeof data.y_spec === "object" ? data.y_spec : null) ||
      (rm.y_spec && typeof rm.y_spec === "object" ? rm.y_spec : null);
    return {
      return_model: rm,
      oos: data.oos || null,
      fitted_at: data.fitted_at || null,
      backend: data.backend || rm.backend || null,
      feature_importance: Array.isArray(data.feature_importance)
        ? data.feature_importance
        : Array.isArray(rm.feature_importance)
          ? rm.feature_importance
          : null,
      y_spec: ySpec,
      n_train_days: data.n_train_days != null ? data.n_train_days : null,
      n_test_days: data.n_test_days != null ? data.n_test_days : null,
      holdout_trading_days:
        data.holdout_trading_days != null ? data.holdout_trading_days : null,
      tau_end_hm: data.tau_end_hm != null ? data.tau_end_hm : null,
      sample_count:
        data.sample_count != null
          ? data.sample_count
          : rm.sample_count != null
            ? rm.sample_count
            : null,
      preview: true,
      version_id: data.version_id || null,
    };
  }

  async function previewSuiteFitVersion(head, versionId, role) {
    if (!head || !_suitePreviewByHead.hasOwnProperty(head)) return;
    const v = normalizeSuiteView(role || _suiteViewByHead[head] || "research");
    const el = suiteFitSelect(head, v);
    const vid = String(versionId || (el && el.value) || "");
    const cur = el && el.dataset.currentId ? String(el.dataset.currentId) : "";
    syncSuiteFitEnableBtn(head);
    if (!vid || (cur && vid === cur)) {
      clearSuiteFitPreview(head);
      await paintHeadSuiteCoef(head);
      if (vid && cur && vid === cur) {
        paintSuiteHeadStatus(head, v, {
          state: "ok",
          chip: "当前",
          message: `当前启用 ${fmtRemTs(
            (_suiteStampByHead[head] &&
              (v === "live"
                ? _suiteStampByHead[head].liveAt
                : _suiteStampByHead[head].researchAt)) ||
              ""
          ) || "版本"}`,
        });
      }
      return;
    }
    const seq = ++_suitePreviewSeq;
    paintSuiteHeadStatus(head, v, {
      state: "busy",
      chip: "预览",
      message: "加载版本预览…",
      busy: true,
    });
    try {
      const res = await fetch(
        `/api/quant/model-versions/preview?head=${encodeURIComponent(
          head
        )}&role=${encodeURIComponent(v)}&version_id=${encodeURIComponent(vid)}`
      );
      const data = await res.json().catch(() => null);
      if (seq !== _suitePreviewSeq) return;
      if (!res.ok || !data || !data.success) {
        clearSuiteFitPreview(head);
        paintSuiteHeadStatus(head, v, {
          state: "error",
          chip: "预览",
          message:
            (data && (data.detail || data.error)) ||
            (!res.ok ? `HTTP ${res.status}` : "预览失败"),
          error: true,
        });
        return;
      }
      const pack = suitePackFromPreviewData(data);
      if (!pack) {
        clearSuiteFitPreview(head);
        paintSuiteHeadStatus(head, v, {
          state: "error",
          chip: "预览",
          message: "该版本无可展示模型",
          error: true,
        });
        return;
      }
      _suitePreviewByHead[head] = { view: v, versionId: vid, pack };
      await paintHeadSuiteCoef(head);
      paintSuiteHeadStatus(head, v, {
        state: "ok",
        chip: "预览",
        message: `预览 ${fmtRemTs(data.fitted_at) || "所选版本"} · 未启用 · 点「启用」写回`,
      });
    } catch (err) {
      if (seq !== _suitePreviewSeq) return;
      clearSuiteFitPreview(head);
      paintSuiteHeadStatus(head, v, {
        state: "error",
        chip: "预览",
        message: (err && err.message) || "预览失败",
        error: true,
      });
    }
  }

  async function deleteSuiteFitVersion(head, versionId, role) {
    if (!head || !versionId || _suiteFitSelectBusy) return;
    const v0 = normalizeSuiteView(role || _suiteViewByHead[head] || "research");
    const el = suiteFitSelect(head, v0);
    const cur = el && el.dataset.currentId ? String(el.dataset.currentId) : "";
    const vid = String(versionId);
    const nOpts = el
      ? [...el.options].filter((o) => o.value).length
      : 0;
    if (cur && vid === cur) {
      paintSuiteHeadStatus(head, v0, {
        state: "error",
        chip: "版本",
        message: "当前槽版本不可删",
        error: true,
      });
      return;
    }
    if (nOpts <= 1) {
      paintSuiteHeadStatus(head, v0, {
        state: "error",
        chip: "版本",
        message: "至少保留一个版本，不能删空列表",
        error: true,
      });
      return;
    }
    const labOpt = el && [...el.options].find((o) => o.value === vid);
    const lab = (labOpt && labOpt.textContent) || vid;
    if (!window.confirm(`删除版本「${lab}」？仅移除版本库，当前槽不变。`)) {
      return;
    }
    const v = v0;
    _suiteFitSelectBusy = true;
    try {
      const res = await fetch("/api/quant/model-versions/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ head, role: v, version_id: vid }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        const msg =
          (data && (data.detail || data.error)) || "删除版本失败";
        paintSuiteHeadStatus(head, v, {
          state: "error",
          chip: "版本",
          message: typeof msg === "string" ? msg : "删除版本失败",
          error: true,
        });
        return;
      }
      const preview = _suitePreviewByHead[head];
      if (preview && String(preview.versionId || "") === vid) {
        clearSuiteFitPreview(head);
        if (el && cur) el.value = cur;
      } else if (el && String(el.value || "") === vid && cur) {
        el.value = cur;
      }
      if (_suiteVersionsByHead[head]) _suiteVersionsByHead[head][v] = null;
      await refreshSuiteFitSelect(head, { role: v });
      if (el && String(el.value || "") === cur) {
        await paintHeadSuiteCoef(head);
      } else if (el && el.value) {
        await previewSuiteFitVersion(head, el.value, v);
      } else {
        await paintHeadSuiteCoef(head);
      }
      paintSuiteHeadStatus(head, v, {
        state: "ok",
        chip: "已删",
        message: `已删除 ${lab}`,
      });
      // 保持菜单打开，方便继续删/选
      const dd = el && el.closest(".quant-suite-fit-dd");
      const menu = dd && dd.querySelector(".quant-suite-fit-dd-menu");
      const btn = dd && dd.querySelector(".quant-suite-fit-dd-btn");
      if (menu && btn && !el.disabled) {
        closeAllSuiteFitMenus();
        menu.hidden = false;
        btn.setAttribute("aria-expanded", "true");
        dd.classList.add("is-open");
      }
    } catch (err) {
      paintSuiteHeadStatus(head, v, {
        state: "error",
        chip: "版本",
        message: (err && err.message) || "删除版本失败",
        error: true,
      });
    } finally {
      _suiteFitSelectBusy = false;
      syncSuiteFitEnableBtn(head);
    }
  }

  async function restoreSuiteFitVersion(head, versionId, role) {
    if (!head || !versionId || _suiteFitSelectBusy) return;
    const v = normalizeSuiteView(role || _suiteViewByHead[head] || "research");
    _suiteFitSelectBusy = true;
    const el = suiteFitSelect(head, v);
    const btn = document.querySelector(
      `.quant-suite-fit-enable[data-suite-fit-enable="${head}"][data-suite-fit-role="${v}"]`
    ) || document.querySelector(
      `.quant-suite-fit-enable[data-suite-fit-enable="${head}"]`
    );
    if (el) el.disabled = true;
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/quant/model-versions/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ head, role: v, version_id: versionId }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        const msg =
          (data && (data.detail || data.error)) || "启用版本失败";
        paintSuiteHeadStatus(head, v, {
          state: "error",
          chip: "版本",
          message: typeof msg === "string" ? msg : "启用版本失败",
          error: true,
        });
        await refreshSuiteFitSelect(head);
        return;
      }
      clearSuiteFitPreview(head);
      await reloadSuiteHeadModel(head);
      paintSuiteHeadStatus(head, v, {
        state: "ok",
        chip: "已启用",
        message: `已启用 ${fmtRemTs(data.fitted_at) || "所选版本"}`,
      });
    } catch (err) {
      paintSuiteHeadStatus(head, v, {
        state: "error",
        chip: "版本",
        message: (err && err.message) || "启用版本失败",
        error: true,
      });
      await refreshSuiteFitSelect(head);
    } finally {
      _suiteFitSelectBusy = false;
      if (el) el.disabled = false;
      syncSuiteFitEnableBtn(head);
    }
  }

  async function reloadSuiteHeadModel(head) {
    if (head === "oo") {
      if (suggest && typeof suggest.refreshReturnModelStatus === "function") {
        await suggest.refreshReturnModelStatus();
      }
      return;
    }
    if (head === "tau") {
      const res = await fetch("/api/quant/tc-lgb/model");
      const data = await res.json().catch(() => ({}));
      cacheHeadSuitePacks("tau", data);
      await paintHeadSuiteCoef("tau");
      rememberSuiteStamps("tau", data);
      syncSuiteChrome("tau");
      return;
    }
    if (head === "oo_rank" || head === "tc_rank") {
      // 只跳过正在拟合的那一头；另一头已完成的草稿仍要画出来
      if (rankFitHeadBusy(head)) return;
      const path =
        head === "tc_rank"
          ? "/api/quant/tc-rank/model"
          : "/api/quant/oo-rank/model";
      const res = await fetch(path);
      const data = await res.json().catch(() => ({}));
      if (rankFitHeadBusy(head)) return;
      const sumId =
        head === "tc_rank" ? "quant-tc-rank-summary" : "quant-oo-rank-summary";
      const sum = document.getElementById(sumId);
      if (sum && typeof paintOoRankDesk === "function") {
        if (head === "tc_rank" && typeof TC_RANK_DESK !== "undefined") {
          await paintOoRankDesk(sum, data, {}, TC_RANK_DESK);
        } else {
          await paintOoRankDesk(sum, data);
        }
      } else {
        cacheHeadSuitePacks(head, data);
        await paintHeadSuiteCoef(head);
        rememberSuiteStamps(head, data);
        syncSuiteChrome(head);
      }
      return;
    }
  }

  function wireSuiteFitSelects() {
    document.querySelectorAll("select.quant-suite-fit-id[data-suite-fit-head]").forEach((el) => {
      ensureSuiteFitDropdown(el);
      if (el.dataset.wiredFitSelect === "1") return;
      el.dataset.wiredFitSelect = "1";
      el.addEventListener("change", () => {
        const head = el.getAttribute("data-suite-fit-head");
        if (!head) return;
        syncSuiteFitEnableBtn(head);
        // 选版本 → 只预览面板；启用才写槽
        void previewSuiteFitVersion(head, el.value, el.getAttribute("data-suite-fit-role"));
      });
    });
    if (!document.documentElement.dataset.wiredSuiteFitMenus) {
      document.documentElement.dataset.wiredSuiteFitMenus = "1";
      document.addEventListener("click", (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest(".quant-suite-fit-dd")) {
          return;
        }
        closeAllSuiteFitMenus();
      });
      document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") closeAllSuiteFitMenus();
      });
    }
    document
      .querySelectorAll("button.quant-suite-fit-enable[data-suite-fit-enable]")
      .forEach((btn) => {
        if (btn.dataset.wiredFitEnable === "1") return;
        btn.dataset.wiredFitEnable = "1";
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          const head = btn.getAttribute("data-suite-fit-enable");
          const role = btn.getAttribute("data-suite-fit-role");
          const el = head ? suiteFitSelect(head, role) : null;
          const vid = el && el.value ? String(el.value) : "";
          if (!head || !vid) return;
          void restoreSuiteFitVersion(head, vid, role);
        });
      });
  }
  wireSuiteFitSelects();

  function syncSuiteChromeShell(head) {
    /** 研究|执行钮、底色、拟合/晋级显隐；不刷新版本下拉。 */
    wireSuiteFitSelects();
    const v = normalizeSuiteView(_suiteViewByHead[head] || "research");
    const liveOn = v === "live";
    const sw = suiteSwitchEl(head);
    if (sw) {
      const toggle = sw.querySelector(".quant-suite-toggle");
      if (toggle) {
        toggle.setAttribute("data-active", v);
        toggle.querySelectorAll(".quant-suite-btn").forEach((btn) => {
          const on = btn.getAttribute("data-suite") === v;
          btn.classList.toggle("is-on", on);
          btn.setAttribute("aria-selected", on ? "true" : "false");
        });
      }
      // 四头面板底色：研究浅蓝 / 执行浅黄
      const fold = sw.closest("details.quant-primary-fold");
      let panel = null;
      if (fold) {
        for (const child of fold.children) {
          if (
            child.classList &&
            child.classList.contains("dashboard-card") &&
            child.classList.contains("quant-pro-card")
          ) {
            panel = child;
            break;
          }
        }
      }
      if (panel) {
        panel.classList.toggle("is-suite-live", liveOn);
        panel.classList.toggle("is-suite-research", !liveOn);
        panel.setAttribute("data-suite-view", v);
      }
    }
    const ui = SUITE_HEAD_UI[head];
    if (ui) {
      const fitBtn = document.getElementById(ui.fitId);
      const promoBtn = document.getElementById(ui.promoteId);
      // oo_rank / tc_rank 共享忙锁：任一在跑则两头拟合/写入都禁，避免叠读日线
      const rankBusy =
        head === "oo_rank" || head === "tc_rank" ? anyRankFitBusy() : false;
      const dualFit = !!(
        fitBtn &&
        promoBtn &&
        (document.querySelector(
          `.quant-suite-fit-id[data-suite-fit-head="${head}"][data-suite-fit-role="live"]`
        ) ||
          document.querySelector(
            `.quant-page[data-quant-recipe="transformer"] [data-version-for="${head}"]`
          ))
      );
      if (dualFit) {
        for (const btn of [fitBtn, promoBtn]) {
          btn.hidden = false;
          btn.disabled = rankBusy;
          btn.tabIndex = rankBusy ? -1 : 0;
          btn.setAttribute("aria-hidden", "false");
        }
      } else if (fitBtn) {
        const showFit = !liveOn;
        fitBtn.hidden = !showFit;
        // 拟合进行中勿因切套重新启用（防双点叠跑）
        fitBtn.disabled = !showFit || rankBusy;
        fitBtn.tabIndex = showFit && !rankBusy ? 0 : -1;
        fitBtn.setAttribute("aria-hidden", showFit ? "false" : "true");
      }
      if (!dualFit && promoBtn) {
        promoBtn.hidden = !liveOn;
        promoBtn.disabled = !liveOn || rankBusy;
        promoBtn.tabIndex = liveOn && !rankBusy ? 0 : -1;
        promoBtn.setAttribute("aria-hidden", liveOn ? "false" : "true");
      }
      const statusEl = document.getElementById(ui.headStatusId);
      const cardHead = statusEl && statusEl.closest(".quant-card-head--fit");
      if (cardHead) {
        cardHead.classList.toggle("is-suite-live", liveOn && !dualFit);
        cardHead.classList.toggle("is-suite-research", dualFit || !liveOn);
        // 执行套 CSS display:none 收起 Holdout；双版本框时 Holdout 保持可配
        cardHead.querySelectorAll(".quant-fit-param--holdout input").forEach((inp) => {
          const lock = liveOn && !dualFit;
          inp.disabled = lock;
          inp.setAttribute("aria-hidden", lock ? "true" : "false");
        });
      }
    }
    syncSuiteFitEnableBtn(head);
  }

  function syncSuiteChrome(head, opts = {}) {
    syncSuiteChromeShell(head);
    syncSuiteFitId(head, opts);
  }

  function syncSuiteToggleUi(head, view, opts = {}) {
    _suiteViewByHead[head] = normalizeSuiteView(view);
    syncSuiteChrome(head, opts);
  }

  function cacheHeadSuitePacks(head, data) {
    if (!head || !_suitePackByHead[head] || !data || typeof data !== "object") {
      return;
    }
    const slot = _suitePackByHead[head];
    if (data.suite_research && typeof data.suite_research === "object") {
      slot.research = data.suite_research;
    } else if (data.research && typeof data.research === "object") {
      const res = data.research;
      if (res.return_model || res.oos) {
        slot.research = {
          return_model: res.return_model || null,
          oos: res.oos || null,
          fitted_at: res.fitted_at || res.promoted_at || null,
          promoted_at: res.promoted_at || null,
          backend: "lightgbm",
          y_spec:
            (res.y_spec && typeof res.y_spec === "object" ? res.y_spec : null) ||
            (res.return_model &&
            res.return_model.y_spec &&
            typeof res.return_model.y_spec === "object"
              ? res.return_model.y_spec
              : null),
          n_train_days: res.n_train_days != null ? res.n_train_days : null,
          n_test_days: res.n_test_days != null ? res.n_test_days : null,
          holdout_trading_days:
            res.holdout_trading_days != null ? res.holdout_trading_days : null,
          tau_end_hm: res.tau_end_hm != null ? res.tau_end_hm : null,
        };
      }
    }
    if (data.suite_live && typeof data.suite_live === "object") {
      slot.live = data.suite_live;
    } else if (data.active && typeof data.active === "object") {
      const act = data.active;
      if (act.return_model) {
        const suiteLive =
          data.suite_live && typeof data.suite_live === "object"
            ? data.suite_live
            : null;
        slot.live = {
          return_model: act.return_model || null,
          oos: null,
          fitted_at: act.fitted_at || act.promoted_at || null,
          promoted_at: act.promoted_at || null,
          backend: "lightgbm",
          deploy_full_sample: !!(
            (suiteLive && suiteLive.deploy_full_sample) ||
            act.deploy_full_sample
          ),
          gate_oos_source:
            (suiteLive && suiteLive.gate_oos_source) ||
            act.gate_oos_source ||
            null,
          y_spec:
            (suiteLive &&
            suiteLive.y_spec &&
            typeof suiteLive.y_spec === "object"
              ? suiteLive.y_spec
              : null) ||
            (act.y_spec && typeof act.y_spec === "object" ? act.y_spec : null) ||
            (act.return_model &&
            act.return_model.y_spec &&
            typeof act.return_model.y_spec === "object"
              ? act.return_model.y_spec
              : null),
          n_train_days:
            (suiteLive && suiteLive.n_train_days != null
              ? suiteLive.n_train_days
              : null) ??
            (act.n_train_days != null ? act.n_train_days : null),
          n_test_days:
            (suiteLive && suiteLive.n_test_days != null
              ? suiteLive.n_test_days
              : null) ??
            (act.n_test_days != null ? act.n_test_days : null),
          holdout_trading_days:
            (suiteLive && suiteLive.holdout_trading_days != null
              ? suiteLive.holdout_trading_days
              : null) ??
            (act.holdout_trading_days != null
              ? act.holdout_trading_days
              : null),
          tau_end_hm:
            (suiteLive && suiteLive.tau_end_hm != null
              ? suiteLive.tau_end_hm
              : null) ?? (act.tau_end_hm != null ? act.tau_end_hm : null),
        };
      }
    }
    // 拟合研究刚返回：顶层 return_model+oos 即研究套。
    // Holdout=0（全样本/执行拟合）不得灌进研究包，否则因子表 Holdout 变 0 日。
    if (
      !slot.research &&
      (data.return_model || data.model) &&
      data.oos &&
      typeof data.oos === "object"
    ) {
      const holdTop =
        data.holdout_trading_days != null
          ? Number(data.holdout_trading_days)
          : data.oos && data.oos.holdout_trading_days != null
            ? Number(data.oos.holdout_trading_days)
            : null;
      if (holdTop == null || !Number.isFinite(holdTop) || holdTop > 0) {
        const topRm = data.return_model || data.model || null;
        slot.research = {
          return_model: topRm,
          oos: data.oos,
          fitted_at: data.fitted_at || null,
          backend: data.backend || (topRm && topRm.backend),
          backends: data.backends || null,
          feature_importance: data.feature_importance || null,
          y_spec:
            (data.y_spec && typeof data.y_spec === "object" ? data.y_spec : null) ||
            (topRm && topRm.y_spec && typeof topRm.y_spec === "object"
              ? topRm.y_spec
              : null),
          n_train_days: data.n_train_days != null ? data.n_train_days : null,
          n_test_days: data.n_test_days != null ? data.n_test_days : null,
          holdout_trading_days:
            data.holdout_trading_days != null ? data.holdout_trading_days : null,
          tau_end_hm: data.tau_end_hm != null ? data.tau_end_hm : null,
        };
      }
    }
    rememberSuiteStamps(head, data);
    // 只刷壳层，勿无 keepPrev 默认刷新把刚拟合的 keepPrev:false 请求挤掉
    syncSuiteChromeShell(head);
  }

  function syncBacktestRoleFromSuite(view) {
    const v = normalizeSuiteView(view);
    try {
      if (backtest && typeof backtest.syncBacktestScoreModelRole === "function") {
        backtest.syncBacktestScoreModelRole(v);
        return;
      }
    } catch (_) {
      /* fall through */
    }
    const el = document.getElementById("quant-score-model-role");
    if (el) el.value = v === "live" ? "live" : "research";
    if (v === "live") {
      const t0 = document.getElementById("paper-t0-score-model-role");
      if (t0) t0.value = "live";
    }
  }

  function versionIdFromStamp(stamp) {
    const base = String(stamp || "")
      .replace(/[^0-9A-Za-z._+-]+/g, "_")
      .replace(/^[._]+|[._]+$/g, "");
    return base ? base.slice(0, 96) : "";
  }

  function suitePackFromFitReport(data) {
    if (!data || typeof data !== "object") return null;
    const rm = data.return_model || data.model || null;
    if (!rm || typeof rm !== "object") return null;
    const fittedAt = data.fitted_at || rm.fitted_at || data.saved_at || null;
    return {
      return_model: rm,
      oos: data.oos && typeof data.oos === "object" ? data.oos : null,
      fitted_at: fittedAt,
      backend: data.backend || rm.backend || null,
      feature_importance: Array.isArray(data.feature_importance)
        ? data.feature_importance
        : Array.isArray(rm.feature_importance)
          ? rm.feature_importance
          : null,
      y_spec:
        (data.y_spec && typeof data.y_spec === "object" ? data.y_spec : null) ||
        (rm.y_spec && typeof rm.y_spec === "object" ? rm.y_spec : null),
      n_train_days: data.n_train_days != null ? data.n_train_days : null,
      n_test_days: data.n_test_days != null ? data.n_test_days : null,
      holdout_trading_days:
        data.holdout_trading_days != null ? data.holdout_trading_days : null,
      tau_end_hm: data.tau_end_hm != null ? data.tau_end_hm : null,
      sample_count:
        data.sample_count != null
          ? data.sample_count
          : rm.sample_count != null
            ? rm.sample_count
            : null,
      preview: true,
      version_id: versionIdFromStamp(fittedAt) || null,
    };
  }

  /** 拟合成功：版本框和因子表面板都落到这次拟合，不弹回已启用的旧槽。 */
  function showFittedSuiteVersion(head, view, data) {
    if (!head || !_suitePreviewByHead.hasOwnProperty(head)) return null;
    const pack = suitePackFromFitReport(data);
    if (!pack) return null;
    const v = normalizeSuiteView(view || _suiteViewByHead[head] || "research");
    const pin = {
      view: v,
      fittedAt: pack.fitted_at || "",
      versionId: pack.version_id || "",
      pack,
    };
    _suiteFitPinByHead[head] = pin;
    _suitePreviewByHead[head] = {
      view: v,
      versionId: pin.versionId,
      pack,
    };
    return pin;
  }

  function setHeadSuiteView(
    head,
    view,
    { paint = true, syncBacktest = true, keepPrev, keepPreview = false } = {}
  ) {
    if (!_suiteViewByHead[head]) return;
    const v = normalizeSuiteView(view);
    // 切研究|执行时丢掉另一侧预览，避免串套。刚拟合保留本次面板包。
    if (!keepPreview) clearSuiteFitPreview(head);
    const chromeOpts = keepPrev === false ? { keepPrev: false } : {};
    syncSuiteToggleUi(head, v, chromeOpts);
    restoreSuiteStatus(head);
    if (syncBacktest) syncBacktestRoleFromSuite(v);
    if (paint) void paintHeadSuiteCoef(head);
  }

  /** 四头卡头状态按套写入并钉视图（研究拟合不得盖住执行） */
  function paintSuiteHeadStatus(head, view, opts = {}) {
    if (!head || !_suiteViewByHead[head]) return;
    const ui = SUITE_HEAD_UI[head];
    if (!ui) return;
    const el = document.getElementById(ui.headStatusId);
    if (!el) return;
    const v = normalizeSuiteView(view);
    _suiteViewByHead[head] = v;
    // 状态刷卡头时勿拉版本列表，避免切套下拉闪一下
    syncSuiteChromeShell(head);
    const statusOpts = {
      state: opts.state || (opts.busy ? "busy" : "idle"),
      chip: opts.chip || (opts.busy ? "拟合中" : "待命"),
      message: opts.message == null ? "" : opts.message,
      messageHtml: !!opts.messageHtml,
      busy: !!opts.busy && !opts.error,
      error: !!opts.error,
      omitRoleMetas: true,
      omitFitMeta: true,
    };
    rememberSuiteStatus(head, v, statusOpts);
    renderRemStatus(el, statusOpts);
  }
  function paintSuiteResearchBusy(head, opts = {}) {
    paintSuiteHeadStatus(head, "research", opts);
  }
  q.paintSuiteHeadStatus = paintSuiteHeadStatus;
  q.paintSuiteResearchBusy = paintSuiteResearchBusy;

  function suiteEmptyHtml(head, view) {
    const isLive = normalizeSuiteView(view) === "live";
    const label =
      head === "tau"
        ? "ŷ_τc"
        : head === "oo_rank"
          ? "ŷ_oo_rank"
          : head === "tc_rank"
            ? "ŷ_τc_rank"
            : "ŷ_oo";
    const msg = isLive
      ? `尚无${label}执行套 · 点「拟合」`
      : `尚无${label}研究套 · 点「拟合」`;
    return `<div class="quant-rem-coef-suite-note">${msg}</div>`;
  }

  async function paintHeadSuiteCoef(head) {
    if (
      _armRecipe &&
      (head === "oo" || head === "tau" || head === "oo_rank" || head === "tc_rank")
    ) {
      return;
    }
    const view = normalizeSuiteView(_suiteViewByHead[head] || "research");
    // 预览刷面板时不 refresh 版本列表，避免选中弹回当前槽
    syncSuiteChromeShell(head);
    const preview = _suitePreviewByHead[head];
    const pack =
      preview &&
      preview.view === view &&
      preview.pack &&
      typeof preview.pack === "object"
        ? preview.pack
        : (_suitePackByHead[head] && _suitePackByHead[head][view]) || null;
    const showOos = view === "research";
    const rm = pack && pack.return_model ? pack.return_model : null;
    let oos = showOos && pack && pack.oos ? { ...pack.oos } : {};
    // 研究套：pack 顶层 Holdout/训测日并入 oos，供因子表 KPI（ŷ_oo / ŷ_τc 与 rank 同口径）
    if (showOos && pack && typeof pack === "object" && oos && typeof oos === "object") {
      if (oos.holdout_trading_days == null && pack.holdout_trading_days != null) {
        oos.holdout_trading_days = pack.holdout_trading_days;
      }
      // attach_holdout_meta 写 n_train_days；因子表读 n_train
      if (oos.n_train == null && oos.n_train_days != null) {
        oos.n_train = oos.n_train_days;
      }
      if (oos.n_test == null && oos.n_test_days != null) {
        oos.n_test = oos.n_test_days;
      }
      if (oos.n_train == null && pack.n_train_days != null) {
        oos.n_train = pack.n_train_days;
      }
      if (oos.n_test == null && pack.n_test_days != null) {
        oos.n_test = pack.n_test_days;
      }
    }
    // rank：盘上 oos 常挂在 oos.oo_rank / oos.tc_rank；因子表 KPI 读扁平字段
    if (
      showOos &&
      (head === "oo_rank" || head === "tc_rank") &&
      oos &&
      typeof oos === "object"
    ) {
      const desk0 = head === "tc_rank" ? TC_RANK_DESK : OO_RANK_DESK;
      oos = flattenRankOos(
        {
          oos,
          holdout_trading_days: pack.holdout_trading_days,
          n_train_days: pack.n_train_days,
          n_test_days: pack.n_test_days,
          recommended_backend: pack.backend || pack.recommended_backend,
        },
        desk0
      );
    }
    const fi = pack && Array.isArray(pack.feature_importance)
      ? pack.feature_importance
      : undefined;
    const opts = { oos, showOos, feature_importance: fi };
    if (head === "oo") {
      if (!rm) {
        const host = document.getElementById("quant-oo-coef-table");
        if (host) host.innerHTML = suiteEmptyHtml(head, view);
        return;
      }
      await renderOoCoefTable(rm, opts);
      return;
    }
    if (head === "tau") {
      if (!rm) {
        const host = document.getElementById("quant-tau-coef-table");
        if (host) host.innerHTML = suiteEmptyHtml(head, view);
        return;
      }
      await renderRemCoefTable(rm, opts);
      return;
    }
    const desk = head === "tc_rank" ? TC_RANK_DESK : OO_RANK_DESK;
    if (!rm) {
      const host = document.getElementById(desk.coefId);
      if (host) host.innerHTML = suiteEmptyHtml(head, view);
      return;
    }
    const rmPaint = {
      ...rm,
      backend: pack.backend || rm.backend,
      feature_importance: fi || rm.feature_importance,
      y_spec:
        (rm.y_spec && typeof rm.y_spec === "object" ? rm.y_spec : null) ||
        (pack.y_spec && typeof pack.y_spec === "object" ? pack.y_spec : null) ||
        rm.y_spec,
    };
    await renderRankCoefTable(desk, rmPaint, opts);
  }

  function bindSuiteToggles() {
    document.querySelectorAll(".quant-suite-switch[data-suite-head]").forEach((sw) => {
      if (sw.dataset.suiteBound === "1") return;
      sw.dataset.suiteBound = "1";
      // summary 内点击勿折叠 details
      sw.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const btn = ev.target && ev.target.closest
          ? ev.target.closest(".quant-suite-btn[data-suite]")
          : null;
        if (!btn || !sw.contains(btn)) return;
        const head = sw.getAttribute("data-suite-head");
        const view = btn.getAttribute("data-suite");
        if (!head || !view) return;
        setHeadSuiteView(head, view, { paint: true });
      });
      syncSuiteChrome(sw.getAttribute("data-suite-head"));
    });
  }
  bindSuiteToggles();

  /** 概览选卡：四头 + ŷ_τ30…90。同时只展开一头。 */
  const DESK_HEADS = [
    "oo",
    "tau",
    "oo_rank",
    "tc_rank",
    "t30",
    "t45",
    "t60",
    "t75",
    "t90",
  ];
  const _armRecipe =
    document.querySelector(".quant-page")?.getAttribute("data-quant-recipe") ===
    "transformer";
  const DESK_HEAD_GATE = _armRecipe
    ? {
        oo: "MSE —",
        tau: "MSE —",
        oo_rank: "Rank IC —",
        tc_rank: "Rank IC —",
        t30: "AUC —",
        t45: "AUC —",
        t60: "AUC —",
        t75: "AUC —",
        t90: "AUC —",
      }
    : {
        oo: "研究|执行 · Holdout IC",
        tau: "研究|执行 · Holdout IC",
        oo_rank: "研究|执行 · Gate lift",
        tc_rank: "研究|执行 · Gate lift",
        t30: "AUC —",
        t45: "AUC —",
        t60: "AUC —",
        t75: "AUC —",
        t90: "AUC —",
      };
  const DESK_HASH = {
    "#quant-section-factors": "oo",
    "#quant-section-tau": "tau",
    "#quant-section-oo-rank": "oo_rank",
    "#quant-section-tc-rank": "tc_rank",
    "#quant-section-t30": "t30",
    "#quant-section-t45": "t45",
    "#quant-section-t60": "t60",
    "#quant-section-t75": "t75",
    "#quant-section-t90": "t90",
  };
  let _deskActiveHead = DESK_HASH[location.hash] || "oo";
  let _deskViewMode = "single";

  function deskSectionOf(head) {
    return document.querySelector(`[data-head-section="${head}"]`);
  }

  function deskPanelOf(head) {
    return document.querySelector(`[data-head-panel="${head}"]`);
  }

  function fmtDeskSlotTs(iso) {
    const s = fmtRemTs(iso);
    if (!s) return "有";
    return s.length >= 16 ? s.slice(5, 16) : s;
  }

  function applyDeskHeadView({ scroll = false } = {}) {
    DESK_HEADS.forEach((head) => {
      const section = deskSectionOf(head);
      const selected = head === _deskActiveHead;
      if (section) section.hidden = _deskViewMode === "single" && !selected;
      if (selected) {
        const panel = deskPanelOf(head);
        if (panel) panel.open = true;
      }
      const card = document.querySelector(
        `.quant-desk-head-card[data-head-select="${head}"]`
      );
      if (card) {
        const focused = _deskViewMode === "single" && selected;
        card.classList.toggle("is-active", focused);
        card.setAttribute("aria-pressed", String(focused));
        card.title = focused ? "当前头" : "查看此头";
      }
    });
    if (_deskViewMode === "all") {
      DESK_HEADS.forEach((head) => {
        const panel = deskPanelOf(head);
        if (panel) panel.open = true;
      });
    }
    if (scroll) {
      const behavior = window.matchMedia("(prefers-reduced-motion: reduce)")
        .matches
        ? "auto"
        : "smooth";
      deskSectionOf(_deskActiveHead)?.scrollIntoView({
        block: "start",
        behavior,
      });
    }
  }

  function selectDeskHead(head, { scroll = true } = {}) {
    if (!DESK_HEADS.includes(head)) return;
    _deskActiveHead = head;
    _deskViewMode = "single";
    applyDeskHeadView({ scroll });
  }

  function syncDeskHeadMatrix() {
    DESK_HEADS.forEach((head) => {
      const stamp = _suiteStampByHead[head] || {};
      const resOn = !!stamp.researchOn;
      const liveOn = !!stamp.liveOn;
      const slots = document.querySelector(
        `[data-head-summary-slots="${head}"]`
      );
      if (slots) {
        const resBit = resOn ? fmtDeskSlotTs(stamp.researchAt) : "无";
        const liveBit = liveOn ? fmtDeskSlotTs(stamp.liveAt) : "无";
        slots.textContent = `研究 ${resBit} · 执行 ${liveBit}`;
      }
      const gate = document.querySelector(
        `[data-head-summary-gate="${head}"]`
      );
      if (gate && !gate.hidden) {
        gate.textContent = gate.dataset.armGate || DESK_HEAD_GATE[head] || "研究|执行";
      }
    });
  }

  function bindDeskHeadMatrix() {
    const grids = document.querySelectorAll(".quant-desk-head-grid");
    if (!grids.length || grids[0].dataset.deskBound === "1") return;
    grids.forEach((grid) => {
      grid.dataset.deskBound = "1";
      grid.querySelectorAll("[data-head-select]").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          if (ev.target?.closest?.(".quant-hub-arm-select")) return;
          const head = btn.getAttribute("data-head-select");
          selectDeskHead(head, { scroll: true });
        });
      });
    });
    // 页内锚点进选卡头时同步选中态
    const hashSel = Object.keys(DESK_HASH)
      .map((href) => `a[href="${href}"]`)
      .join(",");
    document.querySelectorAll(hashSel).forEach((a) => {
      a.addEventListener("click", () => {
        const href = a.getAttribute("href") || "";
        const head = DESK_HASH[href];
        if (!head) return;
        selectDeskHead(head, { scroll: false });
      });
    });
    applyDeskHeadView({ scroll: false });
    syncDeskHeadMatrix();
  }
  bindDeskHeadMatrix();
  installHubArmT();

  async function renderOoCoefTable(rm, opts = {}) {
    const host = document.getElementById("quant-oo-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    if (rm == null) {
      host.innerHTML = "";
      return;
    }
    const showOos =
      opts.showOos != null
        ? !!opts.showOos
        : normalizeSuiteView(_suiteViewByHead.oo) === "research";
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, showOos, head: "oo" })
        : "";
    host.innerHTML = html || "";
  }

  function clearOoResultBox() {
    const box = document.getElementById("quant-oo-result");
    if (box) box.innerHTML = "";
  }

  async function renderRemCoefTable(rm, opts = {}) {
    const host = document.getElementById("quant-tau-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore · 仍用内置中文兜底 */
    }
    if (rm == null) {
      host.innerHTML = "";
      return;
    }
    const showOos =
      opts.showOos != null
        ? !!opts.showOos
        : normalizeSuiteView(_suiteViewByHead.tau) === "research";
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, showOos, head: "τc" })
        : "";
    host.innerHTML = html || "";
  }

  function fmtRemTs(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) {
      return String(iso).replace("T", " ").replace(/\.\d+Z?$/, "").slice(0, 16);
    }
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function fmtRemN(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toLocaleString("en-US") : "—";
  }

  function remIcTone(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    // A 股：正红、负绿
    return n > 0 ? "up" : "down";
  }

  function remStatusMeta(label, value, tip, opts = {}) {
    const tone =
      opts.signed === true
        ? remIcTone(opts.raw != null ? opts.raw : value)
        : opts.tone
          ? String(opts.tone)
          : "";
    return (
      `<span class="quant-rem-meta"${tip ? ` title="${escapeHtml(tip)}"` : ""}>` +
      `<span class="quant-rem-meta-k">${escapeHtml(label)}</span>` +
      `<span class="quant-rem-meta-v${tone ? ` ${tone}` : ""}">${escapeHtml(String(value))}</span>` +
      `</span>`
    );
  }

  function directChildByClass(el, cls) {
    if (!el) return null;
    for (const node of el.children) {
      if (node.classList && node.classList.contains(cls)) return node;
    }
    return null;
  }

  /** 结构不变时只改文字，不重建 .quant-rem-status-msg，呼吸动画不重开。 */
  function patchRemStatusDom(el, parts) {
    if (!el) return false;
    const meta = directChildByClass(el, "quant-rem-status-meta");
    const msg = directChildByClass(el, "quant-rem-status-msg");
    const chipEl = directChildByClass(el, "quant-rem-status-chip");
    const wantMeta = !!parts.hasMeta;
    const wantMsg = !!parts.msgText;
    const wantChip = !!parts.showChip;
    let known = 0;
    for (const node of el.children) {
      if (
        node.classList.contains("quant-rem-status-meta") ||
        node.classList.contains("quant-rem-status-msg") ||
        node.classList.contains("quant-rem-status-chip")
      ) {
        known += 1;
      }
    }
    if (el.children.length !== known) return false;
    if (!!meta !== wantMeta || !!msg !== wantMsg || !!chipEl !== wantChip) return false;
    if (wantMeta && meta.innerHTML !== parts.metasHtml) meta.innerHTML = parts.metasHtml;
    if (wantMsg) {
      if (parts.messageHtml) {
        if (msg.innerHTML !== parts.msgInner) msg.innerHTML = parts.msgInner;
      } else if (msg.textContent !== parts.msgText) {
        msg.textContent = parts.msgText;
      }
    }
    if (wantChip) {
      if (chipEl.getAttribute("data-state") !== parts.chipState) {
        chipEl.setAttribute("data-state", parts.chipState);
      }
      if (chipEl.textContent !== parts.chip) chipEl.textContent = parts.chip;
    }
    const busyOn = !!parts.busy && !parts.error;
    el.classList.toggle("is-busy", busyOn);
    el.classList.toggle("is-error", !!parts.error);
    if (busyOn) el.setAttribute("aria-busy", "true");
    else el.removeAttribute("aria-busy");
    return true;
  }

  /**
   * ŷ_* 卡头状态：拟合时间 / 研究·执行启用时间（或未写盘）；
   * 有启用态 meta 时不再叠「研究+执行」等 chip（与 meta 重复）。
   * busy / error / 尚无 meta 时仍显示 chip。
   * ŷ_oo / ŷ_τc / rank Gate KPI 均在因子表；卡头只留拟合时间与启用态。
   */
  function armTOwnsSuiteStatus(el) {
    if (!el || !suiteHeadFromStatusEl(el)) return false;
    return !!document.querySelector('.quant-page[data-quant-recipe="transformer"]');
  }

  function renderRemStatus(el, opts = {}) {
    if (!el) return;
    // 四头运行条归所选工厂臂，套槽状态不再盖成「仅研究」
    if (armTOwnsSuiteStatus(el)) return;
    const {
      state = "idle",
      chip = "待命",
      message = "",
      fittedAt = null,
      researchAt = null,
      liveAt = null,
      liveOn = null,
      researchOn = null,
      busy = false,
      error = false,
    } = opts;
    const chipState = error ? "error" : busy ? "busy" : state;
    const msgText = formatApiDetail(message, "");
    const msgInner = opts.messageHtml
      ? String(msgText || "")
      : escapeHtml(msgText);
    const metas = [];
    // 拟合时间只用 fittedAt；勿回退 promotedAt（易与启用时间混淆）
    // 四头套条已挂当前套时间：卡头不再叠「拟合 / 研究 / 执行」
    const fitTs = fittedAt || null;
    if (fitTs && !opts.omitFitMeta) {
      metas.push(
        remStatusMeta(
          "拟合",
          fmtRemTs(fitTs),
          `最近一次拟合的模型标识 ${String(fitTs)}（last report / 草稿）`
        )
      );
    }
    if (!opts.omitRoleMetas && (liveOn != null || researchOn != null)) {
      const resTs = researchAt || null;
      const execTs = liveAt || null;
      metas.push(
        remStatusMeta(
          "研究",
          researchOn
            ? resTs
              ? fmtRemTs(resTs)
              : "已启用"
            : "未写盘",
          researchOn
            ? `研究套模型拟合标识${resTs ? ` ${String(resTs)}` : ""}（*_research.json）`
            : "研究套尚未写入 *_research.json"
        )
      );
      metas.push(
        remStatusMeta(
          "执行",
          liveOn
            ? execTs
              ? fmtRemTs(execTs)
              : "已启用"
            : "未写盘",
          liveOn
            ? `执行套模型拟合标识${execTs ? ` ${String(execTs)}` : ""}（live *_model.json）`
            : "执行套尚未写入 live 模型"
        )
      );
    }
    // 拟合/研究/执行 meta 已表达落盘态；chip 仅保留忙碌、失败、或尚未有 meta 的空闲提示
    // 顺序：meta 靠左 → 文案 → chip（忙碌/失败时）
    const showChip = !!busy || !!error || metas.length === 0;
    const metasHtml = metas.join("");
    const html =
      (metas.length
        ? `<span class="quant-rem-status-meta">${metasHtml}</span>`
        : "") +
      (msgText
        ? `<span class="quant-rem-status-msg">${msgInner}</span>`
        : "") +
      (showChip
        ? `<span class="quant-pro-status-chip quant-rem-status-chip" data-state="${escapeHtml(
            chipState
          )}">${escapeHtml(chip)}</span>`
        : "");
    const patched = patchRemStatusDom(el, {
      hasMeta: metas.length > 0,
      metasHtml,
      msgText,
      msgInner,
      messageHtml: !!opts.messageHtml,
      showChip,
      chip,
      chipState,
      busy: !!busy && !error,
      error: !!error,
    });
    if (!patched) setBusyText(el, html, { busy: !!busy && !error, html: true });
    if (error) el.classList.add("is-error");
    else el.classList.remove("is-error");
    const hzHead = /^quant-(t\d+)-summary$/.exec(String(el.id || ""));
    if (hzHead) {
      el.hidden = true;
      el.replaceChildren();
      for (const id of [
        `quant-${hzHead[1]}-lgb-run`,
        `quant-${hzHead[1]}-live-fit`,
      ]) {
        const btn = document.getElementById(id);
        if (btn) btn.disabled = !!(busy && !error);
      }
      const box = document.querySelector(
        `[data-head-section="${hzHead[1]}"] .quant-recipe-console`
      );
      const state = box?.querySelector("[data-recipe-replay-state]");
      const label = state?.querySelector(":scope > span:not(.yhat-tf-arm-state-dur)");
      if (state && (busy || error)) {
        state.dataset.state = error ? "fail" : "busy";
        if (label) label.textContent = chip || (busy ? "拟合中" : "失败");
        if (busy && !error) {
          const from = opts.startedAt || state.dataset.clockFrom || new Date().toISOString();
          state.dataset.clockFrom = from;
          let dur = state.querySelector(".yhat-tf-arm-state-dur");
          if (!dur) {
            dur = document.createElement("span");
            dur.className = "yhat-tf-arm-state-dur";
            state.appendChild(dur);
          }
          dur.dataset.role = "clock";
          document.dispatchEvent(new CustomEvent("quant-console-clock"));
        } else if (state.dataset.clockFrom) {
          document.dispatchEvent(
            new CustomEvent("quant-console-clock", {
              detail: { head: hzHead[1], freeze: "fail", chip: chip || "失败" },
            })
          );
        }
      } else if (state?.dataset.clockFrom) {
        document.dispatchEvent(
          new CustomEvent("quant-console-clock", {
            detail: { head: hzHead[1], freeze: "ok", chip: "完成" },
          })
        );
      }
      const logEl = box?.querySelector("[data-recipe-replay-log]");
      const streamed = String(opts.logTail || "").trim();
      const fallback = String(opts.message || "").trim();
      const rawLog = streamed || (busy || error ? fallback : "");
      const text =
        box?.dataset.hzSuite === "live"
          ? rawLog
              .split("\n")
              .filter((line) => !/\b(?:AUC|Brier|Acc|best_AUC)=/.test(line))
              .join("\n")
              .trim()
          : rawLog;
      if (logEl && text) {
        logEl.hidden = false;
        paintConsoleLog(logEl, text);
      }
    }
  }
  q.renderRemStatus = renderRemStatus;
  document.addEventListener("quant-hz-arm", (ev) => {
    const head = ev?.detail?.head;
    if (head) void loadHorizonConsoleMetrics(head);
  });
  q.renderOoCoefTable = renderOoCoefTable;
  q.clearOoResultBox = clearOoResultBox;
  q.cacheHeadSuitePacks = cacheHeadSuitePacks;
  q.setHeadSuiteView = setHeadSuiteView;
  q.showFittedSuiteVersion = showFittedSuiteVersion;
  q.paintHeadSuiteCoef = paintHeadSuiteCoef;
  q.refreshSuiteFitSelect = refreshSuiteFitSelect;
  q.normalizeSuiteView = normalizeSuiteView;
  q.syncBacktestRoleFromSuite = syncBacktestRoleFromSuite;

  function ridgeDiskFlags(data, opts = {}) {
    const src = data && typeof data === "object" ? data : {};
    let liveOn = src.live_model_present;
    let researchOn = src.research_exists;
    // ŷ_oo status：active.exists / research.exists（无 live_model_present）
    if (liveOn == null && src.active && typeof src.active === "object") {
      liveOn =
        src.active.exists != null
          ? !!src.active.exists
          : !!src.active.return_model;
    }
    if (researchOn == null && src.research && typeof src.research === "object") {
      researchOn =
        src.research.exists != null
          ? !!src.research.exists
          : !!(src.research.return_model || src.research.oos);
    }
    if (liveOn == null && src.suite_live) liveOn = true;
    if (researchOn == null && src.suite_research) researchOn = true;
    if (opts.persistOk) {
      if (liveOn == null && opts.persistRole === "live") liveOn = true;
      if (researchOn == null && opts.persistRole === "research") researchOn = true;
    }
    if (liveOn == null) liveOn = !!(src.exists && !src.shadow);
    if (researchOn == null) researchOn = false;
    return { liveOn: !!liveOn, researchOn: !!researchOn };
  }

  function ridgeEnableChip({
    liveOn,
    researchOn,
    fitted,
    justFitted,
    shadow,
    persistOk,
    persistRole,
    suiteView = null,
  }) {
    const view = suiteView ? normalizeSuiteView(suiteView) : null;
    // 四头按当前套切片：研究拟合不得显示成「研究+执行」
    if (view === "research") {
      if (justFitted) return { chip: "已拟合", state: "ok" };
      if (persistOk && persistRole === "research") {
        return { chip: "仅研究", state: "ok" };
      }
      if (researchOn) return { chip: "仅研究", state: "ok" };
      if (shadow || fitted) return { chip: "已拟合", state: "ok" };
      return { chip: "未启用", state: "idle" };
    }
    if (view === "live") {
      if (persistOk && persistRole === "live") {
        return { chip: "已拟合", state: "ok" };
      }
      if (liveOn) return { chip: "已启用", state: "ok" };
      return { chip: "未启用", state: "idle" };
    }
    if (justFitted) return { chip: "已拟合", state: "ok" };
    if (persistOk && persistRole === "research") {
      return { chip: "仅研究", state: "ok" };
    }
    if (persistOk && persistRole === "live") {
      return researchOn
        ? { chip: "研究+执行", state: "ok" }
        : { chip: "仅执行", state: "warn" };
    }
    if (liveOn && researchOn) return { chip: "研究+执行", state: "ok" };
    if (researchOn) return { chip: "仅研究", state: "ok" };
    if (liveOn) return { chip: "仅执行", state: "warn" };
    if (shadow || fitted) return { chip: "已拟合", state: "ok" };
    return { chip: "未启用", state: "idle" };
  }

  function suiteHeadFromStatusEl(el) {
    if (!el || !el.id) return null;
    for (const [h, ui] of Object.entries(SUITE_HEAD_UI)) {
      if (ui.headStatusId === el.id) return h;
    }
    return null;
  }

  function rememberSuiteStatus(head, view, opts) {
    const slot = _suiteStatusByHead[head];
    if (!slot) return;
    const v = normalizeSuiteView(view);
    slot[v] = {
      state: opts.state || "idle",
      chip: opts.chip || "待命",
      message: opts.message == null ? "" : opts.message,
      messageHtml: !!opts.messageHtml,
      busy: !!opts.busy,
      error: !!opts.error,
      omitRoleMetas: true,
      omitFitMeta: true,
    };
  }

  function restoreSuiteStatus(head) {
    const ui = SUITE_HEAD_UI[head];
    const slot = _suiteStatusByHead[head];
    if (!ui || !slot) return;
    const el = document.getElementById(ui.headStatusId);
    if (!el) return;
    const view = normalizeSuiteView(_suiteViewByHead[head] || "research");
    const stamp = _suiteStampByHead[head] || {};
    const pack = _suitePackByHead[head] || {};
    const liveOn =
      !!stamp.liveOn || !!(pack.live && pack.live.return_model);
    const researchOn =
      !!stamp.researchOn || !!(pack.research && pack.research.return_model);
    if (liveOn) stamp.liveOn = true;
    if (researchOn) stamp.researchOn = true;
    const saved = slot[view];
    if (saved) {
      const msg = String(saved.message || "");
      const staleEmpty =
        (view === "live" &&
          liveOn &&
          (msg.includes("尚无执行套") ||
            msg.includes("先拟合研究") ||
            msg.includes("执行全样本"))) ||
        (view === "research" &&
          researchOn &&
          (msg.includes("点「拟合研究」") || msg.includes("点「拟合」")));
      if (!staleEmpty) {
        renderRemStatus(el, saved);
        return;
      }
      slot[view] = null;
    }
    const painted = ridgeEnableChip({
      liveOn,
      researchOn,
      suiteView: view,
    });
    const message =
      view === "live"
        ? liveOn
          ? ""
          : "尚无执行套 · 点「拟合」"
        : researchOn
          ? "研究 Holdout OOS"
          : "研究 Holdout OOS · 点「拟合」";
    const opts = {
      state: painted.state,
      chip: painted.chip,
      message,
      omitRoleMetas: true,
      omitFitMeta: true,
    };
    rememberSuiteStatus(head, view, opts);
    renderRemStatus(el, opts);
  }

  function paintRidgeEnableStatus(el, data, extra = {}) {
    const src = data && typeof data === "object" ? data : {};
    const flags = ridgeDiskFlags(src, extra);
    const fitted = !!(
      extra.justFitted ||
      extra.fitted ||
      src.last_report_exists ||
      (src.exists && src.shadow) ||
      (src.exists && !flags.liveOn && !flags.researchOn)
    );
    // 四头卡：时间/主按钮在套条；卡头略去研究·执行 meta
    let suiteHead = extra.suiteHead || suiteHeadFromStatusEl(el);
    let suiteView = extra.suiteView || null;
    if (suiteHead) {
      // 显式 suiteView 优先：执行全样本重训带 suiteView=live，不被 justFitted 串到研究
      if (extra.suiteView) {
        suiteView = normalizeSuiteView(extra.suiteView);
        _suiteViewByHead[suiteHead] = suiteView;
      } else if (extra.justFitted || extra.persistRole === "research") {
        suiteView = "research";
        _suiteViewByHead[suiteHead] = "research";
      } else if (extra.persistRole === "live") {
        suiteView = "live";
        _suiteViewByHead[suiteHead] = "live";
      } else {
        suiteView = normalizeSuiteView(
          suiteView || _suiteViewByHead[suiteHead] || "research"
        );
      }
    }
    const painted = ridgeEnableChip({
      ...flags,
      fitted,
      justFitted: !!extra.justFitted,
      shadow: !!src.shadow,
      persistOk: !!extra.persistOk,
      persistRole: extra.persistRole || "",
      suiteView,
    });
    const idleFallback =
      extra.idleMessage ||
      (suiteView === "live"
        ? ""
        : suiteView === "research"
          ? "研究 Holdout OOS"
          : src.last_report_exists
            ? "有上次拟合 · 可启用研究 / 执行"
            : src.note || "");
    let message = extra.message;
    if (message === undefined) {
      // promote 闸明细只挂在「启用」按钮 title / 确认框，不占卡头
      if (painted.chip === "未启用" || painted.chip === "已拟合") {
        message = idleFallback;
      } else {
        message = "";
      }
    }
    // ŷ_τc / ŷ_τ* 卡保留前缀摘要；oo_rank / tc_rank 等排序头不拼
    if (!extra.omitTauEndBit) {
      const tauEndBit =
        typeof formatTauEndBit === "function"
          ? formatTauEndBit(src, {
              forHorizon: !!extra.tauEndForHorizon,
            })
          : "";
      if (tauEndBit && !String(message || "").includes(tauEndBit)) {
        message = message ? `${tauEndBit} · ${message}` : tauEndBit;
      }
    }
    const tiersBit =
      typeof formatTrainTiersBit === "function" ? formatTrainTiersBit(src) : "";
    if (tiersBit && !String(message || "").includes(tiersBit)) {
      message = message ? `${tiersBit} · ${message}` : tiersBit;
    }
    const researchAt =
      extra.researchAt !== undefined
        ? extra.researchAt
        : src.research_fitted_at ||
          src.research_promoted_at ||
          (extra.persistOk && extra.persistRole === "research"
            ? src.fitted_at ||
              src.promoted_at ||
              (src.persisted && src.persisted.promoted_at) ||
              null
            : null);
    const liveAt =
      extra.liveAt !== undefined
        ? extra.liveAt
        : src.live_fitted_at ||
          src.live_promoted_at ||
          (extra.persistOk && extra.persistRole === "live"
            ? src.fitted_at ||
              src.promoted_at ||
              (src.persisted && src.persisted.promoted_at) ||
              null
            : null);
    if (suiteHead) {
      rememberSuiteStamps(suiteHead, src, {
        ...extra,
        researchAt,
        liveAt,
      });
      if (extra.justFitted) {
        showFittedSuiteVersion(
          suiteHead,
          suiteView || _suiteViewByHead[suiteHead] || "research",
          src
        );
      }
      // 拟合/启用成功：清该套版本缓存；keepPrev=false 选最新一条（同套 keepPrev 会钉旧时间）
      if (extra.persistOk || extra.justFitted) {
        const role =
          extra.persistOk && extra.persistRole === "live"
            ? "live"
            : extra.persistOk && extra.persistRole === "research"
              ? "research"
              : normalizeSuiteView(
                  extra.suiteView || _suiteViewByHead[suiteHead] || "research"
                );
        if (_suiteVersionsByHead[suiteHead]) {
          _suiteVersionsByHead[suiteHead][role] = null;
        }
        syncSuiteChrome(suiteHead, { keepPrev: false });
      } else {
        syncSuiteChrome(suiteHead);
      }
    }
    const statusOpts = {
      state: extra.state || painted.state,
      chip: extra.chip || painted.chip,
      message,
      messageHtml: !!extra.messageHtml,
      fittedAt:
        extra.fittedAt !== undefined ? extra.fittedAt : src.fitted_at || null,
      researchAt,
      liveAt,
      liveOn: flags.liveOn,
      researchOn: flags.researchOn,
      omitRoleMetas: !!suiteHead || !!extra.omitRoleMetas,
      omitFitMeta: !!suiteHead || !!extra.omitFitMeta,
      busy: extra.busy,
      error: extra.error,
    };
    if (suiteHead && suiteView) {
      rememberSuiteStatus(suiteHead, suiteView, statusOpts);
      // 仅当当前视图就是目标套时刷新卡头，避免研究拟合状态盖住执行视图
      if (normalizeSuiteView(_suiteViewByHead[suiteHead]) === suiteView) {
        renderRemStatus(el, statusOpts);
      } else {
        restoreSuiteStatus(suiteHead);
      }
    } else {
      renderRemStatus(el, statusOpts);
    }
    return painted;
  }
  q.paintRidgeEnableStatus = paintRidgeEnableStatus;


  const OO_RANK_DESK = {
    resultId: "quant-oo-rank-result",
    coefId: "quant-oo-rank-coef-table",
    head: "oo_rank",
    rankKey: "oo_rank",
    yKey: "topk_mean_y_oo",
    yLabel: "TopK y_oo%",
    icTip: "日频截面 Pearson 均值；原始排序分对 y_oo（对照用，不预示调仓）",
    idleMessage: "研究 Gate lift",
  };
  const TC_RANK_DESK = {
    resultId: "quant-tc-rank-result",
    coefId: "quant-tc-rank-coef-table",
    head: "tc_rank",
    rankKey: "tc_rank",
    yKey: "topk_mean_y_tc",
    yLabel: "TopK y_τc%",
    icTip: "日频截面 Pearson 均值；原始排序分对 y_τc（对照用，不预示调仓）",
    idleMessage: "研究 Gate lift",
  };

  /** 兼容旧调用：统一走 renderRankCoefTable。 */
  async function renderOoRankCoefTable(rm, opts = {}) {
    await renderRankCoefTable(OO_RANK_DESK, rm, opts);
  }

  function clearOoRankResultBox() {
    const box = document.getElementById(OO_RANK_DESK.resultId);
    if (box) box.innerHTML = "";
  }

  /** ŷ_τ* 因子表：LightGBM gain。不再把 Ridge β 当主表。 */
  function horizonCoefPack(data) {
    if (!data || typeof data !== "object") return { model: null, feature_importance: null };
    const be =
      data.backends && typeof data.backends === "object" ? data.backends : {};
    let model = null;
    const rm = data.return_model && typeof data.return_model === "object" ? data.return_model : null;
    const rmBe = String((rm && rm.backend) || data.backend || "").toLowerCase();
    if (rm && rmBe !== "ridge") model = rm;
    const pickFi = (src) =>
      Array.isArray(src) && src.length ? src : null;
    let fi =
      pickFi(data.feature_importance) ||
      pickFi(
        data.tree_return_model && data.tree_return_model.feature_importance
      );
    if (!fi) {
      const treeBe = be.tree && typeof be.tree === "object" ? be.tree : null;
      const treeRm =
        (treeBe && treeBe.return_model_research) ||
        (treeBe && treeBe.return_model) ||
        null;
      fi = pickFi(treeRm && treeRm.feature_importance);
    }
    return { model, feature_importance: fi };
  }

  /** backends.lambdarank 的 gain → 因子表 feature_importance（与 v2 ŷ_oo LightGBM 同壳）。 */
  function ooRankFeatureImportance(data) {
    if (!data || typeof data !== "object") return null;
    if (Array.isArray(data.feature_importance) && data.feature_importance.length) {
      return data.feature_importance;
    }
    const be =
      data.backends && typeof data.backends === "object" ? data.backends : {};
    const packs = [];
    const lr =
      (be.lambdarank && typeof be.lambdarank === "object" && be.lambdarank) ||
      null;
    if (lr) {
      if (lr.return_model_research) packs.push(lr.return_model_research);
      if (lr.return_model) packs.push(lr.return_model);
    }
    // backends 缺嵌套时：顶层 LambdaMART 包也作增益来源
    for (const top of [data.return_model_research, data.return_model]) {
      if (!top || typeof top !== "object") continue;
      const be0 = String(top.backend || "").trim().toLowerCase();
      const sol0 = String(top.solver || "").trim().toLowerCase();
      if (be0 === "lambdarank" || sol0 === "lambdarank" || top.booster_b64) {
        packs.push(top);
      }
    }
    const out = [];
    const seen = new Set();
    for (const pack of packs) {
      const coefs = pack && pack.coefficients;
      if (!coefs || typeof coefs !== "object") continue;
      for (const [key, share] of Object.entries(coefs)) {
        const k = String(key || "").trim();
        if (!k || seen.has(k)) continue;
        const n = Number(share);
        if (!Number.isFinite(n)) continue;
        seen.add(k);
        out.push({ key: k, share: n });
      }
      if (out.length) break;
    }
    return out.length ? out : null;
  }

  function _ooRankLooksRidge(rm) {
    if (!rm || typeof rm !== "object" || !rm.coefficients) return false;
    const be = String(rm.backend || "").trim().toLowerCase();
    const solver = String(rm.solver || "").trim().toLowerCase();
    if (be === "ridge" || solver === "ridge") return true;
    // 无 booster 且非 lambdarank 包 → 按 Ridge 系数表画 β
    if (rm.booster_b64) return false;
    if (be === "lambdarank" || solver === "lambdarank") return false;
    return solver === "ridge" || be === "" || solver === "";
  }

  /** 系数表取 LambdaMART 包（gain%）；不再回落 Ridge β。 */
  function ooRankCoefModel(data) {
    if (!data || typeof data !== "object") return null;
    const be =
      data.backends && typeof data.backends === "object" ? data.backends : {};
    const lrBe = be.lambdarank && typeof be.lambdarank === "object" ? be.lambdarank : null;
    const attachYSpec = (model) => {
      if (!model || typeof model !== "object") return model;
      if (model.y_spec && typeof model.y_spec === "object") return model;
      if (data.y_spec && typeof data.y_spec === "object") {
        return { ...model, y_spec: data.y_spec };
      }
      return model;
    };
    const usable = (rm) =>
      !!(rm && typeof rm === "object" && (rm.booster_b64 || rm.coefficients));
    // 槽顶层 return_model 优先；backends 仅当 fitted_at 对齐才用，避免研究 booster 盖住执行套新时间
    const wantFit =
      (data.return_model && data.return_model.fitted_at) ||
      data.live_fitted_at ||
      data.fitted_at ||
      null;
    const pool = [
      data.return_model,
      lrBe && lrBe.return_model,
      lrBe && lrBe.return_model_research,
      data.return_model_research,
      data.coefficients && typeof data.coefficients === "object" ? data : null,
    ].filter(usable);
    let lr =
      (wantFit &&
        pool.find((rm) => String(rm.fitted_at || "") === String(wantFit))) ||
      pool.find((rm) => !_ooRankLooksRidge(rm)) ||
      pool[0] ||
      null;
    if (lr) {
      const model = attachYSpec({ ...lr });
      if (!_ooRankLooksRidge(model)) {
        model.backend = "lambdarank";
        model.solver = model.solver || "lambdarank";
      }
      return { model };
    }
    return null;
  }

  function rankBackendBox(rec) {
    const key = String(rec || "").toLowerCase();
    if (key === "ridge") {
      return '<span class="quant-rank-backend is-ridge">Ridge</span>';
    }
    if (key === "lambdarank") {
      return '<span class="quant-rank-backend is-lambdarank">LambdaMART</span>';
    }
    if (key === "tree" || key === "lightgbm" || key === "lgb") {
      return '<span class="quant-rank-backend is-lambdarank">LightGBM</span>';
    }
    return "";
  }

  /** 报告/落盘包是否已有可启用的 LambdaMART booster（旧 Ridge 顶层戳仍可能嵌套有）。 */
  function rankHasLambdaPack(src) {
    const doc = src && typeof src === "object" ? src : {};
    const be = doc.backends && typeof doc.backends === "object" ? doc.backends : {};
    const pack = be.lambdarank && typeof be.lambdarank === "object" ? be.lambdarank : null;
    const rm =
      (pack && pack.return_model_research) ||
      (pack && pack.return_model) ||
      null;
    if (rm && typeof rm === "object" && rm.booster_b64) return true;
    const top = doc.return_model;
    if (top && typeof top === "object" && top.booster_b64) {
      const sol = String(top.solver || top.backend || "").toLowerCase();
      if (sol === "lambdarank" || sol === "lightgbm_lambda") return true;
    }
    return false;
  }

  /** 拟合失败文案：物化缺立方时附 hint（请先分钟线物化）。 */
  function formatHorizonFitErrorMessage(data, gateNote = "", httpFallback = "") {
    const src = data && typeof data === "object" ? data : {};
    const rawErr =
      (src.persisted && src.persisted.error) ||
      src.detail ||
      src.error ||
      httpFallback ||
      "";
    // FastAPI 422 detail 常为对象数组；勿 String(obj) → [object Object]
    const errStr = formatApiDetail(rawErr, String(httpFallback || "拟合失败"));
    const hint = String(src.hint || "").trim();
    const code = String(src.error_code || "").trim();
    const needHint =
      !!hint &&
      !errStr.includes(hint) &&
      (code === "materialize_required" || /请先物化/.test(errStr));
    return errStr + (needHint ? ` · 请先${hint}` : "") + String(gateNote || "");
  }
  q.formatHorizonFitErrorMessage = formatHorizonFitErrorMessage;

  function isHorizonMaterializeFail(data) {
    const src = data && typeof data === "object" ? data : {};
    const code = String(src.error_code || "").trim();
    const err = String(src.error || src.tree_error || "");
    return code === "materialize_required" || /请先物化/.test(err);
  }

  /** ŷ_τ30…90：LightGBM Holdout。旧 Ridge 对照不再画。 */
  function renderHorizonOosCompare(data, resultId) {
    const box = document.getElementById(resultId);
    if (!box) return false;
    if (!data || data.success === false) {
      const code = String((data && data.error_code) || "").trim();
      const errRaw = String(
        (data && (data.error || data.tree_error)) || ""
      ).trim();
      if (
        data &&
        (code === "materialize_required" || /请先物化/.test(errRaw))
      ) {
        const hint = String((data && data.hint) || "分钟线物化").trim();
        const short =
          errRaw.length > 72 ? `${errRaw.slice(0, 72)}…` : errRaw;
        box.innerHTML =
          `<div class="quant-oos-compare" aria-label="物化缺失">` +
          `<div class="quant-oos-compare-meta">` +
          `<span class="quant-oos-compare-meta-chip"${
            errRaw ? ` title="${escapeHtml(errRaw)}"` : ""
          }>训练中止 · 请先${escapeHtml(hint)}${
            short ? ` · ${escapeHtml(short)}` : ""
          }</span>` +
          `</div></div>`;
        return true;
      }
      box.innerHTML = "";
      return false;
    }
    const oos = data.oos || {};
    // 嵌套 oos.tree / tree_oos；旧稿仅扁平胜出侧时 Ridge 回落顶层
    const tree =
      (oos.tree && typeof oos.tree === "object" && oos.tree) ||
      (data.tree_oos && typeof data.tree_oos === "object" && data.tree_oos) ||
      {};
    const recBe = String(
      data.recommended_backend || data.backend || oos.recommended_backend || ""
    ).toLowerCase();
    const treeOk = tree.auc != null || tree.brier != null;
    if (!treeOk && recBe === "ridge") {
      box.innerHTML =
        `<div class="quant-oos-compare" aria-label="旧 Ridge 包">` +
        `<div class="quant-oos-compare-meta">` +
        `<span class="quant-oos-compare-meta-chip">旧 Ridge 包已停用，请重拟合 LightGBM</span>` +
        `</div></div>`;
      return true;
    }
    const pack = treeOk ? tree : oos;
    if (pack.auc == null && pack.brier == null) return false;
    const fmtNum = (v) =>
      v == null || !Number.isFinite(Number(v)) ? "—" : _fmtOoRankNum(v);
    const fmtPct = (v) =>
      v == null || !Number.isFinite(Number(v)) ? "—" : `${(Number(v) * 100).toFixed(1)}%`;
    const hit = pack.acc_at_50 != null ? pack.acc_at_50 : pack.hit_rate;
    const dayRange =
      pack.auc_day_min != null && pack.auc_day_max != null
        ? `（${fmtNum(pack.auc_day_min)}–${fmtNum(pack.auc_day_max)} · ${pack.n_auc_days ?? "—"}日）`
        : "";
    const tauRange =
      pack.auc_tau_min != null && pack.auc_tau_max != null
        ? `（${fmtNum(pack.auc_tau_min)}–${fmtNum(pack.auc_tau_max)} · ${pack.n_auc_taus ?? "—"}钟）`
        : "";
    box.innerHTML =
      `<div class="quant-oos-compare" aria-label="LightGBM Holdout">` +
      `<table class="quant-weight-table quant-oos-compare-table">` +
      `<thead><tr><th>指标</th><th>LightGBM</th></tr></thead><tbody>` +
      `<tr><th scope="row">AUC</th><td class="num">${fmtNum(pack.auc)}</td></tr>` +
      (pack.cs_rank_ic != null
        ? `<tr><th scope="row">截面 Rank IC</th><td class="num">${fmtNum(pack.cs_rank_ic)}</td></tr>`
        : "") +
      (pack.auc_day_mean != null
        ? `<tr><th scope="row">按日 AUC</th><td class="num">${fmtNum(pack.auc_day_mean)}${dayRange}</td></tr>`
        : "") +
      (pack.auc_tau_mean != null
        ? `<tr><th scope="row">按钟 AUC</th><td class="num">${fmtNum(pack.auc_tau_mean)}${tauRange}</td></tr>`
        : "") +
      `<tr><th scope="row">Brier</th><td class="num">${fmtNum(pack.brier)}</td></tr>` +
      `<tr><th scope="row">Acc@0.5</th><td class="num">${fmtPct(hit)}</td></tr>` +
      `</tbody></table></div>`;
    return true;
  }

  function horizonMetricPack(data) {
    const src = data && typeof data === "object" ? data : {};
    const oos = src.oos && typeof src.oos === "object" ? src.oos : {};
    const tree = oos.tree && typeof oos.tree === "object" ? oos.tree : {};
    const tf = oos.transformer && typeof oos.transformer === "object" ? oos.transformer : {};
    const be = String(
      src.backend || src.recommended_backend || oos.recommended_backend || ""
    ).toLowerCase();
    if (be === "transformer" || be === "t") return { ...oos, ...tf };
    if (tree.auc != null || tree.brier != null || tree.ic != null) return { ...oos, ...tree };
    return oos;
  }

  function horizonArm(head) {
    const raw = String(
      document.querySelector(`[data-hub-arm-select="${head}"]`)?.value || "L"
    ).toUpperCase();
    return raw === "T" ? "T" : "L";
  }

  function horizonReportMatchesArm(data, arm) {
    const src = data && typeof data === "object" ? data : {};
    const be = String(
      src.backend || src.recommended_backend || src.oos?.recommended_backend || ""
    ).toLowerCase();
    const transformer = be === "transformer" || be === "t";
    return arm === "T" ? transformer : !transformer;
  }

  async function loadHorizonConsoleMetrics(head) {
    const arm = horizonArm(head);
    const url =
      arm === "T"
        ? `/api/quant/yhat-ht/${head}/model`
        : `/api/quant/${head}-lgb/model`;
    try {
      const res = await fetch(url);
      const data = await res.json().catch(() => ({}));
      paintHorizonConsoleMetrics(head, data, { matched: true });
    } catch (_) {
      /* ignore */
    }
  }

  function horizonHoldoutDays(data) {
    const src = data && typeof data === "object" ? data : {};
    const raw =
      src.holdout_trading_days != null
        ? src.holdout_trading_days
        : src.oos && src.oos.holdout_trading_days;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  }

  function markHorizonConsoleSuite(head, live) {
    const box = document.querySelector(
      `[data-head-section="${head}"] .quant-recipe-console`
    );
    if (!box) return;
    if (live) box.dataset.hzSuite = "live";
    else delete box.dataset.hzSuite;
  }

  function blankHorizonMetricCells(box) {
    box?.querySelectorAll("[data-hz-metric]").forEach((el) => {
      el.textContent = "—";
      el.classList.add("is-empty");
    });
  }

  function paintHorizonConsoleMetrics(head, data, opts = {}) {
    const box = document.querySelector(
      `[data-head-section="${head}"] [data-hz-metrics]`
    );
    if (!box) return;
    const consoleBox = box.closest(".quant-recipe-console");
    const liveLocked = consoleBox?.dataset.hzSuite === "live";
    if (!opts.matched && !horizonReportMatchesArm(data, horizonArm(head))) {
      if (!liveLocked) void loadHorizonConsoleMetrics(head);
      return;
    }
    const hold = horizonHoldoutDays(data);
    paintHorizonGate(head, data, { liveLocked: liveLocked || hold === 0 });
    if (hold === 0) {
      blankHorizonMetricCells(box);
      markHorizonConsoleSuite(head, true);
      return;
    }
    // 执行套拟合中或刚结束：不要用上一份研究模型的 Holdout 指标盖回来
    if (liveLocked) return;
    const pack = horizonMetricPack(data);
    const fmt3 = (v) => {
      const n = Number(v);
      return Number.isFinite(n) ? n.toFixed(3) : "—";
    };
    const fmtPct = (v) => {
      const n = Number(v);
      return Number.isFinite(n) ? `${(n * 100).toFixed(1)}%` : "—";
    };
    const cells = {
      auc: fmt3(pack.auc),
      brier: fmt3(pack.brier),
      acc: fmtPct(pack.acc_at_50 != null ? pack.acc_at_50 : pack.hit_rate),
    };
    for (const [key, text] of Object.entries(cells)) {
      const el = box.querySelector(`[data-hz-metric="${key}"]`);
      if (!el) continue;
      el.textContent = text;
      el.classList.toggle("is-empty", text === "—");
    }
  }

  function horizonAucLabel(data) {
    const src = data && typeof data === "object" ? data : {};
    const gate =
      src.promote_gate && typeof src.promote_gate === "object" ? src.promote_gate : {};
    const oos = src.oos && typeof src.oos === "object" ? src.oos : {};
    const raw = gate.auc != null ? gate.auc : oos.auc;
    const n = Number(raw);
    return Number.isFinite(n) ? `AUC ${n.toFixed(3)}` : "AUC —";
  }

  function paintHorizonGate(head, data, { liveLocked = false } = {}) {
    const gate = document.querySelector(`[data-head-summary-gate="${head}"]`);
    if (!gate || !horizonReportMatchesArm(data, horizonArm(head))) return;
    if (liveLocked || horizonHoldoutDays(data) === 0) {
      gate.dataset.armGate = "";
      gate.hidden = true;
      gate.textContent = "";
      return;
    }
    gate.hidden = false;
    const label = horizonAucLabel(data);
    gate.dataset.armGate = label;
    gate.textContent = label;
  }

  /** 概览 ŷ_τ* 卡：研究/执行时间走套戳；有 Holdout 时底行写 AUC。 */
  function paintHorizonDeskCard(sum, data) {
    const id = sum && sum.id ? String(sum.id) : "";
    const matched = /^quant-(t\d+)-summary$/.exec(id);
    if (!matched) return;
    const head = matched[1];
    paintHorizonConsoleMetrics(head, data);
    rememberSuiteStamps(head, data && typeof data === "object" ? data : {});
  }

  function paintHorizonFitStatus(sum, data, extra = {}) {
    const src = data && typeof data === "object" ? data : {};
    paintHorizonDeskCard(sum, src);
    const flags = ridgeDiskFlags(src, {
      persistOk: !!extra.persistOk,
      persistRole: extra.persistRole || "",
    });
    let message = extra.message;
    let messageHtml = !!extra.messageHtml;
    if (message === undefined) {
      if (extra.persistOk || flags.liveOn || flags.researchOn) {
        // 落盘态看卡头「研究/执行」meta；此处只保留 backend 色标
        const be =
          src.backend || src.recommended_backend || "";
        const box = rankBackendBox(be);
        message = box || "";
        messageHtml = !!box;
      } else {
        const rec =
          src.recommended_backend ||
          (src.oos && src.oos.recommended_backend) ||
          src.backend;
        const recTxt =
          rec === "ridge"
            ? "旧 Ridge 包已停用，请重拟合 LightGBM"
            : rec === "tree" || rec === "lightgbm" || rec === "lgb"
              ? "启用将落盘 LightGBM"
              : "启用写入研究槽";
        message = `草稿已存 · ${recTxt}`;
      }
    }
    paintRidgeEnableStatus(sum, src, {
      persistOk: !!extra.persistOk,
      persistRole: extra.persistRole || "",
      justFitted: !!extra.justFitted,
      omitTauEndBit: true,
      message,
      messageHtml,
      idleMessage: extra.idleMessage || "LightGBM Holdout",
      fittedAt:
        extra.fittedAt !== undefined
          ? extra.fittedAt
          : src.fitted_at || null,
    });
  }

  function flattenRankOos(src, desk) {
    const root = src && src.oos && typeof src.oos === "object" ? src.oos : {};
    const nested =
      root[desk.rankKey] && typeof root[desk.rankKey] === "object"
        ? root[desk.rankKey]
        : {};
    // 已扁平（顶层有 gate_lift）与嵌套（oos.oo_rank）都兼容；嵌套字段覆盖同名顶层
    const flat = { ...root, ...nested };
    if (desk.rankKey && flat[desk.rankKey] && typeof flat[desk.rankKey] === "object") {
      delete flat[desk.rankKey];
    }
    const nTrain =
      src.n_train_days != null
        ? src.n_train_days
        : root.n_train_days != null
          ? root.n_train_days
          : flat.n_train;
    const nTest =
      src.n_test_days != null
        ? src.n_test_days
        : root.n_test_days != null
          ? root.n_test_days
          : flat.n_test;
    return {
      ...flat,
      holdout_trading_days:
        root.holdout_trading_days != null
          ? root.holdout_trading_days
          : src.holdout_trading_days != null
            ? src.holdout_trading_days
            : flat.holdout_trading_days,
      n_train: nTrain,
      n_test: nTest,
      recommended_backend:
        root.recommended_backend ||
        src.recommended_backend ||
        flat.recommended_backend,
      y_key: desk.yKey,
      y_label: desk.yLabel,
    };
  }

  async function paintOoRankDesk(sum, data, extra = {}, spec) {
    const desk = spec || OO_RANK_DESK;
    const src = data && typeof data === "object" ? data : {};
    const coefPack = ooRankCoefModel(src);
    const rm = coefPack && coefPack.model;
    const oosFlat = flattenRankOos(src, desk);
    const hasBody = !!(
      (rm && typeof rm === "object") ||
      oosFlat.gate_lift != null ||
      oosFlat.spearman != null ||
      oosFlat[desk.yKey] != null
    );
    const flags = ridgeDiskFlags(src, {
      persistOk: !!extra.persistOk,
      persistRole: extra.persistRole || "",
    });
    let message = extra.message;
    let messageHtml = !!extra.messageHtml;
    if (message === undefined) {
      if (!hasBody) {
        message =
          src.note ||
          (src.last_report_exists
            ? "有上次拟合 · 可启用研究 / 执行"
            : desk.idleMessage);
      } else if (extra.persistOk || flags.liveOn || flags.researchOn) {
        // 落盘态看卡头「研究/执行」meta；旧 Ridge 戳另提示
        const rec =
          src.recommended_backend ||
          src.backend ||
          "lambdarank";
        const beN = String(rec || "").trim().toLowerCase();
        if (beN === "ridge") {
          const hint = rankHasLambdaPack(src)
            ? "请重新启用研究（不重训）"
            : "请重拟合并启用";
          message = `落盘 Ridge（旧）· ${hint}`;
        } else {
          message = "";
        }
        messageHtml = false;
      } else {
        message = "草稿已存 · 可启用研究 / 执行";
      }
    }
    const suiteHead = desk.head === "tc_rank" ? "tc_rank" : "oo_rank";
    const suiteView = extra.suiteView
      ? normalizeSuiteView(extra.suiteView)
      : extra.persistOk && extra.persistRole === "live"
        ? "live"
        : extra.justFitted || (extra.persistOk && extra.persistRole === "research")
          ? "research"
          : normalizeSuiteView(_suiteViewByHead[suiteHead] || "research");
    // 晚到 GET 只避开正在拟合的这一头，勿因另一头在跑而停在「待命」
    if (
      rankFitHeadBusy(suiteHead) &&
      !extra.justFitted &&
      !extra.persistOk &&
      !extra.forceStatus
    ) {
      return;
    }
    paintRidgeEnableStatus(sum, src, {
      persistOk: !!extra.persistOk,
      persistRole: extra.persistRole || "",
      justFitted: !!extra.justFitted,
      suiteView,
      // τc_rank 与 ŷ_τc 同前缀族：非默认钟显示「前缀HH:MM」；oo_rank 无前缀
      omitTauEndBit: desk.head !== "tc_rank",
      message,
      messageHtml,
      idleMessage: desk.idleMessage,
      fittedAt:
        extra.fittedAt !== undefined
          ? extra.fittedAt
          : src.fitted_at || (rm && rm.fitted_at) || null,
    });
    // 对齐 ŷ_oo / ŷ_τc：摘要区清空，OOS KPI 挂因子表；同页研究|执行切换
    const box = document.getElementById(desk.resultId);
    if (box) box.innerHTML = "";
    cacheHeadSuitePacks(suiteHead, src);
    // 仅「刚拟合」写入当前套包。hydrate 时勿用 holdout=0 的 last 盖掉研究套 OOS
    if (rm && typeof rm === "object" && extra.justFitted) {
      const slot = _suitePackByHead[suiteHead];
      if (slot) {
        const ySpec =
          (src.y_spec && typeof src.y_spec === "object" ? src.y_spec : null) ||
          (rm.y_spec && typeof rm.y_spec === "object" ? rm.y_spec : null);
        const fi = ooRankFeatureImportance(src);
        const holdN =
          src.holdout_trading_days != null
            ? src.holdout_trading_days
            : oosFlat && oosFlat.holdout_trading_days != null
              ? oosFlat.holdout_trading_days
              : null;
        const base = {
          return_model: rm,
          fitted_at: src.fitted_at || rm.fitted_at || null,
          backend: src.backend || rm.backend,
          backends: src.backends || null,
          feature_importance: fi,
          y_spec: ySpec,
          n_train_days: src.n_train_days != null ? src.n_train_days : null,
          n_test_days: src.n_test_days != null ? src.n_test_days : null,
          holdout_trading_days: holdN,
          tau_end_hm: src.tau_end_hm != null ? src.tau_end_hm : null,
        };
        if (suiteView === "research") {
          // Holdout=0 全样本不得写入研究包（与 cacheHeadSuitePacks 同口径）
          const holdNum = holdN != null ? Number(holdN) : null;
          if (holdNum == null || !Number.isFinite(holdNum) || holdNum > 0) {
            slot.research = {
              ...(slot.research || {}),
              ...base,
              oos: oosFlat && typeof oosFlat === "object" ? oosFlat : null,
            };
          }
        } else {
          slot.live = {
            ...(slot.live || {}),
            ...base,
            oos: null,
          };
        }
      }
    }
    if (!hasBody && !(_suitePackByHead[suiteHead] || {}).research && !(_suitePackByHead[suiteHead] || {}).live) {
      await renderRankCoefTable(desk, null);
      return;
    }
    if (extra.justFitted && suiteView === "research" && rm) {
      // 刚拟合研究：直接刷因子表 KPI，避免 pack 竞态丢 oos
      setHeadSuiteView(suiteHead, "research", {
        paint: false,
        keepPrev: false,
        keepPreview: true,
      });
      await renderRankCoefTable(desk, rm, {
        oos: oosFlat,
        showOos: true,
        feature_importance: ooRankFeatureImportance(src),
      });
      return;
    }
    if (extra.justFitted) {
      setHeadSuiteView(suiteHead, suiteView, {
        paint: true,
        keepPrev: false,
        keepPreview: true,
      });
      return;
    }
    if (extra.persistOk) {
      void refreshSuiteFitSelect(suiteHead, { keepPrev: false });
    }
    await paintHeadSuiteCoef(suiteHead);
  }

  async function renderRankCoefTable(desk, rm, opts = {}) {
    const host = document.getElementById(desk.coefId);
    if (!host) return;
    if (!rm) {
      host.innerHTML = "";
      return;
    }
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const suiteHead = desk.head === "tc_rank" ? "tc_rank" : "oo_rank";
    const showOos =
      opts.showOos != null
        ? !!opts.showOos
        : normalizeSuiteView(_suiteViewByHead[suiteHead]) === "research";
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, showOos, head: desk.head })
        : "";
    host.innerHTML = html || "";
  }

  function _fmtOoRankNum(v, digits = 4) {
    if (v == null || v === "") return "—";
    const n = Number(v);
    if (!Number.isFinite(n)) return "—";
    return n.toFixed(digits);
  }

  function _ooRankBarPair(a, b) {
    const x = Number(a);
    const y = Number(b);
    const ax = Number.isFinite(x) ? x : null;
    const by = Number.isFinite(y) ? y : null;
    const m = Math.max(Math.abs(ax || 0), Math.abs(by || 0), 1e-12);
    const d =
      ax != null && by != null ? ax - by : null;
    function bar(v, kind, lead) {
      const w =
        v == null ? 0 : Math.max(2, Math.round((100 * Math.abs(v)) / m));
      const dir = v == null ? "" : v < 0 ? " is-neg" : " is-pos";
      const leadCls = lead ? " is-lead" : "";
      return (
        `<span class="quant-oos-bar ${kind}${dir}${leadCls}">` +
        `<i style="width:${v == null ? 0 : w}%"></i></span>`
      );
    }
    return (
      `<div class="quant-oos-bars" aria-hidden="true">` +
      bar(ax, "is-lr", d != null && d > 1e-12) +
      bar(by, "is-rg", d != null && d < -1e-12) +
      `</div>`
    );
  }

  function clearHubHorizonLegacy(id) {
    if (!_armRecipe) return false;
    const host = document.getElementById(id);
    if (host) host.replaceChildren();
    return true;
  }

  async function renderT30CoefTable(rm, opts = {}) {
    if (clearHubHorizonLegacy("quant-t30-coef-table")) return;
    const host = document.getElementById("quant-t30-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, head: "t30" })
        : "";
    host.innerHTML = html || "";
  }

  async function renderT45CoefTable(rm, opts = {}) {
    if (clearHubHorizonLegacy("quant-t45-coef-table")) return;
    const host = document.getElementById("quant-t45-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, head: "t45" })
        : "";
    host.innerHTML = html || "";
  }
  async function renderT60CoefTable(rm, opts = {}) {
    if (clearHubHorizonLegacy("quant-t60-coef-table")) return;
    const host = document.getElementById("quant-t60-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, head: "t60" })
        : "";
    host.innerHTML = html || "";
  }
  async function renderT75CoefTable(rm, opts = {}) {
    if (clearHubHorizonLegacy("quant-t75-coef-table")) return;
    const host = document.getElementById("quant-t75-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, head: "t75" })
        : "";
    host.innerHTML = html || "";
  }
  async function renderT90CoefTable(rm, opts = {}) {
    if (clearHubHorizonLegacy("quant-t90-coef-table")) return;
    const host = document.getElementById("quant-t90-coef-table");
    if (!host) return;
    try {
      if (typeof q.ensureFactorMeta === "function") {
        await q.ensureFactorMeta();
      }
    } catch (_) {
      /* ignore */
    }
    const html =
      typeof q.remCoefTableHtml === "function"
        ? q.remCoefTableHtml(rm, { ...opts, head: "t90" })
        : "";
    host.innerHTML = html || "";
  }

  function ridgeFitNBits(data) {
    const oos = (data && data.oos) || {};
    const rm = (data && data.return_model) || {};
    const bits = [];
    if (data && data.sample_count != null) bits.push(`面板 n=${data.sample_count}`);
    if (rm.n_obs != null) bits.push(`入模 n=${rm.n_obs}`);
    const holdN = oos.holdout_trading_days;
    if (holdN != null && Number.isFinite(Number(holdN))) {
      bits.push(`Holdout ${Number(holdN)}日`);
    }
    if (oos.n_train != null) bits.push(`训 ${fmtRemN(oos.n_train)}`);
    if (oos.n_test != null) bits.push(`测 ${fmtRemN(oos.n_test)}`);
    const byTau = oos.by_tau || {};
    const nd =
      (byTau["09:30"] && byTau["09:30"].n) ||
      (byTau["10:00"] && byTau["10:00"].n) ||
      (byTau["10:30"] && byTau["10:30"].n) ||
      null;
    if (oos.ic != null) {
      const nRow = oos.n_valid ?? oos.n_test ?? "—";
      bits.push(
        nd != null
          ? `OOS IC ${Number(oos.ic).toFixed(3)}（${nRow} 行 / ${nd} 票×日）`
          : `OOS IC ${Number(oos.ic).toFixed(3)}（n=${nRow}）`
      );
    }
    return bits;
  }

  function fmtHorizonTreeSec(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n < 0) return "—";
    if (n < 60) return `${n >= 10 ? Math.round(n) : n.toFixed(1)}s`;
    const m = Math.floor(n / 60);
    const s = Math.round(n % 60);
    return `${m}分${String(s).padStart(2, "0")}秒`;
  }


  function horizonProbFitBits(data) {
    const oos = (data && data.oos) || {};
    const span = data && data.minute_span ? String(data.minute_span) : "";
    const nDays = data && data.minute_days != null ? Number(data.minute_days) : null;
    return [
      data && data.minute_codes_hit != null
        ? `分钟覆盖 ${data.minute_codes_hit}/${data.minute_codes_universe ?? "—"} 票`
        : null,
      span
        ? `5m窗 ${span}${Number.isFinite(nDays) ? `·${nDays}日` : ""}`
        : null,
      ...ridgeFitNBits(data),
      oos.auc != null ? `OOS AUC ${Number(oos.auc).toFixed(3)}` : null,
      oos.cs_rank_ic != null
        ? `截面 Rank IC ${Number(oos.cs_rank_ic).toFixed(3)}`
        : null,
      oos.auc_day_mean != null
        ? `按日 AUC ${Number(oos.auc_day_mean).toFixed(3)}（${oos.n_auc_days ?? "—"}日）`
        : null,
      oos.auc_tau_mean != null
        ? `按钟 AUC ${Number(oos.auc_tau_mean).toFixed(3)}（${oos.n_auc_taus ?? "—"}钟）`
        : null,
      oos.acc_at_50 != null || oos.hit_rate != null
        ? `Acc@0.5 ${(Number(oos.acc_at_50 != null ? oos.acc_at_50 : oos.hit_rate) * 100).toFixed(1)}%（n=${oos.n_valid ?? oos.n_test ?? "—"}）`
        : oos.sign_hit != null
          ? `OOS 命中 ${(Number(oos.sign_hit) * 100).toFixed(1)}%（n=${oos.n_valid ?? oos.n_test ?? "—"}）`
          : null,
      oos.brier != null ? `Brier ${Number(oos.brier).toFixed(3)}` : null,
    ].filter(Boolean);
  }

  function renderHorizonFitSummary(data, resultId) {
    if (clearHubHorizonLegacy(resultId)) return;
    if (!data || typeof data !== "object") return;
    if (renderHorizonOosCompare(data, resultId)) return;
    const box = document.getElementById(resultId);
    if (!box) return;
    const bits = horizonProbFitBits(data);
    if (!bits.length) return;
    box.innerHTML =
      `<p class="quant-attr-note">${bits.map((b) => escapeHtml(String(b))).join(" · ")}</p>`;
  }

  function renderT30FitSummary(data) {
    renderHorizonFitSummary(data, "quant-t30-result");
  }

  function renderT45FitSummary(data) {
    renderHorizonFitSummary(data, "quant-t45-result");
  }
  function renderT60FitSummary(data) {
    renderHorizonFitSummary(data, "quant-t60-result");
  }
  function renderT75FitSummary(data) {
    renderHorizonFitSummary(data, "quant-t75-result");
  }
  function renderT90FitSummary(data) {
    renderHorizonFitSummary(data, "quant-t90-result");
  }

  /** ŷ_τc 启用：不过闸也可点，确认后 force_promote。 */
  let _tauPromoteGate = null;
  function syncRidgePersistPair(liveId, researchId, gate, { hasReport = true } = {}) {
    const buttons = [
      document.getElementById(liveId),
      document.getElementById(researchId),
    ].filter(Boolean);
    buttons.forEach((persistBtn) => {
      const head = persistBtn.closest("[data-head-section]")?.getAttribute("data-head-section") || "";
      if (/^t\d+$/.test(head)) {
        const picked = document.querySelector(`[data-hub-arm-select="${head}"]`)?.value;
        if (String(picked || "").toUpperCase() === "T") return;
      }
      const role = persistBtn.dataset.persistRole || "live";
      if (!hasReport) {
        persistBtn.disabled = true;
        persistBtn.title = "先拟合，再启用";
        persistBtn.classList.remove("is-gate-warn");
        return;
      }
      persistBtn.disabled = false;
      if (gate && gate.ok === false) {
        const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
        persistBtn.title = `未过闸：${blockers} · 点击可确认后强制启用${role === "research" ? "研究套" : "执行套"}`;
        persistBtn.classList.add("is-gate-warn");
      } else {
        persistBtn.title =
          role === "research"
            ? "写入 *_research.json，供历史回测"
            : `写入 live 模型，供交易执行`;
        persistBtn.classList.remove("is-gate-warn");
      }
    });
  }
  function syncTauPersistBtn(gate, { hasReport = true } = {}) {
    _tauPromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-tau-lgb-persist",
      null,
      _tauPromoteGate,
      { hasReport }
    );
  }

  let _t30PromoteGate = null;
  function syncT30PersistBtn(gate, { hasReport = true } = {}) {
    _t30PromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-t30-lgb-persist",
      "quant-t30-lgb-persist-research",
      _t30PromoteGate,
      { hasReport }
    );
  }

  function clearT30ResultBox() {
    const box = document.getElementById("quant-t30-result");
    if (box) box.innerHTML = "";
  }

  let _t45PromoteGate = null;
  function syncT45PersistBtn(gate, { hasReport = true } = {}) {
    _t45PromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-t45-lgb-persist",
      "quant-t45-lgb-persist-research",
      _t45PromoteGate,
      { hasReport }
    );
  }

  function clearT45ResultBox() {
    const box = document.getElementById("quant-t45-result");
    if (box) box.innerHTML = "";
  }
  let _t60PromoteGate = null;
  function syncT60PersistBtn(gate, { hasReport = true } = {}) {
    _t60PromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-t60-lgb-persist",
      "quant-t60-lgb-persist-research",
      _t60PromoteGate,
      { hasReport }
    );
  }

  function clearT60ResultBox() {
    const box = document.getElementById("quant-t60-result");
    if (box) box.innerHTML = "";
  }
  let _t75PromoteGate = null;
  function syncT75PersistBtn(gate, { hasReport = true } = {}) {
    _t75PromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-t75-lgb-persist",
      "quant-t75-lgb-persist-research",
      _t75PromoteGate,
      { hasReport }
    );
  }

  function clearT75ResultBox() {
    const box = document.getElementById("quant-t75-result");
    if (box) box.innerHTML = "";
  }
  let _t90PromoteGate = null;
  function syncT90PersistBtn(gate, { hasReport = true } = {}) {
    _t90PromoteGate = gate && typeof gate === "object" ? gate : null;
    syncRidgePersistPair(
      "quant-t90-lgb-persist",
      "quant-t90-lgb-persist-research",
      _t90PromoteGate,
      { hasReport }
    );
  }

  function clearT90ResultBox() {
    const box = document.getElementById("quant-t90-result");
    if (box) box.innerHTML = "";
  }

  // ŷ_hl / path-ridge 已下线（模块与拟合入口已删）

  // 轻量预填 ŷ_τ30 状态
  void (async () => {
    try {
      const res = await fetch("/api/quant/t30-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-t30-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "t30");
      if (!data.exists) {
        paintHorizonFitStatus(sum, data, {
          idleMessage: data.note || "尚无启用模型 · 可拟合后启用",
        });
        syncT30PersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        if (data.last_report_exists && data.oos) {
          renderT30FitSummary(data);
        } else {
          clearT30ResultBox();
        }
        await renderT30CoefTable(null);
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintHorizonFitStatus(sum, data);
      syncT30PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT30FitSummary(data);
      await renderT30CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (_) {
      /* ignore */
    }
  })();

  // 轻量预填 ŷ_τ45 状态
  void (async () => {
    try {
      const res = await fetch("/api/quant/t45-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-t45-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "t45");
      if (!data.exists) {
        paintHorizonFitStatus(sum, data, {
          idleMessage: data.note || "尚无启用模型 · 可拟合后启用",
        });
        syncT45PersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        if (data.last_report_exists && data.oos) {
          renderT45FitSummary(data);
        } else {
          clearT45ResultBox();
        }
        await renderT45CoefTable(null);
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintHorizonFitStatus(sum, data);
      syncT45PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT45FitSummary(data);
      await renderT45CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (_) {
      /* ignore */
    }
  })();
  // 轻量预填 ŷ_τ60 状态
  void (async () => {
    try {
      const res = await fetch("/api/quant/t60-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-t60-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "t60");
      if (!data.exists) {
        paintHorizonFitStatus(sum, data, {
          idleMessage: data.note || "尚无启用模型 · 可拟合后启用",
        });
        syncT60PersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        if (data.last_report_exists && data.oos) {
          renderT60FitSummary(data);
        } else {
          clearT60ResultBox();
        }
        await renderT60CoefTable(null);
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintHorizonFitStatus(sum, data);
      syncT60PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT60FitSummary(data);
      await renderT60CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (_) {
      /* ignore */
    }
  })();
  // 轻量预填 ŷ_τ75 状态
  void (async () => {
    try {
      const res = await fetch("/api/quant/t75-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-t75-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "t75");
      if (!data.exists) {
        paintHorizonFitStatus(sum, data, {
          idleMessage: data.note || "尚无启用模型 · 可拟合后启用",
        });
        syncT75PersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        if (data.last_report_exists && data.oos) {
          renderT75FitSummary(data);
        } else {
          clearT75ResultBox();
        }
        await renderT75CoefTable(null);
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintHorizonFitStatus(sum, data);
      syncT75PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT75FitSummary(data);
      await renderT75CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (_) {
      /* ignore */
    }
  })();
  // 轻量预填 ŷ_τ90 状态
  void (async () => {
    try {
      const res = await fetch("/api/quant/t90-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-t90-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "t90");
      if (!data.exists) {
        paintHorizonFitStatus(sum, data, {
          idleMessage: data.note || "尚无启用模型 · 可拟合后启用",
        });
        syncT90PersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        if (data.last_report_exists && data.oos) {
          renderT90FitSummary(data);
        } else {
          clearT90ResultBox();
        }
        await renderT90CoefTable(null);
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintHorizonFitStatus(sum, data);
      syncT90PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT90FitSummary(data);
      await renderT90CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (_) {
      /* ignore */
    }
  })();

  // 轻量预填 ŷ_τc 状态（不阻塞）。枢纽页四头不读套槽。
  void (async () => {
    if (_armRecipe) return;
    try {
      const res = await fetch("/api/quant/tc-lgb/model");
      const data = await res.json().catch(() => ({}));
      const sum = document.getElementById("quant-tau-summary");
      // 前缀滑条：按本组（ŷ_τc）最新拟合 tau_end_hm 恢复
      restoreTauEndFromFitReport(data, "tc");
      if (!data.exists) {
        paintRidgeEnableStatus(sum, data);
        syncTauPersistBtn(data.promote_gate, {
          hasReport: !!data.last_report_exists,
        });
        cacheHeadSuitePacks("tau", data);
        await paintHeadSuiteCoef("tau");
        return;
      }
      const oos = data.oos || {};
      const gate = data.promote_gate || null;
      paintRidgeEnableStatus(sum, data);
      syncTauPersistBtn(gate, { hasReport: true });
      cacheHeadSuitePacks("tau", data);
      // 与 cacheHeadSuitePacks 同口径：Holdout=0 顶层不得灌进研究包
      if (
        data.return_model &&
        !_suitePackByHead.tau.research &&
        oos &&
        typeof oos === "object"
      ) {
        const holdTop =
          data.holdout_trading_days != null
            ? Number(data.holdout_trading_days)
            : oos.holdout_trading_days != null
              ? Number(oos.holdout_trading_days)
              : null;
        if (holdTop == null || !Number.isFinite(holdTop) || holdTop > 0) {
          _suitePackByHead.tau.research = {
            return_model: data.return_model,
            oos,
            fitted_at: data.fitted_at || data.research_fitted_at || null,
            backend: data.backend,
            backends: data.backends || null,
            holdout_trading_days:
              data.holdout_trading_days != null
                ? data.holdout_trading_days
                : oos.holdout_trading_days != null
                  ? oos.holdout_trading_days
                  : null,
          };
        }
      }
      await paintHeadSuiteCoef("tau");
    } catch (_) {
      /* ignore */
    }
  })();

  // 轻量预填 ŷ_oo_rank 研究/执行状态
  void (async () => {
    if (_armRecipe) return;
    try {
      const res = await fetch("/api/quant/oo-rank/model");
      const data = await res.json().catch(() => ({}));
      if (rankFitHeadBusy("oo_rank")) return;
      const sum = document.getElementById("quant-oo-rank-summary");
      if (!sum) return;
      await paintOoRankDesk(sum, data);
    } catch (_) {
      /* ignore */
    }
  })();

  // 轻量预填 ŷ_τc_rank 研究/执行状态
  void (async () => {
    if (_armRecipe) return;
    try {
      const res = await fetch("/api/quant/tc-rank/model");
      const data = await res.json().catch(() => ({}));
      if (rankFitHeadBusy("tc_rank")) return;
      const sum = document.getElementById("quant-tc-rank-summary");
      if (!sum) return;
      restoreTauEndFromFitReport(data, "tc_rank");
      await paintOoRankDesk(sum, data, {}, TC_RANK_DESK);
    } catch (_) {
      /* ignore */
    }
  })();

  cluster.wireOosGateTips(els.quantFactorList);
  cluster.wireOosGateTips(els.quantWeightSuggest);

  async function loadPrefsHorizon() {
    try {
      const res = await fetch("/api/prefs");
      const data = await res.json();
      const prefs = (data && data.preferences) || {};
      state.prefsHorizonDays = clampHorizonDays(prefs.horizon_days, 1);
    } catch (_) {
      state.prefsHorizonDays = 1;
    }
    syncHorizonInputs(state.prefsHorizonDays);
    return state.prefsHorizonDays;
  }
  async function saveHorizonAsDefault() {
    const h = readHorizonDays();
    syncHorizonInputs(h);
    const res = await fetch("/api/memory", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preferences: { horizon_days: h } }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error((data && (data.detail || data.error)) || res.statusText);
    }
    const eff = (data && data.effective) || {};
    state.prefsHorizonDays = clampHorizonDays(eff.horizon_days, h);
    syncHorizonInputs(state.prefsHorizonDays);
    return state.prefsHorizonDays;
  }
  // ---- DSL 表达式因子 ----
  function exprTone(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    // A 股：正红、负绿（is-good / is-bad 走 --color-up / --color-down）
    return n > 0 ? "is-good" : "is-bad";
  }

  function exprNum(v) {
    return v == null || v === "" ? "—" : String(v);
  }

  function exprKpi(label, value, sub, raw) {
    return `<div class="dashboard-kpi-card ${exprTone(raw)}"><span class="dashboard-kpi-label">${escapeHtml(label)}</span><span class="dashboard-kpi-value">${escapeHtml(exprNum(value))}</span><span class="dashboard-kpi-sub">${escapeHtml(sub || "")}</span></div>`;
  }

  function exprCssColor(name, fallback) {
    const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return raw || fallback;
  }

  function exprChartPoints(rows) {
    return (rows || [])
      .filter((p) => p && p.date && p.value != null && Number.isFinite(Number(p.value)))
      .map((p) => ({ time: String(p.date).slice(0, 10), value: Number(p.value) }));
  }

  async function paintExprCharts(data) {
    const seriesHost = document.getElementById("quant-expr-series-chart");
    const icHost = document.getElementById("quant-expr-ic-chart");
    const ink = exprCssColor("--ink", "#334155");
    const accent = exprCssColor("--accent", "#2563eb");
    await renderLineChart(seriesHost, exprChartPoints(data.series || data.recent), {
      color: accent,
      emptyText: "因子序列不足",
      disableZoom: true,
    });
    const icNote = data.cs_note || "截面样本不足";
    await renderLineChart(icHost, exprChartPoints(data.cs_ic_path), {
      color: ink,
      zeroLine: true,
      emptyText: icNote,
      disableZoom: true,
    });
  }

  function paintExprKpis(data) {
    const wrap = document.getElementById("quant-expr-kpis");
    const body = document.getElementById("quant-expr-kpi-body");
    if (!wrap || !body) return;
    const csSub = data.cs_rank_ic != null
      ? `${data.cs_days || 0}日 · ${data.cs_names || 0}只`
      : (data.cs_note || "样本不足");
    const irSub = data.cs_positive_rate != null ? `正日 ${data.cs_positive_rate}%` : "日度 Rank IC";
    body.innerHTML = [
      exprKpi("最新", data.last_value, data.last_date || data.code || "", null),
      exprKpi("本票 IC", data.ic, `n=${data.valid_count ?? "—"}`, data.ic),
      exprKpi("本票 Rank IC", data.rank_ic, "时序", data.rank_ic),
      exprKpi("截面 Rank IC", data.cs_rank_ic, csSub, data.cs_rank_ic),
      exprKpi("IR", data.cs_ir, irSub, data.cs_ir),
    ].join("");
    wrap.hidden = false;
  }

  async function runExprEval() {
    const sum = document.getElementById("quant-expr-summary");
    const code = (document.getElementById("quant-expr-code") || {}).value || "茅台";
    const expr = (document.getElementById("quant-expr-text") || {}).value || "";
    const horizon = parseInt((document.getElementById("quant-expr-horizon") || {}).value || "5", 10);
    if (!expr.trim()) {
      if (sum) sum.innerHTML = '<span class="quant-pro-status-chip" data-state="error">错误</span> <span class="quant-rem-status-msg">表达式不能为空</span>';
      return;
    }
    if (sum) sum.innerHTML = '<span class="quant-pro-status-chip" data-state="busy">求值中</span>';
    try {
      const res = await fetch("/api/quant/expr-eval", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, expr, lookback: 120, horizon_days: horizon }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        const err = (data && (data.detail || data.error)) || `HTTP ${res.status}`;
        if (sum) sum.innerHTML = `<span class="quant-pro-status-chip" data-state="error">失败</span> <span class="quant-rem-status-msg">${escapeHtml(String(err))}</span>`;
        const kpis = document.getElementById("quant-expr-kpis");
        if (kpis) kpis.hidden = true;
        await paintExprCharts({ series: [], cs_ic_path: [], cs_note: "求值失败" });
        return;
      }
      const msg = `${data.code || code} · 前瞻 ${data.horizon_days || horizon} 日`;
      if (sum) sum.innerHTML = `<span class="quant-pro-status-chip" data-state="ok">完成</span> <span class="quant-rem-status-msg">${escapeHtml(msg)}</span>`;
      paintExprKpis(data);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      await paintExprCharts(data);
    } catch (e) {
      if (sum) sum.innerHTML = `<span class="quant-pro-status-chip" data-state="error">异常</span> <span class="quant-rem-status-msg">${escapeHtml(String(e.message || e))}</span>`;
    }
  }

  async function openQuantDialog(options = {}) {
    const { autoBacktest = false } = options;
    const page = document.body.dataset.page;
    const useDialog =
      page !== "quant" &&
      page !== "chat" &&
      page !== "strategy" &&
      page !== "replay" &&
      page !== "watching" &&
      page !== "follow" &&
      els.quantDialog &&
      typeof els.quantDialog.showModal === "function";
    const hasStrategy =
      !!document.getElementById("strategy-section-overview") ||
      !!document.getElementById("strategy-regime-board");
    const hasWatching = !!document.getElementById("quant-watching-list") || !!document.getElementById("quant-watching-meta");
    const hasReplay = !!document.getElementById("quant-portfolio-run");
    try {
      if (els.quantMeta) els.quantMeta.textContent = "加载面板…";
      // 先拉研究默认 horizon（memory）与 OLS 标的列表，再跑 IC/OLS/回测
      await loadPrefsHorizon().catch(() => {});
      await cluster.fillExprCodeSelect().catch(() => {});
      const foreground = [];
      const watchingP =
        hasWatching || hasReplay
          ? watching.loadWatchingPanel().catch((err) => {
              watching.setPoolMeta(String(err.message || err));
            })
          : Promise.resolve();
      if (hasWatching || hasReplay) {
        foreground.push(watchingP);
      }
      if (page === "replay") {
        foreground.push(
          watchingP
            .catch(() => {})
            .then(() => backtest.restoreLastPortfolioBacktest())
            .catch(() => {})
        );
        // 做 T 快照可能很大：后台恢复，不挡「跑回测」
        watchingP
          .catch(() => {})
          .then(() => backtest.restoreLastT0Backtest?.())
          .catch(() => {});
      }
      if (hasStrategy) {
        foreground.push(strategy.loadMarketContextPanel().catch(() => {}));
        foreground.push(strategy.loadStrategyList().catch(() => {}));
      }
      // 前台只等名单/策略骨架，超时也放行，避免右侧一直「加载观察…」
      if (foreground.length) {
        await Promise.race([
          Promise.all(foreground),
          new Promise((resolve) => setTimeout(resolve, 12000)),
        ]);
      }
      if (els.quantMeta) {
        setQuantMeta("全局 ŷ_oo");
      }
      if (useDialog) els.quantDialog.showModal();
      // 运维/因子/桥接等后台拉取：不阻塞 tab 加载态
      const background = [];
      if (hasStrategy || els.quantFactorList) {
        background.push(suggest.loadFactorPanel().catch(() => {}));
      }
      if (hasReplay && page !== "replay") {
        background.push(backtest.loadLastBacktestSnapshot().catch(() => {}));
      }
      // 四头套槽状态不再预填；枢纽页只看所选工厂臂。
      if (page === "quant" && (els.quantFactorList || els.quantOlsSummary) && !_armRecipe) {
        background.push(suggest.refreshReturnModelStatus().catch(() => {}));
      }
      Promise.all(background)
        .then(async () => {
          if (autoBacktest && hasReplay) await backtest.runPortfolioBacktest();
        })
        .catch(() => {});
    } catch (err) {
      if (els.quantMeta) els.quantMeta.textContent = String(err.message || err);
      if (useDialog) els.quantDialog.showModal();
    }
  }
  async function onGotoFollow(e) {
    e.preventDefault();
    try {
      await watching.gotoFollowTab();
    } catch (err) {
      if (els.quantMeta) els.quantMeta.textContent = String(err.message || err);
    }
  }

  const btnQuant = document.getElementById("btn-quant");
  if (btnQuant && btnQuant.tagName === "BUTTON" && !btnQuant.dataset.resultsTab) {
    btnQuant.addEventListener("click", () => openQuantDialog());
  }

  on("quant-goto-paper", "click", onGotoFollow);
  on("quant-goto-paper-from-compare", "click", onGotoFollow);

  on("quant-follow-refresh", "click", async (e) => {
    e.preventDefault();
    await watching.loadFollowCard();
  });

  on("quant-watching-sync-follow", "click", async (e) => {
    e.preventDefault();
    try {
      const res = await fetch("/api/watching/refresh?sync_paper=true", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || data.error || res.statusText);
      await watching.loadWatchingPanel();
      await watching.loadFollowCard();
      const el = document.getElementById("quant-follow-summary");
      if (el) el.textContent = `${el.textContent} · 已同步纸面`;
      } catch (err) {
      const el = document.getElementById("quant-follow-summary");
      if (el) el.textContent = String(err.message || err);
      }
  });

  on("quant-watching-init", "click", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("quant-watching-init");
    if (btn) btn.disabled = true;
    watching.setPoolMeta("正在从模板初始化…");
    try {
      const res = await fetch("/api/watching/init", { method: "POST" });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || res.statusText);
      }
      await watching.loadWatchingPanel();
      watching.setWatchingRefreshStatus("已创建观察名单，可用搜索加入股票");
    } catch (err) {
      const msg = String(err.message || err);
      watching.setPoolMeta(msg);
      watching.setWatchingRefreshStatus(msg, { error: true });
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  on("quant-watching-remove", "click", async (e) => {
    e.preventDefault();
    await watching.removeSelectedWatchingItems();
  });

  on("quant-watching-sync", "click", (e) => {
    e.preventDefault();
    watching.openWatchingBuildLayer(watching.getSelectedWatchingCodes());
  });

  on("watching-build-close", "click", (e) => {
    e.preventDefault();
    watching.closeWatchingBuildLayer();
  });

  on("watching-build-cancel", "click", (e) => {
    e.preventDefault();
    watching.closeWatchingBuildLayer();
  });

  on("watching-build-confirm", "click", async (e) => {
    e.preventDefault();
    await watching.confirmWatchingBuild();
  });

  on("watching-build-shares-input", "input", () => {
    state.watchingBuildSharesByCode = {};
    state.watchingBuildAmountByCode = {};
    watching.scheduleWatchingBuildPreview();
  });

  document.querySelectorAll(".watching-build-mode-btn").forEach((btn) => {
    if (btn.dataset.wired === "1") return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      const mode = String(btn.dataset.mode || "amount");
      if (mode === state.watchingBuildMode) return;
      state.watchingBuildMode = mode;
      state.watchingBuildSharesByCode = {};
      state.watchingBuildAmountByCode = {};
      const input = document.getElementById("watching-build-shares-input");
      if (input) {
        if (mode === "amount") input.value = "20000";
        else if (mode === "pct") input.value = "10";
        else input.value = "200";
      }
      watching.syncWatchingBuildModeUI();
      watching.scheduleWatchingBuildPreview();
    });
  });

  const watchingBuildBodyEl = document.getElementById("watching-build-body");
  if (watchingBuildBodyEl && watchingBuildBodyEl.dataset.sharesWired !== "1") {
    watchingBuildBodyEl.dataset.sharesWired = "1";
    watchingBuildBodyEl.addEventListener("input", (e) => {
      const sharesInput = e.target.closest(".watching-build-row-shares");
      if (sharesInput) {
        const code = String(sharesInput.dataset.code || "").trim();
        if (!code) return;
        const n = Math.floor(Number(sharesInput.value || 0) / 100) * 100;
        if (Number.isFinite(n) && n >= 100) {
          state.watchingBuildSharesByCode[code] = n;
        } else {
          delete state.watchingBuildSharesByCode[code];
        }
        watching.scheduleWatchingBuildPreview();
        return;
      }
      const amtInput = e.target.closest(".watching-build-row-amount");
      if (!amtInput) return;
      const code = String(amtInput.dataset.code || "").trim();
      if (!code) return;
      const n = Number(amtInput.value || 0);
      if (Number.isFinite(n) && n > 0) {
        state.watchingBuildAmountByCode[code] = Math.round(n * 100) / 100;
      } else {
        delete state.watchingBuildAmountByCode[code];
      }
      watching.scheduleWatchingBuildPreview();
    });
  }

  on("watching-build-layer", "click", (e) => {
    if (e.target && e.target.id === "watching-build-layer") watching.closeWatchingBuildLayer();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const layer = document.getElementById("watching-build-layer");
    if (layer && !layer.hidden) watching.closeWatchingBuildLayer();
  });

  const watchTableEl = document.getElementById("watching-watchlist-table");
  if (watchTableEl) {
    watchingScoreTips.bindHost(watchTableEl, {
      scoreSelector: ".watching-score-cell[data-score-detail], .paper-hold-score[data-score-detail]",
    });
  }
  if (watchTableEl && watchTableEl.dataset.removeWired !== "1") {
    watchTableEl.dataset.removeWired = "1";
    watchTableEl.addEventListener("click", (e) => {
      const aiBtn = e.target.closest(".watching-ai-btn");
      if (aiBtn) {
        e.preventDefault();
        e.stopPropagation();
        const code = String(aiBtn.dataset.code || "").trim();
        if (code && typeof window.__quantlabOpenAi === "function") {
          window.__quantlabOpenAi(
            `对 ${code}：先 ops(task=prior_brief, stock_code=${code})，再 advise。结合 market_prior 解释能否买与失效条件；若 prior_active 须列出 prior_warnings，并说明 ŷ 未改、纸面可能缩放。不要改配置。`,
            { send: true }
          );
        }
        return;
      }
      const buildBtn = e.target.closest(".watching-build-btn");
      if (buildBtn) {
        e.preventDefault();
        const tr = buildBtn.closest("[data-code]");
        const nameEl = tr ? tr.querySelector(".watching-name-text") : null;
        watching.openWatchingBuildLayer(
          [buildBtn.dataset.code],
          watching.watchingNameFromEl(nameEl, buildBtn.dataset.code)
        );
        return;
      }
      const heldBtn = e.target.closest(".watching-held-btn");
      if (heldBtn) {
        e.preventDefault();
        watching.gotoFollowPage(heldBtn.dataset.code);
        return;
      }
      const sentBadge = e.target.closest(".watching-sent-badge");
      if (sentBadge && !sentBadge.closest(".watching-news-samples")) {
        e.preventDefault();
        const code = sentBadge.dataset.code;
        const tr = sentBadge.closest("[data-code]");
        const nameEl = tr ? tr.querySelector(".watching-name-text") : null;
        const name = watching.watchingNameFromEl(nameEl, tr ? tr.dataset.code : code);
        watching.showWatchingChart(code, name);
        watching.openWatchingNewsDetail(code);
        return;
      }
      // 点击股票名称行时同步显示日线图 + 舆情
      const stockCell = e.target.closest(".watching-stock");
      if (stockCell) {
        const tr = stockCell.closest("[data-code]");
        if (tr && tr.dataset.code) {
          e.preventDefault();
          const nameEl = stockCell.querySelector(".watching-name-text");
          const name = watching.watchingNameFromEl(nameEl, tr.dataset.code);
          watching.showWatchingChart(tr.dataset.code, name);
          watching.openWatchingNewsDetail(tr.dataset.code);
        }
      }
    });
    watchTableEl.addEventListener("change", (e) => {
      const t = e.target;
      if (!(t instanceof HTMLInputElement)) return;
      if (t.id === "watching-select-all") {
        if (state.watchingGrid && state.watchingGridReady) {
          (state.watchingGrid.getData() || []).forEach((rowData) => {
            const code = String((rowData && rowData.code) || "");
            const row = state.watchingGrid.getRow(code);
            if (row) row.update({ picked: !!t.checked });
          });
        } else {
          watchTableEl.querySelectorAll(".watching-pick").forEach((box) => {
            box.checked = t.checked;
          });
        }
        t.indeterminate = false;
        watching.updateWatchingPickCount();
        return;
      }
      if (t.classList.contains("watching-pick")) {
        const code = String(t.dataset.code || t.value || "").trim();
        if (state.watchingGrid && state.watchingGridReady && code) {
          const row = state.watchingGrid.getRow(code);
          if (row) row.update({ picked: !!t.checked });
        }
        watching.syncWatchingSelectAllState();
      }
    });
  }

  on("watching-news-detail-close", "click", (e) => {
    e.preventDefault();
    watching.hideWatchingNewsDetail();
  });

  on("watching-chart-close", "click", (e) => {
    e.preventDefault();
    watching.hideWatchingChart();
  });


  on("quant-factor-run", "click", async (e) => {
    e.preventDefault();
    try {
      await suggest.runFactorIcSuggest();
    } catch (err) {
      if (els.quantMeta) els.quantMeta.textContent = String(err.message || err);
    }
  });

  on("quant-return-model-fit", "click", async (e) => {
    if (_armRecipe) return;
    e.preventDefault();
    const btn = e.currentTarget;
    if (btn) btn.disabled = true;
    try {
      await suggest.runReturnModelFit();
    } catch (err) {
      renderRemStatus(els.quantOlsSummary, {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  on("quant-return-model-promote", "click", async (e) => {
    if (_armRecipe) return;
    e.preventDefault();
    const btn = e.currentTarget;
    if (btn) btn.disabled = true;
    try {
      await suggest.runReturnModelPromote("live");
    } catch (err) {
      renderRemStatus(els.quantOlsSummary, {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    } finally {
      if (btn) btn.disabled = false;
    }
  });


  
  const oosGateTips = createScoreTooltipController();

  on("quant-horizon-save-default", "click", async (e) => {
    e.preventDefault();
    const btn = e.currentTarget;
    if (btn) btn.disabled = true;
    try {
      const h = await saveHorizonAsDefault();
      const msg = `已存研究默认 horizon=${h}d（不影响观察台/交易 live）`;
      if (typeof setQuantMeta === "function") setQuantMeta(msg);
      const replayMeta = document.getElementById("replay-meta");
      if (replayMeta) replayMeta.textContent = msg;
    } catch (err) {
      const detail = String(err.message || err);
      if (typeof setQuantMeta === "function") {
        setQuantMeta(`存默认失败 · ${detail}`, { error: true });
      } else {
        window.alert(detail);
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  });


  on("quant-weight-export", "click", (e) => {
    e.preventDefault();
    if (!state.quantLastWeightDiff || !state.quantLastWeightDiff.success) {
      if (els.quantMeta) els.quantMeta.textContent = "建议尚未就绪，稍后再导出权重 diff";
      return;
    }
    if (state.quantLastWeightDiff.promote_ready === false) {
      const note = state.quantLastWeightDiff.apply_note || "OOS 未过或已跳过";
      if (
        !window.confirm(
          `当前建议 promote_ready=否（${note}）。仍导出 diff 仅供对照？`
        )
      ) {
        return;
      }
    }
    downloadJson(state.quantLastWeightDiff, "signal_config_weight_diff.json");
  });

  async function runTauLgb({
    persist = false,
    forcePromote = false,
    persistRole = "live",
    holdoutOverride = null,
    deployFullSample = false,
    note = "",
    suiteView = null,
  } = {}) {
    const sum = document.getElementById("quant-tau-summary");
    const persistBtn = document.getElementById("quant-tau-lgb-persist");
    const runBtn = document.getElementById("quant-tau-lgb-run");
    const roleLabel = persistRole === "research" ? "研究套" : "执行套";
    const viewKey = suiteView
      ? normalizeSuiteView(suiteView)
      : persist && persistRole === "live"
        ? "live"
        : "research";
    await watchingPoolLimitReady;
    const holdN =
      holdoutOverride != null ? holdoutOverride : readHoldoutTradingDays("tc");
    if (runBtn) runBtn.disabled = true;
    if (persistBtn) persistBtn.disabled = true;
    {
      const busyOpts = {
        state: "busy",
        chip: persist ? "写入中" : "拟合中",
        message: persist
          ? deployFullSample
            ? "全样本包写入执行套…"
            : forcePromote
              ? `强制写入上次拟合（${roleLabel}）…`
              : `写入上次拟合（${roleLabel}）…`
          : holdN === 0
            ? "ŷ_τc 全样本重训…"
            : "ŷ_τc 拟合 + Holdout OOS…",
        busy: true,
      };
      paintSuiteHeadStatus("tau", viewKey, busyOpts);
    }
    try {
      const res = await fetch("/api/quant/tc-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("tc"),
          watching_limit: readWatchingLimit(),
          holdout_trading_days: holdN,
          ...readCrossSectionFitParams("tc"),
          ...readTauEndFitParams("tc"),
          persist: !!persist,
          persist_role: persistRole || "live",
          deploy_full_sample: !!deployFullSample,
          force_promote: !!forcePromote,
          // 拟合一律后台 job（轮询进度）；persist 仍同步写槽。勿 sync，否则按钮长时间 disabled 且无进度
          sync: false,
          note:
            note ||
            (persist
              ? forcePromote
                ? `ui tau force promote ${persistRole}`
                : deployFullSample
                  ? `ui tau promote-exec full-sample`
                  : `ui tau promote ${persistRole}`
              : ""),
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "tau-lgb",
        modelPath: "/api/quant/tc-lgb/model",
        sumEl: sum,
        label: "ŷ_τc",
        suiteHead: "tau",
        suiteView: viewKey,
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: String(err) + gateNote,
          error: true,
        });
        if (!persistFailed) {
          renderRemCoefTable(null);
        }
        if (persistBtn && gate) {
          syncTauPersistBtn(gate, { hasReport: true });
        }
        _tauPromoteGate = gate;
        return false;
      }
      const oos = data.oos || {};
      restoreTauEndFromFitReport(data, "tc");
      const packBit =
        data.feature_pack ||
        `alpha_τc(Z∪atc×${
          data.n_alpha_tc_features != null ? data.n_alpha_tc_features : "?"
        })`;
      const painted = paintRidgeEnableStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
        suiteView: viewKey,
        message: persist ? "" : [packBit, "未写盘"].filter(Boolean).join(" · "),
      });
      _tauPromoteGate = gate;
      syncTauPersistBtn(gate, { hasReport: true });
      cacheHeadSuitePacks("tau", data);
      if (data.return_model) {
        const holdN =
          data.holdout_trading_days != null
            ? data.holdout_trading_days
            : oos.holdout_trading_days != null
              ? oos.holdout_trading_days
              : null;
        const holdNum = holdN != null ? Number(holdN) : null;
        // Holdout=0 全样本勿写入研究包
        const allowResearchPack =
          viewKey !== "research" ||
          holdNum == null ||
          !Number.isFinite(holdNum) ||
          holdNum > 0;
        if (allowResearchPack || viewKey === "live") {
          _suitePackByHead.tau[viewKey] = {
            return_model: data.return_model,
            oos: viewKey === "research" ? oos : null,
            fitted_at:
              data.fitted_at ||
              (data.persisted && data.persisted.fitted_at) ||
              (viewKey === "live"
                ? data.live_fitted_at
                : data.research_fitted_at) ||
              null,
            backend: data.backend,
            backends: data.backends || null,
            holdout_trading_days: holdN,
            n_train_days:
              data.n_train_days != null
                ? data.n_train_days
                : oos.n_train != null
                  ? oos.n_train
                  : null,
            n_test_days:
              data.n_test_days != null
                ? data.n_test_days
                : oos.n_test != null
                  ? oos.n_test
                  : null,
          };
        }
        if (viewKey === "research" || !persist) {
          setHeadSuiteView("tau", viewKey, {
            paint: true,
            keepPrev: false,
            keepPreview: true,
          });
        } else {
          await paintHeadSuiteCoef("tau");
        }
      } else {
        await paintHeadSuiteCoef("tau");
      }
      return true;
    } catch (err) {
      paintSuiteHeadStatus("tau", viewKey, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      if (runBtn) runBtn.disabled = false;
      syncTauPersistBtn(_tauPromoteGate, { hasReport: true });
    }
  }

  /** 刷新后若 tau-lgb 仍在跑：接回进度，避免「拟合」看似死锁且卡头无状态。 */

  async function resumeRankFitJobIfRunning(jobName, head, modelPath, label) {
    const sum = document.getElementById(
      head === "tc_rank" ? "quant-tc-rank-summary" : "quant-oo-rank-summary"
    );
    if (rankFitHeadBusy(head)) return;
    try {
      const { ok, data } = await apiFetch(`/api/jobs/${jobName}?progress=1`);
      const job = (data && data.job) || {};
      if (!ok || !job.id || (job.status !== "running" && job.status !== "queued")) {
        return;
      }
      const viewKey = "research";
      markRankFitInflight(head);
      paintSuiteHeadStatus(head, viewKey, {
        state: "busy",
        chip: "拟合中",
        message: job.message || `${label} 拟合中…`,
        busy: true,
      });
      try {
        const done = await pollRidgeJobUntilDone(jobName, {
          jobId: job.id,
          sumEl: sum,
          label,
          suiteHead: head,
          suiteView: viewKey,
        });
        let status =
          done && done.result && typeof done.result === "object" ? { ...done.result } : {};
        try {
          const stRes = await fetch(modelPath);
          const stData = await stRes.json().catch(() => ({}));
          if (stData && typeof stData === "object") status = { ...stData, ...status };
        } catch (_) {}
        if (head === "tc_rank") restoreTauEndFromFitReport(status, "tc_rank");
        await paintOoRankDesk(sum, status, {
          persistOk: false,
          persistRole: "live",
          justFitted: true,
          suiteView: viewKey,
        }, head === "tc_rank" ? TC_RANK_DESK : OO_RANK_DESK);
      } catch (err) {
        paintSuiteHeadStatus(head, viewKey, {
          state: "error",
          chip: "失败",
          message: describeNetworkFetchError(err),
          error: true,
        });
      } finally {
        stopRankFitBusy(head);
      }
    } catch (_) {}
  }

  async function resumeTauLgbJobIfRunning() {
    const sum = document.getElementById("quant-tau-summary");
    const runBtn = document.getElementById("quant-tau-lgb-run");
    const persistBtn = document.getElementById("quant-tau-lgb-persist");
    try {
      const { ok, data } = await apiFetch("/api/jobs/tau-lgb?progress=1");
      if (!ok) return false;
      const job = (data && data.job) || {};
      if (job.status !== "running" && job.status !== "queued") return false;
      if (runBtn) runBtn.disabled = true;
      if (persistBtn) persistBtn.disabled = true;
      setHeadSuiteView("tau", "research", { paint: false });
      paintSuiteResearchBusy("tau", {
        state: "busy",
        chip: "拟合中",
        message: job.message || "ŷ_τc 后台拟合进行中…",
        busy: true,
      });
      await pollRidgeJobUntilDone("tau-lgb", {
        jobId: job.id,
        sumEl: sum,
        label: "ŷ_τc",
      });
      const modelRes = await fetch("/api/quant/tc-lgb/model");
      const modelData = await modelRes.json().catch(() => ({}));
      if (modelData && typeof modelData === "object") {
        restoreTauEndFromFitReport(modelData, "tc");
        paintRidgeEnableStatus(sum, modelData, { justFitted: true });
        _tauPromoteGate = modelData.promote_gate || null;
        syncTauPersistBtn(_tauPromoteGate, { hasReport: true });
        cacheHeadSuitePacks("tau", modelData);
        setHeadSuiteView("tau", "research", {
          paint: true,
          keepPrev: false,
          keepPreview: true,
        });
      }
      return true;
    } catch (err) {
      if (sum) {
        renderRemStatus(sum, {
          state: "error",
          chip: "失败",
          message: describeNetworkFetchError(err),
          error: true,
        });
      }
      return false;
    } finally {
      if (runBtn) runBtn.disabled = false;
      syncTauPersistBtn(_tauPromoteGate, { hasReport: true });
    }
  }
  async function resumeOoLgbJobIfRunning() {
    const sum = document.getElementById("quant-ols-summary");
    try {
      const { ok, data } = await apiFetch("/api/jobs/oo-lgb?progress=1");
      if (!ok) return false;
      const job = (data && data.job) || {};
      if (job.status !== "running" && job.status !== "queued") return false;
      setHeadSuiteView("oo", "research", { paint: false });
      paintSuiteResearchBusy("oo", {
        state: "busy",
        chip: "拟合中",
        message: job.message || "ŷ_oo 后台拟合进行中…",
        busy: true,
      });
      await pollRidgeJobUntilDone("oo-lgb", {
        jobId: job.id,
        sumEl: sum,
        label: "ŷ_oo",
        suiteHead: "oo",
        suiteView: "research",
      });
      if (suggest && typeof suggest.refreshReturnModelStatus === "function") {
        await suggest.refreshReturnModelStatus({ justFitted: true });
      }
      return true;
    } catch (err) {
      paintSuiteResearchBusy("oo", {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      return false;
    }
  }

  const _horizonFitBusy = {};

  if (document.body.dataset.page === "quant") {
    if (!_armRecipe) {
      void resumeTauLgbJobIfRunning();
      void resumeOoLgbJobIfRunning();
      void resumeRankFitJobIfRunning("oo-rank", "oo_rank", "/api/quant/oo-rank/model", "ŷ_oo_rank");
      void resumeRankFitJobIfRunning("tc-rank", "tc_rank", "/api/quant/tc-rank/model", "ŷ_τc_rank");
    }
    for (const horizonHead of ["t30", "t45", "t60", "t75", "t90"]) {
      void resumeHorizonJobIfRunning(horizonHead);
    }
  }

  async function resumeHorizonJobIfRunning(head) {
    const sum = document.getElementById(`quant-${head}-summary`);
    if (!sum) return false;
    if (_horizonFitBusy[head]) return false;
    _horizonFitBusy[head] = true;
    try {
      const { ok, data } = await apiFetch(`/api/jobs/${head}-lgb?progress=1`);
      if (!ok) return false;
      const job = (data && data.job) || {};
      if (job.status !== "running" && job.status !== "queued") return false;
      renderRemStatus(sum, {
        state: "busy",
        chip: "拟合中",
        message: job.message || "后台拟合进行中…",
        busy: true,
      });
      await pollRidgeJobUntilDone(`${head}-lgb`, {
        jobId: job.id,
        sumEl: sum,
        label: `ŷ_τ${head.slice(1)}`,
      });
      const modelRes = await fetch(`/api/quant/${head}-lgb/model`);
      const modelData = await modelRes.json().catch(() => ({}));
      if (modelData && typeof modelData === "object") {
        paintHorizonFitStatus(sum, modelData, { justFitted: true });
      }
      return true;
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      return false;
    } finally {
      _horizonFitBusy[head] = false;
    }
  }

  function rankFitHeadBusy(head) {
    return !!(_rankFitBusyByHead[head] && _rankFitBusyByHead[head].inflight);
  }

  function anyRankFitBusy() {
    return rankFitHeadBusy("oo_rank") || rankFitHeadBusy("tc_rank");
  }

  function syncRankFitChromeShells() {
    syncSuiteChromeShell("oo_rank");
    syncSuiteChromeShell("tc_rank");
  }

  function stopRankFitBusy(headOrBtnId) {
    const head =
      headOrBtnId === "oo_rank" || headOrBtnId === "tc_rank"
        ? headOrBtnId
        : headOrBtnId === "quant-oo-rank-run"
          ? "oo_rank"
          : headOrBtnId === "quant-tc-rank-run"
            ? "tc_rank"
            : null;
    if (!head || !_rankFitBusyByHead[head]) return;
    const st = _rankFitBusyByHead[head];
    st.gen += 1;
    st.inflight = false;
    if (st.timer) {
      clearInterval(st.timer);
      st.timer = null;
    }
    // 按当前套视图重同步禁用态（勿盲开按钮；两头共享忙锁）
    syncRankFitChromeShells();
  }

  /** 占忙锁；真阶段文案由 job.message 轮询写入，不再猜秒。 */
  function markRankFitInflight(head) {
    if (!head || !_rankFitBusyByHead[head]) return;
    const st = _rankFitBusyByHead[head];
    st.inflight = true;
    st.gen += 1;
    if (st.timer) {
      clearInterval(st.timer);
      st.timer = null;
    }
    syncRankFitChromeShells();
  }

  function rankSlotTimesAfterFit(data, stData, { persist, persistRole, commitResearch }) {
    const persisted =
      data && data.persisted && typeof data.persisted === "object" ? data.persisted : null;
    const wroteLive = !!(
      persist && persistRole === "live" && persisted && persisted.fitted_at
    );
    const wroteResearch = !!(
      persisted &&
      persisted.fitted_at &&
      persisted.success !== false &&
      ((persist && persistRole === "research") || commitResearch)
    );
    const pack = stData && typeof stData === "object" ? stData : {};
    return {
      live: wroteLive
        ? persisted.fitted_at
        : (pack.suite_live && pack.suite_live.fitted_at) ||
          pack.live_fitted_at ||
          (data && data.live_fitted_at) ||
          null,
      research: wroteResearch
        ? persisted.fitted_at
        : (pack.suite_research && pack.suite_research.fitted_at) ||
          pack.research_fitted_at ||
          (data && data.research_fitted_at) ||
          null,
    };
  }

  async function runOoRank({
    persist = false,
    persistRole = "live",
    holdoutOverride = null,
    deployFullSample = false,
    note = "",
    suiteView = null,
    commitResearch = false,
  } = {}) {
    const sum = document.getElementById("quant-oo-rank-summary");
    const roleLabel = persistRole === "research" ? "研究套" : "执行套";
    const viewKey = suiteView
      ? normalizeSuiteView(suiteView)
      : persist && persistRole === "live"
        ? "live"
        : "research";
    if (anyRankFitBusy()) {
      paintSuiteHeadStatus("oo_rank", viewKey, {
        state: "busy",
        chip: "拟合中",
        message: "ŷ_oo_rank / ŷ_τc_rank 正在拟合，请等待当前任务结束",
        busy: true,
      });
      return false;
    }
    await watchingPoolLimitReady;
    const holdN =
      holdoutOverride != null
        ? holdoutOverride
        : readHoldoutTradingDays("oo_rank");
    markRankFitInflight("oo_rank");
    if (persist) {
      paintSuiteHeadStatus("oo_rank", viewKey, {
        state: "busy",
        chip: "写入中",
        message: deployFullSample
          ? "全样本包写入执行套…"
          : `写入上次拟合（${roleLabel}）…`,
        busy: true,
      });
    } else {
      paintSuiteHeadStatus("oo_rank", viewKey, {
        state: "busy",
        chip: "拟合中",
        message: holdN === 0 ? "ŷ_oo_rank 全样本重训…" : "ŷ_oo_rank 拟合 + Holdout…",
        busy: true,
      });
    }
    try {
      const res = await fetch("/api/quant/oo-rank", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("oo_rank"),
          watching_limit: readWatchingLimit(),
          holdout_trading_days: holdN,
          topk_track: 10,
          ndcg_k: 30,
          persist: !!persist,
          persist_role: persistRole || "live",
          deploy_full_sample: !!deployFullSample,
          backend: "lambdarank",
          sync: false,
          commit_research: !!commitResearch,
          ...readCrossSectionFitParams("oo_rank"),
          note:
            note ||
            (persist
              ? `ui oo_rank promote ${persistRole}${
                  deployFullSample ? " full-sample" : ""
                }`
              : ""),
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "oo-rank",
        modelPath: "/api/quant/oo-rank/model",
        sumEl: sum,
        label: "ŷ_oo_rank",
        suiteHead: "oo_rank",
        suiteView: viewKey,
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      if (!httpOk || !data.success) {
        // 业务 error 优先；detail 可能是 fit 字典，勿 String(obj) → [object Object]
        const err = formatApiDetail(
          (data && (data.error || data.detail)) || `HTTP ${res.status}`,
          "ŷ_oo_rank 失败"
        );
        paintSuiteHeadStatus("oo_rank", viewKey, {
          state: "error",
          chip: "失败",
          message: err,
          error: true,
        });
        clearOoRankResultBox();
        renderOoRankCoefTable(null);
        return false;
      }
      let status = data;
      try {
        const stRes = await fetch("/api/quant/oo-rank/model");
        const stData = await stRes.json().catch(() => ({}));
        if (stData && typeof stData === "object") {
          status = { ...stData, ...data };
          // 研究写入的 fitted_at 只进研究戳；执行戳仍以执行套为准
          const slots = rankSlotTimesAfterFit(data, stData, {
            persist,
            persistRole,
            commitResearch,
          });
          status.live_fitted_at = slots.live;
          status.research_fitted_at = slots.research;
          if (stData.suite_live) status.suite_live = stData.suite_live;
          if (stData.suite_research) status.suite_research = stData.suite_research;
          // 优先保留带 LambdaMART booster 的 backends
          const beA =
            data.backends && typeof data.backends === "object"
              ? data.backends
              : null;
          const beB =
            stData.backends && typeof stData.backends === "object"
              ? stData.backends
              : null;
          if (beA && beA.lambdarank) status.backends = beA;
          else if (beB && beB.lambdarank) status.backends = beB;
          else if (beA) status.backends = beA;
          else if (beB) status.backends = beB;
        }
      } catch (_) {}
      const committed = !!(
        commitResearch && data.persisted && data.persisted.success
      );
      try {
        await paintOoRankDesk(sum, status, {
          persistOk: !!persist || committed,
          persistRole: committed ? "research" : persistRole || "live",
          justFitted: !persist && !committed,
          suiteView: viewKey,
        });
      } catch (_) {
        // 拟合/写入已成功；因子表绘制失败不能把卡头改成「失败」，否则研究槽写入会被跳过
        paintSuiteHeadStatus("oo_rank", viewKey, {
          state: "ok",
          chip: persist || committed ? "已写入" : "已拟合",
          message: "结果已落盘 · 因子表未刷新，请刷新页面",
        });
      }
      return committed ? { ok: true, committed: true } : true;
    } catch (err) {
      paintSuiteHeadStatus("oo_rank", viewKey, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      stopRankFitBusy("oo_rank");
    }
  }

  async function runTcRank({
    persist = false,
    persistRole = "live",
    holdoutOverride = null,
    deployFullSample = false,
    note = "",
    suiteView = null,
    commitResearch = false,
  } = {}) {
    const sum = document.getElementById("quant-tc-rank-summary");
    const roleLabel = persistRole === "research" ? "研究套" : "执行套";
    const viewKey = suiteView
      ? normalizeSuiteView(suiteView)
      : persist && persistRole === "live"
        ? "live"
        : "research";
    if (anyRankFitBusy()) {
      paintSuiteHeadStatus("tc_rank", viewKey, {
        state: "busy",
        chip: "拟合中",
        message: "ŷ_oo_rank / ŷ_τc_rank 正在拟合，请等待当前任务结束",
        busy: true,
      });
      return false;
    }
    await watchingPoolLimitReady;
    const holdN =
      holdoutOverride != null
        ? holdoutOverride
        : readHoldoutTradingDays("tc_rank");
    markRankFitInflight("tc_rank");
    if (persist) {
      paintSuiteHeadStatus("tc_rank", viewKey, {
        state: "busy",
        chip: "写入中",
        message: deployFullSample
          ? "全样本包写入执行套…"
          : `写入上次拟合（${roleLabel}）…`,
        busy: true,
      });
    } else {
      paintSuiteHeadStatus("tc_rank", viewKey, {
        state: "busy",
        chip: "拟合中",
        message: holdN === 0 ? "ŷ_τc_rank 全样本重训…" : "ŷ_τc_rank 拟合 + Holdout…",
        busy: true,
      });
    }
    try {
      const res = await fetch("/api/quant/tc-rank", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("tc_rank"),
          watching_limit: readWatchingLimit(),
          holdout_trading_days: holdN,
          topk_track: 10,
          ndcg_k: 30,
          persist: !!persist,
          persist_role: persistRole || "live",
          deploy_full_sample: !!deployFullSample,
          backend: "lambdarank",
          sync: false,
          commit_research: !!commitResearch,
          ...readTauEndFitParams("tc_rank"),
          ...readCrossSectionFitParams("tc_rank"),
          note:
            note ||
            (persist
              ? `ui tc_rank promote ${persistRole}${
                  deployFullSample ? " full-sample" : ""
                }`
              : ""),
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "tc-rank",
        modelPath: "/api/quant/tc-rank/model",
        sumEl: sum,
        label: "ŷ_τc_rank",
        suiteHead: "tc_rank",
        suiteView: viewKey,
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      if (!httpOk || !data.success) {
        // 业务 error 优先；detail 可能是 fit 字典，勿 String(obj) → [object Object]
        const err = formatApiDetail(
          (data && (data.error || data.detail)) || `HTTP ${res.status}`,
          "ŷ_τc_rank 失败"
        );
        paintSuiteHeadStatus("tc_rank", viewKey, {
          state: "error",
          chip: "失败",
          message: err,
          error: true,
        });
        const box = document.getElementById("quant-tc-rank-result");
        if (box) box.innerHTML = "";
        await renderRankCoefTable(TC_RANK_DESK, null);
        return false;
      }
      restoreTauEndFromFitReport(data, "tc_rank");
      let status = data;
      try {
        const stRes = await fetch("/api/quant/tc-rank/model");
        const stData = await stRes.json().catch(() => ({}));
        if (stData && typeof stData === "object") {
          status = { ...stData, ...data };
          const slots = rankSlotTimesAfterFit(data, stData, {
            persist,
            persistRole,
            commitResearch,
          });
          status.live_fitted_at = slots.live;
          status.research_fitted_at = slots.research;
          if (stData.suite_live) status.suite_live = stData.suite_live;
          if (stData.suite_research) status.suite_research = stData.suite_research;
          const beA =
            data.backends && typeof data.backends === "object" ? data.backends : null;
          const beB =
            stData.backends && typeof stData.backends === "object"
              ? stData.backends
              : null;
          if (beA && beA.lambdarank) status.backends = beA;
          else if (beB && beB.lambdarank) status.backends = beB;
          else if (beA) status.backends = beA;
          else if (beB) status.backends = beB;
        }
      } catch (_) {}
      restoreTauEndFromFitReport(status, "tc_rank");
      const committed = !!(
        commitResearch && data.persisted && data.persisted.success
      );
      try {
        await paintOoRankDesk(
          sum,
          status,
          {
            persistOk: !!persist || committed,
            persistRole: committed ? "research" : persistRole || "live",
            justFitted: !persist && !committed,
            suiteView: viewKey,
          },
          TC_RANK_DESK
        );
      } catch (_) {
        paintSuiteHeadStatus("tc_rank", viewKey, {
          state: "ok",
          chip: persist || committed ? "已写入" : "已拟合",
          message: "结果已落盘 · 因子表未刷新，请刷新页面",
        });
      }
      return committed ? { ok: true, committed: true } : true;
    } catch (err) {
      paintSuiteHeadStatus("tc_rank", viewKey, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      stopRankFitBusy("tc_rank");
    }
  }

  function describeNetworkFetchError(err) {
    const msg = String((err && (err.message || err.error)) || err || "");
    if (/failed to fetch|networkerror|load failed|network request failed|fetch failed/i.test(msg)) {
      return "连接中断（拟合过长或服务重启）· 请再点拟合";
    }
    return msg;
  }
  q.describeNetworkFetchError = describeNetworkFetchError;

  function fmtRidgeFitSec(sec) {
    const n = Math.max(0, Math.round(Number(sec) || 0));
    if (n < 60) return `${n}s`;
    const m = Math.floor(n / 60);
    const r = n % 60;
    return `${m}分${String(r).padStart(2, "0")}秒`;
  }
  q.fmtRidgeFitSec = fmtRidgeFitSec;

  function fmtRidgeJobSec(ms) {
    return fmtRidgeFitSec(Math.max(1, Number(ms) / 1000));
  }

  function ridgeFitBusyHint(elapsedSec) {
    const s = Number(elapsedSec) || 0;
    if (s < 8) return "排队 / 读日线缓存";
    if (s < 90) return "组 ŷ_oo 面板（满池上千只可能十余分钟）";
    if (s < 20 * 60) return "LightGBM + Holdout OOS（满池常需十余～数十分钟）";
    return "仍在拟合 · 满池面板很大，请勿重复点「拟合」";
  }
  q.ridgeFitBusyHint = ridgeFitBusyHint;

  async function pollRidgeJobUntilDone(
    jobName,
    { jobId, sumEl, label, suiteHead = null, suiteView = null } = {}
  ) {
    const pollStarted = Date.now();
    // 观察池扩到 500～600 后，ŷ_τc 面板+LightGBM 常超 40 分钟
    const absoluteCapMs = 90 * 60 * 1000;
    let netFailStreak = 0;
    let sawOwnJob = false;
    const paintBusy = (message, logTail = "", startedAt = "") => {
      const opts = {
        state: "busy",
        chip: "拟合中",
        message,
        busy: true,
        logTail,
        startedAt: startedAt || new Date(pollStarted).toISOString(),
      };
      if (suiteHead) {
        paintSuiteHeadStatus(
          suiteHead,
          normalizeSuiteView(suiteView || "research"),
          opts
        );
      } else {
        renderRemStatus(sumEl, opts);
      }
    };
    while (true) {
      if (Date.now() - pollStarted > absoluteCapMs) {
        throw new Error(
          `${label || "拟合"} 超时（>${Math.round(absoluteCapMs / 60000)} 分钟），请再点拟合`
        );
      }
      const { ok, data, status } = await apiFetch(`/api/jobs/${jobName}?progress=1`);
      if (!ok && (!status || status === 0 || status >= 500)) {
        netFailStreak += 1;
        paintBusy(
          `${label || "拟合"}… ${fmtRidgeJobSec(Date.now() - pollStarted)} · 服务短暂断开，重连中（${netFailStreak}）…`
        );
        await new Promise((r) => setTimeout(r, Math.min(4000, 500 * netFailStreak)));
        continue;
      }
      netFailStreak = 0;
      const job = (data && data.job) || {};
      if (jobId && job.id && job.id === jobId) sawOwnJob = true;
      if (jobId && job.id && job.id !== jobId) {
        if (sawOwnJob) {
          throw new Error(`${label || "拟合"} 已被其它任务覆盖，请重试`);
        }
        paintBusy(`${label || "拟合"}… 等待本任务接管`);
        await new Promise((r) => setTimeout(r, 400));
        continue;
      }
      if (job.status === "idle" || !job.id) {
        if (sawOwnJob) {
          throw new Error(`${label || "拟合"} 已中断（可能服务重启），请再点拟合`);
        }
        paintBusy(`${label || "拟合"}… 等待本任务接管`);
        await new Promise((r) => setTimeout(r, 400));
        continue;
      }
      if (job.status === "failed") {
        // 缺 L1/L2：保留 result，交给 formatHorizonFitErrorMessage / isHorizonMaterializeFail
        const matJob = await tryMaterializeFailFromJob({
          job,
          jobName,
          label: label || "拟合",
          apiFetch,
          shape: "result",
        });
        if (matJob) return matJob;
        throw new Error(job.error || `${label || "拟合"} 失败`);
      }
      if (job.status === "done") {
        const full = await apiFetch(`/api/jobs/${jobName}`);
        const got = full && full.ok && full.data && full.data.job;
        if (got && got.result && typeof got.result === "object") return got;
        return job;
      }
      const sec = Math.max(1, Math.round((Date.now() - pollStarted) / 1000));
      const hint = job.message || ridgeFitBusyHint(sec);
      paintBusy(
        `${label || "拟合"}… ${fmtRidgeJobSec(Date.now() - pollStarted)} · ${hint}`,
        job.log_tail || "",
        job.started_at || ""
      );
      await new Promise((r) => setTimeout(r, 1200));
    }
  }

  async function awaitRidgeFitIfBackground(
    res,
    data,
    { persist, jobName, modelPath, sumEl, label, suiteHead = null, suiteView = null }
  ) {
    if (persist || !data || !data.background) {
      return { data, httpOk: res.ok };
    }
    const job = await pollRidgeJobUntilDone(jobName, {
      jobId: data.job && data.job.id,
      sumEl,
      label,
      suiteHead,
      suiteView,
    });
    let next = job && job.result && typeof job.result === "object" ? { ...job.result } : {};
    const stub = !!(next && next.persisted_truncated);
    // 落盘摘要勿盖掉 /model 的完整报告（oos.ridge/tree · backends）
    if (!next.return_model || stub) {
      const modelRes = await fetch(modelPath);
      const modelData = await modelRes.json().catch(() => ({}));
      if (modelData && typeof modelData === "object") {
        next = stub
          ? {
              ...modelData,
              persisted_truncated: true,
              task: next.task || modelData.task,
            }
          : { ...modelData, ...next };
      }
    }
    return { data: next, httpOk: true };
  }
  q.awaitRidgeFitIfBackground = awaitRidgeFitIfBackground;

  function readHzFeatureSet(head) {
    const sec = document.querySelector(`[data-head-section="${head}"]`);
    const on = sec?.querySelector('[data-hub-fields="L"] [data-hz-pool]:checked');
    return String(on?.value || "pool") === "hs300" ? "hs300" : "pool";
  }

  async function runT30Lgb({ persist = false, forcePromote = false, persistRole = "live", holdoutTradingDays = null } = {}) {
    if (_horizonFitBusy.t30) return;
    _horizonFitBusy.t30 = true;
    if (!persist) markHorizonConsoleSuite("t30", holdoutTradingDays === 0);
    const sum = document.getElementById("quant-t30-summary");
    renderRemStatus(sum, {
      state: "busy",
      chip: persist ? "写入中" : "拟合中",
      message: persist
        ? forcePromote
          ? "强制写入上次拟合…"
          : "写入上次拟合…"
        : "ŷ_τ30 LightGBM 训练中…",
      busy: true,
    });
    try {
      await watchingPoolLimitReady;
      const res = await fetch("/api/quant/t30-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("t30"),
          watching_limit: readWatchingLimit(),
          minute_period: "5",
          ...readTauEndFitParams("t30"),
          holdout_trading_days: holdoutTradingDays != null ? holdoutTradingDays : readHoldoutTradingDays("t30"),
          feature_set: readHzFeatureSet("t30"),
          ...readCrossSectionFitParams("t30"),
          persist: !!persist,
          persist_role: persistRole || "live",
          force_promote: !!forcePromote,
          note: persist
            ? forcePromote
              ? `ui t30 force promote ${persistRole}`
              : `ui t30 promote ${persistRole}`
            : "",
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "t30-lgb",
        modelPath: "/api/quant/t30-lgb/model",
        sumEl: sum,
        label: "ŷ_τ30",
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: formatHorizonFitErrorMessage(data, gateNote, `HTTP ${res.status}`),
          error: true,
        });
        if (!persistFailed) {
          if (isHorizonMaterializeFail(data)) renderT30FitSummary(data);
          else clearT30ResultBox();
          renderT30CoefTable(null);
        }
        syncT30PersistBtn(gate, { hasReport: true });
        return;
      }
      const oos = data.oos || {};
      paintHorizonFitStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
      });
      restoreTauEndFromFitReport(data, "t30");
      syncT30PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT30FitSummary(data);
      await renderT30CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      _horizonFitBusy.t30 = false;
    }
  }

  on("quant-t30-lgb-run", "click", async (e) => {
    e.preventDefault();
    try {
      await runT30Lgb({ persist: false });
    } catch (err) {
      const sum = document.getElementById("quant-t30-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t30-live-fit", "click", async (e) => {
    e.preventDefault();
    try {
      await runT30Lgb({ persist: false, holdoutTradingDays: 0 });
    } catch (err) {
      const sum = document.getElementById("quant-t30-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t30-lgb-persist", "click", onT30PersistClick);
  on("quant-t30-lgb-persist-research", "click", onT30PersistClick);
  async function onT30PersistClick(e) {
    e.preventDefault();
    const persistRole = (e.currentTarget && e.currentTarget.dataset.persistRole) || "live";
    const gate = _t30PromoteGate;
    const target =
      persistRole === "research"
        ? "ŷ_τ30 研究套（报告→t30_lgb_model_research.json）"
        : "ŷ_τ30 执行套（研究槽晋级→t30_lgb_model.json；须先启用研究）";
    let forcePromote = false;
    if (gate && gate.ok === false && persistRole === "research") {
      const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
      if (!window.confirm(`promote 未过闸：${blockers}\n\n仍强制写入 ${target} 吗？`)) {
        return;
      }
      forcePromote = true;
    } else if (
      !window.confirm(
        persistRole === "research"
          ? `将 ŷ_τ30 写入 ${target}？LightGBM 落盘；不进 fuse / y_oo_fuse。`
          : `将当前研究套 ŷ_τ30 晋级为执行套？backend 不变；不进 fuse / y_oo_fuse。`
      )
    ) {
      return;
    }
    try {
      await runT30Lgb({ persist: true, forcePromote, persistRole });
    } catch (err) {
      const sum = document.getElementById("quant-t30-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  }

  
  async function runT45Lgb({ persist = false, forcePromote = false, persistRole = "live", holdoutTradingDays = null } = {}) {
    if (_horizonFitBusy.t45) return;
    _horizonFitBusy.t45 = true;
    if (!persist) markHorizonConsoleSuite("t45", holdoutTradingDays === 0);
    const sum = document.getElementById("quant-t45-summary");
    renderRemStatus(sum, {
      state: "busy",
      chip: persist ? "写入中" : "拟合中",
      message: persist
        ? forcePromote
          ? "强制写入上次拟合…"
          : "写入上次拟合…"
        : "ŷ_τ45 LightGBM 训练中…",
      busy: true,
    });
    try {
      await watchingPoolLimitReady;
      const res = await fetch("/api/quant/t45-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("t45"),
          watching_limit: readWatchingLimit(),
          minute_period: "5",
          ...readTauEndFitParams("t45"),
          holdout_trading_days: holdoutTradingDays != null ? holdoutTradingDays : readHoldoutTradingDays("t45"),
          feature_set: readHzFeatureSet("t45"),
          ...readCrossSectionFitParams("t45"),
          persist: !!persist,
          persist_role: persistRole || "live",
          force_promote: !!forcePromote,
          note: persist
            ? forcePromote
              ? `ui t45 force promote ${persistRole}`
              : `ui t45 promote ${persistRole}`
            : "",
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "t45-lgb",
        modelPath: "/api/quant/t45-lgb/model",
        sumEl: sum,
        label: "ŷ_τ45",
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: formatHorizonFitErrorMessage(data, gateNote, `HTTP ${res.status}`),
          error: true,
        });
        if (!persistFailed) {
          if (isHorizonMaterializeFail(data)) renderT45FitSummary(data);
          else clearT45ResultBox();
          renderT45CoefTable(null);
        }
        syncT45PersistBtn(gate, { hasReport: true });
        return;
      }
      const oos = data.oos || {};
      paintHorizonFitStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
      });
      restoreTauEndFromFitReport(data, "t45");
      syncT45PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT45FitSummary(data);
      await renderT45CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      _horizonFitBusy.t45 = false;
    }
  }

  on("quant-t45-lgb-run", "click", async (e) => {
    e.preventDefault();
    try {
      await runT45Lgb({ persist: false });
    } catch (err) {
      const sum = document.getElementById("quant-t45-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t45-live-fit", "click", async (e) => {
    e.preventDefault();
    try {
      await runT45Lgb({ persist: false, holdoutTradingDays: 0 });
    } catch (err) {
      const sum = document.getElementById("quant-t45-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t45-lgb-persist", "click", onT45PersistClick);
  on("quant-t45-lgb-persist-research", "click", onT45PersistClick);
  async function onT45PersistClick(e) {
    e.preventDefault();
    const persistRole = (e.currentTarget && e.currentTarget.dataset.persistRole) || "live";
    const gate = _t45PromoteGate;
    const target =
      persistRole === "research"
        ? "ŷ_τ45 研究套（报告→t45_lgb_model_research.json）"
        : "ŷ_τ45 执行套（研究槽晋级→t45_lgb_model.json；须先启用研究）";
    let forcePromote = false;
    if (gate && gate.ok === false && persistRole === "research") {
      const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
      if (!window.confirm(`promote 未过闸：${blockers}\n\n仍强制写入 ${target} 吗？`)) {
        return;
      }
      forcePromote = true;
    } else if (
      !window.confirm(
        persistRole === "research"
          ? `将 ŷ_τ45 写入 ${target}？LightGBM 落盘；不进 fuse / y_oo_fuse。`
          : `将当前研究套 ŷ_τ45 晋级为执行套？backend 不变；不进 fuse / y_oo_fuse。`
      )
    ) {
      return;
    }
    try {
      await runT45Lgb({ persist: true, forcePromote, persistRole });
    } catch (err) {
      const sum = document.getElementById("quant-t45-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  }

    async function runT60Lgb({ persist = false, forcePromote = false, persistRole = "live", holdoutTradingDays = null } = {}) {
    if (_horizonFitBusy.t60) return;
    _horizonFitBusy.t60 = true;
    if (!persist) markHorizonConsoleSuite("t60", holdoutTradingDays === 0);
    const sum = document.getElementById("quant-t60-summary");
    renderRemStatus(sum, {
      state: "busy",
      chip: persist ? "写入中" : "拟合中",
      message: persist
        ? forcePromote
          ? "强制写入上次拟合…"
          : "写入上次拟合…"
        : "ŷ_τ60 LightGBM 训练中…",
      busy: true,
    });
    try {
      await watchingPoolLimitReady;
      const res = await fetch("/api/quant/t60-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("t60"),
          watching_limit: readWatchingLimit(),
          minute_period: "5",
          ...readTauEndFitParams("t60"),
          holdout_trading_days: holdoutTradingDays != null ? holdoutTradingDays : readHoldoutTradingDays("t60"),
          feature_set: readHzFeatureSet("t60"),
          ...readCrossSectionFitParams("t60"),
          persist: !!persist,
          persist_role: persistRole || "live",
          force_promote: !!forcePromote,
          note: persist
            ? forcePromote
              ? `ui t60 force promote ${persistRole}`
              : `ui t60 promote ${persistRole}`
            : "",
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "t60-lgb",
        modelPath: "/api/quant/t60-lgb/model",
        sumEl: sum,
        label: "ŷ_τ60",
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: formatHorizonFitErrorMessage(data, gateNote, `HTTP ${res.status}`),
          error: true,
        });
        if (!persistFailed) {
          if (isHorizonMaterializeFail(data)) renderT60FitSummary(data);
          else clearT60ResultBox();
          renderT60CoefTable(null);
        }
        syncT60PersistBtn(gate, { hasReport: true });
        return;
      }
      const oos = data.oos || {};
      paintHorizonFitStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
      });
      restoreTauEndFromFitReport(data, "t60");
      syncT60PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT60FitSummary(data);
      await renderT60CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      _horizonFitBusy.t60 = false;
    }
  }

  on("quant-t60-lgb-run", "click", async (e) => {
    e.preventDefault();
    try {
      await runT60Lgb({ persist: false });
    } catch (err) {
      const sum = document.getElementById("quant-t60-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t60-live-fit", "click", async (e) => {
    e.preventDefault();
    try {
      await runT60Lgb({ persist: false, holdoutTradingDays: 0 });
    } catch (err) {
      const sum = document.getElementById("quant-t60-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t60-lgb-persist", "click", onT60PersistClick);
  on("quant-t60-lgb-persist-research", "click", onT60PersistClick);
  async function onT60PersistClick(e) {
    e.preventDefault();
    const persistRole = (e.currentTarget && e.currentTarget.dataset.persistRole) || "live";
    const gate = _t60PromoteGate;
    const target =
      persistRole === "research"
        ? "ŷ_τ60 研究套（报告→t60_lgb_model_research.json）"
        : "ŷ_τ60 执行套（研究槽晋级→t60_lgb_model.json；须先启用研究）";
    let forcePromote = false;
    if (gate && gate.ok === false && persistRole === "research") {
      const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
      if (!window.confirm(`promote 未过闸：${blockers}\n\n仍强制写入 ${target} 吗？`)) {
        return;
      }
      forcePromote = true;
    } else if (
      !window.confirm(
        persistRole === "research"
          ? `将 ŷ_τ60 写入 ${target}？LightGBM 落盘；不进 fuse / y_oo_fuse。`
          : `将当前研究套 ŷ_τ60 晋级为执行套？backend 不变；不进 fuse / y_oo_fuse。`
      )
    ) {
      return;
    }
    try {
      await runT60Lgb({ persist: true, forcePromote, persistRole });
    } catch (err) {
      const sum = document.getElementById("quant-t60-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  }

    async function runT75Lgb({ persist = false, forcePromote = false, persistRole = "live", holdoutTradingDays = null } = {}) {
    if (_horizonFitBusy.t75) return;
    _horizonFitBusy.t75 = true;
    if (!persist) markHorizonConsoleSuite("t75", holdoutTradingDays === 0);
    const sum = document.getElementById("quant-t75-summary");
    renderRemStatus(sum, {
      state: "busy",
      chip: persist ? "写入中" : "拟合中",
      message: persist
        ? forcePromote
          ? "强制写入上次拟合…"
          : "写入上次拟合…"
        : "ŷ_τ75 LightGBM 训练中…",
      busy: true,
    });
    try {
      await watchingPoolLimitReady;
      const res = await fetch("/api/quant/t75-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("t75"),
          watching_limit: readWatchingLimit(),
          minute_period: "5",
          ...readTauEndFitParams("t75"),
          holdout_trading_days: holdoutTradingDays != null ? holdoutTradingDays : readHoldoutTradingDays("t75"),
          feature_set: readHzFeatureSet("t75"),
          ...readCrossSectionFitParams("t75"),
          persist: !!persist,
          persist_role: persistRole || "live",
          force_promote: !!forcePromote,
          note: persist
            ? forcePromote
              ? `ui t75 force promote ${persistRole}`
              : `ui t75 promote ${persistRole}`
            : "",
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "t75-lgb",
        modelPath: "/api/quant/t75-lgb/model",
        sumEl: sum,
        label: "ŷ_τ75",
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: formatHorizonFitErrorMessage(data, gateNote, `HTTP ${res.status}`),
          error: true,
        });
        if (!persistFailed) {
          if (isHorizonMaterializeFail(data)) renderT75FitSummary(data);
          else clearT75ResultBox();
          renderT75CoefTable(null);
        }
        syncT75PersistBtn(gate, { hasReport: true });
        return;
      }
      const oos = data.oos || {};
      paintHorizonFitStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
      });
      restoreTauEndFromFitReport(data, "t75");
      syncT75PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT75FitSummary(data);
      await renderT75CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      _horizonFitBusy.t75 = false;
    }
  }

  on("quant-t75-lgb-run", "click", async (e) => {
    e.preventDefault();
    try {
      await runT75Lgb({ persist: false });
    } catch (err) {
      const sum = document.getElementById("quant-t75-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t75-live-fit", "click", async (e) => {
    e.preventDefault();
    try {
      await runT75Lgb({ persist: false, holdoutTradingDays: 0 });
    } catch (err) {
      const sum = document.getElementById("quant-t75-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t75-lgb-persist", "click", onT75PersistClick);
  on("quant-t75-lgb-persist-research", "click", onT75PersistClick);
  async function onT75PersistClick(e) {
    e.preventDefault();
    const persistRole = (e.currentTarget && e.currentTarget.dataset.persistRole) || "live";
    const gate = _t75PromoteGate;
    const target =
      persistRole === "research"
        ? "ŷ_τ75 研究套（报告→t75_lgb_model_research.json）"
        : "ŷ_τ75 执行套（研究槽晋级→t75_lgb_model.json；须先启用研究）";
    let forcePromote = false;
    if (gate && gate.ok === false && persistRole === "research") {
      const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
      if (!window.confirm(`promote 未过闸：${blockers}\n\n仍强制写入 ${target} 吗？`)) {
        return;
      }
      forcePromote = true;
    } else if (
      !window.confirm(
        persistRole === "research"
          ? `将 ŷ_τ75 写入 ${target}？LightGBM 落盘；不进 fuse / y_oo_fuse。`
          : `将当前研究套 ŷ_τ75 晋级为执行套？backend 不变；不进 fuse / y_oo_fuse。`
      )
    ) {
      return;
    }
    try {
      await runT75Lgb({ persist: true, forcePromote, persistRole });
    } catch (err) {
      const sum = document.getElementById("quant-t75-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  }

    async function runT90Lgb({ persist = false, forcePromote = false, persistRole = "live", holdoutTradingDays = null } = {}) {
    if (_horizonFitBusy.t90) return;
    _horizonFitBusy.t90 = true;
    if (!persist) markHorizonConsoleSuite("t90", holdoutTradingDays === 0);
    const sum = document.getElementById("quant-t90-summary");
    renderRemStatus(sum, {
      state: "busy",
      chip: persist ? "写入中" : "拟合中",
      message: persist
        ? forcePromote
          ? "强制写入上次拟合…"
          : "写入上次拟合…"
        : "ŷ_τ90 LightGBM 训练中…",
      busy: true,
    });
    try {
      await watchingPoolLimitReady;
      const res = await fetch("/api/quant/t90-lgb", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lookback: readFitLookbackDays("t90"),
          watching_limit: readWatchingLimit(),
          minute_period: "5",
          ...readTauEndFitParams("t90"),
          holdout_trading_days: holdoutTradingDays != null ? holdoutTradingDays : readHoldoutTradingDays("t90"),
          feature_set: readHzFeatureSet("t90"),
          ...readCrossSectionFitParams("t90"),
          persist: !!persist,
          persist_role: persistRole || "live",
          force_promote: !!forcePromote,
          note: persist
            ? forcePromote
              ? `ui t90 force promote ${persistRole}`
              : `ui t90 promote ${persistRole}`
            : "",
        }),
      });
      const posted = await res.json().catch(() => ({}));
      const awaited = await awaitRidgeFitIfBackground(res, posted, {
        persist: !!persist,
        jobName: "t90-lgb",
        modelPath: "/api/quant/t90-lgb/model",
        sumEl: sum,
        label: "ŷ_τ90",
      });
      const data = awaited.data || {};
      const httpOk = awaited.httpOk;
      const gate = data.promote_gate || (data.persisted && data.persisted.promote_gate) || null;
      const persistFailed =
        persist &&
        data.persisted &&
        data.persisted.success === false &&
        !data.persisted.skipped;
      if (!httpOk || (!data.success && !persistFailed) || persistFailed) {
        const err =
          (data.persisted && data.persisted.error) ||
          (data && (data.detail || data.error)) ||
          `HTTP ${res.status}`;
        const gateNote =
          gate && Array.isArray(gate.blockers) && gate.blockers.length
            ? ` · 闸：${gate.blockers.join("；")}`
            : "";
        renderRemStatus(sum, {
          state: "error",
          chip: persistFailChip(err),
          message: formatHorizonFitErrorMessage(data, gateNote, `HTTP ${res.status}`),
          error: true,
        });
        if (!persistFailed) {
          if (isHorizonMaterializeFail(data)) renderT90FitSummary(data);
          else clearT90ResultBox();
          renderT90CoefTable(null);
        }
        syncT90PersistBtn(gate, { hasReport: true });
        return;
      }
      const oos = data.oos || {};
      paintHorizonFitStatus(sum, data, {
        persistOk: !!persist,
        persistRole,
        justFitted: !persist,
      });
      restoreTauEndFromFitReport(data, "t90");
      syncT90PersistBtn(gate, { hasReport: true });
      const hPack = horizonCoefPack(data);
      renderT90FitSummary(data);
      await renderT90CoefTable(hPack.model || {}, {
        oos,
        feature_importance: hPack.feature_importance,
      });
    } catch (err) {
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
      throw err;
    } finally {
      _horizonFitBusy.t90 = false;
    }
  }

  on("quant-t90-lgb-run", "click", async (e) => {
    e.preventDefault();
    try {
      await runT90Lgb({ persist: false });
    } catch (err) {
      const sum = document.getElementById("quant-t90-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t90-live-fit", "click", async (e) => {
    e.preventDefault();
    try {
      await runT90Lgb({ persist: false, holdoutTradingDays: 0 });
    } catch (err) {
      const sum = document.getElementById("quant-t90-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-t90-lgb-persist", "click", onT90PersistClick);
  on("quant-t90-lgb-persist-research", "click", onT90PersistClick);
  async function onT90PersistClick(e) {
    e.preventDefault();
    const persistRole = (e.currentTarget && e.currentTarget.dataset.persistRole) || "live";
    const gate = _t90PromoteGate;
    const target =
      persistRole === "research"
        ? "ŷ_τ90 研究套（报告→t90_lgb_model_research.json）"
        : "ŷ_τ90 执行套（研究槽晋级→t90_lgb_model.json；须先启用研究）";
    let forcePromote = false;
    if (gate && gate.ok === false && persistRole === "research") {
      const blockers = (gate.blockers || []).join("；") || "未过 OOS 闸";
      if (!window.confirm(`promote 未过闸：${blockers}\n\n仍强制写入 ${target} 吗？`)) {
        return;
      }
      forcePromote = true;
    } else if (
      !window.confirm(
        persistRole === "research"
          ? `将 ŷ_τ90 写入 ${target}？LightGBM 落盘；不进 fuse / y_oo_fuse。`
          : `将当前研究套 ŷ_τ90 晋级为执行套？backend 不变；不进 fuse / y_oo_fuse。`
      )
    ) {
      return;
    }
    try {
      await runT90Lgb({ persist: true, forcePromote, persistRole });
    } catch (err) {
      const sum = document.getElementById("quant-t90-summary");
      renderRemStatus(sum, {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  }

  
  on("quant-tau-lgb-run", "click", async (e) => {
    if (_armRecipe) return;
    e.preventDefault();
    const holdN = readHoldoutTradingDays("tc");
    try {
      await runTauLgb({
        persist: false,
        holdoutOverride: holdN,
        suiteView: "research",
      });
      const gate = _tauPromoteGate;
      // 未过闸仍写入研究套（无确认弹窗）；闸明细见卡头 / 按钮 title
      const forcePromote = !!(gate && gate.ok === false);
      await runTauLgb({
        persist: true,
        persistRole: "research",
        forcePromote,
        suiteView: "research",
        note: `ui tau fit-research Holdout=${holdN}`,
      });
    } catch (err) {
      paintSuiteHeadStatus("tau", "research", {
        state: "error",
        chip: "失败",
        message: describeNetworkFetchError(err),
        error: true,
      });
    }
  });

  on("quant-tau-lgb-persist", "click", onTauPersistClick);
  async function onTauPersistClick(e) {
    if (_armRecipe) return;
    e.preventDefault();
    try {
      const fitOk = await runTauLgb({
        persist: false,
        holdoutOverride: 0,
        suiteView: "live",
      });
      if (!fitOk) return;
      const persistOk = await runTauLgb({
        persist: true,
        persistRole: "live",
        deployFullSample: true,
        suiteView: "live",
        note: "ui tau promote-exec full-sample",
      });
      if (!persistOk) return;
      const sum = document.getElementById("quant-tau-summary");
      const hasResearch = !!(
        (_suiteStampByHead.tau && _suiteStampByHead.tau.researchOn) ||
        (_suitePackByHead.tau &&
          _suitePackByHead.tau.research &&
          _suitePackByHead.tau.research.return_model)
      );
      setHeadSuiteView("tau", "live", { paint: true, keepPrev: false });
      paintSuiteHeadStatus("tau", "live", {
        state: "ok",
        chip: "已拟合",
        message: hasResearch
          ? "执行套已全样本部署 · Holdout OOS 见研究套"
          : "执行套已全样本部署",
      });
      void refreshSuiteFitSelect("tau", { keepPrev: false });
    } catch (err) {
      paintSuiteHeadStatus("tau", "live", {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    }
  }

  on("quant-oo-rank-run", "click", async (e) => {
    if (_armRecipe) return;
    e.preventDefault();
    const holdN = readHoldoutTradingDays("oo_rank");
    try {
      const fitOk = await runOoRank({
        persist: false,
        persistRole: "research",
        holdoutOverride: holdN,
        suiteView: "research",
        commitResearch: true,
      });
      if (!fitOk) return;
      if (!fitOk.committed) {
        const persistOk = await runOoRank({
          persist: true,
          persistRole: "research",
          suiteView: "research",
          note: `ui oo_rank fit-research Holdout=${holdN}`,
        });
        if (!persistOk) return;
      }
      clearSuiteFitPreview("oo_rank");
      void refreshSuiteFitSelect("oo_rank", { keepPrev: false });
    } catch (err) {
      paintSuiteHeadStatus("oo_rank", "research", {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    }
  });

  on("quant-oo-rank-persist", "click", onOoRankPersistClick);
  async function onOoRankPersistClick(e) {
    if (_armRecipe) return;
    e.preventDefault();
    try {
      const fitOk = await runOoRank({
        persist: false,
        holdoutOverride: 0,
        suiteView: "live",
      });
      if (!fitOk) return;
      const persistOk = await runOoRank({
        persist: true,
        persistRole: "live",
        deployFullSample: true,
        suiteView: "live",
        note: "ui oo_rank promote-exec full-sample",
      });
      if (!persistOk) return;
      const hasResearch = !!(
        (_suiteStampByHead.oo_rank && _suiteStampByHead.oo_rank.researchOn) ||
        (_suitePackByHead.oo_rank &&
          _suitePackByHead.oo_rank.research &&
          _suitePackByHead.oo_rank.research.return_model)
      );
      setHeadSuiteView("oo_rank", "live", { paint: true, keepPrev: false });
      paintSuiteHeadStatus("oo_rank", "live", {
        state: "ok",
        chip: "已拟合",
        message: hasResearch
          ? "执行套已全样本部署 · Holdout OOS 见研究套"
          : "执行套已全样本部署",
      });
      void refreshSuiteFitSelect("oo_rank", { keepPrev: false });
    } catch (err) {
      paintSuiteHeadStatus("oo_rank", "live", {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    }
  }

  
  on("quant-tc-rank-run", "click", async (e) => {
    if (_armRecipe) return;
    e.preventDefault();
    const holdN = readHoldoutTradingDays("tc_rank");
    try {
      const fitOk = await runTcRank({
        persist: false,
        persistRole: "research",
        holdoutOverride: holdN,
        suiteView: "research",
        commitResearch: true,
      });
      if (!fitOk) return;
      if (!fitOk.committed) {
        const persistOk = await runTcRank({
          persist: true,
          persistRole: "research",
          suiteView: "research",
          note: `ui tc_rank fit-research Holdout=${holdN}`,
        });
        if (!persistOk) return;
      }
      clearSuiteFitPreview("tc_rank");
      void refreshSuiteFitSelect("tc_rank", { keepPrev: false });
    } catch (err) {
      paintSuiteHeadStatus("tc_rank", "research", {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    }
  });

  on("quant-tc-rank-persist", "click", onTcRankPersistClick);
  async function onTcRankPersistClick(e) {
    if (_armRecipe) return;
    e.preventDefault();
    try {
      const fitOk = await runTcRank({
        persist: false,
        holdoutOverride: 0,
        suiteView: "live",
      });
      if (!fitOk) return;
      const persistOk = await runTcRank({
        persist: true,
        persistRole: "live",
        deployFullSample: true,
        suiteView: "live",
        note: "ui tc_rank promote-exec full-sample",
      });
      if (!persistOk) return;
      const hasResearch = !!(
        (_suiteStampByHead.tc_rank && _suiteStampByHead.tc_rank.researchOn) ||
        (_suitePackByHead.tc_rank &&
          _suitePackByHead.tc_rank.research &&
          _suitePackByHead.tc_rank.research.return_model)
      );
      setHeadSuiteView("tc_rank", "live", { paint: true, keepPrev: false });
      paintSuiteHeadStatus("tc_rank", "live", {
        state: "ok",
        chip: "已拟合",
        message: hasResearch
          ? "执行套已全样本部署 · Holdout OOS 见研究套"
          : "执行套已全样本部署",
      });
      void refreshSuiteFitSelect("tc_rank", { keepPrev: false });
    } catch (err) {
      paintSuiteHeadStatus("tc_rank", "live", {
        state: "error",
        chip: "失败",
        message: String(err.message || err),
        error: true,
      });
    }
  }

  
  
  on("quant-portfolio-run", "click", async (e) => {
    e.preventDefault();
    try {
      await backtest.runPortfolioBacktest();
    } catch (err) {
      els.quantPortfolioSummary.textContent = String(err.message || err);
      backtest.paintPortfolioChart([], "回测失败");
    }
  });


  on("quant-research-export", "click", (e) => {
    e.preventDefault();
    const result = state.lastBacktestPack && state.lastBacktestPack.result;
    const pack = {
      exported_at: new Date().toISOString(),
      backtest: state.lastBacktestPack,
      curves: backtest.buildResearchCurves(result),
      note: "研究包 · 含 IC/分层/基准曲线；不含实盘指令",
    };
    if (!pack.backtest) {
      if (els.quantPortfolioSummary) els.quantPortfolioSummary.textContent = "请先跑回测";
      return;
    }
    downloadJson(pack, `research_pack_${Date.now()}.json`);
    if (els.quantPortfolioSummary && pack.curves) {
      els.quantPortfolioSummary.textContent =
        (els.quantPortfolioSummary.textContent || "") + " · 已导出研究包(含曲线/promote_meta)";
    }
  });

  on("quant-backtest-report-export", "click", async (e) => {
    e.preventDefault();
    const result = state.lastBacktestPack && state.lastBacktestPack.result;
    if (!result || !result.success) {
      if (els.quantPortfolioSummary) els.quantPortfolioSummary.textContent = "请先跑回测";
      return;
    }
    try {
      const { ok, data, error } = await apiFetch("/api/quant/export/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ result, format: "markdown" }),
      });
      if (!ok) throw new Error(error || "导出失败");
      const blob = new Blob([data.content || ""], {
        type: "text/markdown;charset=utf-8",
      });
      downloadBlob(blob, data.filename || `portfolio_backtest_${Date.now()}.md`);
      if (els.quantPortfolioSummary) {
        els.quantPortfolioSummary.textContent =
          (els.quantPortfolioSummary.textContent || "") + " · 已导出回测报告 MD";
      }
    } catch (err) {
      if (els.quantPortfolioSummary) {
        els.quantPortfolioSummary.textContent = String(err.message || err);
      }
    }
  });

  // 深链到次要块时展开（概览 path rail 已由四头选卡替代）
  const openSecondaryByHash = () => {
    const id = String(location.hash || "").replace(/^#/, "");
    if (!id) return;
    const sec = document.getElementById(id);
    if (!sec) return;
    const fold = sec.querySelector(
      "details.quant-secondary-fold, details.quant-primary-fold"
    );
    if (fold) fold.open = true;
  };
  openSecondaryByHash();
  window.addEventListener("hashchange", openSecondaryByHash);

  on("quant-feedback-suggest", "click", async (e) => {
    e.preventDefault();
    try {
      if (els.quantMeta) els.quantMeta.textContent = "生成配置反馈中…";
      const m = ctx.lastBacktestMetrics || {};
      const { ok, data, error } = await apiFetch("/api/feedback/suggest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          backtest_metrics: {
            win_rate_pct: m.win_rate_pct ?? null,
            max_drawdown_pct: m.max_drawdown_pct ?? null,
            ...(state.quantLastWeightDiff ? { weight_suggest: state.quantLastWeightDiff } : {}),
          },
          paper_metrics: {},
          monitor_alerts: [
            {
              level: "info",
              code: "quant_hub_feedback",
              message: "来自研究枢纽的配置反馈入口",
            },
          ],
        }),
      });
      if (!ok) throw new Error(error || "反馈失败");
      const reasons = (data.reasons || []).filter(Boolean);
      const note =
        reasons.slice(0, 3).join("；") ||
        data.note ||
        "已生成建议（未写盘）· 选股改β请到研究枢纽";
      if (els.quantMeta) els.quantMeta.textContent = note;
    } catch (err) {
      if (els.quantMeta) els.quantMeta.textContent = String(err.message || err);
    }
  });

  ctx.openQuantDialog = openQuantDialog;
  ctx.openReadmeViewer = exportDomain.openReadmeViewer;
  ctx.reloadWatching = watching.loadWatchingPanel;


  document.getElementById("watching-data-quality-fold")?.addEventListener("toggle", (e) => {
    if (e.target.open) watching.loadWatchingDataQuality();
  });
  installNewsArchivePanel();

  // 进页面时先把“折叠 summary 结论”拉出来；同时支持 hash 深链强制打开对应折叠
  const page = document.body.dataset.page || "";
  const hash = String(location.hash || "").replace(/^#/, "");
  // 仅观察台注册：避免 /follow 上覆盖 paper 的当前持仓 getter
  if (page === "watching") {
    window.__quantlabGetCurrentStock = () => {
      if (state.watchingFocusCode) {
        return {
          code: state.watchingFocusCode,
          name:
            state.watchingFocusName ||
            state.watchingNameByCode[state.watchingFocusCode] ||
            "",
        };
      }
      let picked = [];
      if (state.watchingGrid && state.watchingGridReady && typeof state.watchingGrid.getData === "function") {
        picked = (state.watchingGrid.getData() || [])
          .filter((r) => r && r.picked && r.code)
          .map((r) => ({
            code: String(r.code).trim(),
            name: String(r.name || state.watchingNameByCode[r.code] || "").trim(),
          }));
      } else {
        picked = watching.getSelectedWatchingCodes().map((code) => ({
          code: String(code).trim(),
          name: String(state.watchingNameByCode[code] || "").trim(),
        }));
      }
      if (picked.length === 1) return picked[0];
      return null;
    };
  }
  if (hash === "watching-data-quality-fold") {
    document.getElementById("watching-data-quality-fold").open = true;
    watching.loadWatchingDataQuality().catch(() => {});
  } else if (page === "watching") {
    watching.loadWatchingDataQuality().catch(() => {});
  }
  const mctxRefreshBtn = document.getElementById("strategy-mctx-refresh");
  if (mctxRefreshBtn) {
    mctxRefreshBtn.addEventListener("click", (e) => {
      e.preventDefault();
      strategy.refreshMarketContextPanel?.().catch(() => {});
    });
  }
  const PRIOR_BRIEF_PREFILL =
    "请调用 ops(task=prior_brief) 做今日盘前市场先验简报：按 checklist 说明 freshness、激活的 prior、对观察池/持仓影响与失效条件。不要改配置，不要改 score/stance。";
  const PRIOR_DRAFT_PREFILL =
    "请调用 ops(task=feedback_draft, scope=market_prior) 给出 M 层 prior 配置建议草稿：只建议 cross_market / market_sentiment_prior / regulatory_prior / ipo_drain_prior / market_prior_policy，不改 weights/ŷ；不写盘，须人审 POST /api/signal/config/market-prior。";
  const PRIOR_EXPOSURE_PREFILL =
    "请调用 ops(task=prior_exposure) 说明今日监管/IPO 概念与观察池、纸面持仓的真实交集：列出 watching_hits / holding_hits 与 prior_flags；不改仓、不改 ŷ。";
  const PRIOR_VS_REGIME_PREFILL =
    "请调用 ops(task=prior_vs_regime, include_preview=true) 对照 M prior 买入缩放与 Regime 仓位上限：给出 combined_buy_scale、components 与 dry_run 预演摘要；强调预演≠成交、ŷ 不变。";
  const PRIOR_CROSS_PREFILL =
    "请调用 ops(task=prior_brief) 重点解读跨市场：overseas_tech / A50 / lead-lag / liquidity，说明 cross_market prior 是否激活及失效条件；不要改配置。";
  const PRIOR_EVENTS_PREFILL =
    "请先 ops(task=event_flags)，再 ops(task=prior_exposure)：解读监管/IPO 事件旗标与观察池·持仓命中；给出失效条件；不改 ŷ、不写盘。";
  const PRIOR_REVIEW_PREFILL =
    "请调用 ops(task=post_rebalance_review) 做调仓后对照，重点看 market_prior_trim_trades / market_prior_trades_sample：缩仓归因 prior_warnings，勿说成 ŷ 变差；不写盘。";
  function openPriorAi(prefill) {
    if (typeof window.__quantlabOpenAi === "function") {
      window.__quantlabOpenAi(prefill, { send: true });
    }
  }
  const priorAiBindings = [
    ["strategy-prior-brief", PRIOR_BRIEF_PREFILL],
    ["strategy-prior-draft", PRIOR_DRAFT_PREFILL],
    ["strategy-prior-exposure", PRIOR_EXPOSURE_PREFILL],
    ["strategy-prior-vs-regime", PRIOR_VS_REGIME_PREFILL],
    ["strategy-prior-cross", PRIOR_CROSS_PREFILL],
    ["strategy-prior-events", PRIOR_EVENTS_PREFILL],
    ["strategy-prior-review", PRIOR_REVIEW_PREFILL],
  ];
  for (const [id, prefill] of priorAiBindings) {
    const btn = document.getElementById(id);
    if (!btn) continue;
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      openPriorAi(prefill);
    });
  }
  if (page === "strategy") {
    strategy.loadMarketContextPanel?.().catch(() => {});
  }

  ctx.applyQuantArtifact = async function applyQuantArtifact(art) {
    const data = (art && art.data) || {};
    const task = String((art.params && art.params.task) || data.task || "").toLowerCase();
    const summary = (art && art.summary) || "Agent 量化结果";

    if (data.metrics && (data.trades_sample || data.equity_curve || data.equity_curve_tail || data.loaded_stocks)) {
      backtest.renderPortfolioBacktestResult(data);
      backtest.paintPortfolioChart(
        data.equity_curve_tail || data.equity_curve,
        "无净值曲线"
      );
      if (els.quantPortfolioSummary) els.quantPortfolioSummary.textContent = summary;
      return;
    }
    if (data.t0_pnl_total != null || data.t0_trade_days != null || (data.days && task.includes("t0"))) {
      backtest.renderT0BacktestResult(data);
      if (document.querySelector(".replay-t0-section")) return;
      const t0Status = document.getElementById("paper-t0-action-status");
      if (t0Status) t0Status.textContent = summary;
      else if (els.quantMeta) els.quantMeta.textContent = `${summary} · 详情见历史回测`;
      return;
    }
    if (task === "factor_ols" || data.coefficients || data.rows) {
      cluster.renderFactorOls(data);
      return;
    }
    if (data.portfolio_backtest_summary && data.portfolio_backtest_summary.success) {
      const ps = data.portfolio_backtest_summary;
      if (els.quantPortfolioSummary) {
        els.quantPortfolioSummary.textContent = `${summary} · 累计 ${ps.total_return_pct ?? "—"}%`;
      }
      q.renderMetricCards(els.quantBtMetrics, [
        { label: "累计收益", value: fmtPct(ps.total_return_pct), cls: metricClass(ps.total_return_pct) },
        { label: "胜率", value: fmtPct(ps.win_rate_pct) },
        { label: "交易次数", value: escapeHtml(String(ps.trade_count ?? "—")) },
        { label: "来源", value: "Agent" },
      ]);
      applyReplayOverviewKpis(ps, { source: "Agent" });
      backtest.paintPortfolioChart(ps.equity_curve_tail, "无摘要曲线");
      return;
    }
    await openQuantDialog();
  };

  // DSL 表达式因子事件绑定（页面加载即绑定，不依赖 openQuantDialog）
  const _exprBtn = document.getElementById("quant-expr-run");
  if (_exprBtn) _exprBtn.addEventListener("click", runExprEval);
  const syncExprExampleActive = () => {
    const input = document.getElementById("quant-expr-text");
    const current = String((input && input.value) || "").replace(/\s+/g, "");
    document.querySelectorAll(".quant-expr-example").forEach((btn) => {
      const expr = String(btn.getAttribute("data-expr") || "").replace(/\s+/g, "");
      const on = !!expr && expr === current;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  };
  document.querySelectorAll(".quant-expr-example").forEach((btn) => {
    btn.addEventListener("click", () => {
      const input = document.getElementById("quant-expr-text");
      const expr = btn.getAttribute("data-expr") || "";
      if (input && expr) input.value = expr;
      syncExprExampleActive();
      runExprEval();
    });
  });
  const _exprText = document.getElementById("quant-expr-text");
  if (_exprText) _exprText.addEventListener("input", syncExprExampleActive);
  syncExprExampleActive();

  if (document.body.dataset.page === "quant") {
    const auto = new URLSearchParams(location.search).get("auto");
    openQuantDialog({
      autoBacktest: auto === "backtest",
    });
  }
}
