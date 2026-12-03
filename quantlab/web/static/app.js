import { initTheme } from "./js/theme.js";
import { initAiDrawer } from "./js/ai_drawer.js";
import { initCommandPalette } from "./js/command_palette.js";
import { apiFetch } from "./js/api_client.js";
import { escapeHtml } from "./js/shared.js";

const SESSION_KEY = "quantlab_session_id";
const page = document.body.dataset.page || "watching";

try {
  initTheme();
} catch (err) {
  console.error("[QuantLab] init theme failed", err);
}

try {
  initAiDrawer();
} catch (err) {
  console.error("[QuantLab] init ai drawer failed", err);
}

try {
  initCommandPalette();
  document.getElementById("btn-command-palette")?.addEventListener("click", (e) => {
    e.preventDefault();
    window.__quantlabOpenCommandPalette?.();
  });

  // Alt + Shift + G → 打开历史回测
  document.addEventListener("keydown", (e) => {
    if (e.repeat) return;
    if (!(e.altKey && e.shiftKey && String(e.key || "").toLowerCase() === "g")) return;
    const tag = (e.target && e.target.tagName) || "";
    if (
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      e.target?.isContentEditable
    ) {
      return;
    }
    e.preventDefault();
    window.location.href = "/replay";
  });
} catch (err) {
  console.error("[QuantLab] init command palette failed", err);
}

// W4: 实况 WebSocket（纸面/健康）；断线复用 degrade banner
try {
  import("./js/live_ws.js").then((m) => m.initLiveWs());
} catch (err) {
  console.error("[QuantLab] init live ws failed", err);
}

// W0.2: 启动时探测健康；失败则亮降级 Banner
import("./js/api_client.js")
  .then((m) => m.apiFetch("/api/health"))
  .catch(() => {});

if (window.marked) {
  marked.setOptions({ breaks: true, gfm: true });
}

const ctx = {
  SESSION_KEY,
  sessionId: localStorage.getItem(SESSION_KEY) || "",
  page,
  busy: false,
  openQuantDialog: null,
  openReadmeViewer: null,
  refreshHealth: null,
  applyQuantArtifact: null,
  reloadPaper: null,
};

function safeInit(name, fn) {
  try {
    fn();
    return true;
  } catch (err) {
    console.error(`[QuantLab] init ${name} failed`, err);
    const statusEl = document.getElementById("status");
    if (statusEl) statusEl.textContent = `初始化失败(${name}): ${err.message || err}`;
    return false;
  }
}

async function loadModule(name, path) {
  try {
    return await import(path);
  } catch (err) {
    console.error(`[QuantLab] import ${name} failed`, err);
    return null;
  }
}

const V = (typeof window !== "undefined" && window.__ASSET_V__) || "dev";
const QUANT_PAGES = new Set(["quant", "data", "watching", "strategy", "replay", "follow", "dashboard"]);
const PAPER_PAGES = new Set(["paper", "follow"]);

if (ctx.refreshHealth) {
  try {
    ctx.refreshHealth();
  } catch (_) {
    /* health probe is optional at boot */
  }
}

