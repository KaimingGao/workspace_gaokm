import { setProStatusChip } from "./factor_corr_ui.js";
import {
  unwrapJobSnap,
  isJobHeartbeatStale,
  fmtDuration,
  jobTimings,
} from "./cluster_job_ui.js";
import {
  resolveStockDisplayName,
  truncateStockName,
} from "./names.js";

/** 回测中心 · 滚动回测（沪深300 walk-forward，四头各自取 top6，不写模型） */
export function installRollGateUi(q) {
  const { on, apiFetch, escapeHtml } = q;
  const chip = document.getElementById("quant-rg-chip");
  const msgEl = document.getElementById("quant-rg-msg");
  const ranEl = document.getElementById("quant-rg-ran");
  const ranMenu = document.getElementById("quant-rg-ran-menu");
  const btn = document.getElementById("quant-rg-run");
  const progressEl = document.getElementById("quant-rg-progress");
  const windowEl = document.getElementById("quant-rg-window");
  const baselineEl = document.getElementById("quant-rg-baseline");
  const armsBadgeEl = document.getElementById("quant-rg-arms-badge");
  const foldChart = document.getElementById("quant-rg-fold-chart");
  const foldBlock = foldChart && foldChart.closest(".quant-rg-fold-block");
  const dayHost = document.getElementById("quant-rg-day-table");
  const dayStrip = document.getElementById("quant-rg-day-strip");
  const daysHint = document.getElementById("quant-rg-days-hint");
  const section = document.getElementById("quant-section-roll-gate");
  const ARM_HEADS = ["oo", "tc", "oo_rank", "tc_rank"];
  // 四头独立评测：key=summary/fold 字段名，id=DOM id 前缀，label=展示名
  const KPI_HEADS = [
    { key: "oo", id: "oo", label: "oo" },
    { key: "tc", id: "tc", label: "τc" },
    { key: "oo_rank", id: "oo-rank", label: "oo_rank" },
    { key: "tc_rank", id: "tc-rank", label: "τc_rank" },
  ];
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
    const label = String(shortLabel || "").trim();
    setProStatusChip(chip, state, label);
    // 无文案时整颗 chip 隐藏，避免 busy 的 ::before 闪点残留
    if (chip) chip.hidden = !label;
    msgEl.textContent = state === "busy" ? "" : detail || label || "";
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
    apply(lookbackEl, p.lookback, 300, 1000);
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
    const validLookback = (n) => Number.isInteger(n) && n >= 300 && n <= 1000;
    const validHoldout = (n) => Number.isInteger(n) && n >= 1 && n <= 10;
    const validFolds = (n) => Number.isInteger(n) && n >= 1 && n <= 30;
    const validEnsembles = (n) => Number.isInteger(n) && n >= 1 && n <= 3;
    if (!validLookback(lookback) || !validHoldout(holdout) || !validFolds(folds) || !validEnsembles(ensembles)) {
      let invalidEl = lookbackEl;
      let errMsg = "训练窗需为 300–1000 的整数";
      if (!validLookback(lookback)) {
        invalidEl = lookbackEl;
        errMsg = "训练窗需为 300–1000 的整数";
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
    // 后端子步多为「fold N/M [i/k] τc LambdaMART 段1/1」，无「拟合」字样；
    // LambdaMART 不含 lambdarank/lgb 子串，必须单独识别，否则会把整段 job.message 当 label。
    if (
      /拟合|fit|lambdarank|lambdamart|ridge|lightgbm|lgb|名次/i.test(msg)
    ) {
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
      phase.stage === "prep" ? "准备阶段：拉沪深300日线并建面板" : "";
    // 进度头只保留 F 芯片 + 短阶段名；不回显「fold N/M [i/k] …」整段 job.message
    const headLabel =
      phase.stage === "fit"
        ? "拟合"
        : phase.stage === "score"
          ? "打分"
          : phase.stage === "prep" || phase.stage === "queue"
            ? phase.label
            : phase.stage === "done"
              ? "完成"
              : "";
    progressEl.hidden = false;
    progressEl.classList.toggle("is-prep", cur <= 0 || phase.stage === "prep");
    progressEl.classList.toggle("is-fit", phase.stage === "fit");
    progressEl.classList.toggle("is-warn", heartbeat != null && heartbeat >= 180);
    progressEl.innerHTML = `
      <div class="quant-bars-progress-head quant-rg-progress-head">
        <span class="quant-bars-progress-phase">${escapeHtml(phase.chip)}</span>
        <span class="quant-rg-progress-label">${escapeHtml(headLabel)}${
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

  function hitTone(pct) {
    if (pct == null || !Number.isFinite(Number(pct))) return "";
    return Number(pct) >= 50 ? "is-ok" : "is-danger";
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

  /** 沪深300 全池等权 open→open 基线：胜率 + 个股上涨比例（Holdout 参考）。 */
  function paintBaseline(doc) {
    if (!baselineEl) return;
    const base = doc && doc.summary ? doc.summary.baseline : null;
    const dayPct = base && base.up_day_pct;
    if (dayPct == null || !Number.isFinite(Number(dayPct))) {
      baselineEl.hidden = true;
      baselineEl.innerHTML = "";
      return;
    }
    const upDays = Number(base.up_days) || 0;
    const nDays = Number(base.n_days) || 0;
    const upPct = base.up_stock_pct;
    const upTxt =
      upPct == null || !Number.isFinite(Number(upPct))
        ? "—"
        : `${Number(upPct).toFixed(1)}%`;
    const hits = Number(base.up_stocks) || 0;
    const nStocks = Number(base.n_stocks) || 0;
    const chips = [
      '<span class="quant-rg-window-chip">沪深300 等权基线</span>',
      `<span class="quant-rg-window-chip">胜率 <span class="quant-rg-baseline-value">${Number(
        dayPct
      ).toFixed(1)}%</span>${nDays ? ` · ${upDays}/${nDays} 日` : ""}</span>`,
      `<span class="quant-rg-window-chip">个股上涨 <span class="quant-rg-baseline-value">${escapeHtml(
        upTxt
      )}</span>${nStocks ? ` · ${hits}/${nStocks}` : ""}</span>`,
    ];
    baselineEl.hidden = false;
    baselineEl.innerHTML = chips.join("");
    baselineEl.title =
      "全池等权 open→open：胜率 = 等权组合上涨的交易日占比（对标有仓胜率）；个股上涨 = 正收益股票日 / 全部股票日（对标按笔命中率）";
  }

  function paintKpis(doc) {
    const sum = doc && doc.summary ? doc.summary : null;
    for (const head of KPI_HEADS) {
      const arm = sum && sum[head.key] ? sum[head.key] : null;
      const id = head.id;
      setKpi(
        `quant-rg-kpi-${id}-hit`,
        fmtHit(arm),
        fmtHitSub(arm),
        hitTone(arm?.hit_pct),
        { title: hitTitle(arm) }
      );
      setMeter(`quant-rg-meter-${id}`, arm?.hit_pct, hitTone(arm?.hit_pct));
      setKpi(
        `quant-rg-kpi-${id}-pick-hit`,
        fmtPickPct(arm),
        fmtPickSub(arm),
        hitTone(arm?.pick_hit_pct),
        { title: pickTitle() }
      );
      setMeter(
        `quant-rg-meter-pick-${id}`,
        arm?.pick_hit_pct,
        hitTone(arm?.pick_hit_pct)
      );
    }
    paintWindow(doc);
    paintBaseline(doc);
    paintArmsBadge(doc);
  }

  function hitBar(pct, tone) {
    if (pct == null || !Number.isFinite(Number(pct))) {
      return '<span class="quant-rg-hitbar is-empty"><span class="quant-rg-hitbar-fill" style="width:0"></span><span class="quant-rg-hitbar-base"></span></span>';
    }
    const w = Math.max(0, Math.min(100, Number(pct)));
    return `<span class="quant-rg-hitbar ${tone || ""}"><span class="quant-rg-hitbar-fill" style="width:${w}%"></span><span class="quant-rg-hitbar-base" title="50%"></span></span>`;
  }

  function paintFoldChart(doc) {
    if (!foldChart) return;
    const folds = Array.isArray(doc?.folds) ? doc.folds : [];
    if (!folds.length) {
      foldChart.innerHTML = "";
      foldChart.hidden = true;
      if (foldBlock) foldBlock.hidden = true;
      return;
    }
    if (foldBlock) foldBlock.hidden = false;
    foldChart.hidden = false;
    const rows = folds
      .map((f) => {
        const win =
          f.eval_start && f.eval_end
            ? `${String(f.eval_start).slice(5)}–${String(f.eval_end).slice(5)}`
            : "";
        const bars = KPI_HEADS.map((h) => {
          const arm = f[h.key] && typeof f[h.key] === "object" ? f[h.key] : null;
          const pct = arm?.hit_pct;
          return `<div class="quant-rg-fold-barline" title="${escapeHtml(
            `${h.label} ${fmtHit(arm)}`
          )}">
              <span class="quant-rg-fold-arm">${escapeHtml(h.label)}</span>
              ${hitBar(pct, hitTone(pct))}
              <span class="quant-rg-fold-pct ${hitTone(pct)}">${escapeHtml(fmtHit(arm))}</span>
            </div>`;
        }).join("");
        return `<div class="quant-rg-fold-row">
          <div class="quant-rg-fold-lab">F${escapeHtml(String(f.fold ?? ""))}<span class="muted">${escapeHtml(win)}</span></div>
          <div class="quant-rg-fold-bars">${bars}</div>
        </div>`;
      })
      .join("");
    foldChart.innerHTML = rows;
  }

  function dayOutcome(row) {
    if (!row) return { kind: "empty", label: "空闸", reason: "empty" };
    if (row.empty) {
      const reason = String(row.reason || "empty");
      return { kind: "empty", label: "空闸", reason };
    }
    if (row.hit) return { kind: "hit", label: "胜", reason: "" };
    return { kind: "miss", label: "负", reason: "" };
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

  /** 真实涨跌幅：面板 ys 是百分点。 */
  function fmtDayRet(v) {
    if (v == null || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(2)}%`;
  }

  function retToneClass(v) {
    if (v == null || !Number.isFinite(Number(v))) return "";
    const n = Number(v);
    if (n > 1e-12) return "is-up";
    if (n < -1e-12) return "is-down";
    return "";
  }

  /** 表格股票格：上行名称、下行代码。 */
  function stockCellHtml(s) {
    const code = String(s?.code ?? "").trim();
    const name = resolveStockDisplayName(code, s?.name);
    if (!code && !name) {
      return `<td class="quant-rg-day-stock">—</td>`;
    }
    const fullName = name || code;
    const { display } = truncateStockName(fullName);
    const title =
      name && code && name !== code ? `${name} ${code}` : fullName;
    return `<td class="quant-rg-day-stock" title="${escapeHtml(title)}">
      <span class="quant-rg-day-stock-name">${escapeHtml(display)}</span>
      ${
        code
          ? `<span class="quant-rg-day-stock-code">${escapeHtml(code)}</span>`
          : ""
      }
    </td>`;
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

  /** 判断当前 dayArm 是否为排序头。 */
  function isRankArm(arm) {
    return /_rank$/.test(String(arm || ""));
  }

  /**
   * 本头排序信号：新落盘用 signal；旧落盘回退 y_hat / rank_score。
   * 展开子表与日行共用，避免旧 all_stocks 无 signal 时整列变 —。
   */
  function headSignal(row, rankArm) {
    if (!row || typeof row !== "object") return null;
    if (row.signal != null && Number.isFinite(Number(row.signal))) {
      return row.signal;
    }
    return rankArm ? row.rank_score : row.y_hat;
  }

  function fmtDayRank(v) {
    if (v == null || v === "") return "—";
    return String(v);
  }

  function dayPickStocks(d) {
    const nPicks = Math.max(1, Number(d?.n_picks) || 6);
    const all = Array.isArray(d?.all_stocks) ? d.all_stocks : [];
    if (all.length) {
      const picked = all.filter((s) => Number(s?.rank) <= nPicks);
      if (picked.length) return picked.slice(0, nPicks);
      return all.slice(0, nPicks);
    }
    // 旧落盘无 all_stocks：用 codes 兜底
    const codes = Array.isArray(d?.codes) ? d.codes : [];
    if (!codes.length && d?.code) {
      return [
        {
          rank: d.rank ?? 1,
          code: d.code,
          name: "",
          signal: d.signal,
          y_hat: d.y_hat,
          rank_score: d.rank_score,
          y_true: d.label,
        },
      ];
    }
    return codes.slice(0, nPicks).map((code, idx) => ({
      rank: idx + 1,
      code,
      name: "",
      signal: idx === 0 ? d.signal : null,
      y_hat: idx === 0 ? d.y_hat : null,
      rank_score: idx === 0 ? d.rank_score : null,
      y_true: null,
    }));
  }

  function dayRestStocks(d) {
    const nPicks = Math.max(1, Number(d?.n_picks) || 6);
    const all = Array.isArray(d?.all_stocks) ? d.all_stocks : [];
    return all.filter((s) => Number(s?.rank) > nPicks);
  }

  function stockDataCells(s, rankArm, scoreTitle) {
    const ret = s?.y_true;
    return `${stockCellHtml(s)}
      <td class="num quant-rg-day-score" title="${escapeHtml(scoreTitle)}">${escapeHtml(fmtDayY(headSignal(s, rankArm)))}</td>
      <td class="num quant-rg-day-ret ${retToneClass(ret)}" title="真实涨跌幅（百分点）">${escapeHtml(fmtDayRet(ret))}</td>
      <td class="num quant-rg-day-rank-col" title="该头排序名次">${escapeHtml(fmtDayRank(s?.rank))}</td>`;
  }

  /**
   * 逐日表：外表列出策略 top N；展开只补其余股票。同表列对齐。
   * 列：▶ · 折 · 日期 · 结果 · 股票 · 预估分 · 真实涨跌幅 · 名次
   */
  function paintDayTable(doc) {
    if (!dayHost) return;
    const days = collectDays(doc, dayArm);
    if (!days.length) {
      dayHost.innerHTML =
        '<p class="quant-empty muted">无逐日明细（跑完或读上次后展开）。</p>';
      paintDayStrip(doc);
      return;
    }
    const rankArm = isRankArm(dayArm);
    const scoreLabel = rankArm ? "排序分" : "ŷ";
    const scoreTitle = rankArm
      ? "排序模型预估分"
      : "回归模型预估分（截面 z）";
    let prevFold = null;
    const rows = days
      .map((d, i) => {
        const empty = !!d.empty;
        const out = dayOutcome(d);
        const fold = d.fold != null ? `F${d.fold}` : "—";
        const foldChanged =
          prevFold != null && String(d.fold) !== String(prevFold);
        prevFold = d.fold;
        const picks = empty ? [] : dayPickStocks(d);
        const rest = empty ? [] : dayRestStocks(d);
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
        const toggleBtn = rest.length
          ? `<button class="quant-rg-day-toggle" type="button" aria-expanded="false" data-toggle="${i}" title="展开其余股票">▶</button>`
          : "";

        if (empty || !picks.length) {
          return `<tr class="${rowCls}" data-day-idx="${i}" title="${escapeHtml(String(d.date || ""))}">
            <td class="quant-rg-day-toggle-cell"></td>
            <td class="quant-rg-day-fold">${escapeHtml(fold)}</td>
            <td class="quant-rg-day-date">${escapeHtml(fmtDayDate(d.date))}</td>
            <td class="quant-rg-day-out"><span class="quant-rg-out quant-rg-out--${out.kind}">${escapeHtml(out.label)}</span></td>
            <td class="quant-rg-day-stock">—</td>
            <td class="num quant-rg-day-score">—</td>
            <td class="num quant-rg-day-ret">—</td>
            <td class="num quant-rg-day-rank-col">—</td>
          </tr>`;
        }

        const pickRows = picks
          .map((s, pickIdx) => {
            const isHead = pickIdx === 0;
            const cls = [
              "quant-rg-day-pick",
              isHead ? rowCls : "",
              "is-picked",
            ]
              .filter(Boolean)
              .join(" ");
            return `<tr class="${cls}" ${isHead ? `data-day-idx="${i}"` : ""} title="${escapeHtml(String(d.date || ""))}">
              <td class="quant-rg-day-toggle-cell">${isHead ? toggleBtn : ""}</td>
              <td class="quant-rg-day-fold">${isHead ? escapeHtml(fold) : ""}</td>
              <td class="quant-rg-day-date">${isHead ? escapeHtml(fmtDayDate(d.date)) : ""}</td>
              <td class="quant-rg-day-out">${
                isHead
                  ? `<span class="quant-rg-out quant-rg-out--${out.kind}">${escapeHtml(out.label)}</span>`
                  : ""
              }</td>
              ${stockDataCells(s, rankArm, scoreTitle)}
            </tr>`;
          })
          .join("");
        const childRows = buildExpandedChildRows(rest, rankArm, i, scoreTitle);
        return `${pickRows}${childRows}`;
      })
      .join("");
    dayHost.innerHTML = `<table class="quant-weight-table quant-rg-day-table">
      <colgroup>
        <col class="quant-rg-col-toggle" />
        <col class="quant-rg-col-fold" />
        <col class="quant-rg-col-date" />
        <col class="quant-rg-col-out" />
        <col class="quant-rg-col-stock" />
        <col class="quant-rg-col-score" />
        <col class="quant-rg-col-ret" />
        <col class="quant-rg-col-rank" />
      </colgroup>
      <thead><tr>
        <th></th><th>折</th><th>日期</th><th>结果</th><th>股票</th>
        <th class="num" title="${escapeHtml(scoreTitle)}">${escapeHtml(scoreLabel)}</th>
        <th class="num" title="真实涨跌幅（百分点）">真实涨跌幅</th>
        <th class="num" title="该头排序名次">名次</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
    // 绑定 ▶：只改 aria-expanded，展开态靠 CSS rotate(90deg)
    dayHost.querySelectorAll("[data-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = btn.getAttribute("data-toggle");
        const childRows = dayHost.querySelectorAll(
          `tr[data-day-children="${idx}"]`
        );
        if (!childRows.length) return;
        const open = childRows[0].hidden;
        childRows.forEach((row) => {
          row.hidden = !open;
        });
        btn.setAttribute("aria-expanded", open ? "true" : "false");
      });
    });
    paintDayStrip(doc);
  }

  /** 展开行：只含 top N 之外的其余股票；列与外表对齐。 */
  function buildExpandedChildRows(rest, rankArm, dayIdx, scoreTitle) {
    return (rest || [])
      .map((s) => {
        return `<tr class="quant-rg-day-child" data-day-children="${dayIdx}" hidden>
          <td class="quant-rg-day-toggle-cell"></td>
          <td class="quant-rg-day-fold"></td>
          <td class="quant-rg-day-date"></td>
          <td class="quant-rg-day-out"></td>
          ${stockDataCells(s, rankArm, scoreTitle)}
        </tr>`;
      })
      .join("");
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
        paintFoldChart(null);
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
          return {
            ...f,
            oo: mergeArm("oo"),
            tc: mergeArm("tc"),
            oo_rank: mergeArm("oo_rank"),
            tc_rank: mergeArm("tc_rank"),
          };
        }),
      };
    }
    lastDoc = doc;
    paintKpis(doc);
    paintFoldChart(doc);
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
        setBusy(true);
        setStatus("busy", "运行中", "");
        if (isJobHeartbeatStale(job, 180)) {
          setStatus("warn", "心跳慢", "任务可能仍在拟合…");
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
        setStatus("busy", "运行中", "");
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
          "Walk-forward · 四头各自取 top6"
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
    paintFoldChart(null);
    paintDayTable(null);
    setStatus("busy", "运行中", "");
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
      setStatus("busy", "运行中", "");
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
      dayArm = KPI_HEADS.some((h) => h.key === arm) ? arm : "oo";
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
