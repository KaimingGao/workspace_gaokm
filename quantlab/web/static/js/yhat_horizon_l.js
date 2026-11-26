/** 模型中心 · Horizon·L · /yhat-hl · ŷ_τ30…90 基线（Ridge+LightGBM；⌘⇧K） */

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

function pickOosSides(data) {
  const oos = (data && data.oos) || {};
  const tree =
    (oos.tree && typeof oos.tree === "object" && oos.tree) ||
    (data.tree_oos && typeof data.tree_oos === "object" && data.tree_oos) ||
    {};
  let ridge =
    (oos.ridge && typeof oos.ridge === "object" && oos.ridge) ||
    (data.ridge_oos && typeof data.ridge_oos === "object" && data.ridge_oos) ||
    {};
  if (
    ridge.auc == null &&
    ridge.brier == null &&
    (oos.auc != null || oos.brier != null) &&
    String(data.recommended_backend || data.backend || oos.recommended_backend || "")
      .toLowerCase() !== "tree"
  ) {
    ridge = oos;
  }
  return { oos, tree, ridge };
}

function recommendedBackend(data) {
  const oos = (data && data.oos) || {};
  return String(
    data.recommended_backend ||
      oos.recommended_backend ||
      data.backend ||
      ""
  ).toLowerCase();
}

function backendLabel(be) {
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
        `<span class="quant-oos-compare-meta-chip">双训中止 · 请先${escapeHtml(hint)}</span>` +
        `</div></div>`;
      return;
    }
    box.innerHTML = err
      ? `<p class="quant-attr-note">${escapeHtml(err)}</p>`
      : "";
    return;
  }
  const { tree, ridge } = pickOosSides(data);
  if (tree.auc == null && ridge.auc == null && tree.brier == null && ridge.brier == null) {
    box.innerHTML = `<p class="quant-attr-note">尚无 Holdout 对照</p>`;
    return;
  }
  const rec = recommendedBackend(data);
  const treeHit = tree.acc_at_50 != null ? tree.acc_at_50 : tree.hit_rate;
  const ridgeHit = ridge.acc_at_50 != null ? ridge.acc_at_50 : ridge.hit_rate;
  const rows = [
    ["AUC", fmtNum(tree.auc), fmtNum(ridge.auc)],
    ["Brier", fmtNum(tree.brier), fmtNum(ridge.brier)],
    ["Acc@0.5", fmtPct(treeHit), fmtPct(ridgeHit)],
  ];
  const gate = data.promote_gate || {};
  const gateBit =
    gate.ok === true
      ? "过闸"
      : gate.ok === false
        ? `未过${Array.isArray(gate.blockers) && gate.blockers[0] ? ` · ${gate.blockers[0]}` : ""}`
        : "";
  box.innerHTML =
    `<div class="quant-oos-compare" aria-label="${escapeHtml(HEAD_LABEL[head])} Holdout">` +
    `<div class="quant-oos-compare-meta">` +
    `<span class="quant-oos-compare-meta-chip">择优 ${escapeHtml(backendLabel(rec))}</span>` +
    (gateBit
      ? `<span class="quant-oos-compare-meta-chip">${escapeHtml(String(gateBit).slice(0, 48))}</span>`
      : "") +
    `<span class="quant-oos-compare-meta-chip">启用在研究枢纽</span>` +
    `</div>` +
    `<table class="quant-oos-compare-table"><thead><tr>` +
    `<th scope="col">指标</th><th scope="col">LightGBM</th><th scope="col">Ridge</th>` +
    `</tr></thead><tbody>` +
    rows
      .map(
        ([k, a, b]) =>
          `<tr><th scope="row">${escapeHtml(k)}</th>` +
          `<td>${escapeHtml(a)}</td><td>${escapeHtml(b)}</td></tr>`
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
      message: `${label}… ${sec}s · ${job.message || "后台双训中"}`,
    });
    await new Promise((r) => setTimeout(r, 1200));
  }
}

async function loadHeadModel(head) {
  const { ok, data } = await apiFetch(`/api/quant/${head}-ridge/model`);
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
    message: fitted ? `上次 ${fitted} · 启用在研究枢纽` : "草稿已存 · 启用在研究枢纽",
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
        ? `Horizon·L 已就绪 ${ready}/5 · Ridge+LightGBM · AUC 择优 · 启用在研究枢纽`
        : "Horizon·L 待命 · 双训后对照 AUC · 启用在研究枢纽"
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
    message: `${label} 双训 LightGBM + Ridge · Holdout AUC 择优…`,
  });
  try {
    await watchingPoolLimitReady;
    const res = await fetch(`/api/quant/${head}-ridge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lookback: params.readFitLookbackDays(head),
        watching_limit: params.readWatchingLimit(),
        ridge_lambda: 1.0,
        minute_period: "5",
        ...params.readTauEndFitParams(head),
        holdout_trading_days: params.readHoldoutTradingDays(head),
        ...params.readCrossSectionFitParams(head),
        persist: false,
        note: `ui horizon factory ${head}`,
      }),
    });
    const posted = await res.json().catch(() => ({}));
    if (!res.ok && !posted.background) {
      throw new Error(formatApiDetail(posted.detail || posted.error, `HTTP ${res.status}`));
    }
    let data = posted;
    if (posted && posted.background) {
      data = await pollJob(`${head}-ridge`, {
        jobId: posted.job && posted.job.id,
        head,
        label,
      });
      const model = await apiFetch(`/api/quant/${head}-ridge/model`);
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
      message: "草稿已存 · 启用在研究枢纽",
    });
    paintGate(head, data.promote_gate || null);
    params.restoreTauEndFromFitReport(data, head);
    renderOosCompare(head, data);
    setMeta(`${label} 拟合完成 · 择优 ${rec} · 启用在研究枢纽`);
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
      const { ok, data } = await apiFetch(`/api/jobs/${head}-ridge?progress=1`);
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
      const result = await pollJob(`${head}-ridge`, {
        jobId: job.id,
        head,
        label,
      });
      const model = await apiFetch(`/api/quant/${head}-ridge/model`);
      const dataOut =
        model.ok && model.data && typeof model.data === "object"
          ? { ...model.data, ...result }
          : result;
      paintStatus(head, {
        state: "ok",
        chip: backendLabel(recommendedBackend(dataOut)),
        message: "草稿已存 · 启用在研究枢纽",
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

export function initYhatHorizonL() {
  params.hydrateTauEndParams();
  params.hydrateHoldoutTradingDays?.();
  params.hydrateFitLookbackDays?.();
  wireHeadSelect();
  wireActions();
  applyFocus();
  syncFitButtons();
  void refreshAll().then(() => resumeRunningJobs());
}
