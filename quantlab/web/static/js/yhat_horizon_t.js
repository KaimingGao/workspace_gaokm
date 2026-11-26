/** 模型中心 · Horizon·T · /yhat-ht · ŷ_τ30…90 Transformer 验证（BCE；不写 live） */

import { apiFetch } from "./api_client.js";
import { escapeHtml, formatApiDetail } from "./shared.js";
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

function resultBox(head) {
  return document.getElementById(`yhat-h-${head}-result`);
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
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(digits);
}

function fmtPct(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return `${(n * 100).toFixed(1)}%`;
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

function renderOosCompare(head, data) {
  const box = resultBox(head);
  if (!box) return;
  if (!data || data.success === false) {
    const err = String((data && (data.error || data.detail)) || "").trim();
    const code = String((data && data.error_code) || "").trim();
    if (code === "materialize_required" || /请先物化/.test(err)) {
      const hint = String((data && data.hint) || "分钟线物化").trim();
      box.innerHTML =
        `<div class="quant-oos-compare" aria-label="物化缺失">` +
        `<div class="quant-oos-compare-meta">` +
        `<span class="quant-oos-compare-meta-chip">训练中止 · 请先${escapeHtml(hint)}</span>` +
        `</div></div>`;
      return;
    }
    box.innerHTML = err
      ? `<p class="quant-attr-note">${escapeHtml(err)}</p>`
      : "";
    return;
  }
  const tf = pickTransformerOos(data);
  if (tf.auc == null && tf.brier == null && tf.acc_at_50 == null && tf.hit_rate == null) {
    box.innerHTML = `<p class="quant-attr-note">尚无 Holdout 对照</p>`;
    return;
  }
  const hit = tf.acc_at_50 != null ? tf.acc_at_50 : tf.hit_rate;
  const rows = [
    ["AUC", fmtNum(tf.auc)],
    ["Brier", fmtNum(tf.brier)],
    ["Acc@0.5", fmtPct(hit)],
  ];
  const gate = data.promote_gate || {};
  const gateBit =
    gate.ok === true
      ? "过闸"
      : gate.ok === false
        ? `未过${Array.isArray(gate.blockers) && gate.blockers[0] ? ` · ${gate.blockers[0]}` : ""}`
        : "";
  const nTest = tf.n_test != null ? tf.n_test : tf.n_valid;
  box.innerHTML =
    `<div class="quant-oos-compare" aria-label="${escapeHtml(HEAD_LABEL[head])} Holdout">` +
    `<div class="quant-oos-compare-meta">` +
    `<span class="quant-oos-compare-meta-chip">Transformer · BCE</span>` +
    (nTest != null
      ? `<span class="quant-oos-compare-meta-chip">n=${escapeHtml(String(nTest))}</span>`
      : "") +
    (gateBit
      ? `<span class="quant-oos-compare-meta-chip">${escapeHtml(String(gateBit).slice(0, 48))}</span>`
      : "") +
    `<span class="quant-oos-compare-meta-chip">验证轨 · 不写 live</span>` +
    `</div>` +
    `<table class="quant-oos-compare-table"><thead><tr>` +
    `<th scope="col">指标</th><th scope="col">Transformer</th>` +
    `</tr></thead><tbody>` +
    rows
      .map(
        ([k, a]) =>
          `<tr><th scope="row">${escapeHtml(k)}</th>` +
          `<td>${escapeHtml(a)}</td></tr>`
      )
      .join("") +
    `</tbody></table></div>`;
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
    const n = Number(el.value);
    if (k && Number.isFinite(n)) out[k] = n;
  }
  return out;
}

function syncFitButtons() {
  for (const head of HEADS) {
    const btn = document.querySelector(`[data-act="fit"][data-head="${head}"]`);
    if (!btn) continue;
    btn.disabled = !!busy[head];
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
      throw new Error(job.error || `${label} 失败`);
    }
    if (job.status === "done") {
      const full = await apiFetch(`/api/jobs/${jobName}`);
      const got = full && full.ok && full.data && full.data.job;
      return (got && got.result) || job.result || {};
    }
    const sec = Math.max(1, Math.round((Date.now() - started) / 1000));
    paintStatus(head, {
      state: "busy",
      chip: "拟合中",
      message: `${label}… ${sec}s · ${job.message || "后台 Transformer 训练中"}`,
    });
    await new Promise((r) => setTimeout(r, 1200));
  }
}

async function loadHeadModel(head) {
  const { ok, data } = await apiFetch(`/api/quant/yhat-ht/${head}/model`);
  if (!ok || !data || typeof data !== "object") {
    paintStatus(head, {
      state: "idle",
      chip: "待命",
      message: "尚未拟合",
    });
    paintGate(head, null);
    const box = resultBox(head);
    if (box) box.innerHTML = "";
    return null;
  }
  if (data.success === false && !data.oos) {
    paintStatus(head, {
      state: "idle",
      chip: "待命",
      message: formatApiDetail(data.error || data.detail, "尚未拟合"),
    });
    paintGate(head, data.promote_gate || null);
    renderOosCompare(head, data);
    return data;
  }
  const rec = backendLabel(recommendedBackend(data));
  const fitted = data.fitted_at ? String(data.fitted_at).slice(0, 19).replace("T", " ") : "";
  paintStatus(head, {
    state: "ok",
    chip: rec !== "—" ? rec : "已拟合",
    message: fitted ? `上次 ${fitted} · 验证轨 · 不写 live` : "研究草稿 · 不写 live",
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
  renderOosCompare(head, data);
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
        ? `Horizon·T 已就绪 ${ready}/5 · Transformer · BCE · Holdout AUC · 验证轨 · 不写 live`
        : "Horizon·T 待命 · 序列 Transformer · BCE · 验证轨 · 不写 live"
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
  paintStatus(head, {
    state: "busy",
    chip: "拟合中",
    message: `${label} Transformer · BCE · Holdout AUC…`,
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
        ...params.readTauEndFitParams(head),
        holdout_trading_days: params.readHoldoutTradingDays(head),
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
      renderOosCompare(head, data);
      return;
    }
    const rec = backendLabel(recommendedBackend(data));
    paintStatus(head, {
      state: "ok",
      chip: rec !== "—" ? rec : "已拟合",
      message: "研究草稿 · 不写 live",
    });
    paintGate(head, data.promote_gate || null);
    params.restoreTauEndFromFitReport(data, head);
    renderOosCompare(head, data);
    setMeta(`${label} 拟合完成 · 择优 ${rec} · 验证轨 · 不写 live`);
  } catch (err) {
    paintStatus(head, {
      state: "error",
      chip: "失败",
      message: err && err.message ? err.message : "拟合失败",
    });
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
        message: "研究草稿 · 不写 live",
      });
      paintGate(head, dataOut.promote_gate || null);
      renderOosCompare(head, dataOut);
    } catch (err) {
      paintStatus(head, {
        state: "error",
        chip: "失败",
        message: err && err.message ? err.message : "拟合失败",
      });
    } finally {
      busy[head] = false;
      syncFitButtons();
    }
  }
}

function wireActions() {
  document.getElementById("yhat-h-refresh")?.addEventListener("click", () => {
    void refreshAll();
  });
  document.getElementById("yhat-h-retry")?.addEventListener("click", () => {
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
  wireActions();
  applyFocus();
  syncFitButtons();
  void refreshAll().then(() => resumeRunningJobs());
}
