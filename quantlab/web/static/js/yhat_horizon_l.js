/** 模型中心 · Horizon·L · /yhat-hl · ŷ_τ30…90 基线（LightGBM；⌘⇧K） */

import { apiFetch } from "./api_client.js";
import { escapeHtml, formatApiDetail } from "./shared.js";
import { tryMaterializeFailFromJob } from "./quant/horizon_job_fail.js";
import {
  buildHorizonVersionItem,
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

function pickTreeOos(data) {
  const oos = (data && data.oos) || {};
  const tree =
    (oos.tree && typeof oos.tree === "object" && oos.tree) ||
    (data.tree_oos && typeof data.tree_oos === "object" && data.tree_oos) ||
    null;
  if (tree && (tree.auc != null || tree.brier != null || tree.accuracy != null)) {
    return tree;
  }
  if (oos && (oos.auc != null || oos.brier != null || oos.accuracy != null)) {
    return oos;
  }
  return tree || {};
}

function paintSideMetrics(root, tag, side) {
  const hit = hitOf(side);
  setMetric(root, tag, "auc", fmtNum(side?.auc));
  setMetric(root, tag, "brier", fmtNum(side?.brier));
  setMetric(root, tag, "acc", fmtPct(hit));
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
  setConsoleHtml(el, text, text ? escapeHtml(text).replace(/\n/g, "<br>") : "");
  if (text && stick) el.scrollTop = el.scrollHeight;
}

function clearFitConsole(head) {
  renderFitConsole(head, null, { running: false, message: "尚未拟合" });
}

function fitSummaryLines(data, tree, hasMetrics) {
  const lines = [
    hasMetrics ? "Holdout 完成" : "尚无 Holdout",
    tree?.auc != null ? `AUC ${fmtNum(tree.auc)}` : "",
    tree?.brier != null ? `Brier ${fmtNum(tree.brier)}` : "",
    hitOf(tree) != null ? `Acc@0.5 ${fmtPct(hitOf(tree))}` : "",
  ];
  if (!data || typeof data !== "object") return lines;
  if (data.l1_hit_rate != null && Number.isFinite(Number(data.l1_hit_rate))) {
    lines.push(`L1命中 ${Math.round(Number(data.l1_hit_rate) * 100)}%`);
  }
  const l1n =
    (Number(data.l1_head_hit) || 0) + (Number(data.l1_stitch_hit) || 0);
  if (l1n || data.rebuild_5m != null) {
    lines.push(`L1=${l1n} · 5m回退=${Number(data.rebuild_5m) || 0}`);
  }
  if (data.lookback != null) lines.push(`lookback ${data.lookback}`);
  if (data.tau_end_hm) lines.push(`前缀→${data.tau_end_hm}`);
  return lines;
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
  const poolOn = sectionOf(head)?.querySelector("[data-pool]:checked");
  const pool = String(poolOn?.value || "pool").trim() === "hs300" ? "沪深300" : "大池";
  renderParamChips(paramsEl, [
    ["池子", pool],
    ["训练窗", lookEl?.value ? `${lookEl.value}日` : ""],
    ["Holdout", holdEl?.value ? `${holdEl.value}日` : ""],
    ["前缀", tauEl?.textContent?.trim() || ""],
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
    setArmState(root.querySelector('[data-arm-state="L"]'), {
      text: running ? "训练中" : bad ? "失败" : "待运行",
      tone: running ? "busy" : bad ? "error" : "idle",
    });
    if (!running) paintSideMetrics(root, "L", null);
    root.querySelector('[data-arm-console="L"]')?.classList.remove("is-lead");
    let streamed = String(logTail || (data && data.log_tail) || "").trim();
    if (!streamed) {
      streamed = running
        ? message || "后台 LightGBM 训练中…"
        : bad
          ? err || "拟合失败"
          : "待命 · 点拟合后在此输出进度";
    } else if (!running && bad && err && !streamed.includes(err)) {
      streamed = `${streamed}\n${err}`;
    }
    setArmLog(root, "L", streamed);
    if (verdict) {
      verdict.textContent = running
        ? "LightGBM · logistic · Holdout"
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

  const tree = pickTreeOos(data);
  const hasMetrics = hasOosMetrics(tree);
  const fitted = localFitStamp(data.fitted_at);

  if (statusEl) {
    statusEl.textContent = hasMetrics ? "Holdout 完成" : "待命";
    statusEl.dataset.state = hasMetrics ? "ok" : "idle";
  }
  if (metaEl) {
    const bits = [];
    if (fitted) bits.push(`上次 ${fitted}`);
    bits.push("LightGBM");
    bits.push("启用在研究枢纽");
    metaEl.textContent = message || bits.join(" · ");
  }

  const secL = root.querySelector('[data-arm-console="L"]');
  if (secL) secL.classList.toggle("is-lead", hasMetrics);

  setArmState(root.querySelector('[data-arm-state="L"]'), {
    text: hasMetrics ? "完成" : "待运行",
    tone: hasMetrics ? "ok" : "idle",
  });
  paintSideMetrics(root, "L", tree);
  const streamed = String(data.log_tail || "").trim();
  setArmLog(
    root,
    "L",
    streamed || fitSummaryLines(data, tree, hasMetrics)
  );

  const gate = data.promote_gate || {};
  const gateBit =
    gate.ok === true
      ? "过闸"
      : gate.ok === false
        ? `未过${Array.isArray(gate.blockers) && gate.blockers[0] ? ` · ${gate.blockers[0]}` : ""}`
        : "";
  if (verdict) {
    const parts = ["LightGBM · logistic"];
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

/** 与后端 archive 同一套 id 规整：fitted_at 里不安全字符换成 `_`。 */
function normVid(raw) {
  return String(raw || "")
    .replace(/[^0-9A-Za-z._+-]+/g, "_")
    .replace(/^[._]+|[._]+$/g, "")
    .slice(0, 96);
}

function versionItemFromData(data) {
  if (!data) return null;
  const fittedRaw = String(data.fitted_at || "").trim();
  const tree = pickTreeOos(data);
  if (
    data.success === false &&
    !data.last_report_exists &&
    !hasOosMetrics(tree)
  ) {
    return null;
  }
  if (!fittedRaw && !hasOosMetrics(tree)) return null;
  const gate = data.promote_gate || {};
  // 研究草稿可删（last / shadow）；仅 live 且无 last 时不挂 ×
  const deletable = !!(
    data.last_report_exists ||
    data.shadow ||
    (data.success && !data.promoted)
  );
  return buildHorizonVersionItem({
    fittedAt: fittedRaw,
    auc: tree?.auc,
    gateOk: gate.ok === true ? true : gate.ok === false ? false : null,
    arm: "L",
    id: normVid(data.version_id || data.run_id || fittedRaw || "last") || "last",
    deletable,
  });
}

function fillVersionSelect(head) {
  fillHorizonVersionSelect({
    root: sectionOf(head)?.querySelector("[data-version-for]"),
    items: versionLists[head] || [],
    deleteTitle: "删除该版本（研究草稿）",
  });
}

function setVersionFromData(head, data) {
  modelCache[head] = data && typeof data === "object" ? data : null;
  const item = versionItemFromData(data);
  const rest = (versionLists[head] || []).filter(
    (it) => !item || String(it.id) !== String(item.id)
  );
  versionLists[head] = item ? [item, ...rest] : rest;
  fillVersionSelect(head);
}

/** 拉归档列表；当前草稿默认置顶，但已删掉的归档不再回填。 */
async function loadVersionList(head) {
  const { ok, data } = await apiFetch(
    `/api/quant/yhat-hl/${encodeURIComponent(head)}/versions`
  );
  if (!ok || !data || !Array.isArray(data.items)) return;
  const mapped = data.items.map((row) =>
    buildHorizonVersionItem({
      fittedAt: row.fitted_at || "",
      auc: row.auc,
      gateOk: row.gate_ok === true ? true : row.gate_ok === false ? false : null,
      arm: "L",
      id: row.id,
      deletable: row.deletable !== false,
    })
  );
  const cached = modelCache[head];
  const item = versionItemFromData(cached);
  const vid = cached && cached.version_id ? String(cached.version_id) : "";
  const archived = item && mapped.some((it) => String(it.id) === String(item.id));
  const keepCurrent = item && (!vid || archived);
  versionLists[head] = keepCurrent
    ? [item, ...mapped.filter((it) => String(it.id) !== String(item.id))]
    : mapped;
  fillVersionSelect(head);
}

async function previewVersion(head, runId) {
  if (!runId) return;
  const { ok, data } = await apiFetch(
    `/api/quant/yhat-hl/versions/preview?head=${encodeURIComponent(
      head
    )}&run_id=${encodeURIComponent(runId)}`
  );
  if (!ok || !data || data.success === false) return;
  modelCache[head] = data;
  renderFitConsole(head, data);
  paintGate(head, data.promote_gate || null);
  paintStatus(head, {
    state: "ok",
    chip: "回看",
    message: `回看 ${localFitStamp(data.fitted_at)} · 不改当前草稿`,
  });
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
  const currentItem = versionItemFromData(modelCache[head]);
  const isCurrent = !!currentItem && String(currentItem.id) === runId;
  const archivedCurrent = !!(modelCache[head] && modelCache[head].version_id);
  if (
    !window.confirm(
      isCurrent && !archivedCurrent
        ? `删除版本「${label}」？只清除当前研究草稿，执行槽未动。`
        : `删除版本「${label}」？只去掉这条归档，执行槽未动。`
    )
  ) {
    return;
  }
  const url =
    isCurrent && !archivedCurrent
      ? `/api/quant/yhat-hl/${encodeURIComponent(head)}/versions`
      : `/api/quant/yhat-hl/${encodeURIComponent(head)}/versions?run_id=${encodeURIComponent(
          runId
        )}`;
  const { ok, data, error } = await apiFetch(url, { method: "DELETE" });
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
    message:
      data?.note ||
      (isCurrent && !archivedCurrent ? "研究草稿已清除" : "归档已删除"),
  });
  if (isCurrent && !archivedCurrent) {
    await loadHeadModel(head);
  } else {
    await loadVersionList(head);
  }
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
      const cached = modelCache[head];
      const cachedId = versionItemFromData(cached)?.id || "";
      if (cached && cachedId === String(picked.dataset.versionId || "")) {
        renderFitConsole(head, cached);
      } else {
        void previewVersion(head, picked.dataset.versionId || "");
      }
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

function readHlFeatureSet(head) {
  const sec = sectionOf(head);
  const on = sec?.querySelector("[data-pool]:checked");
  return String(on?.value || "pool").trim() === "hs300" ? "hs300" : "pool";
}

function readHlParams(head) {
  return { feature_set: readHlFeatureSet(head) };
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
    const msg = `${label}… ${sec}s · ${job.message || "后台 LightGBM 训练中"}`;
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
  const { ok, data } = await apiFetch(`/api/quant/${head}-lgb/model`);
  if (!ok || !data || typeof data !== "object") {
    paintStatus(head, {
      state: "idle",
      chip: "待命",
      message: "尚未拟合",
    });
    paintGate(head, null);
    clearFitConsole(head);
    setVersionFromData(head, null);
    await loadVersionList(head);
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
  const fitted = localFitStamp(data.fitted_at);
  paintStatus(head, {
    state: "ok",
    chip: "LightGBM",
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
  renderFitConsole(head, data);
  setVersionFromData(head, data);
  await loadVersionList(head);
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
        ? `Horizon·L 已就绪 ${ready}/5 · LightGBM · 启用在研究枢纽`
        : "Horizon·L 待命 · LightGBM · 启用在研究枢纽"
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
  const tauEndParams = params.readTauEndFitParams(head);
  const startMsg = `${label} LightGBM · 前缀${tauEndParams.tau_end_hm || "—"}…`;
  paintStatus(head, {
    state: "busy",
    chip: "拟合中",
    message: startMsg,
  });
  renderFitConsole(head, null, { running: true, message: startMsg });
  try {
    await watchingPoolLimitReady;
    const res = await fetch(`/api/quant/${head}-lgb`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lookback: params.readFitLookbackDays(head),
        watching_limit: params.readWatchingLimit(),
        minute_period: "5",
        ...tauEndParams,
        holdout_trading_days: params.readHoldoutTradingDays(head),
        ...params.readCrossSectionFitParams(head),
        ...readHlParams(head),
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
      data = await pollJob(`${head}-lgb`, {
        jobId: posted.job && posted.job.id,
        head,
        label,
      });
      const model = await apiFetch(`/api/quant/${head}-lgb/model`);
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
    paintStatus(head, {
      state: "ok",
      chip: "LightGBM",
      message: "草稿已存 · 启用在研究枢纽",
    });
    paintGate(head, data.promote_gate || null);
    params.restoreTauEndFromFitReport(data, head, { force: true });
    renderFitConsole(head, data);
    setVersionFromData(head, data);
    setMeta(`${label} 拟合完成 · LightGBM · 启用在研究枢纽`);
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
      const { ok, data } = await apiFetch(`/api/jobs/${head}-lgb?progress=1`);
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
      renderFitConsole(head, null, {
        running: true,
        message: job.message || "后台拟合进行中…",
        logTail: job.log_tail || "",
      });
      const label = HEAD_LABEL[head];
      const result = await pollJob(`${head}-lgb`, {
        jobId: job.id,
        head,
        label,
      });
      if (result && result.success === false) {
        paintStatus(head, {
          state: "error",
          chip: "失败",
          message: formatApiDetail(result.error || result.detail, "拟合失败"),
        });
        paintGate(head, result.promote_gate || null);
        renderFitConsole(head, result);
        continue;
      }
      const model = await apiFetch(`/api/quant/${head}-lgb/model`);
      const dataOut =
        model.ok && model.data && typeof model.data === "object"
          ? { ...model.data, ...result }
          : result;
      paintStatus(head, {
        state: "ok",
        chip: "LightGBM",
        message: "草稿已存 · 启用在研究枢纽",
      });
      paintGate(head, dataOut.promote_gate || null);
      renderFitConsole(head, dataOut);
      setVersionFromData(head, dataOut);
      void loadVersionList(head);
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

export function initYhatHorizonL() {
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
