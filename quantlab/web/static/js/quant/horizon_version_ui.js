/** Horizon·L / ·T 版本下拉：短时间戳 · 指标 · 一字徽标 · 删除。 */

const BADGE_CHAR = {
  过闸: "过",
  未过闸: "未",
  验证: "验",
  LightGBM: "L",
  Transformer: "T",
  正式: "正",
  预训练: "预",
  失败: "败",
  部分完成: "半",
};

const BADGE_TITLE = {
  过: "过闸",
  未: "未过闸",
  验: "验证草稿",
  L: "LightGBM",
  T: "Transformer",
  正: "正式",
  预: "预训练",
  败: "失败",
  半: "部分完成",
};

/** 本地完整时间：`2026-11-27 02:22`（状态条 / meta；对齐 Arm fmtRemTs）。 */
export function localFitStamp(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  const d = new Date(s);
  if (!Number.isNaN(d.getTime())) {
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }
  return s.slice(0, 19).replace("T", " ");
}

/**
 * 拟合时间 → `11-27 02:22`（本地时区）。
 * ``fitted_at`` 多为 UTC ISO（``…Z``）；勿直接 slice 字符串，否则会差 8 小时。
 */
export function shortStamp(raw) {
  const full = localFitStamp(raw);
  if (!full) return "—";
  if (full.length >= 16 && full[4] === "-" && full[7] === "-") {
    return `${full.slice(5, 10)} ${full.slice(11, 16)}`;
  }
  return full.slice(0, 16) || "—";
}

export function versionChipTone(text) {
  const name = BADGE_TITLE[text] || text;
  if (name === "未过闸" || name === "失败" || name === "部分完成") {
    return name === "失败" ? "bad" : "warn";
  }
  if (name === "过闸" || name === "正式") return "ok";
  return "";
}

/**
 * @param {object} opts
 * @param {string} [opts.fittedAt]
 * @param {number|null} [opts.auc]
 * @param {boolean|null} [opts.gateOk]
 * @param {string} [opts.arm] L|T|LightGBM|Transformer
 * @param {string} [opts.id]
 * @param {boolean} [opts.deletable]
 */
export function buildHorizonVersionItem({
  fittedAt = "",
  auc = null,
  gateOk = null,
  arm = "",
  id = "",
  deletable = true,
} = {}) {
  const stamp = shortStamp(fittedAt);
  const bits = [stamp || "last"];
  if (auc != null && Number.isFinite(Number(auc))) {
    bits.push(`AUC ${Number(auc).toFixed(3)}`);
  }
  if (gateOk === true) bits.push("过");
  else if (gateOk === false) bits.push("未");
  const armBit = BADGE_CHAR[arm] || String(arm || "").trim();
  if (armBit && armBit.length <= 2) bits.push(armBit);
  const vid = String(id || fittedAt || stamp || "last").trim() || "last";
  return {
    id: vid,
    label: bits.join(" · "),
    status: "done",
    model_id: vid,
    deletable: deletable !== false,
  };
}

function versionParts(label) {
  const bits = String(label || "")
    .split(" · ")
    .map((bit) => bit.trim())
    .filter(Boolean);
  return { stamp: bits[0] || "—", meta: bits.slice(1) };
}

/** 末列：已启用 ●，否则可删 ×（单格，避免挤到下一行）。 */
function versionTrail(id, enabledId, stamp, title) {
  if (enabledId && id === enabledId) {
    const mark = document.createElement("span");
    mark.className = "yhat-tf-version-on";
    mark.title = "已启用";
    mark.setAttribute("aria-label", "已启用");
    return mark;
  }
  const del = document.createElement("button");
  del.type = "button";
  del.className = "yhat-tf-version-del";
  del.dataset.versionDelete = id;
  del.textContent = "×";
  del.title = title || "删除该版本";
  del.setAttribute("aria-label", `删除版本 ${stamp}`);
  return del;
}

/**
 * 填充 Horizon 版本按钮与下拉（短名 + 徽标 chip + ×）。
 * @param {object} opts
 * @param {HTMLElement|null} opts.root `[data-version-for]`
 * @param {object[]} opts.items
 * @param {string} [opts.deleteTitle]
 */
export function fillHorizonVersionSelect({
  root,
  items,
  deleteTitle,
  enabledId = "",
} = {}) {
  const btn = root?.querySelector(".yhat-tf-version-btn");
  const menu = root?.querySelector(".yhat-tf-version-menu");
  if (!root || !btn || !menu) return;
  const list = Array.isArray(items) ? items : [];
  const enabled = String(enabledId || "");
  const current = String(root.dataset.value || enabled || list[0]?.id || "");
  const shown = list.find((it) => String(it.id) === current) || list[0];
  btn.textContent = shown ? String(shown.label || shown.id) : "尚无版本";
  btn.title = shown
    ? String(shown.label || shown.model_id || shown.id)
    : btn.textContent;
  root.dataset.value = shown ? String(shown.id) : "";
  root.dataset.enabledId = enabled;
  menu.replaceChildren();
  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "yhat-tf-version-empty";
    empty.textContent = "尚无版本";
    menu.append(empty);
    return;
  }
  for (const it of list) {
    const id = String(it.id || "");
    if (!id) continue;
    const row = document.createElement("div");
    row.className = "yhat-tf-version-item";
    row.dataset.versionId = id;
    row.dataset.versionLabel = String(it.label || id);
    row.setAttribute("role", "option");
    const on = id === String(root.dataset.value || "");
    row.setAttribute("aria-selected", on ? "true" : "false");
    if (on) row.classList.add("is-current");
    if (enabled && id === enabled) row.classList.add("is-enabled");
    const parts = versionParts(it.label || id);
    const stamp = document.createElement("span");
    stamp.className = "yhat-tf-version-stamp";
    stamp.textContent = parts.stamp;
    const metric = document.createElement("span");
    metric.className = "yhat-tf-version-metric";
    const aucBit = parts.meta.find((b) => b.startsWith("AUC")) || "";
    metric.textContent = aucBit;
    const chips = document.createElement("span");
    chips.className = "yhat-tf-version-meta";
    for (const bit of parts.meta) {
      if (bit === aucBit) continue;
      const chip = document.createElement("span");
      chip.className = "yhat-tf-version-chip";
      const tone = versionChipTone(bit);
      if (tone) chip.classList.add(`is-${tone}`);
      const full = BADGE_TITLE[bit];
      if (full) {
        chip.title = full;
        chip.setAttribute("aria-label", full);
      }
      chip.textContent = bit;
      chips.append(chip);
    }
    if (it.deletable !== false) {
      row.append(
        stamp,
        metric,
        chips,
        versionTrail(id, enabled, parts.stamp, deleteTitle)
      );
    } else {
      row.append(stamp, metric, chips);
    }
    menu.append(row);
  }
}
