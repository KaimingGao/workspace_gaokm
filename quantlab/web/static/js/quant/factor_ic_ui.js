/**
 * 因子 IC + OLS β 合并表 HTML。
 */
import { escapeHtml } from "../shared.js";
import { researchGridHtml, metricCell } from "./research_grid.js";
import { metricClass } from "./bt_result.js";
const _V = (typeof window !== "undefined" && window.__ASSET_V__) || "dev";
const { classifyFactor, isRemovedFactor } = await import(
  `./factor_meta.js?v=${encodeURIComponent(_V)}`
);

/**
 * @param {{
 *   escapeHtml?: typeof escapeHtml,
 *   researchGridHtml?: typeof researchGridHtml,
 *   metricCell?: typeof metricCell,
 *   metricClass?: typeof metricClass,
 *   factorMetaByName: Record<string, object>,
 *   factorMetaByLabel: Record<string, object>,
 *   factorNameCellHtml: (name: string, label?: string, fallbackDescription?: string) => string,
 *   factorTaxonomyCellHtml?: (name: string, label?: string, fallbackDescription?: string) => string,
 * }} deps
 */
export function createFactorIcUi(deps) {
  const esc = deps.escapeHtml || escapeHtml;
  const gridHtml = deps.researchGridHtml || researchGridHtml;
  const cell = deps.metricCell || metricCell;
  const mcls = deps.metricClass || metricClass;
  const factorMetaByName = deps.factorMetaByName;
  const factorMetaByLabel = deps.factorMetaByLabel;
  const factorNameCellHtml = deps.factorNameCellHtml;
  const factorTaxonomyCellHtml =
    deps.factorTaxonomyCellHtml ||
    ((name, label, fallbackDescription) =>
      factorNameCellHtml(name, label, fallbackDescription));

  function fmtEmptyCell(title) {
    const tip =
      title != null && String(title).trim()
        ? ` title="${esc(String(title).trim())}"`
        : "";
    return `<span class="quant-cell-empty"${tip}>—</span>`;
  }

  function _tauClocksFromYSpec(formula, ySpec) {
    const grid = Array.isArray(ySpec && ySpec.tau_grid) ? ySpec.tau_grid : [];
    const fromSpec = grid
      .map((x) => String(x || "").trim().slice(0, 5))
      .filter((s) => /^\d{2}:\d{2}$/.test(s));
    if (fromSpec.length >= 2) return fromSpec;
    const m = String(formula || "").match(/τ∈\{([^}]+)\}/);
    if (!m) return fromSpec;
    return m[1]
      .split(",")
      .map((s) => s.trim().slice(0, 5))
      .filter((s) => /^\d{2}:\d{2}$/.test(s));
  }

  function compactYSpecFormula(formula, ySpec) {
    const raw = String(formula || "").trim();
    const clocks = _tauClocksFromYSpec(raw, ySpec);
    if (clocks.length < 3) return raw;
    const base = (raw.split("·")[0] || raw).trim() || raw;
    return `${base} · 5m τ ${clocks[0]}–${clocks[clocks.length - 1]}`;
  }

  function pickTauAnchorKeys(keys) {
    const sorted = [...keys].sort();
    const out = [];
    const add = (k) => {
      if (k && sorted.includes(k) && !out.includes(k)) out.push(k);
    };
    add(sorted[0]);
    if (sorted.length > 1) add(sorted[1]);
    add("10:00");
    add(sorted[sorted.length - 1]);
    return out;
  }

  function tauHitSparkline(keys, byTau, anchorKeys) {
    const sorted = [...keys].sort();
    const anchors = Array.isArray(anchorKeys) ? anchorKeys : [];
    const hits = sorted.map((t) => {
      const n = Number((byTau[t] || {}).sign_hit);
      return Number.isFinite(n) ? n : null;
    });
    const vals = hits.filter((v) => v != null);
    if (vals.length < 2) return "";
    const lo = Math.min(...vals);
    const hi = Math.max(...vals);
    const span = Math.max(1e-6, hi - lo);
    const w = 88;
    const h = 22;
    const padX = 3;
    const padY = 3;
    const xy = [];
    hits.forEach((v, i) => {
      if (v == null) return;
      const x = padX + (i / Math.max(1, hits.length - 1)) * (w - 2 * padX);
      const y = h - padY - ((v - lo) / span) * (h - 2 * padY);
      const t = sorted[i];
      xy.push({
        t,
        x,
        y,
        live: t === "10:00",
        anchor: anchors.includes(t),
      });
    });
    if (xy.length < 2) return "";
    const line = xy.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    const yBase = (h - padY).toFixed(1);
    const area =
      `${xy[0].x.toFixed(1)},${yBase} ${line} ${xy[xy.length - 1].x.toFixed(1)},${yBase}`;
    const y50 =
      lo < 0.5 && hi > 0.5
        ? h - padY - ((0.5 - lo) / span) * (h - 2 * padY)
        : null;
    const live = xy.find((p) => p.live);
    return (
      `<svg class="quant-rem-coef-tau-spark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true">` +
      (y50 != null
        ? `<line class="is-base" x1="${padX}" x2="${w - padX}" y1="${y50.toFixed(1)}" y2="${y50.toFixed(1)}"></line>`
        : "") +
      (live
        ? `<line class="is-live-x" x1="${live.x.toFixed(1)}" x2="${live.x.toFixed(1)}" y1="${padY}" y2="${yBase}"></line>`
        : "") +
      `<polygon class="is-area" points="${area}"></polygon>` +
      `<polyline class="is-line" points="${line}"></polyline>` +
      xy
        .map((p) => {
          const r = p.live ? 2.4 : p.anchor ? 1.85 : 1.0;
          const cls = p.live ? "is-live" : p.anchor ? "is-anchor" : "";
          return `<circle class="${cls}" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${r}"></circle>`;
        })
        .join("") +
      `</svg>`
    );
  }

  function fmtOlsCell(v) {
    if (v == null || v === "") return fmtEmptyCell();
    const n = Number(v);
    if (!Number.isFinite(n)) return esc(String(v));
    const text = n.toFixed(4);
    return cell(esc(text), mcls(n));
  }

  /** 因子 IC + 因子系数 β 合并为一张表（一组一表主列=β，非权重） */
  function factorIcWeightMergedHtml(panelOrExp, suggest, ols) {
    const panelRows =
      (panelOrExp && panelOrExp.rows) ||
      (panelOrExp && panelOrExp.panel && panelOrExp.panel.rows) ||
      (panelOrExp && panelOrExp.factors) ||
      [];
    const list = Array.isArray(panelRows) ? panelRows : [];
    const coefFromSuggest =
      suggest && suggest.coefficients && typeof suggest.coefficients === "object"
        ? suggest.coefficients
        : {};
    const isGroupTsIc = !!(panelOrExp && panelOrExp.mode === "group_ts_ic");
    const isGroupCsIc = !!(panelOrExp && panelOrExp.mode === "group_cs_ic");
    const olsCoefs =
      ols && ols.success && ols.coefficients && typeof ols.coefficients === "object"
        ? ols.coefficients
        : {};
    const olsReasons =
      ols && ols.exclusion_reasons && typeof ols.exclusion_reasons === "object"
        ? ols.exclusion_reasons
        : {};
    const icReasonsTop =
      (panelOrExp &&
        panelOrExp.exclusion_reasons &&
        typeof panelOrExp.exclusion_reasons === "object" &&
        panelOrExp.exclusion_reasons) ||
      (panelOrExp &&
        panelOrExp.panel &&
        panelOrExp.panel.exclusion_reasons &&
        typeof panelOrExp.panel.exclusion_reasons === "object" &&
        panelOrExp.panel.exclusion_reasons) ||
      {};
    const IC_REASON = {
      sparse: { short: "缺测", tip: "有效配对不足（n<3）" },
      constant: { short: "常数", tip: "因子分几乎无波动" },
      flat: { short: "收益平", tip: "前瞻收益几乎无波动" },
      other: { short: "未算", tip: "暂无有效 IC" },
    };
    const OLS_REASON = {
      sparse: { short: "缺测", tip: "有效观测过少（如缺基本面 PIT / 数据源）" },
      constant: { short: "常数", tip: "样本内几乎常数，无法估系数" },
      coverage: { short: "覆盖", tip: "为凑完整行被剔除" },
      collinear: { short: "共线", tip: "共线/奇异被剔除" },
      other: { short: "未入模", tip: "未进入最终回归" },
    };

    const byName = {};
    for (const r of list) {
      const name = r.factor || r.name || "";
      if (!name || isRemovedFactor(name)) continue;
      const meta0 = factorMetaByName[name] || {};
      const label =
        (r.label && r.label !== name ? r.label : null) ||
        meta0.label ||
        r.label ||
        name;
      if (r.description) {
        const prev = factorMetaByName[name] || {};
        const tax = classifyFactor(name, prev);
        factorMetaByName[name] = {
          ...prev,
          name,
          label: label !== name ? label : meta0.label || label,
          description: r.description,
          family: tax.family,
          family_label: tax.familyLabel,
          family_tip: tax.familyTip,
          source: tax.source,
          source_label: tax.sourceLabel,
          source_note: tax.sourceNote,
        };
        const lab = factorMetaByName[name].label;
        if (lab) factorMetaByLabel[lab] = factorMetaByName[name];
      }
      const ic =
        r.ic != null ? Number(r.ic) : r.ic_mean != null ? Number(r.ic_mean) : null;
      const pear = r.pearson && typeof r.pearson === "object" ? r.pearson : null;
      const nRaw =
        r.sample_count != null
          ? r.sample_count
          : r.n != null
            ? r.n
            : pear && pear.day_count != null
              ? pear.day_count
              : pear && pear.n != null
                ? pear.n
                : null;
      const n = nRaw != null && Number.isFinite(Number(nRaw)) ? Number(nRaw) : null;
      let icir =
        r.icir != null
          ? Number(r.icir)
          : pear && pear.icir != null
            ? Number(pear.icir)
            : null;
      if (icir != null && !Number.isFinite(icir)) icir = null;
      const icReason =
        r.exclusion_reason ||
        r.ic_reason ||
        (ic == null ? icReasonsTop[name] : null) ||
        null;
      byName[name] = { name, label, ic, n, icir, icReason };
    }
    const nameSet = new Set([
      ...Object.keys(byName),
      ...Object.keys(olsCoefs),
      ...Object.keys(coefFromSuggest),
      ...Object.keys(olsReasons),
      ...Object.keys(icReasonsTop),
    ].filter((n) => !isRemovedFactor(n)));
    if (!nameSet.size) return "";

    const rows = [...nameSet]
      .map((name) => {
        const meta = factorMetaByName[name] || {};
        const base = byName[name] || {
          name,
          label: meta.label || name,
          ic: null,
          n: null,
          icir: null,
          icReason: icReasonsTop[name] || null,
        };
        if (meta.label && (!base.label || base.label === name)) {
          base.label = meta.label;
        }
        const hasOlsKey =
          Object.prototype.hasOwnProperty.call(olsCoefs, name) ||
          Object.prototype.hasOwnProperty.call(coefFromSuggest, name);
        const olsVal = hasOlsKey
          ? olsCoefs[name] != null
            ? olsCoefs[name]
            : coefFromSuggest[name]
          : null;
        const olsReason = olsReasons[name] || null;
        let icReason =
          base.icReason || (base.ic == null ? icReasonsTop[name] : null) || null;
        if (base.ic == null && !icReason && list.length) icReason = "other";
        const absBeta =
          olsVal != null && Number.isFinite(Number(olsVal))
            ? Math.abs(Number(olsVal))
            : 0;
        const tax = classifyFactor(name, meta);
        return {
          ...base,
          ols: olsVal,
          olsReason,
          icReason,
          scanHot: absBeta >= 0.05,
          family: tax.family,
          familyLabel: tax.familyLabel,
          familyTip: tax.familyTip,
          familyOrder: tax.familyOrder,
          source: tax.source,
        };
      })
      .sort(
        (a, b) =>
          (a.familyOrder ?? 99) - (b.familyOrder ?? 99) ||
          String(a.name).localeCompare(String(b.name))
      );

    return gridHtml(
      [
        {
          id: "factor",
          label: "因子",
          flex: true,
          flexMin: "18rem",
          flexFr: 2.4,
          title: "名称 + 经济族 / 来源徽章",
        },
        {
          id: "ic",
          label: "IC",
          widthPct: 11,
          num: true,
          title: isGroupCsIc
            ? "组内日截面 IC 均值：每日组员横截面 corr(因子, 前瞻收益) 再对日平均"
            : isGroupTsIc
              ? "单票组时序 IC 回退：因子值与前瞻收益的 Pearson"
              : "因子与前瞻收益相关（截面为日均 IC）",
        },
        {
          id: "icir",
          label: "ICIR",
          widthPct: 11,
          num: true,
          title: isGroupCsIc
            ? "组内 IC̄/σ(IC)：日截面 IC 序列稳定性"
            : isGroupTsIc
              ? "单票组无日截面序列，ICIR 不适用"
              : "IC̄/σ(IC)：截面 IC 稳定性",
        },
        {
          id: "n",
          label: "n",
          widthPct: 8,
          num: true,
          title: isGroupCsIc
            ? "有效截面日数（每日至少 min_names 只组员）"
            : isGroupTsIc
              ? "单票组该因子有效配对样本数"
              : "有效样本数",
        },
        {
          id: "ols",
          label: "系数β",
          widthPct: 16,
          num: true,
          title:
            "因子系数 β：组内/单票 OLS 对标准化因子的 ŷ% 斜率（可负）。" +
            "选股真源；不是归一化权重。",
        },
      ],
      rows,
      (col, r) => {
        if (col.id === "factor") return factorTaxonomyCellHtml(r.name, r.label);
        if (col.id === "ic") {
          if (r.ic != null) {
            const cls = r.ic >= 0.03 ? "up" : r.ic <= -0.03 ? "down" : "";
            const tip = isGroupCsIc
              ? `组内日均截面 IC=${Number(r.ic).toFixed(4)}`
              : isGroupTsIc
                ? `单票组时序 IC=${Number(r.ic).toFixed(4)}`
                : `IC=${Number(r.ic).toFixed(4)}`;
            return `<span title="${esc(tip)}">${cell(
              esc(Number(r.ic).toFixed(4)),
              cls
            )}</span>`;
          }
          if (r.icReason) {
            const info = IC_REASON[r.icReason] || IC_REASON.other;
            return `<span class="quant-factor-reason" title="${esc(info.tip)}">${esc(
              info.short
            )}</span>`;
          }
          return fmtEmptyCell();
        }
        if (col.id === "icir") {
          if (
            isGroupTsIc &&
            (r.icir == null || !Number.isFinite(Number(r.icir)))
          ) {
            return `<span class="quant-factor-reason" title="单票组时序 IC，无日截面序列">不适用</span>`;
          }
          if (r.icir == null || !Number.isFinite(Number(r.icir))) return fmtEmptyCell();
          const v = Number(r.icir);
          const cls = v >= 0.25 ? "up" : v <= -0.25 ? "down" : "";
          const tip = "ICIR = 日截面 IC 均值 / 标准差";
          return `<span title="${esc(tip)}">${cell(
            esc(v.toFixed(2)),
            cls
          )}</span>`;
        }
        if (col.id === "n")
          return r.n != null ? esc(String(r.n)) : fmtEmptyCell();
        if (col.id === "ols") {
          if (r.ols != null) {
            const tip =
              `因子系数 β=${Number(r.ols).toFixed(4)}：z 上 ŷ 百分点斜率；驱动组收益分`;
            return `<span title="${esc(tip)}">${fmtOlsCell(r.ols)}</span>`;
          }
          if (r.olsReason) {
            const info = OLS_REASON[r.olsReason] || OLS_REASON.other;
            return `<span class="quant-factor-reason" title="${esc(info.tip)}">${esc(
              info.short
            )}</span>`;
          }
          return fmtEmptyCell();
        }
        return fmtEmptyCell();
      },
      {
        emptyText: "暂无因子",
        rowClass: (r) => (r && r.scanHot ? "is-scan-hot" : ""),
      }
    );
  }

  const REM_FEAT_LABELS = {
    gap_pct: "跳空 %",
    open_gap: "开盘缺口",
    sector_gap_breadth: "同业缺口广度",
    theme_day: "主题日",
    gap_atr: "缺口 / ATR",
    gap_vs_sector: "行业相对缺口",
    yclose_loc: "昨收位置",
    tau_lag1: "昨真实 close/open−1 %",
    tau_ma5: "近5日真实 close/open−1 均 %",
    t30_lag1: "昨同钟真实 τ⊕25/30/35均 %",
    t30_ma5: "近5日同钟真实 τ⊕25/30/35均 %",
    ret_last_45m: "近45交易分钟收益 %",
    crosses_lunch_45: "未来45m是否跨午休",
    vol_last_45m_vs_avg: "近45m量/前缀均量",
    sector_ret_last_45m: "板块中位近45m %",
    ret_last_45m_vs_sector: "近45m相对板块 %",
    t45_lag1: "昨同钟真实 τ⊕40/45/50均 %",
    t45_ma5: "近5日同钟真实 τ⊕40/45/50均 %",
    ret_last_60m: "近60交易分钟收益 %",
    crosses_lunch_60: "未来60m是否跨午休",
    vol_last_60m_vs_avg: "近60m量/前缀均量",
    sector_ret_last_60m: "板块中位近60m %",
    ret_last_60m_vs_sector: "近60m相对板块 %",
    t60_lag1: "昨同钟真实 τ⊕55/60/65均 %",
    t60_ma5: "近5日同钟真实 τ⊕55/60/65均 %",
    ret_last_75m: "近75交易分钟收益 %",
    crosses_lunch_75: "未来75m是否跨午休",
    vol_last_75m_vs_avg: "近75m量/前缀均量",
    sector_ret_last_75m: "板块中位近75m %",
    ret_last_75m_vs_sector: "近75m相对板块 %",
    t75_lag1: "昨同钟真实 τ⊕70/75/80均 %",
    t75_ma5: "近5日同钟真实 τ⊕70/75/80均 %",
    ret_last_90m: "近90交易分钟收益 %",
    crosses_lunch_90: "未来90m是否跨午休",
    vol_last_90m_vs_avg: "近90m量/前缀均量",
    sector_ret_last_90m: "板块中位近90m %",
    ret_last_90m_vs_sector: "近90m相对板块 %",
    t90_lag1: "昨同钟真实 τ⊕85/90/95均 %",
    t90_ma5: "近5日同钟真实 τ⊕85/90/95均 %",
    path_lag1: "昨真实极值序 %",
    path_ma5: "近5日真实极值序均 %",
    ret_open_to_tau: "开盘→τ 收益 %",
    ret_prev_to_tau: "昨收→τ 收益 %",
    range_pct: "前缀振幅 %",
    loc_hl: "HL 位置",
    up_extent: "相对开盘上探 %",
    down_extent: "相对开盘下探 %",
    path_sign: "路径符号",
    pullback_from_high: "自高回撤 %",
    bounce_from_low: "自低反弹 %",
    ret_last_15m: "近15m 收益 %",
    ret_last_5m: "近5m 收益 %",
    ret_last_30m: "近30交易分钟收益 %",
    session_elapsed: "已过交易分钟（09:30=0）",
    session_remain: "距收盘剩余交易分钟",
    crosses_lunch: "未来30m是否跨午休",
    session_vwap_dev: "τ价相对会话VWAP %",
    vol_last_30m_vs_avg: "近30m量/前缀均量",
    sector_ret_last_30m: "板块中位近30m %",
    ret_last_30m_vs_sector: "近30m相对板块 %",
    realized_vol: "前缀已实现波动 %",
    vol_last3_vs_avg: "近3根量/均量",
    tau_elapsed_min: "τ距开盘分钟",
    sector_ret_to_tau: "板块中位开→τ %",
    ret_vs_sector: "开→τ 相对板块 %",
    t_hi_frac: "最高点相对前缀进度",
    t_lo_frac: "最低点相对前缀进度",
    t_hi_minus_lo: "高点进度−低点进度",
    room_to_high: "距前缀高点空间 %",
    room_to_low: "距前缀低点空间 %",
    mom_accel_5_15: "近5m−近15m 动量差 %",
    mom_accel_5_30: "近5m−近30m 动量差 %",
    vol_down_up: "下跌量/上涨量",
    range_efficiency: "|开→τ|/振幅（趋势效率 0–1）",
    vp_confirm: "开→τ×(近3量比−1) 量价确认",
    vol_up_share: "上涨量占比 0–1",
    pullback_x_vol: "自高回撤×近3量比",
    ret_oc: "昨开→昨收 %",
    ret_cc: "昨收→前收 %",
    y_on_today: "今开/昨开 %",
    yest_close_loc: "昨收位置",
    yest_vol_ratio: "昨量/均量",
    dist_to_up_limit: "距涨停 %",
    yest_gap: "昨隔夜缺口 %",
    on_ma5: "近5日隔夜缺口均 %",
    // ŷ_τ* alpha_τh / raw_ath_*（与 ATH_FEAT_LABELS 对齐；旧包无 feat_labels 时仍可读）
    raw_ath_GAP: "跳空 %",
    raw_ath_GAP_ABS: "|跳空| %",
    raw_ath_RET_OT: "开→τ %",
    raw_ath_RET_PT: "昨收→τ %",
    raw_ath_OPEN0: "今开/昨收",
    raw_ath_CLOSE0: "τ价/昨收",
    raw_ath_TAU_IN_YRANGE: "τ价在昨高低位置",
    raw_ath_GAP_VS_YRANGE: "跳空/昨振幅",
    raw_ath_GAP_ATR: "跳空/ATR",
    raw_ath_ABOVE_YHIGH: "今开破昨高",
    raw_ath_BELOW_YLOW: "今开破昨低",
    raw_ath_NEAR_UPLIMIT: "距涨停",
    raw_ath_NEAR_DNLIMIT: "距跌停",
    raw_ath_YRANGE_PCT: "昨振幅占比",
    raw_ath_YCLOSE_LOC: "昨收位置",
    raw_ath_YVOL_Z20: "昨量 Z20",
    raw_ath_YHIGH0: "昨高/昨收",
    raw_ath_YLOW0: "昨低/昨收",
    raw_ath_YBODY: "昨实体占比",
    raw_ath_YKLEN: "昨振幅占比",
    raw_ath_YUPPER_SHARE: "昨上影占比",
    raw_ath_YLOWER_SHARE: "昨下影占比",
    raw_ath_MOM3_C: "近3日收盘动量",
    raw_ath_RET_LAST_5M: "近5m 收益 %",
    raw_ath_RET_LAST_15M: "近15m 收益 %",
    raw_ath_SESSION_ELAPSED: "已过交易分钟（09:30=0）",
    raw_ath_SESSION_REMAIN: "距收盘剩余交易分钟",
    raw_ath_SESSION_VWAP_DEV: "τ价相对会话VWAP %",
    raw_ath_VOL_LAST3_VS_AVG: "近3根量/均量",
    raw_ath_REALIZED_VOL: "前缀已实现波动 %",
    raw_ath_TAU_ELAPSED_MIN: "τ距开盘分钟",
    raw_ath_RET_LAST_30: "近30交易分钟收益 %",
    raw_ath_RET_LAST_45: "近45交易分钟收益 %",
    raw_ath_RET_LAST_60: "近60交易分钟收益 %",
    raw_ath_RET_LAST_75: "近75交易分钟收益 %",
    raw_ath_RET_LAST_90: "近90交易分钟收益 %",
    raw_ath_VOL_LAST_30_VS_AVG: "近30m量/前缀均量",
    raw_ath_VOL_LAST_45_VS_AVG: "近45m量/前缀均量",
    raw_ath_VOL_LAST_60_VS_AVG: "近60m量/前缀均量",
    raw_ath_VOL_LAST_75_VS_AVG: "近75m量/前缀均量",
    raw_ath_VOL_LAST_90_VS_AVG: "近90m量/前缀均量",
    raw_ath_CROSSES_LUNCH: "未来30m是否跨午休",
    raw_ath_CROSSES_LUNCH_45: "未来45m是否跨午休",
    raw_ath_CROSSES_LUNCH_60: "未来60m是否跨午休",
    raw_ath_CROSSES_LUNCH_75: "未来75m是否跨午休",
    raw_ath_CROSSES_LUNCH_90: "未来90m是否跨午休",
    raw_ath_SECTOR_RET_LAST_30: "板块中位近30m %",
    raw_ath_SECTOR_RET_LAST_45: "板块中位近45m %",
    raw_ath_SECTOR_RET_LAST_60: "板块中位近60m %",
    raw_ath_SECTOR_RET_LAST_75: "板块中位近75m %",
    raw_ath_SECTOR_RET_LAST_90: "板块中位近90m %",
    raw_ath_RET_LAST_30_VS_SECTOR: "近30m相对板块 %",
    raw_ath_RET_LAST_45_VS_SECTOR: "近45m相对板块 %",
    raw_ath_RET_LAST_60_VS_SECTOR: "近60m相对板块 %",
    raw_ath_RET_LAST_75_VS_SECTOR: "近75m相对板块 %",
    raw_ath_RET_LAST_90_VS_SECTOR: "近90m相对板块 %",
    raw_ath_RET_LAST_H: "本头短窗收益 %",
    raw_ath_VOL_LAST_H_VS_AVG: "本头短窗量/均量",
    raw_ath_CROSSES_LUNCH_H: "本头窗是否跨午休",
    raw_ath_SECTOR_RET_LAST_H: "本头板块中位短窗 %",
    raw_ath_RET_LAST_H_VS_SECTOR: "本头短窗相对板块 %",
    raw_ath_H_LAG1: "本头同钟 lag1",
    raw_ath_H_MA5: "本头同钟 ma5",
    // 与 factor_registry 对齐的兜底中文（meta 未加载时仍可读）
    momentum: "动量",
    volume_price: "量价",
    volatility: "波动",
    relative_strength: "相对强弱",
    reversal: "反转",
    liquidity: "流动性",
    value: "估值",
    quality: "质量",
    technical_pattern: "技术形态",
    weekly_confirm: "周线确认",
    ma_slope: "均线斜率",
    gap_risk: "跳空风险",
    size: "规模",
    earnings_yield: "盈利收益率",
    growth: "成长",
    dividend: "股息",
    money_flow: "资金流",
    amihud: "非流动性",
    idio_momentum: "特异动量",
  };

  function remFactorDisplayLabel(name, featLabels) {
    const key = String(name || "").trim();
    if (!key) return "—";
    const fromRm =
      featLabels && typeof featLabels === "object" && featLabels[key] != null
        ? String(featLabels[key]).trim()
        : "";
    if (fromRm && fromRm !== key) return fromRm;
    const meta = factorMetaByName[key] || {};
    const fromMeta = meta.label != null ? String(meta.label).trim() : "";
    // meta 若仍是英文键名，继续兜底
    if (fromMeta && fromMeta !== key) return fromMeta;
    let lab = REM_FEAT_LABELS[key];
    // z_τh_* / z_τc_* 与裸名共用中文（用前缀长度，勿写死 4）
    if (!lab && key.startsWith("z_τh_")) lab = REM_FEAT_LABELS[key.slice("z_τh_".length)];
    if (!lab && key.startsWith("z_τc_")) lab = REM_FEAT_LABELS[key.slice("z_τc_".length)];
    return lab || fromMeta || key;
  }

  const LAG_FEAT_CANON = {};
  const LAG_FEAT_ALIASES = {};

  function canonLagFeatName(name) {
    const key = String(name || "").trim();
    return LAG_FEAT_CANON[key] || key;
  }

  function pickNamedNum(bag, canon) {
    if (!bag || typeof bag !== "object") return null;
    const keys = [canon, ...(LAG_FEAT_ALIASES[canon] || [])];
    for (const k of keys) {
      if (bag[k] != null && Number.isFinite(Number(bag[k]))) return Number(bag[k]);
    }
    return null;
  }

  /**
   * ŷ_oo / ŷ_τc / ŷ_τ30…90 / ŷ_oo_rank / ŷ_τc_rank 因子表：入模因子；KPI + β/gain 图。
   * @param {object|null} rm return_model 或含 coefficients 的报告块
   * @param {{ oos?: object, showOos?: boolean, suiteNote?: string, head?: "τc"|"tc"|"tau"|"oo"|"path"|"r"|"t30"|"t45"|"t60"|"t75"|"t90"|"oo_rank"|"tc_rank", topN?: number } } [opts]
   *   ``topN`` 默认 10：表体只展 |β| TopN，其余进折叠。
   */
  function remCoefTableHtml(rm, opts = {}) {
    if (!rm || typeof rm !== "object") return "";
    // 同页研究|执行：研究 showOos=true（默认）；执行仅因子 + 脚注
    const showOos = opts.showOos !== false;
    const isOo = opts.head === "oo";
    const isTcRank = opts.head === "tc_rank";
    const isOoRank = opts.head === "oo_rank" || isTcRank;
    const _ooBe = String(rm.backend || "").trim().toLowerCase();
    const _ooSolver = String(rm.solver || "").trim().toLowerCase();
    const _hasBooster =
      !!rm.booster_b64 ||
      !!(
        rm.booster &&
        typeof rm.booster === "object" &&
        (rm.booster.payload_b64 || rm.booster.format)
      );
    const _schemaLgb = String(rm.schema || "").includes("lgb");
    const _ooCoefs =
      rm.coefficients && typeof rm.coefficients === "object"
        ? rm.coefficients
        : {};
    // 残缺包：有 feature_names、无 β（LGB 落盘空 coefficients）→ 仍按 LGB 表壳，勿退回 |β|%/λ
    const _namesOnlyLgb =
      Array.isArray(rm.feature_names) &&
      rm.feature_names.length > 0 &&
      !Object.keys(_ooCoefs).length;
    const isTc = opts.head === "τc" || opts.head === "tc" || opts.head === "tau";
    // ŷ_oo / ŷ_τc LightGBM：backend/schema/booster；残缺包用 names+空β 兜底
    const isReturnLgb =
      _ooBe === "lightgbm" ||
      _ooBe === "lgb" ||
      _ooSolver === "lightgbm" ||
      _hasBooster ||
      _schemaLgb ||
      _namesOnlyLgb;
    const isTcLgb = isTc && isReturnLgb;
    // 表壳/gain% 列：ŷ_oo 与 ŷ_τc LightGBM 共用（变量名沿用 isOoLgb）
    const isOoLgb = (isOo && isReturnLgb) || isTcLgb;
    // 启用自适应后 return_model 可能是 Ridge；增益文案仅 LambdaMART booster
    const isOoRankRidge =
      isOoRank &&
      (_ooBe === "ridge" || (_ooSolver === "ridge" && !rm.booster_b64));
    // ŷ_oo / ŷ_τc LGB 与 oo_rank LambdaMART 分开，避免 tip/排序误用 rank 分支语义
    const isOoLgbGain = isOoLgb;
    const isOoRankGain = (isOoRank && !isOoRankRidge) || isOoLgbGain;
    // ŷ_oo_rank 画 Ridge 包时并入 LambdaMART gain；ŷ_τ* 画 Ridge 时并入 LightGBM gain
    const isOoDual = isOoRank && isOoRankRidge;
    const isT30 = opts.head === "t30";
    const isT45 = opts.head === "t45";
    const isT60 = opts.head === "t60";
    const isT75 = opts.head === "t75";
    const isT90 = opts.head === "t90";
    const isHorizon = isT30 || isT45 || isT60 || isT75 || isT90;
    const isR = opts.head === "r" || isHorizon;
    const isPath = opts.head === "path";
    const yhatTag = isPath
      ? "ŷ_hl"
      : isOo
        ? "ŷ_oo"
      : isTcRank
        ? "ŷ_τc_rank"
      : isOoRank
        ? "ŷ_oo_rank"
        : isT90
          ? "ŷ_τ90"
          : isT75
            ? "ŷ_τ75"
            : isT60
              ? "ŷ_τ60"
              : isT45
                ? "ŷ_τ45"
                : isT30
                  ? "ŷ_τ30"
              : opts.head === "r" || isTc
                ? "ŷ_τc"
                : "ŷ_*";
    const coefs =
      rm.coefficients && typeof rm.coefficients === "object" ? rm.coefficients : {};
    // μ/σ：优先训练窗 zscore_*；CS-z 包（ŷ_oo / ŷ_τc LGB）用 impute_*（入模 raw 样本矩）
    const means =
      (rm.zscore_means &&
        typeof rm.zscore_means === "object" &&
        Object.keys(rm.zscore_means).length > 0 &&
        rm.zscore_means) ||
      (rm.z_means &&
        typeof rm.z_means === "object" &&
        Object.keys(rm.z_means).length > 0 &&
        rm.z_means) ||
      (rm.impute_means && typeof rm.impute_means === "object" && rm.impute_means) ||
      {};
    const stds =
      (rm.zscore_stds &&
        typeof rm.zscore_stds === "object" &&
        Object.keys(rm.zscore_stds).length > 0 &&
        rm.zscore_stds) ||
      (rm.z_stds &&
        typeof rm.z_stds === "object" &&
        Object.keys(rm.z_stds).length > 0 &&
        rm.z_stds) ||
      (rm.impute_stds && typeof rm.impute_stds === "object" && rm.impute_stds) ||
      {};
    const remOpenExtra = new Set([
      "gap_pct",
      "open_gap",
      "sector_gap_breadth",
      "theme_day",
      "gap_atr",
      "gap_vs_sector",
      "yclose_loc",
    ]);
    const remMinuteExtra = new Set([
      "ret_open_to_tau",
      "ret_prev_to_tau",
      "range_pct",
      "loc_hl",
      "up_extent",
      "down_extent",
      "path_sign",
      "pullback_from_high",
      "bounce_from_low",
      "ret_last_15m",
      "ret_last_5m",
      "ret_last_30m",
      "ret_last_45m",
      "ret_last_60m",
      "ret_last_75m",
      "ret_last_90m",
      "session_elapsed",
      "session_remain",
      "crosses_lunch",
      "crosses_lunch_45",
      "crosses_lunch_60",
      "crosses_lunch_75",
      "crosses_lunch_90",
      "session_vwap_dev",
      "vol_last_30m_vs_avg",
      "vol_last_45m_vs_avg",
      "vol_last_60m_vs_avg",
      "vol_last_75m_vs_avg",
      "vol_last_90m_vs_avg",
      "sector_ret_last_30m",
      "ret_last_30m_vs_sector",
      "sector_ret_last_45m",
      "ret_last_45m_vs_sector",
      "sector_ret_last_60m",
      "ret_last_60m_vs_sector",
      "sector_ret_last_75m",
      "ret_last_75m_vs_sector",
      "sector_ret_last_90m",
      "ret_last_90m_vs_sector",
      "realized_vol",
      "vol_last3_vs_avg",
      "tau_elapsed_min",
      "sector_ret_to_tau",
      "ret_vs_sector",
      "t_hi_frac",
      "t_lo_frac",
      "t_hi_minus_lo",
      "room_to_high",
      "room_to_low",
      "mom_accel_5_15",
      "mom_accel_5_30",
      "vol_down_up",
      "range_efficiency",
      "vp_confirm",
      "vol_up_share",
      "pullback_x_vol",
    ]);
    const histLagExtra = new Set([
      "tau_lag1",
      "tau_ma5",
      "t30_lag1",
      "t30_ma5",
      "t45_lag1",
      "t45_ma5",
      "t60_lag1",
      "t60_ma5",
      "t75_lag1",
      "t75_ma5",
      "t90_lag1",
      "t90_ma5",
      "path_lag1",
      "path_ma5",
      "yest_gap",
      "on_ma5",
    ]);
    const pathExtra = new Set([
      "gap_pct",
      "sector_gap_breadth",
      "theme_day",
      "gap_atr",
      "gap_vs_sector",
      "yclose_loc",
    ]);
    const activeList = Array.isArray(rm.active_features)
      ? rm.active_features.map(String)
      : Array.isArray(rm.feature_names) && rm.feature_names.length
        ? rm.feature_names.map(String)
        : Object.keys(coefs);
    const seenCanon = new Set();
    const canonActive = [];
    for (const raw of activeList) {
      const name = canonLagFeatName(raw);
      if (seenCanon.has(name)) continue;
      seenCanon.add(name);
      canonActive.push(name);
    }
    const featLabels =
      rm.feat_labels && typeof rm.feat_labels === "object" ? rm.feat_labels : null;
    const remBareName = (name) => {
      const n = String(name || "");
      for (const p of ["z_τh_", "z_τc_", "z_oo_"]) {
        if (n.startsWith(p)) return n.slice(p.length);
      }
      return n;
    };
    const remKindForName = (name) => {
      const bare = remBareName(name);
      if (histLagExtra.has(name) || histLagExtra.has(bare)) return "历史";
      if (isPath) {
        if (remMinuteExtra.has(name) || remMinuteExtra.has(bare)) return "分钟";
        if (
          pathExtra.has(name) ||
          pathExtra.has(bare) ||
          remOpenExtra.has(name) ||
          remOpenExtra.has(bare)
        )
          return "开盘";
        return "其它";
      }
      if (
        name.startsWith("raw_ath_") ||
        name.startsWith("raw_atc_") ||
        name.startsWith("raw_aoo_")
      )
        return "衍生";
      if (remMinuteExtra.has(name) || remMinuteExtra.has(bare)) return "分钟";
      if (remOpenExtra.has(name) || remOpenExtra.has(bare)) return "开盘";
      if (name.startsWith("z_τh_") || name.startsWith("z_τc_")) return "开盘";
      return "日线";
    };
    // 双训 / ŷ_oo·ŷ_τc LightGBM：先收 feature_importance → gain%
    const gainByKey = {};
    const fiIn =
      (Array.isArray(opts.feature_importance) && opts.feature_importance) ||
      (Array.isArray(rm.feature_importance) && rm.feature_importance) ||
      null;
    const isDual = isOoDual || (isHorizon && !!fiIn && Object.keys(coefs).length > 0);
    if ((isDual || isOoLgb || (isOoRank && !isOoRankRidge)) && fiIn) {
      for (const g of fiIn) {
        if (!g || typeof g !== "object") continue;
        const k = canonLagFeatName(String(g.key || g.name || "").trim());
        if (!k) continue;
        const share =
          g.share != null && Number.isFinite(Number(g.share))
            ? Number(g.share)
            : g.gain != null && Number.isFinite(Number(g.gain))
              ? Number(g.gain)
              : null;
        if (share == null) continue;
        gainByKey[k] = share <= 1.5 ? share * 100 : share;
      }
    }
    let rows = canonActive
      .map((name) => {
        // ŷ_oo / ŷ_τc LightGBM：无 β，用 gain% 作主列；无 gain 仍留行（空单元格）
        // LambdaMART：无 β 时同样走 gain%（勿因空 coefficients 整表空白）
        if (isOoLgb || (isOoRank && !isOoRankRidge && !Object.keys(coefs).length)) {
          const gShare = gainByKey[name];
          const hasGain = gShare > 0;
          const share01 = hasGain ? gShare / 100 : 0;
          return {
            name,
            label: remFactorDisplayLabel(name, featLabels),
            ols: hasGain ? share01 : null,
            abs: hasGain ? Math.abs(share01) : 0,
            kind: remKindForName(name),
            mu: pickNamedNum(means, name),
            sd: pickNamedNum(stds, name),
            scanHot: false,
            gainShare: hasGain ? gShare : null,
          };
        }
        const ols = pickNamedNum(coefs, name);
        if (ols == null) return null;
        const mu = pickNamedNum(means, name);
        const sd = pickNamedNum(stds, name);
        return {
          name,
          label: remFactorDisplayLabel(name, featLabels),
          ols,
          abs: Math.abs(ols),
          kind: remKindForName(name),
          mu,
          sd,
          scanHot: Math.abs(ols) >= 0.05,
        };
      })
      .filter(Boolean);
    const absSum = rows.reduce((s, r) => s + r.abs, 0) || 1;
    const maxAbs = Math.max(...rows.map((r) => r.abs), 1e-9);
    const hasOoGain = isDual && Object.keys(gainByKey).length > 0;
    // Ridge 滤掉的恒等对（SUMP/SUMN 等）仍可能有树/LambdaMART gain：补行，β 空缺
    if (hasOoGain) {
      const have = new Set(rows.map((r) => r.name));
      for (const [k, gShare0] of Object.entries(gainByKey)) {
        if (have.has(k) || !(gShare0 > 0)) continue;
        rows.push({
          name: k,
          label: remFactorDisplayLabel(k, featLabels),
          ols: null,
          abs: 0,
          kind: remKindForName(k),
          mu: pickNamedNum(means, k),
          sd: pickNamedNum(stds, k),
          scanHot: false,
          gainOnly: true,
          gainShare: gShare0,
        });
        have.add(k);
      }
    }
    const pickGain = (name) => {
      if (gainByKey[name] != null) return gainByKey[name];
      const bare = remBareName(name);
      if (bare && bare !== name && gainByKey[bare] != null) return gainByKey[bare];
      return isHorizon ? 0 : null;
    };
    rows = rows
      .map((r) => ({
        ...r,
        share: (r.abs / absSum) * 100,
        gainShare: isOoLgb
          ? r.gainShare
          : hasOoGain
            ? r.gainShare != null
              ? r.gainShare
              : pickGain(r.name)
            : null,
      }))
      .sort((a, b) =>
        isOoLgb
          ? (b.gainShare || 0) - (a.gainShare || 0) ||
            String(a.name).localeCompare(String(b.name))
          : b.abs - a.abs || (b.gainShare || 0) - (a.gainShare || 0)
      )
      .map((r, i) => ({ ...r, rank: i + 1 }));
    if (!rows.length) {
      return `<p class="sub">暂无 ${yhatTag} 入模因子</p>`;
    }
    const ooLgbMissingGain =
      isOoLgb && !Object.keys(gainByKey).length
        ? `<p class="sub">缺少 feature_importance（gain%）；请重新拟合后再看因子条。下方 OOS 仍可读。</p>`
        : "";

    const intercept =
      rm.intercept != null && Number.isFinite(Number(rm.intercept))
        ? Number(rm.intercept)
        : null;
    const n =
      rm.sample_count != null
        ? rm.sample_count
        : rm.n_obs != null
          ? rm.n_obs
          : null;
    const r2 =
      rm.r_squared != null && Number.isFinite(Number(rm.r_squared))
        ? Number(rm.r_squared)
        : null;
    const lamRaw =
      rm.l2 != null
        ? rm.l2
        : rm.lambda_l2 != null
          ? rm.lambda_l2
          : rm.ridge_lambda;
    const lam =
      lamRaw != null && Number.isFinite(Number(lamRaw)) ? Number(lamRaw) : null;
    const ySpecObj = rm.y_spec && typeof rm.y_spec === "object" ? rm.y_spec : {};
    const ySpecRaw =
      ySpecObj.formula ||
      (isPath
        ? "extreme_order(low,high)"
        : isTcRank
          ? "rank(price[τ]->close[T])"
          : opts.head === "oo_rank"
            ? "rank(open[T]->open[T+1])"
        : isOo
          ? "open[T+1]/open[T]-1"
          : isT90
            ? "mean(price[τ+85m],price[τ+90m],price[τ+95m])/price[τ]-1"
            : isT75
              ? "mean(price[τ+70m],price[τ+75m],price[τ+80m])/price[τ]-1"
              : isT60
                ? "mean(price[τ+55m],price[τ+60m],price[τ+65m])/price[τ]-1"
                : isT45
                  ? "mean(price[τ+40m],price[τ+45m],price[τ+50m])/price[τ]-1"
                  : isT30
                    ? "mean(price[τ+25m],price[τ+30m],price[τ+35m])/price[τ]-1"
                : opts.head === "r"
                  ? "price[τ]/close[T]-1"
                  : isTc
                    ? "close[T]/price[τ]-1"
                    : "close[T]/open[T]-1");
    const ySpecProbRaw =
      isHorizon && (ySpecObj.unit === "prob" || String(rm.head_kind || "") === "prob")
        ? ySpecObj.label ||
          (String(ySpecRaw).trim().startsWith("I(")
            ? ySpecRaw
            : `I((${String(ySpecRaw).split("·")[0].trim() || ySpecRaw})>0)`)
        : ySpecRaw;
    const ySpec = compactYSpecFormula(ySpecProbRaw, ySpecObj).replace(
      /\s*\|\s*watching_day\s*/g,
      ""
    );
    const ySpecClocks = _tauClocksFromYSpec(ySpecRaw, ySpecObj);
    const oosAll = opts.oos && typeof opts.oos === "object" ? opts.oos : {};
    // 执行视图不挂 OOS / Gate KPI（禁止用全样本或研究 OOS 冒充执行指标）
    const oos = showOos ? oosAll : {};
    const useProbKpis =
      isHorizon &&
      ((oos.auc != null && Number.isFinite(Number(oos.auc))) ||
        ySpecObj.unit === "prob" ||
        String(rm.head_kind || "") === "prob");
    const openN = rows.filter((r) => r.kind === "开盘" || r.kind === "路径").length;
    const minuteN = rows.filter((r) => r.kind === "分钟").length;
    const histN = rows.filter((r) => r.kind === "历史").length;
    const derivedN = rows.filter((r) => r.kind === "衍生").length;
    const extraList = [
      ...new Set(
        (Array.isArray(rm.extra_features) ? rm.extra_features : [])
          .map((k) => canonLagFeatName(k))
          .filter(Boolean)
      ),
    ];
    const activeSet = new Set(canonActive);
    const omittedFromExtra = extraList.filter((k) => !activeSet.has(k));
    const exclKeys = Object.keys(rm.exclusion_reasons || {});
    const exclN = new Set([...exclKeys, ...omittedFromExtra]).size;
    const omitTip = omittedFromExtra.length
      ? `未入模：${omittedFromExtra.join("、")}`
      : exclN > 0
        ? "未入模因子已隐藏"
        : "";
    const posN = rows.filter((r) => r.ols >= 0).length;
    const negN = rows.length - posN;
    const ySpecTip =
      `${yhatTag} 训练标签 · ${ySpec}` +
      (ySpecClocks.length >= 2
        ? /5m τ/.test(ySpec)
          ? ` · ${ySpecClocks.length} 钟`
          : ` · ${ySpecClocks.length} 钟每5分 ${ySpecClocks[0]}–${ySpecClocks[ySpecClocks.length - 1]}`
        : "");

    const kpi = (label, value, tip, opts = {}) => {
      let tone = "";
      if (opts.signed) {
        const n = Number(opts.raw != null ? opts.raw : value);
        if (Number.isFinite(n) && n !== 0) tone = n > 0 ? "up" : "down";
      }
      return (
        `<span class="quant-rem-coef-kpi" title="${esc(tip || String(value) || label)}">` +
        `<span class="quant-rem-coef-kpi-k">${esc(label)}</span>` +
        `<span class="quant-rem-coef-kpi-v${tone ? ` ${tone}` : ""}">${esc(String(value))}</span>` +
        `</span>`
      );
    };

    const nFmt =
      n != null && Number.isFinite(Number(n))
        ? Number(n).toLocaleString("en-US")
        : null;
    const interceptTip = isHorizon
        ? "无因子时的 p_up = sigmoid(logistic 截距)。研究/执行同 β（Holdout 前训；执行=研究槽晋级）。"
        : isR
          ? "截距：Holdout 前训 β。研究/执行同系数，仅槽位版本不同；live 默认读执行槽。"
          : "模型截距（%）";
    const fmtLogitAsP = (z) => {
      const p = 1 / (1 + Math.exp(-Number(z)));
      return Number.isFinite(p) ? `${(p * 100).toFixed(1)}%` : "—";
    };
    const nTip = oos.holdout_trading_days != null
      ? "Holdout 前训入模行（研究/执行同 β；执行由研究槽晋级）"
      : "入模行数；OOS 训/测 n 见同区 Holdout KPI";
    const oosIcTip = oos.holdout_trading_days != null
        ? `Holdout ${oos.holdout_trading_days} 日拼样本 Pearson（旧口径）`
        : "拼样本 Pearson（旧口径）";
    const csIcTip = "对齐 Qlib IC：每日截面 Pearson 再对日平均";
    const csRankTip = "对齐 Qlib Rank IC：每日截面 Spearman 再对日平均";

    // 样本 n / Holdout / 训·测：ŷ_oo / ŷ_τc / rank 挂因子表 KPI；ŷ_τ* 仍走对照板
    const sampleKpis =
      isHorizon
        ? ""
        : (nFmt != null ? kpi("样本 n", nFmt, nTip) : "") +
          (oos.holdout_trading_days != null &&
          Number.isFinite(Number(oos.holdout_trading_days))
            ? kpi(
                "Holdout",
                `${Number(oos.holdout_trading_days)}日`,
                "近 N 个交易日不进训练（Holdout）"
              )
            : "") +
          (oos.n_train != null && Number.isFinite(Number(oos.n_train))
            ? kpi(
                "训 n",
                Number(oos.n_train).toLocaleString("en-US"),
                "Holdout 前训练集"
              )
            : "") +
          (oos.n_test != null && Number.isFinite(Number(oos.n_test))
            ? kpi(
                "测 n",
                Number(oos.n_test).toLocaleString("en-US"),
                "Holdout 样本外"
              )
            : "");
    const sampleRow = sampleKpis
      ? `<div class="quant-rem-coef-sample" role="group" aria-label="样本与 Holdout">` +
        sampleKpis +
        `</div>`
      : "";

    const rankYKey =
      oos.y_key ||
      (isTcRank ? "topk_mean_y_tc" : "topk_mean_y_oo");
    const rankYLabel = oos.y_label || (isTcRank ? "TopK y_τc%" : "TopK y_oo%");
    const rankMetrics = isOoRank
      ? `<div class="quant-rem-coef-spec-metrics" role="group" aria-label="${esc(
          isTcRank ? "τc_rank 模型摘要" : "oo_rank 模型摘要"
        )}">` +
        (oos.gate_lift != null && Number.isFinite(Number(oos.gate_lift))
          ? kpi("Gate lift", Number(oos.gate_lift).toFixed(3), "Holdout 日 Gate 相对全日 lift（winsor 均值）", {
              signed: true,
              raw: oos.gate_lift,
            })
          : "") +
        (oos.gate_mean_y != null && Number.isFinite(Number(oos.gate_mean_y))
          ? kpi("Gate y%", Number(oos.gate_mean_y).toFixed(3), "Holdout Gate 等权标签均值", {
              signed: true,
              raw: oos.gate_mean_y,
            })
          : "") +
        (oos.ndcg_at_k != null && Number.isFinite(Number(oos.ndcg_at_k))
          ? kpi("NDCG", Number(oos.ndcg_at_k).toFixed(3), "Holdout NDCG@K")
          : "") +
        (oos[rankYKey] != null && Number.isFinite(Number(oos[rankYKey]))
          ? kpi(rankYLabel, Number(oos[rankYKey]).toFixed(3), "Holdout TopK 等权标签均值", {
              signed: true,
              raw: oos[rankYKey],
            })
          : "") +
        (oos.spearman != null && Number.isFinite(Number(oos.spearman))
          ? kpi("Rank IC", Number(oos.spearman).toFixed(3), "日截面 Spearman 均值", {
              signed: true,
              raw: oos.spearman,
            })
          : "") +
        (oos.cs_ic != null && Number.isFinite(Number(oos.cs_ic))
          ? kpi("IC", Number(oos.cs_ic).toFixed(3), csIcTip, {
              signed: true,
              raw: oos.cs_ic,
            })
          : "") +
        (oos.cs_icir != null && Number.isFinite(Number(oos.cs_icir))
          ? kpi("ICIR", Number(oos.cs_icir).toFixed(3), "日频 IC 均值/标准差", {
              signed: true,
              raw: oos.cs_icir,
            })
          : "") +
        // 入模/特征/省略属模型结构，研究|执行都显示（不跟 Holdout OOS）
        kpi(
          "入模",
          `${rows.length}`,
          `开盘 ${openN} · 分钟 ${minuteN} · 历史 ${histN}`
        ) +
        (Array.isArray(rm.feature_names) && rm.feature_names.length
          ? kpi("特征", String(rm.feature_names.length), "入模列数")
          : "") +
        (exclN > 0 ? kpi("省略", exclN, omitTip) : "") +
        `</div>`
      : "";

    // ŷ_τ*：基率·λ·AUC·入模等 KPI 下掉（对照在上方 OOS 板）
    // rank：单头 Gate KPI + 入模结构；ŷ_oo / ŷ_τc LightGBM：Holdout OOS（无截距/R²/λ/β±）
    const ooOosKpis =
      (oos.cs_ic != null && Number.isFinite(Number(oos.cs_ic))
        ? kpi("IC", Number(oos.cs_ic).toFixed(3), csIcTip, {
            signed: true,
            raw: oos.cs_ic,
          })
        : "") +
      (oos.cs_rank_ic != null && Number.isFinite(Number(oos.cs_rank_ic))
        ? kpi("Rank IC", Number(oos.cs_rank_ic).toFixed(3), csRankTip, {
            signed: true,
            raw: oos.cs_rank_ic,
          })
        : oos.spearman != null && Number.isFinite(Number(oos.spearman))
          ? kpi("Rank IC", Number(oos.spearman).toFixed(3), "日截面 Spearman 均值", {
              signed: true,
              raw: oos.spearman,
            })
          : "") +
      (oos.cs_icir != null && Number.isFinite(Number(oos.cs_icir))
        ? kpi("ICIR", Number(oos.cs_icir).toFixed(3), "日频 IC 均值/标准差", {
            signed: true,
            raw: oos.cs_icir,
          })
        : "") +
      (oos.cs_top_mean_y != null && Number.isFinite(Number(oos.cs_top_mean_y))
        ? kpi(
            "Top10% y",
            Number(oos.cs_top_mean_y).toFixed(3),
            oos.cs_proxy_note ||
              "Holdout 日截面 ŷ 头部 10% 实现收益均值；贴近组合选股",
            { signed: true, raw: oos.cs_top_mean_y }
          )
        : "") +
      (oos.cs_ls_mean_y != null && Number.isFinite(Number(oos.cs_ls_mean_y))
        ? kpi(
            "LS y",
            Number(oos.cs_ls_mean_y).toFixed(3),
            "Holdout 日截面 ŷ 头−尾 10% 实现收益；组合多空代理",
            { signed: true, raw: oos.cs_ls_mean_y }
          )
        : "") +
      (oos.cs_top_gt0_ratio != null && Number.isFinite(Number(oos.cs_top_gt0_ratio))
        ? kpi(
            "Top>0日",
            `${(Number(oos.cs_top_gt0_ratio) * 100).toFixed(0)}%`,
            "头部 10% 日均收益 > 0 的 Holdout 日占比"
          )
        : "") +
      // 已有日频 IC 时不再叠拼样 IC（ŷ_oo LGB 主看 cs_ic）
      (!isOoLgb && oos.ic != null && Number.isFinite(Number(oos.ic))
        ? kpi(
            oos.cs_ic != null ? "拼样IC" : "OOS IC",
            Number(oos.ic).toFixed(3),
            oosIcTip,
            { signed: true, raw: oos.ic }
          )
        : !isOoLgb
          ? ""
          : oos.cs_ic == null && oos.ic != null && Number.isFinite(Number(oos.ic))
            ? kpi("OOS IC", Number(oos.ic).toFixed(3), oosIcTip, {
                signed: true,
                raw: oos.ic,
              })
            : "") +
      (oos.sign_hit_rate != null && Number.isFinite(Number(oos.sign_hit_rate))
        ? kpi(
            "命中",
            `${(Number(oos.sign_hit_rate) * 100).toFixed(1)}%`,
            "样本外方向命中率"
          )
        : oos.sign_hit != null && Number.isFinite(Number(oos.sign_hit))
          ? kpi(
              "命中",
              `${(Number(oos.sign_hit) * 100).toFixed(1)}%`,
              "样本外方向命中率"
            )
          : "");
    const ooLgbMetrics = isOoLgb
      ? `<div class="quant-rem-coef-spec-metrics" role="group" aria-label="ŷ_oo 摘要">` +
        ooOosKpis +
        kpi(
          "入模",
          `${rows.length}`,
          `开盘 ${openN} · 分钟 ${minuteN} · 历史 ${histN}`
        ) +
        (Array.isArray(rm.feature_names) && rm.feature_names.length
          ? kpi("特征", String(rm.feature_names.length), "入模列数")
          : "") +
        (exclN > 0 ? kpi("省略", exclN, omitTip) : "") +
        `</div>`
      : "";
    const metrics = isHorizon
      ? ""
      : isOoRank
        ? rankMetrics
      : isOoLgb
        ? ooLgbMetrics
      : `<div class="quant-rem-coef-spec-metrics" role="group" aria-label="${esc(
        isPath
          ? "path 模型摘要"
          : isOo
            ? "oo 模型摘要"
              : isT90
                ? "t90 模型摘要"
                : isT75
                  ? "t75 模型摘要"
                  : isT60
                    ? "t60 模型摘要"
                    : isT45
                      ? "t45 模型摘要"
                      : isT30
                        ? "t30 模型摘要"
                        : isR
                          ? "r 模型摘要"
                          : "τ 模型摘要"
      )}">` +
      (intercept != null
        ? kpi(
            useProbKpis ? "基率" : "截距",
            useProbKpis ? fmtLogitAsP(intercept) : intercept.toFixed(3),
            interceptTip
          )
        : "") +
      (!useProbKpis && r2 != null
        ? kpi("R²", r2.toFixed(3), "全面板样本内拟合优度，非 OOS")
        : "") +
      (lam != null
        ? kpi(
            "λ",
            lam,
            useProbKpis
              ? "logistic Ridge L2（只罚斜率）"
              : "Ridge 收缩"
          )
        : "") +
      (useProbKpis && oos.auc != null && Number.isFinite(Number(oos.auc))
        ? kpi("AUC", Number(oos.auc).toFixed(3), "Holdout ROC-AUC；随机≈0.50，promote≥0.52")
        : "") +
      (useProbKpis &&
      ((oos.acc_at_50 != null && Number.isFinite(Number(oos.acc_at_50))) ||
        (oos.hit_rate != null && Number.isFinite(Number(oos.hit_rate))))
        ? kpi(
            "Acc@0.5",
            `${(Number(oos.acc_at_50 != null ? oos.acc_at_50 : oos.hit_rate) * 100).toFixed(1)}%`,
            "Acc@0.5：I(p_up≥0.5) 与 I(窗相对收益>0) 同号；与做 T 投票中点同口径"
          )
        : "") +
      (useProbKpis &&
      oos.precision_at_50 != null &&
      Number.isFinite(Number(oos.precision_at_50))
        ? kpi(
            "Prec@0.5",
            `${(Number(oos.precision_at_50) * 100).toFixed(1)}%`,
            "Precision@0.5：报涨(p≥0.5)里真涨占比"
          )
        : "") +
      (useProbKpis &&
      oos.recall_at_50 != null &&
      Number.isFinite(Number(oos.recall_at_50))
        ? kpi(
            "Rec@0.5",
            `${(Number(oos.recall_at_50) * 100).toFixed(1)}%`,
            "Recall@0.5：真涨里被报涨占比；p 整体偏低时接近 0"
          )
        : "") +
      (useProbKpis &&
      oos.pred_up_rate != null &&
      Number.isFinite(Number(oos.pred_up_rate))
        ? kpi(
            "Pred≥0.5",
            `${(Number(oos.pred_up_rate) * 100).toFixed(1)}%`,
            "p_up≥0.5 占比；远低于基率说明概率压在中点下"
          )
        : "") +
      (useProbKpis && oos.brier != null && Number.isFinite(Number(oos.brier))
        ? kpi("Brier", Number(oos.brier).toFixed(3), "越小越好；0.25≈瞎猜")
        : "") +
      (!useProbKpis && oos.cs_ic != null && Number.isFinite(Number(oos.cs_ic))
        ? kpi("IC", Number(oos.cs_ic).toFixed(3), csIcTip, {
            signed: true,
            raw: oos.cs_ic,
          })
        : "") +
      (!useProbKpis && oos.cs_rank_ic != null && Number.isFinite(Number(oos.cs_rank_ic))
        ? kpi("Rank IC", Number(oos.cs_rank_ic).toFixed(3), csRankTip, {
            signed: true,
            raw: oos.cs_rank_ic,
          })
        : "") +
      (!useProbKpis && oos.cs_icir != null && Number.isFinite(Number(oos.cs_icir))
        ? kpi("ICIR", Number(oos.cs_icir).toFixed(3), "日频 IC 均值/标准差", {
            signed: true,
            raw: oos.cs_icir,
          })
        : "") +
      (!useProbKpis &&
      oos.cs_top_mean_y != null &&
      Number.isFinite(Number(oos.cs_top_mean_y))
        ? kpi(
            "Top10% y",
            Number(oos.cs_top_mean_y).toFixed(3),
            oos.cs_proxy_note ||
              "Holdout 日截面 ŷ 头部 10% 实现收益均值；贴近组合选股，IC↑而此项≤0 时常对应回测变差",
            { signed: true, raw: oos.cs_top_mean_y }
          )
        : "") +
      (!useProbKpis &&
      oos.cs_ls_mean_y != null &&
      Number.isFinite(Number(oos.cs_ls_mean_y))
        ? kpi(
            "LS y",
            Number(oos.cs_ls_mean_y).toFixed(3),
            "Holdout 日截面 ŷ 头−尾 10% 实现收益；组合多空代理",
            { signed: true, raw: oos.cs_ls_mean_y }
          )
        : "") +
      (!useProbKpis &&
      oos.cs_top_gt0_ratio != null &&
      Number.isFinite(Number(oos.cs_top_gt0_ratio))
        ? kpi(
            "Top>0日",
            `${(Number(oos.cs_top_gt0_ratio) * 100).toFixed(0)}%`,
            "头部 10% 日均收益 > 0 的 Holdout 日占比"
          )
        : "") +
      (!useProbKpis && oos.ic != null && Number.isFinite(Number(oos.ic))
        ? kpi(
            oos.cs_ic != null ? "拼样IC" : "OOS IC",
            Number(oos.ic).toFixed(3),
            oosIcTip,
            { signed: true, raw: oos.ic }
          )
        : "") +
      (!useProbKpis && oos.sign_hit_rate != null && Number.isFinite(Number(oos.sign_hit_rate))
        ? kpi(
            "命中",
            `${(Number(oos.sign_hit_rate) * 100).toFixed(1)}%`,
            "样本外方向命中率"
          )
        : !useProbKpis && oos.sign_hit != null && Number.isFinite(Number(oos.sign_hit))
          ? kpi(
              "命中",
              `${(Number(oos.sign_hit) * 100).toFixed(1)}%`,
              "样本外方向命中率"
            )
          : !useProbKpis && oos.median_hit != null && Number.isFinite(Number(oos.median_hit))
            ? kpi(
                "中位命中",
                `${(Number(oos.median_hit) * 100).toFixed(1)}%`,
                "ŷ 与 y 是否同在中位以上；≈50% 即无排序信息"
              )
            : "") +
      kpi(
        "入模",
        `${rows.length}`,
        isPath
          ? `开盘 ${openN} · 分钟 ${minuteN} · 历史 ${histN}`
          : isHorizon
              ? `开盘 ${openN} · 分钟 ${minuteN} · 历史 ${histN} · 衍生 ${derivedN}`
              : `开盘 ${openN} · 分钟 ${minuteN} · 历史 ${histN}`
      ) +
      kpi("β±", `${posN}/${negN}`, "正系数 / 负系数个数") +
      (exclN > 0 ? kpi("省略", exclN, omitTip) : "") +
      `</div>`;

    const byTau = oos.by_tau && typeof oos.by_tau === "object" ? oos.by_tau : null;
    const byTauKeys = byTau
      ? Object.keys(byTau).filter((k) => byTau[k] && Number(byTau[k].n) > 0)
      : [];
    const byTauTip = isHorizon
      ? "p_up>0.5 与 τ 后相对窗收益（减同日同钟池中位）同号；标签不含开→τ，晚钟不会被已实现路径垫高"
      : isPath
      ? "极值序标签下 τ 越晚特征更贴标签，命中易虚高；优先分档对照，live 仍用决策钟"
      : "τ→close 标签不含开→τ，晚钟 hit 不会被已实现路径机械垫高；人审看各档 IC，勿把 by_tau hit 曲线当越好";
    const byTauHit = (t) => {
      const b = (byTau && byTau[t]) || {};
      return b.sign_hit != null && Number.isFinite(Number(b.sign_hit))
        ? Number(b.sign_hit)
        : null;
    };
    const byTauChip = (t) => {
      const b = (byTau && byTau[t]) || {};
      const hitN = byTauHit(t);
      const hit = hitN != null
          ? `${(hitN * 100).toFixed(0)}%`
          : "—";
      const ic =
        b.ic != null && Number.isFinite(Number(b.ic))
          ? Number(b.ic).toFixed(2)
          : "—";
      const live = t === "10:00";
      return (
        `<span class="quant-rem-coef-spec-tick${
          live ? " is-live" : ""
        }" title="${esc(`${t} · n=${b.n ?? "—"} · hit=${hit} · IC=${ic}${live ? " · 调仓截钟" : ""}`)}">` +
        `<span class="quant-rem-coef-spec-tick-k">${esc(t)}</span>` +
        `<span class="quant-rem-coef-spec-tick-v">${esc(hit)}</span>` +
        `</span>`
      );
    };
    const byTauKeysSorted = [...byTauKeys].sort();
    const byTauFullTip =
      byTauTip +
      (byTauKeysSorted.length
        ? " · " +
          byTauKeysSorted
            .map((t) => {
              const h = byTauHit(t);
              if (h == null) return `${t} —`;
              return `${t} ${(h * 100).toFixed(0)}%`;
            })
            .join(" · ")
        : "");
    const firstHit = byTauHit(byTauKeysSorted[0]);
    const lastHit = byTauHit(byTauKeysSorted[byTauKeysSorted.length - 1]);
    const spanLbl =
      firstHit != null && lastHit != null
          ? `${(firstHit * 100).toFixed(0)}→${(lastHit * 100).toFixed(0)}%`
        : "";
    const anchorKeys =
      byTauKeysSorted.length > 5
        ? pickTauAnchorKeys(byTauKeysSorted)
        : byTauKeysSorted;
    const spark =
      byTauKeysSorted.length >= 2
        ? tauHitSparkline(byTauKeysSorted, byTau, anchorKeys)
        : "";
    const yDot = ySpec.indexOf("·");
    const yBase = (yDot >= 0 ? ySpec.slice(0, yDot) : ySpec).trim();
    const yGrid = yDot >= 0 ? ySpec.slice(yDot + 1).trim() : "";
    const specTau =
      byTauKeys.length > 1
        ? `<div class="quant-rem-coef-spec-tau" title="${esc(byTauFullTip)}">` +
          `<span class="quant-rem-coef-spec-k">OOS · τ</span>` +
          spark +
          (spanLbl
            ? `<span class="quant-rem-coef-spec-span">${esc(spanLbl)}</span>`
            : "") +
          `<span class="quant-rem-coef-spec-anchors">${anchorKeys
            .map(byTauChip)
            .join("")}</span>` +
          `</div>`
        : "";
    // 与 ŷ_oo / ŷ_τc 同壳：rank 也挂 y 定义公式（+ Gate KPI）
    const specY =
      `<div class="quant-rem-coef-spec-y" title="${esc(ySpecTip)}">` +
      `<span class="quant-rem-coef-spec-k">y</span>` +
      `<span class="quant-rem-coef-spec-f">${esc(yBase)}</span>` +
      (yGrid ? `<span class="quant-rem-coef-spec-grid">${esc(yGrid)}</span>` : "") +
      `</div>`;
    const specRow =
      !specY && !specTau && !metrics
        ? ""
        : `<div class="quant-rem-coef-spec" role="group" aria-label="${esc(
            `${yhatTag} 标签与 OOS`
          )}">` +
          specY +
          specTau +
          metrics +
          `</div>`;

    // 双训图例按行内实际类型（对齐 v2 ŷ_oo / ŷ_τc）
    const kindLegendBits = isDual
      ? [...new Set(rows.map((r) => r.kind).filter(Boolean))]
          .sort()
          .map((k) => {
            const cls =
              k === "开盘" || k === "路径"
                ? "is-open"
                : k === "分钟"
                  ? "is-minute"
                  : k === "衍生"
                    ? "is-derived"
                    : "is-eod";
            return `<span class="quant-rem-leg ${cls}">${esc(k)}</span>`;
          })
          .join("")
      : isPath
        ? `<span class="quant-rem-leg is-open">开盘</span>` +
          `<span class="quant-rem-leg is-minute">分钟</span>` +
          `<span class="quant-rem-leg is-eod">历史</span>`
          : `<span class="quant-rem-leg is-open">开盘</span>` +
            `<span class="quant-rem-leg is-minute">分钟</span>` +
            `<span class="quant-rem-leg is-eod">历史</span>` +
            (isHorizon
              ? `<span class="quant-rem-leg is-derived">衍生</span>`
              : "");
    const headLegend =
      `<div class="quant-rem-coef-legend" aria-hidden="true">` +
      (isOoRankGain
        ? ""
        : `<span class="quant-rem-leg is-pos">正β</span>` +
          `<span class="quant-rem-leg is-neg">负β</span>`) +
      kindLegendBits +
      `</div>`;

    const signedBarCell = (val, scaleMax, tip) => {
      if (val == null || !Number.isFinite(Number(val))) return fmtEmptyCell();
      const n = Number(val);
      const pos = n >= 0;
      const half = Math.max(6, (Math.abs(n) / scaleMax) * 50);
      return (
        `<div class="quant-rem-beta-cell" title="${esc(tip)}">` +
        `<div class="quant-rem-beta-track is-bipolar" aria-hidden="true">` +
        `<span class="quant-rem-coef-bar-zero"></span>` +
        `<div class="quant-rem-coef-bar-fill ${pos ? "is-pos" : "is-neg"}" style="${
          pos
            ? `left:50%;width:${half.toFixed(1)}%`
            : `right:50%;width:${half.toFixed(1)}%`
        }"></div>` +
        `</div>` +
        `<span class="quant-rem-beta-num ${pos ? "is-pos" : "is-neg"}">${
          pos ? "+" : ""
        }${n.toFixed(3)}</span>` +
        `</div>`
      );
    };

    const betaCell = (r) => {
      if (isOoLgb && !(r.gainShare > 0)) {
        return fmtEmptyCell("无 gain");
      }
      if (r.ols == null || !Number.isFinite(Number(r.ols))) {
        return fmtEmptyCell(
          r.gainOnly
            ? "Ridge 未入模（恒等份额对已滤）；左侧 gain% 为 LambdaMART/树贡献"
            : isOoLgb
              ? "无 gain"
              : "无 β"
        );
      }
      // LambdaMART / ŷ_oo LGB：份额作百分数条
      if (isOoRankGain) {
        const raw = Number(r.ols);
        const pct =
          Math.abs(raw) <= 1.5 ? Math.abs(raw) * 100 : Math.abs(raw);
        if (!(pct > 0)) return fmtEmptyCell("无 gain");
        const w = Math.max(2, Math.min(100, (pct / (maxAbs <= 1.5 ? maxAbs * 100 : maxAbs)) * 100));
        return (
          `<div class="quant-rem-share-cell" title="${esc(
            `gain=${pct.toFixed(2)}%：${
              isOoLgb ? "LightGBM" : "LambdaMART"
            } 分裂增益份额（全特征归一化 Σ≈100%；与 tip gain% 同口径）`
          )}">` +
          `<div class="quant-rem-share-track" aria-hidden="true">` +
          `<div class="quant-rem-share-fill is-gain" style="width:${w.toFixed(1)}%"></div>` +
          `</div>` +
          `<span class="quant-rem-share-num">${fmtGainPct(pct)}%</span>` +
          `</div>`
        );
      }
      const tip = isHorizon
        ? `β=${r.ols.toFixed(4)}：因子高 1σ → logit ${r.ols >= 0 ? "+" : ""}${r.ols.toFixed(3)}（p_up 随之升降）`
        : `β=${r.ols.toFixed(4)}：因子高 1σ → ${yhatTag} 约 ${r.ols >= 0 ? "+" : ""}${r.ols.toFixed(3)}pp`;
      return signedBarCell(r.ols, maxAbs, tip);
    };

    const shareCell = (r) => {
      const w = Math.max(2, Math.min(100, r.share));
      return (
        `<div class="quant-rem-share-cell" title="${esc(
          `${isOoRankGain ? "gain 份额" : "|β|占比"} ${r.share.toFixed(1)}%`
        )}">` +
        `<div class="quant-rem-share-track" aria-hidden="true">` +
        `<div class="quant-rem-share-fill" style="width:${w.toFixed(1)}%"></div>` +
        `</div>` +
        `<span class="quant-rem-share-num">${r.share.toFixed(1)}%</span>` +
        `</div>`
      );
    };

    const fmtGainPct = (pct) =>
      pct < 1 ? pct.toFixed(2) : pct < 10 ? pct.toFixed(1) : pct.toFixed(0);

    /** 量纲过大用科学计数（对齐 v2 ŷ_oo） */
    const fmtMuSd = (v) => {
      const n = Number(v);
      if (!Number.isFinite(n)) return null;
      const a = Math.abs(n);
      if (a >= 1e6 || (a > 0 && a < 1e-3)) return n.toExponential(2);
      if (a >= 1000) return n.toFixed(0);
      if (a >= 100) return n.toFixed(1);
      return n.toFixed(2);
    };

    /** 入模 canon 键（z_* / raw_*）主列显示英文键；中文只进 tip */
    const remShowsEnglishKey = (name) => {
      const n = String(name || "");
      return (
        n.startsWith("z_τh_") ||
        n.startsWith("z_τc_") ||
        n.startsWith("z_oo_") ||
        n.startsWith("raw_ath_") ||
        n.startsWith("raw_atc_") ||
        n.startsWith("raw_aoo_")
      );
    };

    const remFactorFallbackTip = (r) => {
      const nm = String(r.name || "");
      const zh = remFactorDisplayLabel(nm, featLabels);
      const engPrimary = remShowsEnglishKey(nm);
      // 主列已是英文键时 tip 用中文；否则 tip 用中文并挂英文键
      const shown = engPrimary
        ? zh && zh !== nm
          ? zh
          : nm || "因子"
        : r.kind === "历史" && zh && zh !== nm
          ? zh
          : r.label || nm || "因子";
      const key = engPrimary
        ? ""
        : nm && shown !== nm
          ? `（${nm}）`
          : "";
      if (isOoLgb) {
        if (r.kind === "分钟") {
          return `${shown}${key}：≤τ 的 5m 路径摘要。gain% 为 LightGBM 分裂贡献份额。`;
        }
        if (r.kind === "开盘") {
          return `${shown}${key}：开盘/截面特征。gain% 为 LightGBM 分裂贡献份额。`;
        }
        if (r.kind === "历史") {
          return `${shown}${key}：PIT 历史真实标签（不含当日）。gain% 为 LightGBM 分裂贡献份额。`;
        }
        return isTcLgb
          ? `${shown}${key}：开锚 alpha_tc（raw_atc_* · ≤T−1 + 今开/τ）。gain 为 LightGBM 分裂贡献份额。`
          : `${shown}${key}：开锚 alpha_oo（raw_aoo_* · ≤T−1 + 今开）。gain 为 LightGBM 分裂贡献份额。`;
      }
      if (r.kind === "分钟") {
        return `${shown}${key}：≤τ 的 5m 路径摘要。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (r.kind === "开盘") {
        return `${shown}${key}：开盘/截面特征。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (r.kind === "历史") {
        return `${shown}${key}：PIT 历史真实标签（不含当日）。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (isOoRank) {
        return `${shown}${key}：开锚 alpha_oo（raw_aoo_* · ≤T−1 + 今开）。gain 为 LambdaMART 分裂贡献份额；β 为同窗 Ridge。`;
      }
      if (nm.startsWith("z_τh_")) {
        return `${shown}${key}：ŷ_τ* Z（z_τh_* · 开盘/截面 + 非 OC 分钟 + τ lag）。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (nm.startsWith("raw_ath_")) {
        return `${shown}${key}：τ 窗 alpha_τh（raw_ath_* · ≤T−1 + price[τ]；轻量 GAP/YK + 短窗升格）。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (nm.startsWith("raw_atc_")) {
        return `${shown}${key}：τ 锚 alpha_tc（raw_atc_* · ≤T−1 + price[τ]）。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      if (nm.startsWith("raw_aoo_")) {
        return `${shown}${key}：开锚 alpha_oo（raw_aoo_* · ≤T−1 + 今开）。正 β 表示该值偏高时 ${yhatTag} 更高。`;
      }
      return `${shown}${key}：T−1 日线因子。正 β 表示该值偏高时 ${yhatTag} 更高。`;
    };

    const factorCell = (r) => {
      const display = remShowsEnglishKey(r.name) ? r.name : r.label || r.name;
      return (
        `<span class="quant-rem-factor">` +
        `<span class="quant-rem-rank" title="${isOoRankGain ? "gain 排名" : "|β| 排名"}">${esc(String(r.rank))}</span>` +
        `<span class="quant-rem-factor-main">${factorNameCellHtml(
          r.name,
          display,
          remFactorFallbackTip(r)
        )}</span>` +
        `</span>`
      );
    };

    // 列宽：因子 flex 16rem/2 · 类型 88 · μ/σ 112 · β 300（各头一致）· gain%/|β|% 340（同宽）
    // 列序：因子 · 类型 · μ · σ · [gain%] · β · [|β|%]（oo_rank 双训无 |β|%）
    const betaW = 300;
    const shareW = 340;
    const gainHeadTip =
      isHorizon || isOoLgb
        ? "LightGBM 增益份额（全特征归一化 Σ≈100%；条长相对 Top 表最大）"
        : "LambdaMART 增益份额（全特征归一化 Σ≈100%；条长相对 Top 表最大，对齐 v2 ŷ_oo）";
    const gainCol = hasOoGain
      ? [
          {
            id: "gain",
            label: "gain%",
            width: shareW,
            num: true,
            headClass: "is-case-keep",
            title: gainHeadTip,
          },
        ]
      : [];
    const coefColumns = [
      {
        id: "factor",
        label: "因子",
        flex: true,
        flexMin: "16rem",
        flexFr: 2,
        title: "悬停因子名查看口径说明",
      },
      {
        id: "kind",
        label: "类型",
        width: 88,
        center: true,
        title: isPath
          ? "开盘=缺口 Z；分钟=≤τ 前缀小包；历史=PIT 昨样本（不含当日）"
          : isOoRank
              ? "日线=开锚 alpha_oo / 注册因子"
              : "开盘=缺口 Z；分钟=≤τ 的 5m 路径；历史=PIT 昨样本（不含当日）",
      },
      // 与 ŷ_oo_rank 同列：因子 · 类型 · μ · σ · gain%（ŷ_oo / ŷ_τc LGB 用 impute_* 填 μ/σ）
      {
        id: "mu",
        label: "μ",
        width: 112,
        num: true,
        headClass: "is-case-keep",
        title: "入模样本内原始特征均值（z-score 前；过大时用科学计数）",
      },
      {
        id: "sd",
        label: "σ",
        width: 112,
        num: true,
        headClass: "is-case-keep",
        title: "入模样本内原始特征标准差（z-score 前；过大时用科学计数）",
      },
      ...(isDual ? gainCol : []),
      {
        id: "ols",
        label: isOoRankGain ? "gain%" : "β",
        width: betaW,
        num: true,
        headClass: "is-case-keep",
        title: isOoLgb
          ? "LightGBM 分裂增益份额（Σ≈100%）；与 tip gain% 同口径"
          : isOoRankGain
            ? "LambdaMART 分裂增益份额（Σ≈100%）；与 tip / 成交拆解 gain% 同口径"
            : "标准化斜率：右正左负；数值叠在彩条靠右",
      },
      // LightGBM / LambdaMART 主列已是 gain%；双训才另开 gain 旁列。勿再挂 |β|%
      ...(isDual || isOoRank || isOoLgb
        ? []
        : [
            {
              id: "share",
              label: "|β|%",
              width: shareW,
              num: true,
              title: "|β| / Σ|β|：相对解释权重",
            },
          ]),
      ...(!isDual && !isOoLgb ? gainCol : []),
    ];

    const topNRaw = opts.topN != null ? Number(opts.topN) : 10;
    const topN =
      Number.isFinite(topNRaw) && topNRaw > 0
        ? Math.max(1, Math.min(200, Math.floor(topNRaw)))
        : 10;
    const topRows = rows.slice(0, topN);
    const restRows = rows.slice(topN);
    const maxGainShare = Math.max(
      0.01,
      ...topRows.map((r) =>
        r.gainShare != null && Number.isFinite(Number(r.gainShare))
          ? Number(r.gainShare)
          : 0
      )
    );

    const gainCell = (r) => {
      if (r.gainShare == null || !Number.isFinite(Number(r.gainShare))) {
        return fmtEmptyCell();
      }
      const pct = Number(r.gainShare);
      const w = Math.max(6, Math.min(100, (pct / maxGainShare) * 100));
      const gainEngine = isHorizon || isOoLgb ? "LightGBM" : "LambdaMART";
      return (
        `<div class="quant-rem-share-cell" title="${esc(
          `${gainEngine} gain 份额 ${fmtGainPct(pct)}%（全特征归一化 Σ≈100%；条长相对 Top 表最大）`
        )}">` +
        `<div class="quant-rem-share-track" aria-hidden="true">` +
        `<div class="quant-rem-share-fill is-gain" style="width:${w.toFixed(
          1
        )}%"></div>` +
        `</div>` +
        `<span class="quant-rem-share-num">${fmtGainPct(pct)}%</span>` +
        `</div>`
      );
    };

    const coefCellHtml = (col, r) => {
      if (col.id === "factor") return factorCell(r);
      if (col.id === "kind") {
        const chipClass =
          r.kind === "开盘" || r.kind === "路径"
            ? "is-open"
            : r.kind === "分钟"
              ? "is-minute"
              : r.kind === "衍生"
                ? "is-derived"
                : "is-eod";
        const kindTip = r.kind === "分钟"
            ? "≤τ 的 5m 路径摘要（分钟 τ）"
            : r.kind === "开盘"
              ? "开盘/截面特征"
              : r.kind === "历史"
                ? "PIT 历史真实标签（不含当日）"
                : r.kind === "衍生"
                  ? "量价衍生 raw_*（alpha_oo / alpha_tc / alpha_th）"
                  : "T−1 日线因子";
        return (
          `<span class="quant-rem-kind-chip ${chipClass}" title="${esc(kindTip)}">${esc(
            r.kind
          )}</span>`
        );
      }
      if (col.id === "ols") return betaCell(r);
      if (col.id === "share") return shareCell(r);
      if (col.id === "gain") return gainCell(r);
      if (col.id === "mu") {
        const t = fmtMuSd(r.mu);
        if (t == null) return fmtEmptyCell();
        const tip =
          Math.abs(Number(r.mu)) >= 1e6
            ? `原始均值 ${Number(r.mu).toExponential(4)}`
            : `原始均值 ${t}`;
        return `<span title="${esc(tip)}">${cell(esc(t), "")}</span>`;
      }
      if (col.id === "sd") {
        const t = fmtMuSd(r.sd);
        if (t == null) return fmtEmptyCell();
        const tip =
          Math.abs(Number(r.sd)) >= 1e6
            ? `原始标准差 ${Number(r.sd).toExponential(4)}`
            : `原始标准差 ${t}`;
        return `<span title="${esc(tip)}">${cell(esc(t), "")}</span>`;
      }
      return fmtEmptyCell();
    };

    const coefGridOpts = {
      emptyText: `暂无 ${yhatTag} 入模因子`,
      rowClass: (r) => {
        const bits = [];
        if (r && r.scanHot) bits.push("is-scan-hot");
        if (r && r.ols < 0) bits.push("is-beta-neg");
        return bits.join(" ");
      },
    };

    const topGrid = gridHtml(
      coefColumns,
      topRows,
      coefCellHtml,
      coefGridOpts
    );
    const restFold =
      restRows.length > 0
        ? `<details class="quant-rem-coef-more">` +
          `<summary class="quant-rem-coef-more-sum">` +
          `其余 ${restRows.length} 个因子` +
          `<span class="quant-rem-coef-more-hint">${
            isOoLgb || isOoRankGain ? "按 gain 续排" : "按 |β| 续排"
          } · 默认折叠</span>` +
          `</summary>` +
          `<div class="quant-rem-coef-more-body">${gridHtml(
            coefColumns,
            restRows,
            coefCellHtml,
            coefGridOpts
          )}</div>` +
          `</details>`
        : "";

    // 标题对齐 v2：主轴用「因子表」；oo_rank 双训同壳
    const headTitle0 = isOoRank
      ? isOoRankGain
        ? "ŷ_oo_rank 增益"
        : hasOoGain || isDual
          ? "ŷ_oo_rank 因子表"
          : "ŷ_oo_rank Ridge 系数"
      : isOo || isTc || isHorizon
        ? `${yhatTag} 因子表`
        : useProbKpis
          ? `${yhatTag} 概率头`
          : `${yhatTag} 系数表`;
    const headTitle = isTcRank
      ? String(headTitle0).replaceAll("ŷ_oo_rank", "ŷ_τc_rank")
      : headTitle0;
    // 副标题（gain%/|β|/TopN/折叠）下掉，表头只留「因子表」
    const head =
      `<div class="quant-rem-coef-head">` +
      `<div class="quant-rem-coef-head-main">` +
      `<span class="quant-rem-coef-title">${esc(headTitle)}</span>` +
      sampleRow +
      `</div>` +
      headLegend +
      `</div>`;

    const suiteNoteHtml = opts.suiteNote
      ? `<div class="quant-rem-coef-suite-note">${esc(String(opts.suiteNote))}</div>`
      : "";

    return (
      `<div class="quant-rem-coef">` +
      head +
      suiteNoteHtml +
      specRow +
      ooLgbMissingGain +
      `<div class="quant-rem-coef-frame">${topGrid}${restFold}</div>` +
      `</div>`
    );
  }

  return { factorIcWeightMergedHtml, remCoefTableHtml, fmtEmptyCell, fmtOlsCell };
}