async function bootWorkspace() {
  const __perfT0 = typeof performance !== "undefined" ? performance.now() : Date.now();

  const [paperMod, quantMod] = await Promise.all([
    loadModule("paper", `./js/paper.js?v=${V}`),
    loadModule("quant", `./js/quant.js?v=${V}`),
  ]);

  const failed = [];
  if (!paperMod) failed.push("paper");
  if (!quantMod) failed.push("quant");

  if (paperMod && PAPER_PAGES.has(page)) {
    safeInit("paper", () => paperMod.initPaper(ctx));
  }
  // follow / dashboard 不装研究枢纽（fit-gap 进页自动拉会拖死纸面）
  if (quantMod && QUANT_PAGES.has(page) && page !== "follow" && page !== "dashboard") {
    safeInit("quant", () => quantMod.initQuant(ctx));
  }
  if (page === "watching") {
    const dockMod = await loadModule("research_dock", `./js/research_dock.js?v=${V}`);
    if (dockMod) safeInit("research_dock", () => dockMod.initResearchDock());
  }
  if (page === "dashboard") {
    const dashboardMod = await loadModule("dashboard", `./js/dashboard.js?v=${V}`);
    if (dashboardMod) safeInit("dashboard", () => dashboardMod.initDashboard(ctx));
  }
  if (page === "yhat_l" || page === "yhat_t" || page === "yhat_r" || page === "yhat_bt") {
    const yhatTfMod = await loadModule("yhat_tf", `./js/yhat_tf.js?v=${V}`);
    if (page === "yhat_bt") {
      if (yhatTfMod) safeInit(page, () => yhatTfMod.initYhatBt());
      const rollGateMod = await loadModule("roll_gate", `./js/quant/roll_gate_ui.js?v=${V}`);
      if (rollGateMod) {
        safeInit("roll_gate", () =>
          rollGateMod.installRollGateUi({
            on(id, type, handler) {
              const el = typeof id === "string" ? document.getElementById(id) : id;
              if (!el) return null;
              el.addEventListener(type, handler);
              return el;
            },
            apiFetch,
            escapeHtml,
          })
        );
      }
    } else {
      const factory = page === "yhat_l" ? "L" : page === "yhat_r" ? "R" : "T";
      if (yhatTfMod) safeInit(page, () => yhatTfMod.initYhatTf(ctx, factory));
    }
  }
  if (page === "yhat_hl") {
    const yhatHLMod = await loadModule("yhat_horizon_l", `./js/yhat_horizon_l.js?v=${V}`);
    if (yhatHLMod) safeInit(page, () => yhatHLMod.initYhatHorizonL());
  }
  if (page === "yhat_ht") {
    const yhatHTMod = await loadModule("yhat_horizon_t", `./js/yhat_horizon_t.js?v=${V}`);
    if (yhatHTMod) safeInit(page, () => yhatHTMod.initYhatHorizonT());
  }

  if (
    QUANT_PAGES.has(page) &&
    page !== "follow" &&
    page !== "dashboard" &&
    page !== "data" &&
    ctx.openQuantDialog
  ) {
    // follow / dashboard 不进研究枢纽引导加载，避免拖慢交易执行主链路
    ctx.openQuantDialog().catch((err) => console.error("[QuantLab] openQuantDialog", err));
  }

  if (failed.length) {
    const statusEl = document.getElementById("status");
    const followMeta = document.getElementById("follow-meta");
    const msg = `部分面板未加载: ${failed.join(", ")}`;
    if (followMeta) {
      followMeta.textContent = `${msg} · 请强刷（Ctrl+Shift+R 或 Cmd+Shift+R）`;
    }
    if (statusEl && statusEl.textContent.includes("面板")) {
      statusEl.textContent = msg;
      statusEl.className = "status bad";
    }
  }

  // W4：性能预算持续观测（首屏/初始化耗时）
  try {
    const dt = (typeof performance !== "undefined" ? performance.now() : Date.now()) - __perfT0;
    if (dt > 2500) {
      console.warn("[QuantLab][Perf] bootWorkspace slow", { ms: Math.round(dt) });
      const statusEl = document.getElementById("status");
      if (statusEl && !String(statusEl.textContent || "").includes("Perf")) {
        statusEl.textContent = `性能：首屏初始化耗时 ${Math.round(dt)}ms（持续观测）`;
        statusEl.className = "status warn";
      }
    }
  } catch (_) {
    /* ignore */
  }
}

bootWorkspace().catch((err) => {
  console.error("[QuantLab] workspace boot failed", err);
  const statusEl = document.getElementById("status");
  if (statusEl) {
    statusEl.textContent = `面板加载失败: ${err.message || err}`;
    statusEl.className = "status bad";
  }
});
