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
const versionLists = Object.fromEntries(HEADS.map((h) => [h, []]));
const modelCache = Object.fromEntries(HEADS.map((h) => [h, null]));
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

function setArmState(el, { text = "待运行", tone = "idle" } = {}) {
  if (!el) return;
  el.dataset.state = tone;
  el.replaceChildren();
  const label = document.createElement("span");
  label.textContent = text;
  el.append(label);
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

function readHtFeatureSet(head) {
  const section = sectionOf(head);
  const on = section?.querySelector("[data-pool]:checked");
  return String(on?.value || "pool").trim() === "hs300" ? "hs300" : "pool";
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

function highlightLog(text) {
  const re = /\b([A-Za-z_][A-Za-z0-9_]*)(=|:)\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|nan|None)/g;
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
  renderFitConsole(head, {
    success: false,
    error: message,
    log_tail: err && err.logTail ? err.logTail : "",
  });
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

function renderFitConsole(head, data, { running = false, message = "", logTail = "" } = {}) {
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
  const pool = readHtFeatureSet(head);
  renderParamChips(paramsEl, [
    ["因子", readHtFeatureLabel(head)],
    ["池子", pool === "hs300" ? "沪深300" : "大池"],
    ["训练窗", lookEl?.value ? `${lookEl.value}日` : ""],
    ["Holdout", holdEl?.value ? `${holdEl.value}日` : ""],
    ["前缀", tauEl?.textContent?.trim() || ""],
    ["seq", readHtParam(head, "seq_len")],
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

  if (running || !data || failed) {
    const bad = failed && !unset;
    if (statusEl) {
      statusEl.textContent = running ? "拟合中" : bad ? "失败" : "待命";
      statusEl.dataset.state = running ? "busy" : bad ? "error" : "idle";
    }
    if (metaEl) metaEl.textContent = message || (unset ? "尚未拟合" : "");
    setArmState(root.querySelector('[data-arm-state="T"]'), {
      text: running ? "训练中" : bad ? "失败" : "待运行",
      tone: running ? "busy" : bad ? "error" : "idle",
    });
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
  const fitted = data.fitted_at
    ? String(data.fitted_at).slice(0, 19).replace("T", " ")
    : "";
  const nTest = tf.n_test != null ? tf.n_test : tf.n_valid;

  if (statusEl) {
    statusEl.textContent = hasMetrics ? "Holdout 完成" : "待命";
    statusEl.dataset.state = hasMetrics ? "ok" : "idle";
  }
  if (metaEl) {
    const bits = [];
    if (fitted) bits.push(`上次 ${fitted}`);
    if (nTest != null) bits.push(`n=${nTest}`);
    bits.push("验证轨 · 不写 live");
    metaEl.textContent = message || bits.join(" · ");
  }

  const secT = root.querySelector('[data-arm-console="T"]');
  if (secT) secT.classList.toggle("is-lead", hasMetrics);
  setArmState(root.querySelector('[data-arm-state="T"]'), {
    text: hasMetrics ? "完成" : "待运行",
    tone: hasMetrics ? "ok" : "idle",
  });
  paintSideMetrics(root, "T", tf);
  const streamed = String(data.log_tail || "").trim();
  setArmLog(
    root,
    "T",
    streamed || [
      hasMetrics ? "Holdout 完成" : "尚无 Holdout",
      tf?.auc != null ? `AUC ${fmtNum(tf.auc)}` : "",
      tf?.brier != null ? `Brier ${fmtNum(tf.brier)}` : "",
      hitOf(tf) != null ? `Acc@0.5 ${fmtPct(hitOf(tf))}` : "",
      data.device ? `device ${data.device}` : "",
      data.epochs_ran != null ? `epochs ${data.epochs_ran}` : "",
    ]
  );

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
  out.feature_set = readHtFeatureSet(head);
  return out;
}

function versionItemFromData(data) {
  if (!data || data.success === false) return null;
  const fitted = data.fitted_at
    ? String(data.fitted_at).slice(0, 19).replace("T", " ")
    : "";
  const tf = pickTransformerOos(data);
  if (!fitted && !hasOosMetrics(tf)) return null;
  const id = String(data.run_id || fitted || "last").trim() || "last";
  const bits = [fitted || "last"];
  if (tf?.auc != null) bits.push(`AUC ${fmtNum(tf.auc)}`);
  const gate = data.promote_gate || {};
  if (gate.ok === true) bits.push("过闸");
  else if (gate.ok === false) bits.push("未过闸");
  bits.push("验证");
  return { id, label: bits.join(" · "), status: "done", model_id: id, deletable: true };
}

function versionDelBtn(id, stamp) {
  const del = document.createElement("button");
  del.type = "button";
  del.className = "yhat-tf-version-del";
  del.dataset.versionDelete = id;
  del.textContent = "×";
  del.title = "删除该版本（验证草稿）";
  del.setAttribute("aria-label", `删除版本 ${stamp}`);
  return del;
}

function fillVersionSelect(head) {
  const root = sectionOf(head)?.querySelector("[data-version-for]");
  const btn = root?.querySelector(".yhat-tf-version-btn");
  const menu = root?.querySelector(".yhat-tf-version-menu");
  if (!root || !btn || !menu) return;
  const items = versionLists[head] || [];
  const current = String(root.dataset.value || items[0]?.id || "");
  const shown = items.find((it) => String(it.id) === current) || items[0];
  btn.textContent = shown ? String(shown.label || shown.id) : "尚无版本";
  btn.title = shown?.model_id ? String(shown.model_id) : btn.textContent;
  root.dataset.value = shown ? String(shown.id) : "";
  menu.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "yhat-tf-version-empty";
    empty.textContent = "尚无版本";
    menu.append(empty);
    return;
  }
  for (const it of items) {
    const id = String(it.id || "");
    if (!id) continue;
    const row = document.createElement("div");
    row.className = "yhat-tf-version-item";
    row.dataset.versionId = id;
    row.setAttribute("role", "option");
    const on = id === String(root.dataset.value || "");
    row.setAttribute("aria-selected", on ? "true" : "false");
    if (on) row.classList.add("is-current");
    const stamp = document.createElement("span");
    stamp.className = "yhat-tf-version-stamp";
    const stampText = String(it.label || id).split(" · ")[0] || id;
    stamp.textContent = stampText;
    const metric = document.createElement("span");
    metric.className = "yhat-tf-version-metric";
    const aucBit = String(it.label || "")
      .split(" · ")
      .find((b) => b.startsWith("AUC"));
    metric.textContent = aucBit || "";
    const meta = document.createElement("span");
    meta.className = "yhat-tf-version-meta";
    if (it.deletable !== false) {
      row.append(stamp, metric, meta, versionDelBtn(id, stampText));
    } else {
      row.append(stamp, metric, meta);
    }
    menu.append(row);
  }
}

function setVersionFromData(head, data) {
  modelCache[head] = data && typeof data === "object" ? data : null;
  const item = versionItemFromData(data);
  versionLists[head] = item ? [item] : [];
  fillVersionSelect(head);
}

function closeVersionMenus(except) {
  document.querySelectorAll(".yhat-h-page .yhat-tf-version-menu").forEach((menu) => {
    if (except && menu === except) return;
    menu.hidden = true;
    menu.parentElement
      ?.querySelector(".yhat-tf-version-btn")
      ?.setAttribute("aria-expanded", "false");
  });
}

async function onVersionDelete(head, runId) {
  if (!runId) return;
  const items = versionLists[head] || [];
  const it = items.find((row) => String(row.id) === runId);
  const label = String(it?.label || runId);
  if (
    !window.confirm(`删除版本「${label}」？只去掉这条验证草稿。`)
  ) {
    return;
  }
  const { ok, data, error } = await apiFetch(
    `/api/quant/yhat-ht/${encodeURIComponent(head)}/versions`,
    { method: "DELETE" }
  );
  if (!ok) {
    paintStatus(head, {
      state: "warn",
      chip: "删除失败",
      message: formatApiDetail(error || data?.error || data?.detail, "删除失败"),
    });
    return;
  }
  closeVersionMenus();
  paintStatus(head, {
    state: "ok",
    chip: "已删",
    message: data?.note || "验证草稿已清除",
  });
  await loadHeadModel(head);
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
      void onVersionDelete(head, del.dataset.versionDelete || "");
      return;
    }
    const picked = ev.target.closest("[data-version-id]");
    if (picked) {
      closeVersionMenus();
      versionRoot.dataset.value = picked.dataset.versionId || "";
      fillVersionSelect(head);
      const cached = modelCache[head];
      if (cached) renderFitConsole(head, cached);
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
    const msg = `${label}… ${sec}s · ${job.message || "后台 Transformer 训练中"}`;
    paintStatus(head, {
      state: "busy",
      chip: "拟合中",
      message: msg,
    });
    renderFitConsole(head, null, {
      running: true,
      message: msg,
      logTail: job.log_tail || "",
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
    clearFitConsole(head);
    setVersionFromData(head, null);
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
    setVersionFromData(head, data);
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
  renderFitConsole(head, data);
  setVersionFromData(head, data);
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
  const startMsg = `${label} Transformer · BCE · Holdout AUC…`;
  paintStatus(head, {
    state: "busy",
    chip: "拟合中",
    message: startMsg,
  });
  renderFitConsole(head, null, { running: true, message: startMsg });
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
      renderFitConsole(head, data);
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
    renderFitConsole(head, data);
    setVersionFromData(head, data);
    setMeta(`${label} 拟合完成 · 择优 ${rec} · 验证轨 · 不写 live`);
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
      renderFitConsole(head, dataOut);
      setVersionFromData(head, dataOut);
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
  wireVersions();
  wireActions();
  applyFocus();
  syncFitButtons();
  for (const head of HEADS) fillVersionSelect(head);
  void refreshAll().then(() => resumeRunningJobs());
}
