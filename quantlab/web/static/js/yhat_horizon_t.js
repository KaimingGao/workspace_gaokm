/** 模型中心 · Horizon·T · /yhat-ht · ŷ_τ30…90 Transformer（BCE；对齐 Arm·T：Holdout + 版本回看） */

import { apiFetch } from "./api_client.js";
import { escapeHtml, formatApiDetail } from "./shared.js";
import { paintFitCurves } from "./fit_curves.js";
import { tryMaterializeFailFromJob } from "./quant/horizon_job_fail.js";
import {
  fillHorizonVersionSelect,
  localFitStamp,
} from "./quant/horizon_version_ui.js";
import {
  createResearchParams,
  watchingPoolLimitReady,
  awaitWatchingPoolLimitReady,
} from "./quant/params.js";

const HEADS = ["t30", "t45", "t60", "t75", "t90"];
const HEAD_LABEL = {
  t30: "ŷ_τ30",
  t45: "ŷ_τ45",
  t60: "ŷ_τ60",
  t75: "ŷ_τ75",
  t90: "ŷ_τ90",
};

const params = createResearchParams();
const busy = Object.fromEntries(HEADS.map((h) => [h, false]));
/** head → { items, enabledId }（只拉研究套归档，同 Arm·T） */
const versionLists = Object.fromEntries(
  HEADS.map((h) => [h, { items: [], enabledId: "" }])
);
const modelCache = Object.fromEntries(HEADS.map((h) => [h, null]));
/** 拟合进行中：各头 started_at，供 console「训练中」旁实时耗时（对齐 Arm·T） */
const liveSince = new Map();
let clockTimer = 0;
let activeHead = "t30";
let viewMode = "single";
let refreshing = false;

function $(sel, root = document) {
  return root.querySelector(sel);
}

function $all(sel, root = document) {
  return Array.from(root.querySelectorAll(sel));
}

function pageRoot() {
  return $(".yhat-h-page");
}

function sectionOf(head) {
  return document.querySelector(`[data-head-section="${head}"]`);
}

function statusStrip(head) {
  return document.querySelector(`[data-status-for="${head}"]`);
}

function fitInfo(head) {
  return document.querySelector(`[data-fit-info-for="${head}"]`);
}

function parseStamp(raw) {
  // Job 槽 started_at 是 Unix 秒（number）；UI 本地用 ISO。二者都要能算出耗时。
  if (raw == null || raw === "") return NaN;
  if (typeof raw === "number" && Number.isFinite(raw)) {
    return raw < 1e12 ? raw * 1000 : raw;
  }
  const text = String(raw).trim();
  if (!text) return NaN;
  if (/^\d+(\.\d+)?$/.test(text)) {
    const n = Number(text);
    if (!Number.isFinite(n)) return NaN;
    return n < 1e12 ? n * 1000 : n;
  }
  return new Date(text.includes("T") ? text : text.replace(" ", "T")).getTime();
}

