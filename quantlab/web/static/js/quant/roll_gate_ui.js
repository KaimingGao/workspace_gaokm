import { setProStatusChip } from "./factor_corr_ui.js";
import {
  unwrapJobSnap,
  isJobHeartbeatStale,
  fmtDuration,
  jobTimings,
} from "./cluster_job_ui.js";

/** 回测中心 · 滚动回测（沪深300 walk-forward，ŷ>0.1% ∧ 名次<6，不写模型） */
export function installRollGateUi(q) {
  const { on, apiFetch, escapeHtml } = q;
  const chip = document.getElementById("quant-rg-chip");
  const msgEl = document.getElementById("quant-rg-msg");
  const ranEl = document.getElementById("quant-rg-ran");
  const ranMenu = document.getElementById("quant-rg-ran-menu");
  const btn = document.getElementById("quant-rg-run");
  const progressEl = document.getElementById("quant-rg-progress");
  const windowEl = document.getElementById("quant-rg-window");
  const armsBadgeEl = document.getElementById("quant-rg-arms-badge");
  const foldHost = document.getElementById("quant-rg-fold-table");
  const foldChart = document.getElementById("quant-rg-fold-chart");
  const dayHost = document.getElementById("quant-rg-day-table");
  const dayStrip = document.getElementById("quant-rg-day-strip");
  const daysHint = document.getElementById("quant-rg-days-hint");
  const section = document.getElementById("quant-section-roll-gate");
  const ARM_HEADS = ["oo", "tc", "oo_rank", "tc_rank"];
  const lookbackEl = document.getElementById("quant-rg-lookback");
  const holdoutEl = document.getElementById("quant-rg-holdout");
  const foldsEl = document.getElementById("quant-rg-folds");
  const ensemblesEl = document.getElementById("quant-rg-ensembles");
  const armEls = Object.fromEntries(
    ARM_HEADS.map((head) => [
      head,
      document.querySelector(`[data-rg-arm="${head}"]`),
    ])
  );

  if (
    !chip ||
    !msgEl ||
    !btn ||
    !section ||
    !lookbackEl ||
    !holdoutEl ||
    !foldsEl ||
    !ensemblesEl ||
    ARM_HEADS.some((head) => !armEls[head])
  ) {
    return { refresh: async () => {}, start: async () => {} };
  }

  let busy = false;
  let pollTimer = null;
  let pollGen = 0;
  let lastDoc = null;
  let hubArms = null;
  let dayArm = "oo";
  let pollFailStreak = 0;
  /** 历史执行记录（新→旧）与固定查看的 run_id；空 = 跟随最新。 */
  let historyRuns = [];
  let pinnedRunId = "";
  let historySeq = 0;
  const POLL_FAIL_LIMIT = 8;
  const ARM_HEAD_LABEL = {
    oo: "ŷ_oo",
    tc: "ŷ_τc",
    oo_rank: "ŷ_oo_rank",
    tc_rank: "ŷ_τc_rank",
  };
  const ARM_MODEL_LABEL = {
    oo: { R: "Ridge", L: "LightGBM", T: "Transformer" },
    tc: { R: "Ridge", L: "LightGBM", T: "Transformer" },
    oo_rank: { R: "名次 Ridge", L: "LambdaMART", T: "T·LambdaRank" },
    tc_rank: { R: "名次 Ridge", L: "LambdaMART", T: "T·LambdaRank" },
  };

  function normalizeRollArm(raw) {
    const arm = String(raw || "").trim().toUpperCase();
    return arm === "R" || arm === "L" ? arm : "";
  }

  function readRollArms() {
    return Object.fromEntries(
      ARM_HEADS.map((head) => [head, normalizeRollArm(armEls[head].value)])
    );
  }

  function applyDefaultArms(raw) {
    ARM_HEADS.forEach((head) => {
      armEls[head].value = normalizeRollArm(raw && raw[head]) || "R";
    });
    syncArmSegButtons();
  }

  /** 把隐藏 select 的取值同步到可视分段按钮的 aria-pressed。 */
  function syncArmSegButtons() {
    ARM_HEADS.forEach((head) => {
      const sel = armEls[head];
      if (!sel) return;
      const val = normalizeRollArm(sel.value) || "R";
      const seg = sel.closest(".quant-rg-arm-seg");
      if (!seg) return;
      seg.querySelectorAll(".quant-rg-arm-seg-btn").forEach((btn) => {
        const on = btn.getAttribute("data-val") === val;
        btn.setAttribute("aria-pressed", on ? "true" : "false");
      });
    });
  }

  function setStatus(state, shortLabel, detail) {
    setProStatusChip(chip, state, shortLabel);
    msgEl.textContent = detail || shortLabel || "";
  }

  /** 四头臂徽标：结果显示当次快照，无结果时预览滚动回测下拉。 */
  function paintArmsBadge(doc) {
    if (!armsBadgeEl) return;
    const fromDoc = doc && doc.params && doc.params.arms;
    const arms = doc
      ? fromDoc && typeof fromDoc === "object"
        ? fromDoc
        : null
      : readRollArms();
    const letters = arms
      ? ARM_HEADS.map((h) => String(arms[h] || "").trim().toUpperCase())
      : [];
    if (!letters.length || !letters.every(Boolean)) {
      armsBadgeEl.hidden = true;
      armsBadgeEl.textContent = "";
      return;
    }
    const unsupported = letters.some((a) => a !== "R" && a !== "L");
    const seq = ARM_HEADS.map((head, i) => {
      const arm = letters[i];
      const model = (ARM_MODEL_LABEL[head] || {})[arm] || "未知";
      const tip = `${ARM_HEAD_LABEL[head]} · Arm·${arm}（${model}）`;
      return `<span class="quant-rg-arms-badge-arm" data-arm="${escapeHtml(arm)}" title="${escapeHtml(tip)}">${escapeHtml(arm)}</span>`;
    }).join('<span class="quant-rg-arms-badge-sep" aria-hidden="true">.</span>');
    armsBadgeEl.hidden = false;
    armsBadgeEl.classList.toggle("is-warn", unsupported);
    armsBadgeEl.innerHTML =
      '<span class="quant-rg-arms-badge-k">四头臂</span>' +
      `<span class="quant-rg-arms-badge-seq">${seq}</span>` +
      (unsupported
        ? '<span class="quant-rg-arms-badge-hint">滚动回测仅 R / L</span>'
        : "");
    armsBadgeEl.title = `顺序：${ARM_HEADS.map((h) => ARM_HEAD_LABEL[h]).join(" · ")}`;
  }

  async function loadHubArms() {
    try {
      const { ok, data } = await apiFetch("/api/quant/hub/arms");
      if (ok && data && data.arms && typeof data.arms === "object") {
        hubArms = data.arms;
        if (!lastDoc) applyDefaultArms(hubArms);
        paintArmsBadge(lastDoc);
      }
    } catch (_) {
      /* 臂默认值读取失败不阻塞主流程 */
    }
  }

  function ranIso(doc) {
    if (!doc || typeof doc !== "object") return "";
    return String(doc.finished_at || doc.updated_at || doc.saved_at || "").trim();
  }

  /** 时间展示：完成时刻优先，否则最近落盘；本地时区，精确到分。 */
  function fmtRanLocal(iso) {
    const raw = String(iso || "").trim();
    if (!raw) return "";
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) {
      return raw.replace("T", " ").replace(/\.\d+.*$/, "").slice(0, 16);
    }
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function fmtRanParams(run) {
    const bits = [];
    const src = run || {};
    if (src.lookback != null) bits.push(`LB${src.lookback}`);
    if (src.holdout != null) bits.push(`HD${src.holdout}`);
    if (src.folds != null) bits.push(`F${src.folds}`);
    if (src.ensembles != null) bits.push(`EN${src.ensembles}`);
    return bits.join("/");
  }

  function runLabel(run) {
    const stamp = fmtRanLocal(run && (run.finished_at || run.saved_at));
    const params = fmtRanParams(run);
    return `${stamp || "未标时间"}${params ? ` · ${params}` : ""}`;
  }

  function pickedRunId() {
    if (pinnedRunId) return pinnedRunId;
    const iso = ranIso(lastDoc);
    const hit = iso
      ? historyRuns.find((r) => String(r.finished_at || "") === iso)
      : null;
    return String((hit || historyRuns[0] || {}).run_id || "");
  }

  function closeHistoryMenu() {
    if (!ranMenu) return;
    ranMenu.hidden = true;
    ranEl?.classList.remove("is-open");
    ranEl?.setAttribute("aria-expanded", "false");
  }

  function paintRan(doc) {
    if (!ranEl) return;
    let rid = pinnedRunId;
    if (!rid) {
      const iso = doc === undefined ? ranIso(lastDoc) : ranIso(doc);
      const hit = iso
        ? historyRuns.find((r) => String(r.finished_at || "") === iso)
        : null;
      rid = String((hit || historyRuns[0] || {}).run_id || "");
    }
    const run = historyRuns.find((r) => String(r.run_id || "") === rid);
    if (!run) {
      ranEl.innerHTML = '<span class="quant-rg-ran-stamp">上次 —</span>';
      ranEl.title = "尚无执行记录";
      return;
    }
    const stamp = fmtRanLocal(run.finished_at || run.saved_at) || "—";
    const params = fmtRanParams(run);
    ranEl.innerHTML =
      `<span class="quant-rg-ran-stamp">${escapeHtml(stamp)}</span>` +
      (params ? `<span class="quant-rg-ran-meta">${escapeHtml(params)}</span>` : "");
    ranEl.title = `历史执行：${stamp}${params ? ` · ${params}` : ""}`;
  }

  function historyChip(label, pct) {
    if (pct == null || !Number.isFinite(Number(pct))) return "";
    const tone = Number(pct) >= 50 ? "is-ok" : "is-bad";
    return `<span class="quant-rg-ran-chip ${tone}">${escapeHtml(label)} ${Number(pct).toFixed(1)}%</span>`;
  }

  function historyRow(run) {
    const rid = String(run.run_id || "");
    const selected = rid === pickedRunId();
    const stamp = fmtRanLocal(run.finished_at || run.saved_at) || "未标时间";
    const params = fmtRanParams(run) || "—";
    const chips = [
      historyChip("胜", run.oo_hit_pct),
      historyChip("笔", run.oo_pick_hit_pct),
    ].join("");
    return `<div class="quant-rg-ran-item${selected ? " is-current" : ""}" role="option" aria-selected="${selected ? "true" : "false"}" data-run-id="${escapeHtml(rid)}" title="查看该次结果">
      <span class="quant-rg-ran-item-stamp">${escapeHtml(stamp)}</span>
      <span class="quant-rg-ran-item-meta">${escapeHtml(params)}</span>
      <span class="quant-rg-ran-item-chips">${chips}</span>
      <span class="quant-rg-ran-item-mark" aria-hidden="true"></span>
    </div>`;
  }

  function paintHistoryUi() {
    if (!ranEl) return;
    if (ranMenu) {
      ranMenu.innerHTML = historyRuns.length
        ? historyRuns.map(historyRow).join("")
        : '<div class="quant-rg-ran-empty">尚无执行记录</div>';
    }
    ranEl.disabled = busy || !historyRuns.length;
    paintRan();
  }

  async function loadHistory() {
    const seq = ++historySeq;
    try {
      const { ok, data } = await apiFetch("/api/quant/roll-gate/history");
      if (seq !== historySeq) return;
      if (ok && data && Array.isArray(data.runs)) historyRuns = data.runs;
    } catch (_) {
      /* 历史列表失败不阻塞主流程 */
    }
    if (
      pinnedRunId &&
      !historyRuns.some((r) => String(r.run_id || "") === pinnedRunId)
    ) {
      pinnedRunId = "";
    }
    paintHistoryUi();
  }

  /** 选中/装载某次结果时，把 LB / HD / 轮数 / EN / 四头臂对齐该次配置。 */
  function syncRunParams(doc) {
    const p = doc && doc.params ? doc.params : null;
    if (!p) return;
    const apply = (el, raw, min, max) => {
      const n = Number(raw);
      if (!el || !Number.isInteger(n) || n < min || n > max) return;
      el.value = String(n);
    };
    apply(lookbackEl, p.lookback, 100, 1000);
    apply(holdoutEl, p.holdout, 1, 10);
    apply(foldsEl, p.folds, 1, 30);
    apply(ensemblesEl, p.ensembles, 1, 3);
    const savedArms = p.arms && typeof p.arms === "object" ? p.arms : null;
    if (savedArms) {
      ARM_HEADS.forEach((head) => {
        const arm = normalizeRollArm(savedArms[head]);
        if (arm) armEls[head].value = arm;
      });
      syncArmSegButtons();
    }
  }

  async function viewHistory(runId) {
    const rid = String(runId || "").trim();
    if (!rid) return;
    pinnedRunId = rid;
    closeHistoryMenu();
    try {
      const { ok, data, error } = await apiFetch(
        `/api/quant/roll-gate/history/${encodeURIComponent(rid)}`
      );
      if (!ok || !data || data.exists === false) {
        pinnedRunId = "";
        paintHistoryUi();
        setStatus(
          "warn",
          "读取失败",
          String(error || data?.detail || "历史结果不可读")
        );
        return;
      }
      applyDoc(data);
      syncRunParams(data);
      const run = historyRuns.find((r) => String(r.run_id || "") === rid);
      setStatus(
        "ok",
        "历史结果",
        run ? runLabel(run) : fmtRanLocal(ranIso(data))
      );
    } catch (err) {
      setStatus("warn", "读取失败", String((err && err.message) || err || ""));
    }
  }

  function toggleHistoryMenu() {
    if (!ranMenu || ranEl.disabled) return;
    if (!ranMenu.hidden) {
      closeHistoryMenu();
      return;
    }
    paintHistoryUi();
    ranMenu.hidden = false;
    ranEl.classList.add("is-open");
    ranEl.setAttribute("aria-expanded", "true");
  }

  function setBusy(on) {
    busy = !!on;
    btn.disabled = busy;
    lookbackEl.disabled = busy;
    holdoutEl.disabled = busy;
    foldsEl.disabled = busy;
    ensemblesEl.disabled = busy;
    ARM_HEADS.forEach((head) => {
      armEls[head].disabled = busy;
    });
    if (ranEl) ranEl.disabled = busy || !historyRuns.length;
    section.classList.toggle("is-busy", busy);
  }

  function readRunParams() {
    const lookback = Number(lookbackEl.value);
    const holdout = Number(holdoutEl.value);
    const folds = Number(foldsEl.value);
    const ensembles = Number(ensemblesEl.value);
    const arms = readRollArms();
    const validLookback = (n) => Number.isInteger(n) && n >= 100 && n <= 1000;
    const validHoldout = (n) => Number.isInteger(n) && n >= 1 && n <= 10;
    const validFolds = (n) => Number.isInteger(n) && n >= 1 && n <= 30;
    const validEnsembles = (n) => Number.isInteger(n) && n >= 1 && n <= 3;
    if (!validLookback(lookback) || !validHoldout(holdout) || !validFolds(folds) || !validEnsembles(ensembles)) {
      let invalidEl = lookbackEl;
      let errMsg = "训练窗需为 100–1000 的整数";
      if (!validLookback(lookback)) {
        invalidEl = lookbackEl;
        errMsg = "训练窗需为 100–1000 的整数";
      } else if (!validHoldout(holdout)) {
        invalidEl = holdoutEl;
        errMsg = "Holdout 需为 1–10 的整数";
      } else if (!validFolds(folds)) {
        invalidEl = foldsEl;
        errMsg = "验证轮数需为 1–30 的整数";
      } else {
        invalidEl = ensemblesEl;
        errMsg = "Ensemble 模型数需为 1–3 的整数";
      }
      setStatus("error", "参数无效", errMsg);
      invalidEl.focus();
      invalidEl.reportValidity();
      return null;
    }
    const invalidArm = ARM_HEADS.find((head) => !arms[head]);
    if (invalidArm) {
      setStatus("error", "参数无效", "四头模型臂需分别选择 R 或 L");
      armEls[invalidArm].focus();
      return null;
    }
    return { lookback, holdout, folds, ensembles, arms };
  }

  function parseRgPhase(message, cur, tot) {
    const msg = String(message || "").trim();
    const low = msg.toLowerCase();
    if (/排队|启动|入队/.test(msg)) {
      return { chip: "QUEUE", label: "排队", stage: "queue", step: 0 };
    }
    if (/日线/.test(msg) && !/fold/.test(low)) {
      return { chip: "LOAD", label: "拉日线", stage: "prep", step: 0 };
    }
    if (/建\s*oo|oo\s*日面板/.test(msg)) {
      return { chip: "PANEL", label: "建 oo 面板", stage: "prep", step: 0 };
    }
    if (/建\s*τc|建\s*tc|τc\s*日面板|tc\s*日面板/.test(msg)) {
      return { chip: "PANEL", label: "建 τc 面板", stage: "prep", step: 0 };
    }
    if (/打分|score/.test(msg)) {
      return {
        chip: tot ? `F${cur}/${tot}` : "SCORE",
        label: "打分",
        stage: "score",
        step: 5,
      };
    }
    if (/拟合|fit|lambdarank|ridge|lightgbm|lgb/i.test(msg)) {
      let label = "拟合";
      let step = 1;
      if (/OO\s*LightGBM|oo\s*lightgbm|OO\s*LGB|oo\s*lgb/i.test(msg)) {
        label = "拟合 ŷ_oo";
        step = 1;
      } else if (/OO\s*Ridge|oo\s*ridge/i.test(msg)) {
        label = "拟合 ŷ_oo";
        step = 1;
      } else if (/oo\s*名次\s*Ridge|oo\s*rank\s*ridge/i.test(msg)) {
        label = "拟合 oo 名次";
        step = 2;
      } else if (/OO\s*Lambda|oo\s*lambda/i.test(msg)) {
        label = "拟合 oo LambdaMART";
        step = 2;
      } else if (
        /τc\s*LightGBM|tc\s*lightgbm|τc\s*LGB|tc\s*lgb|τc\s*Ridge|tc\s*ridge/i.test(
          msg
        )
      ) {
        label = "拟合 ŷ_τc";
        step = 3;
      } else if (/τc\s*名次\s*Ridge|tc\s*名次\s*Ridge|tc\s*rank\s*ridge/i.test(msg)) {
        label = "拟合 τc 名次";
        step = 4;
      } else if (/τc\s*Lambda|tc\s*lambda/i.test(msg)) {
        label = "拟合 τc LambdaMART";
        step = 4;
      }
      return {
        chip: tot ? `F${cur}/${tot}` : "FIT",
        label,
        stage: "fit",
        step,
      };
    }
    if (/完成/.test(msg)) {
      return { chip: "DONE", label: "完成", stage: "done", step: 6 };
    }
    if (cur <= 0) {
      return { chip: "PREP", label: msg || "准备", stage: "prep", step: 0 };
    }
    return {
      chip: tot ? `F${cur}/${tot}` : "RUN",
      label: msg || "运行中",
      stage: "run",
      step: 0,
    };
  }

  /** 准备阶段（拉日线 + 建两块面板）占整体进度的比例；折区间从这点往后排，开跑首折时不回退。 */
  const PREP_SHARE = 0.08;

  function prepPctHint(stage, message) {
    const msg = String(message || "");
    const end = PREP_SHARE * 100;
    if (stage === "queue") return end * 0.25;
    if (/日线/.test(msg)) return end * 0.55;
    if (/建\s*oo|oo\s*日面板/.test(msg)) return end * 0.8;
    if (/建\s*τc|建\s*tc|τc\s*日面板/.test(msg)) return end * 0.95;
    if (stage === "prep") return end * 0.7;
    return null;
  }

  /** 折内细进度：准备 / 4 段拟合 / 打分 → 落在折区间内，避免长时间钉死在折边界 */
  function foldAwarePct(cur, tot, phase, rawPct) {
    const t = Math.max(1, tot);
    const prepPct = PREP_SHARE * 100;
    const raw = Number(rawPct);
    const floor = Number.isFinite(raw) ? raw : 0;
    if (cur <= 0) {
      const hint = prepPctHint(phase.stage, phase.label);
      return Math.max(floor, hint != null ? hint : prepPct * 0.5);
    }
    // 准备占 PREP_SHARE，剩余区间均分给各折
    const base = prepPct + ((cur - 1) / t) * (100 - prepPct);
    const span = (100 - prepPct) / t;
    let frac = 0.08;
    if (phase.stage === "fit") {
      const step = Math.max(1, Math.min(4, Number(phase.step) || 1));
      frac = (step - 0.35) / 5;
    } else if (phase.stage === "score") {
      frac = 0.88;
    } else if (phase.stage === "done") {
      frac = 1;
    }
    const soft = base + span * frac;
    // 折内按阶段推进，不越过本折终点（Job 宏进度是折边界，不能再当折内下限）
    return Math.min(base + span * 0.97, soft);
  }

  function paintProgress(job) {
    if (!progressEl) return;
    if (!job || String(job.status || "") !== "running") {
      progressEl.hidden = true;
      progressEl.classList.remove("is-warn", "is-prep", "is-fit");
      progressEl.textContent = "";
      return;
    }
    const cur = Math.max(0, Number(job.current) || 0);
    const tot = Math.max(0, Number(job.total) || 0) || 3;
    const msg = String(job.message || "").trim();
    const phase = parseRgPhase(msg, cur, tot);
    const { elapsed, heartbeat } = jobTimings(job);
    const pct = Math.max(
      0,
      Math.min(100, foldAwarePct(cur, tot, phase, job.pct))
    );
    const alive = heartbeat == null || heartbeat < 120;
    const longFit = phase.stage === "fit" && alive;

    const foldPills = Array.from({ length: tot }, (_, i) => {
      const n = i + 1;
      const st = cur > n ? "is-done" : cur === n ? "is-active" : "is-pending";
      const title =
        st === "is-done"
          ? `折 ${n} 完成`
          : st === "is-active"
            ? `折 ${n} · ${phase.label}`
            : `折 ${n} 待跑`;
      return `<span class="quant-rg-fold-pill ${st}" title="${escapeHtml(title)}"><span class="quant-rg-fold-pill-n">${n}</span></span>`;
    }).join("");

    const facts = [];
    if (tot > 0) {
      facts.push(
        cur > 0
          ? `折 <strong>${cur}</strong>/${tot}`
          : `准备 · 共 <strong>${tot}</strong> 折`
      );
    }
    if (elapsed != null) facts.push(`已用 <strong>${fmtDuration(elapsed)}</strong>`);
    if (heartbeat != null) {
      const hbCls = heartbeat >= 180 ? " quant-job-hb-stale" : "";
      facts.push(
        `<span class="${hbCls.trim()}">心跳 <strong>${fmtDuration(heartbeat)}</strong></span>`
      );
    }
    if (longFit) {
      facts.push("<span class=\"quant-rg-alive\">计算中</span>");
    }

    const hint =
      phase.stage === "fit"
        ? "单折按调仓当前臂重训四头；心跳在刷新即未卡死"
        : phase.stage === "prep"
          ? "准备阶段：拉沪深300日线并建面板"
          : "";
    const detail = msg && msg !== phase.label ? msg : "";
    progressEl.hidden = false;
    progressEl.classList.toggle("is-prep", cur <= 0 || phase.stage === "prep");
    progressEl.classList.toggle("is-fit", phase.stage === "fit");
    progressEl.classList.toggle("is-warn", heartbeat != null && heartbeat >= 180);
    progressEl.innerHTML = `
      <div class="quant-bars-progress-head quant-rg-progress-head">
        <span class="quant-bars-progress-phase">${escapeHtml(phase.chip)}</span>
        <span class="quant-rg-progress-label">${escapeHtml(phase.label)}${
          longFit ? '<span class="quant-rg-pulse" aria-hidden="true"></span>' : ""
        }</span>
        <span class="quant-bars-progress-pct">${pct.toFixed(0)}%</span>
      </div>
      <div class="quant-rg-fold-track" aria-label="分折进度">${foldPills}</div>
      <div class="quant-bars-progress-track"><div class="quant-bars-progress-fill" style="width:${pct}%"></div></div>
      <div class="quant-bars-progress-facts">${facts
        .map((f) => `<span>${f}</span>`)
        .join("")}</div>
      ${
        hint
          ? `<div class="quant-bars-progress-hint quant-rg-progress-hint">${escapeHtml(hint)}</div>`
          : ""
      }
      ${
        detail
          ? `<div class="quant-bars-progress-msg quant-rg-progress-msg">${escapeHtml(detail)}</div>`
          : ""
      }`;
  }

  function fmtHit(arm) {
    if (!arm || arm.hit_pct == null || !arm.n) return "—";
    return `${Number(arm.hit_pct).toFixed(1)}%`;
  }

  function _edgeTxt(pct) {
    const edge = Number(pct) - 50;
    return Number.isFinite(edge) ? `${edge >= 0 ? "+" : ""}${edge.toFixed(1)}pp` : "";
  }

  function fmtHitSub(arm) {
    if (!arm) return "vs 50% 基线";
    const n = Number(arm.n) || 0;
    const hits = Number(arm.hits) || 0;
    if (!n) return "无有仓日";
    const edgeTxt = _edgeTxt(arm.hit_pct);
    return `${hits}/${n}${edgeTxt ? ` · ${edgeTxt}` : ""}`;
  }

  function fmtPickPct(arm) {
    const pct = arm && arm.pick_hit_pct;
    if (pct == null || !Number.isFinite(Number(pct))) return "—";
    return `${Number(pct).toFixed(1)}%`;
  }

  function fmtPickSub(arm) {
    const n = Number(arm && arm.pick_n) || 0;
    const hits = Number(arm && arm.pick_hits) || 0;
    if (!n) return "无入选笔";
    const edgeTxt = _edgeTxt(arm.pick_hit_pct);
    return `${hits}/${n} 笔${edgeTxt ? ` · ${edgeTxt}` : ""}`;
  }

  function hitTitle(arm) {
    if (!arm) return "";
    const n = Number(arm.n) || 0;
    const hits = Number(arm.hits) || 0;
    return `有仓胜率 ${hits}/${n}：有仓日等权组合收益>0 的交易日占比`;
  }

  function pickTitle() {
    return "按笔命中率：每只入选股票每日计一笔，该股收益>0 记命中；空仓日不计分母";
  }

  function fmtEmpty(arm) {
    if (!arm) return "—";
    const empty = Number(arm.empty) || 0;
    const total =
      Number(arm.total_days) || empty + (Number(arm.n) || 0);
    if (!total) return "—";
    return `${empty}/${total}`;
  }

  function fmtEmptySub(arm) {
    if (!arm) return "不计胜率分母";
    const empty = Number(arm.empty) || 0;
    const total =
      Number(arm.total_days) || empty + (Number(arm.n) || 0);
    if (!total) return "不计胜率分母";
    return `${((100 * empty) / total).toFixed(0)}% 决策日空闸`;
  }

  function fmtRet(arm) {
    if (!arm || arm.mean_ret == null) return "—";
    const v = Number(arm.mean_ret);
    if (!Number.isFinite(v)) return "—";
    const sign = v > 0 ? "+" : "";
    return `${sign}${v.toFixed(3)}%`;
  }

  function hitTone(pct) {
    if (pct == null || !Number.isFinite(Number(pct))) return "";
    return Number(pct) >= 50 ? "is-ok" : "is-danger";
  }

  function retTone(v) {
    if (v == null || !Number.isFinite(Number(v))) return "";
    if (Number(v) > 1e-12) return "is-up";
    if (Number(v) < -1e-12) return "is-down";
    return "";
  }

  function setMeter(id, pct, tone) {
    const meter = document.getElementById(id);
    if (!meter) return;
    const fill = meter.querySelector(".quant-rg-meter-fill");
    const w = pct == null || !Number.isFinite(Number(pct))
      ? 0
      : Math.max(0, Math.min(100, Number(pct)));
    meter.classList.remove("is-ok", "is-danger", "is-empty");
    if (pct == null || !Number.isFinite(Number(pct))) {
      meter.classList.add("is-empty");
    } else if (tone) {
      meter.classList.add(tone);
    }
    if (fill) fill.style.width = `${w}%`;
  }

  function setKpi(id, value, sub, tone, { signed = false, title = "" } = {}) {
    const el = document.getElementById(id);
    if (el) {
      el.textContent = value;
      el.classList.remove("is-ok", "is-danger", "is-up", "is-down");
      if (tone) el.classList.add(tone);
    }
    const subEl = document.getElementById(`${id}-sub`);
    if (subEl && sub != null) {
      subEl.textContent = sub;
      subEl.title = title || "";
    }
    const card = el?.closest(".quant-kpi-card");
    if (card) {
      card.classList.toggle("is-empty", value === "—" || !value);
      card.classList.remove("is-good", "is-bad", "is-mid");
      if (tone === "is-ok" || (signed && tone === "is-up")) {
        card.classList.add("is-good");
      } else if (tone === "is-danger" || (signed && tone === "is-down")) {
        card.classList.add("is-bad");
      }
    }
  }

  function paintWindow(doc) {
    if (!windowEl) return;
    if (!doc || !doc.window) {
      windowEl.hidden = true;
      windowEl.textContent = "";
      return;
    }
    const win = doc.window;
    const folds = Array.isArray(doc.folds) ? doc.folds : [];
    const params = doc.params || {};
    const bits = [];
    if (win.start && win.end) bits.push(`${win.start} → ${win.end}`);
    if (win.n_test_days != null) bits.push(`${win.n_test_days} 决策日`);
    if (win.n_pool != null) bits.push(`沪深300 ${win.n_pool}`);
    if (params.lookback != null) bits.push(`LB ${params.lookback}`);
    if (params.holdout != null) bits.push(`HD ${params.holdout}`);
    if (params.ensembles != null) bits.push(`EN ${params.ensembles}`);
    bits.push(`折 ${folds.length}/${params.folds || 10}`);
    if (doc.partial) bits.push("部分结果");
    windowEl.hidden = !bits.length;
    windowEl.innerHTML = bits
      .map((b) => `<span class="quant-rg-window-chip">${escapeHtml(b)}</span>`)
      .join("");
  }

  function paintKpis(doc) {
    const sum = doc && doc.summary ? doc.summary : null;
    const oo = sum && sum.oo ? sum.oo : null;
    const tc = sum && sum.tc ? sum.tc : null;

    setKpi(
      "quant-rg-kpi-oo-hit",
      fmtHit(oo),
      fmtHitSub(oo),
      hitTone(oo?.hit_pct),
      { title: hitTitle(oo) }
    );
    setMeter("quant-rg-meter-oo", oo?.hit_pct, hitTone(oo?.hit_pct));
    setKpi(
      "quant-rg-kpi-oo-pick-hit",
      fmtPickPct(oo),
      fmtPickSub(oo),
      hitTone(oo?.pick_hit_pct),
      { title: pickTitle() }
    );
    setMeter(
      "quant-rg-meter-pick-oo",
      oo?.pick_hit_pct,
      hitTone(oo?.pick_hit_pct)
    );
    setKpi("quant-rg-kpi-oo-empty", fmtEmpty(oo), fmtEmptySub(oo));
    setKpi(
      "quant-rg-kpi-oo-ret",
      fmtRet(oo),
      "open→open",
      retTone(oo?.mean_ret),
      { signed: true }
    );

    setKpi(
      "quant-rg-kpi-tc-hit",
      fmtHit(tc),
      fmtHitSub(tc),
      hitTone(tc?.hit_pct),
      { title: hitTitle(tc) }
    );
    setMeter("quant-rg-meter-tc", tc?.hit_pct, hitTone(tc?.hit_pct));
    setKpi(
      "quant-rg-kpi-tc-pick-hit",
      fmtPickPct(tc),
      fmtPickSub(tc),
      hitTone(tc?.pick_hit_pct),
      { title: pickTitle() }
    );
    setMeter(
      "quant-rg-meter-pick-tc",
      tc?.pick_hit_pct,
      hitTone(tc?.pick_hit_pct)
    );
    setKpi("quant-rg-kpi-tc-empty", fmtEmpty(tc), fmtEmptySub(tc));
    setKpi(
      "quant-rg-kpi-tc-ret",
      fmtRet(tc),
      "τ→close",
      retTone(tc?.mean_ret),
      { signed: true }
    );
    paintWindow(doc);
    paintArmsBadge(doc);
  }

  function hitBar(pct, tone) {
    if (pct == null || !Number.isFinite(Number(pct))) {
      return '<span class="quant-rg-hitbar is-empty"><span class="quant-rg-hitbar-fill" style="width:0"></span><span class="quant-rg-hitbar-base"></span></span>';
    }
    const w = Math.max(0, Math.min(100, Number(pct)));
    return `<span class="quant-rg-hitbar ${tone || ""}"><span class="quant-rg-hitbar-fill" style="width:${w}%"></span><span class="quant-rg-hitbar-base" title="50%"></span></span>`;
  }

  function armCell(arm, key) {
    if (!arm) return "—";
    if (key === "hit") {
      if (arm.hit_pct == null || !arm.n) return "—";
      const tone = hitTone(arm.hit_pct);
      return `<div class="quant-rg-hitcell">${hitBar(arm.hit_pct, tone)}<div class="quant-rg-hitcell-txt"><span class="${tone}">${escapeHtml(
        fmtHit(arm)
      )}</span> <span class="muted">${escapeHtml(fmtHitSub(arm))}</span></div></div>`;
    }
    if (key === "empty") return escapeHtml(fmtEmpty(arm));
    if (key === "ret") {
      const tone = retTone(arm.mean_ret);
      return `<span class="${tone}">${escapeHtml(fmtRet(arm))}</span>`;
    }
    return "—";
  }

  function paintFoldChart(doc) {
    if (!foldChart) return;
    const folds = Array.isArray(doc?.folds) ? doc.folds : [];
    if (!folds.length) {
      foldChart.innerHTML = "";
      foldChart.hidden = true;
      return;
    }
    foldChart.hidden = false;
    const rows = folds
      .map((f) => {
        const oo = f.oo && typeof f.oo === "object" ? f.oo : null;
        const tc = f.tc && typeof f.tc === "object" ? f.tc : null;
        const ooPct = oo?.hit_pct;
        const tcPct = tc?.hit_pct;
        const win =
          f.eval_start && f.eval_end
            ? `${String(f.eval_start).slice(5)}–${String(f.eval_end).slice(5)}`
            : "";
        return `<div class="quant-rg-fold-row">
          <div class="quant-rg-fold-lab">F${escapeHtml(String(f.fold ?? ""))}<span class="muted">${escapeHtml(win)}</span></div>
          <div class="quant-rg-fold-bars">
            <div class="quant-rg-fold-barline" title="oo ${escapeHtml(fmtHit(oo))}">
              <span class="quant-rg-fold-arm">oo</span>
              ${hitBar(ooPct, hitTone(ooPct))}
              <span class="quant-rg-fold-pct ${hitTone(ooPct)}">${escapeHtml(fmtHit(oo))}</span>
            </div>
            <div class="quant-rg-fold-barline" title="τc ${escapeHtml(fmtHit(tc))}">
              <span class="quant-rg-fold-arm">τc</span>
              ${hitBar(tcPct, hitTone(tcPct))}
              <span class="quant-rg-fold-pct ${hitTone(tcPct)}">${escapeHtml(fmtHit(tc))}</span>
            </div>
          </div>
        </div>`;
      })
      .join("");
    foldChart.innerHTML = rows;
  }

  function paintFoldTable(doc) {
    if (!foldHost) return;
    paintFoldChart(doc);
    const folds = Array.isArray(doc?.folds) ? doc.folds : [];
    if (!folds.length) {
      foldHost.innerHTML =
        '<p class="quant-empty muted">尚未跑折。点「运行」按当前 Holdout 与验证轮数启动沪深300 walk-forward。</p>';
      return;
    }
    const rows = folds
      .map((f) => {
        const win =
          f.eval_start && f.eval_end
            ? `${f.eval_start}→${f.eval_end}`
            : "—";
        const oo = f.oo && typeof f.oo === "object" ? f.oo : null;
        const tc = f.tc && typeof f.tc === "object" ? f.tc : null;
        const err = f.ok === false ? String(f.error || "fail") : "";
        return `<tr>
          <td class="quant-rg-fold-idx">F${escapeHtml(String(f.fold ?? ""))}${err ? ` <span class="muted">${escapeHtml(err)}</span>` : ""}</td>
          <td class="quant-rg-fold-win">${escapeHtml(win)}</td>
          <td>${armCell(oo, "hit")}</td>
          <td>${armCell(oo, "empty")}</td>
          <td>${armCell(oo, "ret")}</td>
          <td>${armCell(tc, "hit")}</td>
          <td>${armCell(tc, "empty")}</td>
          <td>${armCell(tc, "ret")}</td>
        </tr>`;
      })
      .join("");
    foldHost.innerHTML = `<table class="quant-weight-table quant-rg-fold-table">
      <thead><tr>
        <th>折</th><th>评测窗</th>
        <th>oo 胜率</th><th>oo 空/闸</th><th>oo 日均</th>
        <th>τc 胜率</th><th>τc 空/闸</th><th>τc 日均</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  }

  const DAY_REASON_LABEL = {
    ok: "—",
    empty: "空闸",
    y_gate: "ŷ 门槛",
    rank: "名次",
    rank_score: "相对分",
    no_day: "无截面",
    bad_day: "截面坏",
    no_rows: "无有效行",
  };

  function dayOutcome(row) {
    if (!row) return { kind: "empty", label: "空闸", reason: "empty" };
    if (row.empty) {
      const reason = String(row.reason || "empty");
      return { kind: "empty", label: "空闸", reason };
    }
    if (row.hit) return { kind: "hit", label: "胜", reason: "" };
    return { kind: "miss", label: "负", reason: "" };
  }

  function dayNote(row) {
    const out = dayOutcome(row);
    if (out.kind !== "empty") return "—";
    const reason = out.reason || "empty";
    if (reason === "empty") return "—";
    return DAY_REASON_LABEL[reason] || reason;
  }

  function fmtDayDate(raw) {
    const s = String(raw || "");
    if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(5, 10);
    return s || "—";
  }

  function fmtDayY(v) {
    if (v == null || !Number.isFinite(Number(v))) return "—";
    return Number(v).toFixed(3);
  }

  function fmtDayLabel(v, empty) {
    if (empty || v == null || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(3)}%`;
  }

  function collectDays(doc, arm) {
    const folds = Array.isArray(doc?.folds) ? doc.folds : [];
    const out = [];
    for (const f of folds) {
      const pack = f && f[arm];
      const days = pack && Array.isArray(pack.days) ? pack.days : [];
      for (const d of days) {
        if (d && typeof d === "object") {
          out.push({
            ...d,
            fold: d.fold != null ? d.fold : f.fold,
          });
        }
      }
    }
    return out;
  }

  function paintDayStrip(doc) {
    if (!dayStrip) return;
    const days = collectDays(doc, dayArm);
    if (!days.length) {
      dayStrip.innerHTML = "";
      dayStrip.hidden = true;
      if (daysHint) daysHint.textContent = "有仓 / 空闸序列";
      return;
    }
    dayStrip.hidden = false;
    let hit = 0;
    let miss = 0;
    let empty = 0;
    const cells = days
      .map((d, i) => {
        const out = dayOutcome(d);
        let cls = "is-empty";
        let title = `${d.date || ""} · ${out.label}`;
        const nPicks = Number(d.n_picks) || (d.code ? 1 : 0);
        const codeBit =
          d.code && nPicks > 1 ? `${d.code}×${nPicks}` : d.code || "";
        if (out.kind === "empty") {
          empty += 1;
        } else if (out.kind === "hit") {
          hit += 1;
          cls = "is-hit";
          title = `${d.date || ""} · 胜 · ${codeBit}`;
        } else {
          miss += 1;
          cls = "is-miss";
          title = `${d.date || ""} · 负 · ${codeBit}`;
        }
        return `<button type="button" class="quant-rg-dot ${cls}" data-day-idx="${i}" title="${escapeHtml(
          title
        )}" aria-label="${escapeHtml(title)}"></button>`;
      })
      .join("");
    dayStrip.innerHTML = `<div class="quant-rg-dot-row">${cells}</div>
      <div class="quant-rg-dot-legend">
        <span><i class="quant-rg-dot is-hit"></i>胜 ${hit}</span>
        <span><i class="quant-rg-dot is-miss"></i>负 ${miss}</span>
        <span><i class="quant-rg-dot is-empty"></i>空闸 ${empty}</span>
      </div>`;
    dayStrip.querySelectorAll(".quant-rg-dot[data-day-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-day-idx"));
        const row = dayHost?.querySelector(`tr[data-day-idx="${idx}"]`);
        if (!row) return;
        row.scrollIntoView({ block: "nearest", behavior: "smooth" });
        row.classList.add("is-flash");
        window.setTimeout(() => row.classList.remove("is-flash"), 900);
      });
    });
    if (daysHint) {
      daysHint.textContent = `${days.length} 日 · 胜 ${hit} · 空闸 ${empty}`;
    }
  }

  function paintDayTable(doc) {
    if (!dayHost) return;
    const days = collectDays(doc, dayArm);
    if (!days.length) {
      dayHost.innerHTML =
        '<p class="quant-empty muted">无逐日明细（跑完或读上次后展开）。</p>';
      paintDayStrip(doc);
      return;
    }
    let prevFold = null;
    const rows = days
      .map((d, i) => {
        const empty = !!d.empty;
        const out = dayOutcome(d);
        const fold = d.fold != null ? `F${d.fold}` : "—";
        const foldChanged =
          prevFold != null && String(d.fold) !== String(prevFold);
        prevFold = d.fold;
        const nPicks = Number(d.n_picks) || (d.code && !empty ? 1 : 0);
        const code = d.code
          ? nPicks > 1
            ? `${d.code}×${nPicks}`
            : String(d.code)
          : "—";
        const codeTitle =
          Array.isArray(d.codes) && d.codes.length
            ? d.codes.join(" ")
            : String(d.code || "");
        const y = fmtDayY(d.y_hat);
        const rank = fmtDayY(d.rank_score);
        const lab = fmtDayLabel(d.label, empty);
        const note = dayNote(d);
        const rowCls = [
          out.kind === "hit"
            ? "is-hit"
            : out.kind === "miss"
              ? "is-miss"
              : "is-empty-day",
          foldChanged ? "is-fold-break" : "",
        ]
          .filter(Boolean)
          .join(" ");
        return `<tr class="${rowCls}" data-day-idx="${i}" title="${escapeHtml(
          String(d.date || "")
        )}">
          <td class="quant-rg-day-fold">${escapeHtml(fold)}</td>
          <td class="quant-rg-day-date">${escapeHtml(fmtDayDate(d.date))}</td>
          <td class="quant-rg-day-out"><span class="quant-rg-out quant-rg-out--${out.kind}">${escapeHtml(
            out.label
          )}</span></td>
          <td class="quant-rg-day-code" title="${escapeHtml(codeTitle)}">${escapeHtml(code)}</td>
          <td class="num quant-rg-day-y">${escapeHtml(y)}</td>
          <td class="num quant-rg-day-rank" title="Rank 预估值">${escapeHtml(rank)}</td>
          <td class="num quant-rg-day-ret ${retTone(
            empty ? null : d.label
          )}">${escapeHtml(lab)}</td>
          <td class="quant-rg-day-note"><span class="quant-rg-note">${escapeHtml(
            note
          )}</span></td>
        </tr>`;
      })
      .join("");
    dayHost.innerHTML = `<table class="quant-weight-table quant-rg-day-table">
      <thead><tr>
        <th>折</th><th>日期</th><th>结果</th><th>代码</th><th title="Y 预估值">ŷ</th><th title="Rank 预估值">Rank</th><th>收益</th><th>备注</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
    paintDayStrip(doc);
  }

  function docHasFolds(doc) {
    return !!(doc && Array.isArray(doc.folds) && doc.folds.length);
  }

  /** 跑完的折 success 仍是 false、partial 为 true。这种结果要画，不能等三折都成功。 */
  function canPaintDoc(doc) {
    if (!doc) return false;
    if (doc.success !== false) return true;
    return doc.partial === true && docHasFolds(doc);
  }

  function applyDoc(doc, { fromPartial = false } = {}) {
    if (!canPaintDoc(doc)) {
      if (!fromPartial) {
        lastDoc = null;
        paintKpis(null);
        paintFoldTable(null);
        paintDayTable(null);
        paintRan(null);
      }
      return;
    }
    if (
      fromPartial &&
      lastDoc &&
      Array.isArray(lastDoc.folds) &&
      Array.isArray(doc.folds)
    ) {
      const sameRun =
        String(doc.job_id || "").trim() &&
        String(doc.job_id || "").trim() === String(lastDoc.job_id || "").trim();
      const byFold = new Map(
        lastDoc.folds.map((f) => [Number(f.fold), f])
      );
      doc = {
        ...doc,
        folds: doc.folds.map((f) => {
          const prev = byFold.get(Number(f.fold));
          if (!prev) return f;
          const mergeArm = (arm) => {
            const cur = f[arm];
            const old = prev[arm];
            if (!cur || typeof cur !== "object") return cur;
            // 显式空数组 = 本折无逐日，勿继承上一轮
            if (Array.isArray(cur.days)) {
              if (cur.days.length) return cur;
              return { ...cur, days: [] };
            }
            // progress 剥掉 days 时才补；且必须同 job
            if (
              sameRun &&
              old &&
              Array.isArray(old.days) &&
              old.days.length
            ) {
              return { ...cur, days: old.days };
            }
            return cur;
          };
          return { ...f, oo: mergeArm("oo"), tc: mergeArm("tc") };
        }),
      };
    }
    lastDoc = doc;
    paintKpis(doc);
    paintFoldTable(doc);
    paintDayTable(doc);
    paintRan(doc, { keep: fromPartial && !ranIso(doc) });
  }

  function stopPoll() {
    pollGen += 1;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function fetchLast() {
    const { ok, data } = await apiFetch("/api/quant/roll-gate/last");
    if (!ok || !data || data.exists === false) return null;
    // 进行中的落盘 success=false 且 partial=true，含已完成折的逐日明细
    if (data.success === false && data.partial !== true) return null;
    return data;
  }

  async function fetchProgress() {
    const { ok, data } = await apiFetch(
      "/api/quant/roll-gate/progress"
    );
    if (!ok || !data) return null;
    return data;
  }

  function sameRunDoc(doc, job) {
    if (!doc || typeof doc !== "object") return false;
    const docId = String(doc.job_id || "").trim();
    const jobId = String(job?.id || "").trim();
    if (docId && jobId) return docId === jobId;
    // 无 job_id 的旧落盘：仅在非运行态采用；运行中拒绝，避免串到上一轮
    return false;
  }

  function partialForThisJob(partial, job) {
    if (!partial || !Array.isArray(partial.folds) || !partial.folds.length) {
      return false;
    }
    if (!job?.id) return partial.partial === true;
    return sameRunDoc(partial, job);
  }

  async function pollOnce(gen) {
    if (gen !== pollGen) return;
    try {
      const prog = await fetchProgress();
      if (gen !== pollGen) return;
      // 网络空响：勿立刻清 busy；连续失败再放行
      if (!prog) {
        pollFailStreak += 1;
        if (busy) {
          setStatus(
            "warn",
            "进度暂失",
            pollFailStreak >= POLL_FAIL_LIMIT
              ? "多次读进度失败，已解除运行锁；可刷新或再点运行"
              : "网络异常，继续等待任务…"
          );
          if (pollFailStreak >= POLL_FAIL_LIMIT) {
            stopPoll();
            setBusy(false);
            paintProgress(null);
          }
        }
        return;
      }
      pollFailStreak = 0;
      const job = unwrapJobSnap(prog) || prog?.job;
      const status = String(job?.status || prog?.progress?.status || "");
      if (!status) {
        if (busy) {
          pollFailStreak += 1;
          setStatus("warn", "进度暂失", "任务槽无状态，继续等待…");
          if (pollFailStreak >= POLL_FAIL_LIMIT) {
            stopPoll();
            setBusy(false);
            paintProgress(null);
          }
          return;
        }
      }
      paintProgress(job);

      const partial = prog?.progress?.partial;
      if (partialForThisJob(partial, job)) {
        applyDoc(partial, { fromPartial: true });
      }

      if (status === "running") {
        const msg = String(
          job?.message || prog?.progress?.message || "运行中…"
        );
        const fold = Number(job?.current || prog?.progress?.fold || 0);
        const folds = Number(job?.total || prog?.progress?.folds || 10);
        setBusy(true);
        setStatus(
          "busy",
          folds ? `fold ${fold}/${folds}` : "运行中",
          msg
        );
        if (isJobHeartbeatStale(job, 180)) {
          setStatus("warn", "心跳慢", msg || "任务可能仍在拟合…");
        }
        // 子进程运行时 Web 内存可能还没有折表（partial 为空）；每折落盘的
        // last 只要 job_id 对得上就画，保证折表与汇总自动更新。
        try {
          const last = await fetchLast();
          if (gen === pollGen && last && sameRunDoc(last, job)) {
            applyDoc(last, { fromPartial: true });
          }
        } catch (_) {
          /* ignore */
        }
        return;
      }

      stopPoll();
      setBusy(false);
      paintProgress(null);

      if (status === "failed" || status === "error") {
        try {
          const last = await fetchLast();
          if (gen === pollGen && canPaintDoc(last)) {
            applyDoc(last, { fromPartial: true });
          }
        } catch (_) {
          /* ignore */
        }
        setStatus(
          "error",
          "失败",
          String(job?.error || job?.message || "滚动回测失败")
        );
        return;
      }

      pinnedRunId = "";
      await loadHistory();
      const last = await fetchLast();
      if (last) {
        applyDoc(last);
        syncRunParams(last);
        const note = last.partial ? "部分结果" : "完成";
        setStatus("ok", last.partial ? "部分完成" : "完成", note);
      } else if (status === "done") {
        setStatus("ok", "完成", "结果已写入，刷新可读上次");
      } else {
        setStatus("idle", "空闲", "点「运行」开始 walk-forward");
      }
    } catch (err) {
      if (gen !== pollGen) return;
      pollFailStreak += 1;
      setStatus(
        "warn",
        "轮询异常",
        String((err && err.message) || err || "progress 失败")
      );
      if (pollFailStreak >= POLL_FAIL_LIMIT) {
        stopPoll();
        setBusy(false);
        paintProgress(null);
        setStatus(
          "error",
          "轮询中断",
          "连续失败已解除运行锁；请刷新或再点运行"
        );
      }
    }
  }

  function startPoll() {
    stopPoll();
    pollFailStreak = 0;
    const gen = pollGen;
    pollTimer = setInterval(() => {
      void pollOnce(gen);
    }, 2500);
    void pollOnce(gen);
  }

  async function refresh() {
    if (!document.getElementById("quant-section-roll-gate")) return null;
    try {
      await Promise.all([loadHistory(), loadHubArms()]);
      const prog = await fetchProgress();
      const job = unwrapJobSnap(prog) || prog?.job;
      const status = String(job?.status || "");
      if (status === "running") {
        setBusy(true);
        setStatus("busy", "运行中", String(job?.message || "恢复进度…"));
        paintProgress(job);
        startPoll();
        const partial = prog?.progress?.partial;
        if (partialForThisJob(partial, job)) {
          applyDoc(partial, { fromPartial: true });
        }
        const last = await fetchLast();
        if (last && sameRunDoc(last, job)) applyDoc(last, { fromPartial: true });
        else paintRan(lastDoc);
        return last && sameRunDoc(last, job) ? last : null;
      }
      if (pinnedRunId) {
        // 正在查看历史记录：自动刷新不得覆盖画布
        return lastDoc;
      }
      const last = await fetchLast();
      if (last) {
        applyDoc(last);
        syncRunParams(last);
        setStatus(
          "ok",
          last.partial ? "上次（部分）" : "上次结果",
          last.note || "完成"
        );
      } else {
        applyDoc(null);
        setStatus(
          "idle",
          "未跑",
          "Walk-forward · ŷ>0.1% ∧ rank<6"
        );
      }
      return last;
    } catch (err) {
      setStatus(
        "warn",
        "读取失败",
        String((err && err.message) || err || "")
      );
      return null;
    }
  }

  async function start() {
    if (busy) {
      setStatus("warn", "运行中", "请等待当前任务结束");
      return null;
    }
    const params = readRunParams();
    if (!params) return null;
    setBusy(true);
    pollFailStreak = 0;
    lastDoc = null;
    pinnedRunId = "";
    paintKpis(null);
    paintFoldTable(null);
    paintDayTable(null);
    setStatus("busy", "启动中", "入队沪深300 walk-forward…");
    paintProgress({
      status: "running",
      pct: 0,
      current: 0,
      total: params.folds,
      message: "排队中…",
    });
    try {
      const { ok, data, error } = await apiFetch(
        "/api/quant/roll-gate",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(params),
        }
      );
      if (!ok || !data || data.success === false) {
        setBusy(false);
        paintProgress(null);
        setStatus(
          "error",
          "启动失败",
          String(error || data?.error || data?.detail || "无法启动")
        );
        return null;
      }
      if (data.reused) {
        setStatus("busy", "已有任务", "复用运行中的滚动回测");
      } else {
        setStatus("busy", `fold 0/${params.folds}`, "拉沪深300日线…");
      }
      startPoll();
      return data;
    } catch (err) {
      setBusy(false);
      paintProgress(null);
      setStatus(
        "error",
        "启动失败",
        String((err && err.message) || err || "")
      );
      return null;
    }
  }

  on("quant-rg-run", "click", (e) => {
    e.preventDefault();
    void start();
  });

  on("quant-rg-ran", "click", (e) => {
    e.preventDefault();
    toggleHistoryMenu();
  });

  on("quant-rg-ran-menu", "click", (e) => {
    const row = e.target.closest("[data-run-id]");
    if (!row) return;
    const rid = String(row.getAttribute("data-run-id") || "").trim();
    if (rid) void viewHistory(rid);
  });

  document.addEventListener("click", (e) => {
    if (!ranMenu || ranMenu.hidden) return;
    const box = document.getElementById("quant-rg-history");
    if (box && !box.contains(e.target)) closeHistoryMenu();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeHistoryMenu();
  });

  // 四头臂分段按钮：点击切换隐藏 select 并派发 change，保持徽标预览同步。
  section.addEventListener("click", (e) => {
    const btn =
      e.target && e.target.closest
        ? e.target.closest(".quant-rg-arm-seg-btn")
        : null;
    if (!btn) return;
    const head = String(btn.getAttribute("data-arm") || "");
    const val = String(btn.getAttribute("data-val") || "");
    const sel = armEls[head];
    if (!sel || !val || sel.value === val) return;
    sel.value = val;
    syncArmSegButtons();
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // 全局臂仅提供无结果时的默认值；滚动回测下拉只更新待运行预览。
  document.addEventListener("change", (e) => {
    const rgSel =
      e.target && e.target.closest
        ? e.target.closest("[data-rg-arm]")
        : null;
    if (rgSel) {
      if (!lastDoc) paintArmsBadge(null);
      return;
    }
    const sel =
      e.target && e.target.closest
        ? e.target.closest("[data-hub-arm-select]")
        : null;
    if (!sel) return;
    const key = String(sel.getAttribute("data-hub-arm-select") || "");
    const head = key === "tau" ? "tc" : key;
    if (!ARM_HEADS.includes(head)) return;
    hubArms = {
      ...(hubArms || {}),
      [head]: String(sel.value || "").toUpperCase(),
    };
    if (!lastDoc) {
      armEls[head].value = normalizeRollArm(hubArms[head]) || "R";
      syncArmSegButtons();
      paintArmsBadge(null);
    }
  });

  document.querySelectorAll(".quant-rg-day-tab").forEach((tab) => {
    tab.addEventListener("click", (e) => {
      e.preventDefault();
      const arm = String(tab.getAttribute("data-arm") || "oo");
      dayArm = arm === "tc" ? "tc" : "oo";
      document.querySelectorAll(".quant-rg-day-tab").forEach((t) => {
        const onTab = t === tab;
        t.classList.toggle("is-active", onTab);
        t.setAttribute("aria-selected", onTab ? "true" : "false");
      });
      paintDayTable(lastDoc);
    });
  });

  syncArmSegButtons();
  void refresh();

  return { refresh, start };
}