function fmtDur(sec) {
  const n = Number(sec);
  if (!Number.isFinite(n) || n < 0) return "";
  const total = Math.max(0, Math.round(n));
  const s = total % 60;
  const m = Math.floor(total / 60) % 60;
  const h = Math.floor(total / 3600);
  const secBit = `${String(s).padStart(2, "0")}s`;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m ${secBit}`;
  if (m > 0) return `${m}m ${secBit}`;
  return secBit;
}

function elapsedClock(startedAt) {
  const t0 = parseStamp(startedAt);
  if (Number.isNaN(t0)) return "";
  const sec = Math.max(0, Math.floor((Date.now() - t0) / 10000) * 10);
  return fmtDur(sec) || "00s";
}

function spentDur(startedAt, finishedAt, fallbackSec) {
  const t0 = parseStamp(startedAt);
  const t1 = parseStamp(finishedAt);
  if (!Number.isNaN(t0) && !Number.isNaN(t1) && t1 >= t0) {
    return fmtDur(Math.floor((t1 - t0) / 1000));
  }
  return fmtDur(fallbackSec);
}

function rememberLiveStart(head, startedAt) {
  const t0 = parseStamp(startedAt);
  if (!Number.isNaN(t0)) {
    liveSince.set(head, new Date(t0).toISOString());
  } else if (!liveSince.has(head)) {
    liveSince.set(head, new Date().toISOString());
  }
  return liveSince.get(head) || "";
}

function tickHtClocks() {
  for (const head of HEADS) {
    const state = fitInfo(head)?.querySelector(
      '[data-arm-state="T"][data-clock-from]'
    );
    if (!state) continue;
    const text = elapsedClock(state.dataset.clockFrom);
    const node = state.querySelector("[data-role='clock']");
    if (node && text && node.textContent !== text) node.textContent = text;
  }
}

function syncHtClock() {
  const any = document.querySelector(
    '.yhat-h-page [data-arm-state="T"][data-clock-from]'
  );
  if (!any) {
    if (clockTimer) {
      window.clearInterval(clockTimer);
      clockTimer = 0;
    }
    return;
  }
  if (clockTimer) return;
  clockTimer = window.setInterval(tickHtClocks, 10000);
}

/** Arm·T 同款：状态文案旁挂耗时（训练中为 clock，结束为 dur） */
function setArmState(el, { text = "待运行", tone = "idle", dur = "", clock = "", clockFrom = "" } = {}) {
  if (!el) return;
  el.dataset.state = tone;
  if (clockFrom) el.dataset.clockFrom = clockFrom;
  else delete el.dataset.clockFrom;
  let label = el.querySelector(":scope > span:not(.yhat-tf-arm-state-dur)");
  if (!label) {
    label = document.createElement("span");
    el.appendChild(label);
  }
  label.textContent = text;
  const shown = clock || dur || "";
  let durEl = el.querySelector(".yhat-tf-arm-state-dur");
  if (!shown) {
    durEl?.remove();
    syncHtClock();
    return;
  }
  if (!durEl) {
    durEl = document.createElement("span");
    durEl.className = "yhat-tf-arm-state-dur";
    el.appendChild(durEl);
  }
  durEl.dataset.role = clock ? "clock" : "dur";
  if (durEl.textContent !== shown) durEl.textContent = shown;
  syncHtClock();
}

function fitElapsedSec(data) {
  const t = data && data.timing;
  if (!t || typeof t !== "object") return null;
  const s = Number(t.fit_s);
  return Number.isFinite(s) && s >= 0 ? s : null;
}

function setMetric(root, tag, key, value) {
  const el = root.querySelector(`[data-arm-metric="${tag}:${key}"]`);
  if (!el) return;
  el.textContent = value;
  el.classList.toggle("is-empty", value === "—");
}

function renderParamChips(el, pairs) {
  if (!el) return;
  el.replaceChildren();
  for (const [k, v] of pairs) {
    if (v == null || v === "") continue;
    const chip = document.createElement("span");
    chip.className = "yhat-tf-fit-chip";
    chip.innerHTML = `${escapeHtml(k)} <strong>${escapeHtml(String(v))}</strong>`;
    el.append(chip);
  }
}

function hitOf(side) {
  if (!side || typeof side !== "object") return null;
  return side.acc_at_50 != null ? side.acc_at_50 : side.hit_rate;
}

function hasOosMetrics(side) {
  if (!side || typeof side !== "object") return false;
  return side.auc != null || side.brier != null || hitOf(side) != null;
}

function readHtParam(head, key) {
  const section = sectionOf(head);
  const el = section?.querySelector(`[data-ht-param="${key}"]`);
  return el?.value ? String(el.value) : "";
}

function readHtFeatureLabel(head) {
  const text = sectionOf(head)?.querySelector(".yhat-tf-feat-fixed")?.textContent;
  return String(text || "").trim();
}

function poolLabel(params) {
  if (!params || typeof params !== "object") return "";
  const stage = String(params.train_stage || "");
  const fs = String(params.feature_set || "");
  if (stage === "chain" || params.chain || params.pretrain_run_id) {
    return "大池→沪深300";
  }
  if (stage === "finetune" || fs === "hs300") return "沪深300";
  if (stage === "pretrain" || fs === "pool") return "大池";
  return "";
}

function readHtPool(head) {
  const section = sectionOf(head);
  const boxes = section ? $all("[data-pool]", section) : [];
  if (!boxes.length) return { feature_set: "hs300", train_stage: "" };
  const picked = boxes.filter((el) => el.checked).map((el) => el.value);
  if (picked.includes("pool") && picked.includes("hs300")) {
    return { feature_set: "pool", train_stage: "chain" };
  }
  if (picked.includes("hs300")) {
    return { feature_set: "hs300", train_stage: "" };
  }
  if (picked.includes("pool")) {
    return { feature_set: "pool", train_stage: "pretrain" };
  }
  return { feature_set: "hs300", train_stage: "" };
}

function applyHtPool(head, params) {
  const section = sectionOf(head);
  const boxes = section ? $all("[data-pool]", section) : [];
  if (!boxes.length || !params) return;
  const stage = String(params.train_stage || "");
  const fs = String(params.feature_set || "");
  const chained = !!(params.chain || params.pretrain_run_id || stage === "chain");
  if (!stage && !fs && !chained) return;
  const want = new Set();
  if (chained) {
    want.add("pool");
    want.add("hs300");
  } else if (stage === "finetune" || fs === "hs300") {
    want.add("hs300");
  } else {
    want.add("pool");
  }
  boxes.forEach((el) => {
    el.checked = want.has(el.value);
  });
}

function isChainFinetuneStartLine(line) {
  const s = String(line || "").trim();
  return (
    /^={3,}.*沪深300微调/.test(s) ||
    /^HorizonT\s+finetune\b/.test(s) ||
    /^transformer\s+init=pretrain\b/.test(s)
  );
}

/** 链式 job：预训练收束后显示「预训练完成」，微调开始后回到「拟合中」。 */
function chainPollChip(message, logTail) {
  const blob = `${String(message || "")}\n${String(logTail || "")}`;
  const lines = blob.split(/\n+/).map((s) => s.trim()).filter(Boolean);
  let pretrainDone = false;
  let finetuneStarted = false;
  for (const line of lines) {
    if (isChainFinetuneStartLine(line)) {
      finetuneStarted = true;
      continue;
    }
    if (/大池预训练完成/.test(line) || /预训练完成/.test(line)) {
      pretrainDone = true;
    }
  }
  if (pretrainDone && !finetuneStarted) {
    return { chip: "预训练完成", state: "busy" };
  }
  return { chip: "拟合中", state: "busy" };
}

function setMeta(text) {
  const el = document.getElementById("yhat-h-meta");
  if (el) el.textContent = text;
}

function paintStatus(head, { state = "idle", chip = "待命", message = "" } = {}) {
  const strip = statusStrip(head);
  if (!strip) return;
  const chipEl = strip.querySelector(".quant-pro-status-chip");
  const msgEl = strip.querySelector(".yhat-tf-status-msg");
  if (chipEl) {
    chipEl.dataset.state = state;
    chipEl.textContent = chip;
  }
  if (msgEl) msgEl.textContent = message || "";
  const cardChip = document.querySelector(`[data-head-summary-status="${head}"]`);
  if (cardChip) {
    cardChip.dataset.state = state;
    cardChip.textContent = chip;
  }
}

function paintGate(head, gate) {
  const el = document.querySelector(`[data-head-summary-gate="${head}"]`);
  if (!el) return;
  if (!gate || typeof gate !== "object") {
    el.textContent = "Gate · AUC";
    return;
  }
  if (gate.ok === true) {
    el.textContent = "Gate · 过闸";
    return;
  }
  if (gate.ok === false) {
    const blockers = Array.isArray(gate.blockers) ? gate.blockers.filter(Boolean) : [];
    el.textContent = blockers.length
      ? `Gate · ${String(blockers[0]).slice(0, 28)}`
      : "Gate · 未过";
    return;
  }
  el.textContent = "Gate · AUC";
}

function fmtNum(v, digits = 3) {
  if (v == null || v === "") return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(digits);
}

function fmtPct(v) {
  if (v == null || v === "") return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return `${(n * 100).toFixed(1)}%`;
}

function isUnsetFitError(err) {
  return /尚未拟合|not\s*fitted|no\s*model/i.test(String(err || ""));
}

function pickTransformerOos(data) {
  const oos = (data && data.oos) || {};
  const tf =
    (oos.transformer && typeof oos.transformer === "object" && oos.transformer) ||
    (data.transformer_oos && typeof data.transformer_oos === "object" && data.transformer_oos) ||
    {};
  if (tf.auc != null || tf.brier != null || tf.acc_at_50 != null) return tf;
  if (oos.auc != null || oos.brier != null || oos.acc_at_50 != null) return oos;
  return tf;
}

function recommendedBackend(data) {
  const oos = (data && data.oos) || {};
  return String(
    data.recommended_backend ||
      oos.recommended_backend ||
      data.backend ||
      "transformer"
  ).toLowerCase();
}

function backendLabel(be) {
  if (be === "transformer" || be === "tf" || be === "ht") return "Transformer";
  if (be === "ridge") return "Ridge";
  if (be === "tree" || be === "lightgbm" || be === "lgb") return "LightGBM";
  return be || "—";
}

function paintSideMetrics(root, tag, side) {
  const hit = hitOf(side);
  setMetric(root, tag, "auc", fmtNum(side?.auc));
  setMetric(root, tag, "brier", fmtNum(side?.brier));
  setMetric(root, tag, "acc", fmtPct(hit));
}

function escConsole(s) {
  return String(s).replace(/[&<>]/g, (c) => (c === "&" ? "&amp;" : c === "<" ? "&lt;" : "&gt;"));
}

/** 与 Arm·T 同口径高亮：指标名白名单 + 通用 key=value。 */
const HT_METRIC_NAME =
  "AUC|Brier|Acc|train_loss|loss|avg|lr|grad|step|ep|n_tr|n_te|n|best_ep|best_AUC|seq_len|F|rankIC|ICIR|sign_hit|mse|ndcg30|topY";

function highlightLog(text) {
  const re = new RegExp(
    `\\b(${HT_METRIC_NAME}|[A-Za-z_][A-Za-z0-9_]*)(=|:)\\s*(-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?|nan|None)`,
    "g"
  );
  return String(text ?? "")
    .split("\n")
    .map((line) => {
      re.lastIndex = 0;
      let html = "";
      let i = 0;
      for (const m of line.matchAll(re)) {
        html += escConsole(line.slice(i, m.index));
        const gap = m[0].slice(m[1].length, m[0].length - m[3].length);
        html += `<span class="ytf-k">${escConsole(m[1])}</span>${escConsole(gap)}<span class="ytf-m">${escConsole(m[3])}</span>`;
        i = m.index + m[0].length;
      }
      html += escConsole(line.slice(i));
      return html;
    })
    .join("\n");
}

function setConsoleHtml(el, text, html) {
  if (el.textContent !== text) el.innerHTML = html;
}

function paintFitFailure(head, err) {
  const message = err && err.message ? err.message : "拟合失败";
  paintStatus(head, { state: "error", chip: "失败", message });
  renderFitConsole(
    head,
    {
      success: false,
      error: message,
      log_tail: err && err.logTail ? err.logTail : "",
    },
    {
      startedAt: liveSince.get(head) || "",
      finishedAt: new Date().toISOString(),
    }
  );
}

function setArmLog(root, tag, lines) {
  const el = root?.querySelector(`[data-arm-log="${tag}"]`);
  if (!el) return;
  const text = Array.isArray(lines)
    ? lines.map((x) => String(x ?? "")).filter((x) => x.trim()).join("\n")
    : String(lines || "").trim();
  const stick = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  el.hidden = false;
  setConsoleHtml(el, text, text ? highlightLog(text) : "");
  if (text && stick) el.scrollTop = el.scrollHeight;
}

function clearFitConsole(head) {
  renderFitConsole(head, null, { running: false, message: "尚未拟合" });
}

function renderFitConsole(
  head,
  data,
  { running = false, message = "", logTail = "", startedAt = "", finishedAt = "" } = {}
) {
  const root = fitInfo(head);
  if (!root) return;
  root.hidden = false;
  const statusEl = root.querySelector("[data-fit-info-status]");
  const metaEl = root.querySelector("[data-fit-info-meta]");
  const paramsEl = root.querySelector("[data-fit-info-params]");
  const noteEl = root.querySelector("[data-fit-info-note]");
  const verdict = root.querySelector("[data-contrast-protocol]");
  const tauEl = document.getElementById(`quant-fit-tau-end-${head}-val`);
  const holdEl = document.getElementById(`quant-holdout-days-${head}`);
  const lookEl = document.getElementById(`quant-fit-lookback-${head}`);
  const pool = readHtPool(head);
  renderParamChips(paramsEl, [
    ["因子", readHtFeatureLabel(head)],
    ["池子", poolLabel(pool) || "沪深300"],
    ["训练窗", lookEl?.value ? `${lookEl.value}日` : ""],
    ["Holdout", holdEl?.value ? `${holdEl.value}日` : ""],
    ["前缀", tauEl?.textContent?.trim() || ""],
    ["近端α_τh", readHtParam(head, "seq_len")],
    ["batch", readHtParam(head, "batch_size")],
    ["T采样%", readHtParam(head, "t_sample_pct")],
    ["d_model", readHtParam(head, "d_model")],
    ["layers", readHtParam(head, "nlayers")],
    ["epochs", readHtParam(head, "epochs")],
  ]);

  const failed = !!(data && data.success === false);
  const err = String((data && (data.error || data.detail)) || "").trim();
  const code = String((data && data.error_code) || "").trim();
  const unset = failed && isUnsetFitError(err);
  const armEl = root.querySelector('[data-arm-state="T"]');

  if (running || !data || failed) {
    const bad = failed && !unset;
    if (statusEl) {
      statusEl.textContent = running ? "拟合中" : bad ? "失败" : "待命";
      statusEl.dataset.state = running ? "busy" : bad ? "error" : "idle";
    }
    if (metaEl) metaEl.textContent = message || (unset ? "尚未拟合" : "");
    if (running) {
      const from = rememberLiveStart(head, startedAt);
      setArmState(armEl, {
        text: "训练中",
        tone: "busy",
        clockFrom: from,
        clock: elapsedClock(from),
      });
    } else if (bad) {
      const dur = spentDur(
        startedAt || liveSince.get(head) || "",
        finishedAt || new Date().toISOString(),
        fitElapsedSec(data)
      );
      liveSince.delete(head);
      setArmState(armEl, { text: "失败", tone: "fail", dur });
    } else {
      liveSince.delete(head);
      setArmState(armEl, { text: "待运行", tone: "idle" });
    }
    if (!running) paintSideMetrics(root, "T", null);
    root.querySelector('[data-arm-console="T"]')?.classList.remove("is-lead");
    let streamed = String(logTail || (data && data.log_tail) || "").trim();
    if (!streamed) {
      streamed = running
        ? message || "后台 Transformer · BCE…"
        : bad
          ? err || "拟合失败"
          : "待命 · 点拟合后在此输出进度";
    } else if (!running && bad && err && !streamed.includes(err)) {
      streamed = `${streamed}\n${err}`;
    }
    setArmLog(root, "T", streamed);
    // 训练中也画板：后端边训边写 curve jsonl，轮询带上 fit_curve
    paintFitCurves(root, data?.fit_curve || null);
    if (verdict) {
      verdict.textContent = running
        ? "Transformer · BCE · Holdout AUC"
        : unset
          ? "尚无 Holdout 对照"
          : "";
    }
    if (noteEl) {
      if (!running && (code === "materialize_required" || /请先物化/.test(err))) {
        const hint = String((data && data.hint) || "分钟线物化").trim();
        noteEl.hidden = false;
        noteEl.textContent = `训练中止 · 请先${hint}`;
      } else if (!running && bad && err) {
        noteEl.hidden = false;
        noteEl.textContent = err;
      } else {
        noteEl.hidden = true;
        noteEl.textContent = "";
      }
    }
    return;
  }

  const tf = pickTransformerOos(data);
  const hasMetrics = hasOosMetrics(tf);
  const fitted = localFitStamp(data.fitted_at);
  const nTest = tf.n_test != null ? tf.n_test : tf.n_valid;

  if (statusEl) {
    statusEl.textContent = hasMetrics ? "Holdout 完成" : "待命";
    statusEl.dataset.state = hasMetrics ? "ok" : "idle";
  }
  if (metaEl) {
    const bits = [];
    if (fitted) bits.push(`上次 ${fitted}`);
    if (nTest != null) bits.push(`n=${nTest}`);
    metaEl.textContent = message || bits.join(" · ");
  }

  const secT = root.querySelector('[data-arm-console="T"]');
  if (secT) secT.classList.toggle("is-lead", hasMetrics);
  if (hasMetrics) {
    const dur = spentDur(
      startedAt || liveSince.get(head) || "",
      finishedAt,
      fitElapsedSec(data)
    );
    liveSince.delete(head);
    setArmState(armEl, { text: "完成", tone: "ok", dur });
  } else {
    liveSince.delete(head);
    setArmState(armEl, { text: "待运行", tone: "idle" });
  }
  paintSideMetrics(root, "T", tf);
  const streamed = String(data.log_tail || "").trim();
  const summary = [
    hasMetrics ? "Holdout 完成" : "尚无 Holdout",
    tf?.auc != null ? `AUC ${fmtNum(tf.auc)}` : "",
    tf?.brier != null ? `Brier ${fmtNum(tf.brier)}` : "",
    hitOf(tf) != null ? `Acc@0.5 ${fmtPct(hitOf(tf))}` : "",
    data.device ? `device ${data.device}` : "",
    data.epochs_ran != null ? `epochs ${data.epochs_ran}` : "",
  ];
  if (data.l1_hit_rate != null && Number.isFinite(Number(data.l1_hit_rate))) {
    summary.push(`L1命中 ${Math.round(Number(data.l1_hit_rate) * 100)}%`);
  }
  const l1n =
    (Number(data.l1_head_hit) || 0) + (Number(data.l1_stitch_hit) || 0);
  if (l1n || data.rebuild_5m != null) {
    summary.push(`L1=${l1n} · 5m回退=${Number(data.rebuild_5m) || 0}`);
  }
  setArmLog(root, "T", streamed || summary);
  paintFitCurves(root, data.fit_curve || null);

  const gate = data.promote_gate || {};
  const gateBit =
    gate.ok === true
      ? "过闸"
      : gate.ok === false
        ? `未过${Array.isArray(gate.blockers) && gate.blockers[0] ? ` · ${gate.blockers[0]}` : ""}`
        : "";
  if (verdict) {
    const parts = ["Transformer · BCE"];
    if (gateBit) parts.push(gateBit);
    if (!hasMetrics) parts.push("尚无 Holdout 对照");
    verdict.textContent = parts.join(" · ");
  }
  if (noteEl) {
    noteEl.hidden = true;
    noteEl.textContent = "";
  }
}

function applyFocus() {
  const root = pageRoot();
  if (!root) return;
  for (const head of HEADS) {
    const card = root.querySelector(`[data-head-select="${head}"]`);
    const section = sectionOf(head);
    const on = viewMode === "all" || head === activeHead;
    if (card) {
      card.classList.toggle("is-active", head === activeHead || viewMode === "all");
      card.setAttribute("aria-pressed", head === activeHead || viewMode === "all" ? "true" : "false");
    }
    if (section) {
      section.hidden = !on;
      const fold = section.querySelector("details[data-head-panel]");
      if (fold && on) fold.open = true;
    }
  }
}

function wireHeadSelect() {
  const root = pageRoot();
  if (!root) return;
  root.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest && ev.target.closest("[data-head-select]");
    if (!btn || !root.contains(btn)) return;
    const head = btn.getAttribute("data-head-select");
    if (!HEADS.includes(head)) return;
    ev.preventDefault();
    if (viewMode === "single" && head === activeHead) {
      viewMode = "all";
    } else {
      viewMode = "single";
      activeHead = head;
    }
    applyFocus();
  });
}


function readHtParams(head) {
  const sec = sectionOf(head) || document;
  const out = {};
  for (const el of $all("[data-ht-param]", sec)) {
    const k = el.getAttribute("data-ht-param");
    if (!k || k === "loss" || el.disabled) continue;
    const n = Number(el.value);
    if (Number.isFinite(n)) out[k] = n;
  }
  const pool = readHtPool(head);
  out.feature_set = pool.feature_set;
  if (pool.train_stage) out.train_stage = pool.train_stage;
  else out.train_stage = "";
  return out;
}

function versionRootOf(head) {
  return sectionOf(head)?.querySelector(`[data-version-for="${head}"]`);
}

function fillVersionSelect(head) {
  const pack = versionLists[head] || { items: [], enabledId: "" };
  fillHorizonVersionSelect({
    root: versionRootOf(head),
    items: pack.items || [],
    enabledId: pack.enabledId || "",
    deleteTitle: "删除该归档版本",
  });
}

async function loadVersionLists(head) {
  const res = await apiFetch(
    `/api/quant/yhat-ht/versions?head=${encodeURIComponent(head)}&suite=research`
  );
  const items = res.ok && Array.isArray(res.data?.items) ? res.data.items : [];
  versionLists[head] = {
    items,
    enabledId: String(res.data?.enabled_id || ""),
  };
  fillVersionSelect(head);
  return versionLists[head];
}

function closeVersionMenus(except) {
  document.querySelectorAll(".yhat-h-page .yhat-tf-version-menu").forEach((menu) => {
    if (except && menu === except) return;
    menu.hidden = true;
    menu
      .closest(".yhat-tf-version")
      ?.querySelector(".yhat-tf-version-btn")
      ?.setAttribute("aria-expanded", "false");
  });
}

async function onVersionDelete(head, runId) {
  if (!runId) return;
  const pack = versionLists[head] || {};
  const items = pack.items || [];
  const it = items.find((row) => String(row.id) === runId);
  const label = String(it?.label || runId);
  if (!window.confirm(`删除版本「${label}」？只去掉这条归档。`)) return;
  const q = new URLSearchParams({
    head,
    run_id: runId,
    suite: "research",
  });
  const { ok, data, error } = await apiFetch(
    `/api/quant/yhat-ht/versions?${q.toString()}`,
    { method: "DELETE" }
  );
  if (!ok || data?.success === false || data?.ok === false) {
    paintStatus(head, {
      state: "warn",
      chip: "删除失败",
      message: formatApiDetail(
        error || data?.error || data?.detail,
        "删除失败"
      ),
    });
    return;
  }
  closeVersionMenus();
  paintStatus(head, {
    state: "ok",
    chip: "已删",
    message: "归档已删除",
  });
  await loadVersionLists(head);
  await loadHeadModel(head);
}

async function previewVersion(head, runId) {
  if (!runId) return;
  const { ok, data } = await apiFetch(
    `/api/quant/yhat-ht/versions/preview?head=${encodeURIComponent(head)}&run_id=${encodeURIComponent(runId)}`
  );
  if (!ok || !data || data.success === false) return;
  modelCache[head] = data;
  renderFitConsole(head, data);
  paintGate(head, data.promote_gate || null);
  params.restoreTauEndFromFitReport(data, head);
}

function wireVersions() {
  const root = pageRoot();
  if (!root) return;
  root.addEventListener("click", (ev) => {
    const versionRoot = ev.target?.closest?.("[data-version-for]");
    if (!versionRoot || !root.contains(versionRoot)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const head = versionRoot.getAttribute("data-version-for");
    if (!HEADS.includes(head)) return;
    const btn = versionRoot.querySelector(".yhat-tf-version-btn");
    const menu = versionRoot.querySelector(".yhat-tf-version-menu");
    if (!btn || !menu || btn.disabled) return;
    const del = ev.target.closest("[data-version-delete]");
    if (del) {
      ev.stopImmediatePropagation?.();
      void onVersionDelete(head, del.dataset.versionDelete || "");
      return;
    }
    const picked = ev.target.closest("[data-version-id]");
    if (picked) {
      closeVersionMenus();
      versionRoot.dataset.value = picked.dataset.versionId || "";
      fillVersionSelect(head);
      void previewVersion(head, picked.dataset.versionId || "");
      return;
    }
    if (!ev.target.closest(".yhat-tf-version-btn")) return;
    const willOpen = menu.hidden;
    closeVersionMenus();
    if (!willOpen) return;
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
  });
  document.addEventListener("click", () => closeVersionMenus());
}

function syncFitButtons() {
  for (const head of HEADS) {
    sectionOf(head)
      ?.querySelectorAll(`[data-act="fit"][data-head="${head}"]`)
      .forEach((btn) => {
        btn.disabled = !!busy[head];
      });
    fillVersionSelect(head);
  }
}

async function pollJob(jobName, { jobId, head, label } = {}) {
  const started = Date.now();
  const capMs = 45 * 60 * 1000;
  let sawOwn = false;
  while (true) {
    if (Date.now() - started > capMs) {
      throw new Error(`${label} 超时，请再点拟合`);
    }
    const { ok, data, status } = await apiFetch(`/api/jobs/${jobName}?progress=1`);
    if (!ok && (!status || status === 0 || status >= 500)) {
      paintStatus(head, {
        state: "busy",
        chip: "拟合中",
        message: `${label}… 服务短暂断开，重连中…`,
      });
      await new Promise((r) => setTimeout(r, 1500));
      continue;
    }
    const job = (data && data.job) || {};
    if (jobId && job.id && job.id === jobId) sawOwn = true;
    if (jobId && job.id && job.id !== jobId) {
      if (sawOwn) throw new Error(`${label} 已被其它任务覆盖，请重试`);
      await new Promise((r) => setTimeout(r, 400));
      continue;
    }
    if (job.status === "failed") {
      const mat = await tryMaterializeFailFromJob({
        job,
        jobName,
        label,
        apiFetch,
        shape: "payload",
      });
      if (mat) return mat;
      const err = new Error(job.error || `${label} 失败`);
      err.logTail = String(job.log_tail || "");
      throw err;
    }
    if (job.status === "done") {
      const full = await apiFetch(`/api/jobs/${jobName}`);
      const got = full && full.ok && full.data && full.data.job;
      return (got && got.result) || job.result || {};
    }
    const sec = Math.max(1, Math.round((Date.now() - started) / 1000));
    const jobMsg = job.message || "后台 Transformer 训练中";
    const msg = `${label}… ${sec}s · ${jobMsg}`;
    const chainChip =
      String(job.params?.train_stage || readHtPool(head).train_stage || "") === "chain"
        ? chainPollChip(jobMsg, job.log_tail || "")
        : { chip: "拟合中", state: "busy" };
    paintStatus(head, {
      state: chainChip.state,
      chip: chainChip.chip,
      message: msg,
    });
    // 边训边画：model 接口即使尚未 last 也会带回 live fit_curve
    let liveCurve = null;
    try {
      const model = await apiFetch(`/api/quant/yhat-ht/${head}/model`);
      if (model.ok && model.data && typeof model.data === "object") {
        liveCurve = model.data.fit_curve || null;
      }
    } catch (_err) {
      liveCurve = null;
    }
    renderFitConsole(
      head,
      liveCurve ? { fit_curve: liveCurve } : null,
      {
        running: true,
        message: msg,
        logTail: job.log_tail || "",
        startedAt: job.started_at || liveSince.get(head) || "",
      }
    );
    await new Promise((r) => setTimeout(r, 1200));
  }
}

async function loadHeadModel(head) {
  await loadVersionLists(head).catch(() => {});
  const { ok, data } = await apiFetch(`/api/quant/yhat-ht/${head}/model`);
  if (!ok || !data || typeof data !== "object") {
    paintStatus(head, {
      state: "idle",
      chip: "待命",
      message: "尚未拟合",
    });
    paintGate(head, null);
    clearFitConsole(head);
    modelCache[head] = null;
    return null;
  }
  if (data.success === false && !data.oos) {
    paintStatus(head, {
      state: "idle",
      chip: "待命",
      message: formatApiDetail(data.error || data.detail, "尚未拟合"),
    });
    paintGate(head, data.promote_gate || null);
    renderFitConsole(head, data);
    modelCache[head] = data;
    return data;
  }
  const rec = backendLabel(recommendedBackend(data));
  const fitted = localFitStamp(data.fitted_at);
  paintStatus(head, {
    state: "ok",
    chip: rec !== "—" ? rec : "已拟合",
    message: fitted ? `上次 ${fitted}` : "已拟合",
  });
  paintGate(head, data.promote_gate || null);
  params.restoreTauEndFromFitReport(data, head);
  if (data.holdout_trading_days != null) {
    const el = document.getElementById(`quant-holdout-days-${head}`);
    if (el) el.value = String(data.holdout_trading_days);
  }
  if (data.lookback != null || data.n_train_days != null) {
    const lb = data.lookback != null ? data.lookback : data.n_train_days;
    const el = document.getElementById(`quant-fit-lookback-${head}`);
    if (el && lb != null) el.value = String(lb);
  }
  applyHtPool(head, {
    feature_set: data.feature_set,
    train_stage: data.train_stage,
    chain: data.chain,
    pretrain_run_id: data.pretrain_run_id,
  });
  renderFitConsole(head, data);
  modelCache[head] = data;
  return data;
}

async function refreshAll() {
  if (refreshing) return;
  refreshing = true;
  const errBox = document.getElementById("yhat-h-load-error");
  if (errBox) errBox.hidden = true;
  const root = pageRoot();
  if (root) root.setAttribute("aria-busy", "true");
  setMeta("正在读取五头状态…");
  try {
    await awaitWatchingPoolLimitReady(2500).catch(() => {});
    const results = await Promise.all(HEADS.map((h) => loadHeadModel(h)));
    const ready = results.filter((d) => d && d.success !== false && (d.oos || d.backend)).length;
    setMeta(
      ready
        ? `Horizon·T 已就绪 ${ready}/5 · Transformer · BCE · Holdout 验证`
        : "Horizon·T 待命 · α_τh钟点序列 Transformer · BCE · Holdout 验证"
    );
  } catch (err) {
    if (errBox) {
      errBox.hidden = false;
      const text = errBox.querySelector("[data-load-error-text]");
      if (text) text.textContent = err && err.message ? err.message : "状态加载失败，请重试。";
    }
    setMeta("状态加载失败");
  } finally {
    refreshing = false;
    if (root) root.removeAttribute("aria-busy");
  }
}

async function runFit(head) {
  if (!HEADS.includes(head) || busy[head]) return;
  busy[head] = true;
  syncFitButtons();
  const label = HEAD_LABEL[head];
  // 先锁前缀：避免 refreshAll 异步 /model 预填在点拟合瞬间把滑条拽回去
  const tauEndParams = params.readTauEndFitParams(head);
  const holdout = params.readHoldoutTradingDays(head);
  const startMsg = `${label} · Transformer · BCE · Holdout · 前缀${tauEndParams.tau_end_hm || "—"}…`;
  const fitStartedAt = new Date().toISOString();
  paintStatus(head, {
    state: "busy",
    chip: "拟合中",
    message: startMsg,
  });
  renderFitConsole(head, null, {
    running: true,
    message: startMsg,
    startedAt: fitStartedAt,
  });
  try {
    await watchingPoolLimitReady;
    const res = await fetch(`/api/quant/yhat-ht/${head}/fit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lookback: params.readFitLookbackDays(head),
        watching_limit: params.readWatchingLimit(),
        minute_period: "5",
        ...tauEndParams,
        holdout_trading_days: holdout,
        suite: "research",
        ...params.readCrossSectionFitParams(head),
        ...readHtParams(head),
        note: `ui horizon-t ${head}`,
      }),
    });
    const posted = await res.json().catch(() => ({}));
    if (!res.ok && !posted.background) {
      throw new Error(formatApiDetail(posted.detail || posted.error, `HTTP ${res.status}`));
    }
    let data = posted;
    if (posted && posted.background) {
      data = await pollJob(`yhat-ht-${head}`, {
        jobId: posted.job && posted.job.id,
        head,
        label,
      });
      const model = await apiFetch(`/api/quant/yhat-ht/${head}/model`);
      if (model.ok && model.data && typeof model.data === "object") {
        data = { ...model.data, ...data };
      }
    }
    if (data && data.success === false) {
      paintStatus(head, {
        state: "error",
        chip: "失败",
        message: formatApiDetail(data.error || data.detail, "拟合失败"),
      });
      paintGate(head, data.promote_gate || null);
      renderFitConsole(head, data, {
        startedAt: fitStartedAt,
        finishedAt: new Date().toISOString(),
      });
      await loadVersionLists(head);
      return;
    }
    const rec = backendLabel(recommendedBackend(data));
    paintStatus(head, {
      state: "ok",
      chip: rec !== "—" ? rec : "已拟合",
      message: "已归档",
    });
    paintGate(head, data.promote_gate || null);
    // force：写回本次实际拟合前缀（不被「用户拖条」守卫挡住）
    params.restoreTauEndFromFitReport(data, head, { force: true });
    renderFitConsole(head, data, {
      startedAt: fitStartedAt,
      finishedAt: new Date().toISOString(),
    });
    modelCache[head] = data;
    await loadVersionLists(head);
    setMeta(`${label} 拟合完成 · ${rec}`);
  } catch (err) {
    paintFitFailure(head, err);
  } finally {
    busy[head] = false;
    syncFitButtons();
  }
}

async function resumeRunningJobs() {
  for (const head of HEADS) {
    if (busy[head]) continue;
    try {
      const { ok, data } = await apiFetch(`/api/jobs/yhat-ht-${head}?progress=1`);
      if (!ok) continue;
      const job = (data && data.job) || {};
      if (job.status !== "running" && job.status !== "queued") continue;
      busy[head] = true;
      syncFitButtons();
      paintStatus(head, {
        state: "busy",
        chip: "拟合中",
        message: job.message || "后台拟合进行中…",
      });
      const label = HEAD_LABEL[head];
      const resumeStarted = job.started_at || new Date().toISOString();
      renderFitConsole(head, null, {
        running: true,
        message: job.message || "后台拟合进行中…",
        logTail: job.log_tail || "",
        startedAt: resumeStarted,
      });
      const result = await pollJob(`yhat-ht-${head}`, {
        jobId: job.id,
        head,
        label,
      });
      const model = await apiFetch(`/api/quant/yhat-ht/${head}/model`);
      const dataOut =
        model.ok && model.data && typeof model.data === "object"
          ? { ...model.data, ...result }
          : result;
      paintStatus(head, {
        state: "ok",
        chip: backendLabel(recommendedBackend(dataOut)),
        message: "拟合完成",
      });
      paintGate(head, dataOut.promote_gate || null);
      renderFitConsole(head, dataOut, {
        startedAt: resumeStarted,
        finishedAt: new Date().toISOString(),
      });
      modelCache[head] = dataOut;
      await loadVersionLists(head);
    } catch (err) {
      paintFitFailure(head, err);
    } finally {
      busy[head] = false;
      syncFitButtons();
    }
  }
}

function wireActions() {
  document.getElementById("yhat-h-refresh")?.addEventListener("click", () => {
    params.clearTauEndUserTouch?.("horizon");
    void refreshAll();
  });
  document.getElementById("yhat-h-retry")?.addEventListener("click", () => {
    params.clearTauEndUserTouch?.("horizon");
    void refreshAll();
  });
  pageRoot()?.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest && ev.target.closest('[data-act="fit"]');
    if (!btn) return;
    const head = btn.getAttribute("data-head");
    if (!HEADS.includes(head)) return;
    ev.preventDefault();
    void runFit(head);
  });
}

export function initYhatHorizonT() {
  params.hydrateTauEndParams();
  params.hydrateHoldoutTradingDays?.();
  params.hydrateFitLookbackDays?.();
  wireHeadSelect();
  wireVersions();
  wireActions();
  applyFocus();
  syncFitButtons();
  for (const head of HEADS) fillVersionSelect(head);
  void refreshAll().then(() => resumeRunningJobs());
}
