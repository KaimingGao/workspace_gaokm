/** Arm·T 运行台曲线。训练画步均损失；Holdout 画（回归 mse / 排序 ndcg30 / Horizon·T auc）+ sign_hit（或 Brier）。样式对齐仪表盘「净值路径」：细网格、主指标在右轴、2px 折线、悬停十字线。底轴是 step 或 epoch。best epoch 在 Holdout 图上标 best。 */

/** 与仪表盘净值图同高 */
const CHART_H = 200;

function cssToken(name, fallback) {
  try {
    const v = getComputedStyle(document.documentElement)
      .getPropertyValue(name)
      .trim();
    return v || fallback;
  } catch (_) {
    return fallback;
  }
}

function finite(raw) {
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

function column(rows, key) {
  return (rows || []).map((row) => finite(row?.[key]));
}

function hasFinite(values) {
  return (values || []).some((n) => n != null);
}

const curveResize = new WeakMap();

function watchBoard(board, draw) {
  if (typeof ResizeObserver === "undefined") return;
  let slot = curveResize.get(board);
  if (!slot) {
    slot = { draw, width: -1 };
    slot.obs = new ResizeObserver(() => {
      const width = Math.round(board.getBoundingClientRect().width);
      if (width < 2 || width === slot.width) return;
      slot.width = width;
      slot.draw();
    });
    slot.obs.observe(board);
    curveResize.set(board, slot);
  }
  slot.draw = draw;
}

function lastFinite(values) {
  for (let i = (values || []).length - 1; i >= 0; i -= 1) {
    if (values[i] != null) return values[i];
  }
  return null;
}

function bestMarks(curve, epochs) {
  const raw = Array.isArray(curve?.bests) ? curve.bests : [];
  const marks = raw
    .map((mark) => ({
      index: Number(mark?.index),
      ep: finite(mark?.ep),
      stage: String(mark?.stage || ""),
    }))
    .filter(
      (mark) =>
        Number.isInteger(mark.index) &&
        mark.index >= 0 &&
        mark.index < epochs.length &&
        mark.ep != null
    );
  if (marks.length) return marks;
  const bestEp = finite(curve?.best_ep);
  if (bestEp == null) return [];
  const index = epochs.findIndex((row) => Number(row?.ep) === bestEp);
  return index >= 0 ? [{ index, ep: bestEp, stage: "" }] : [];
}

function fmt(n, digits) {
  return n == null ? "" : Number(n).toFixed(digits);
}

/** 图例胶囊：对齐 lightweight-charts 图例（色标 + 等宽小字）。带 series 的可点击只看该线。 */
function legendChip(color, text, opts = {}) {
  let swatch = "";
  if (color) {
    swatch = `<span class="yhat-tf-fit-legend-swatch" style="background:${color}"></span>`;
  } else if (opts.dash) {
    swatch = `<span class="yhat-tf-fit-legend-swatch is-dash"></span>`;
  }
  if (Number.isInteger(opts.series)) {
    return `<button type="button" class="yhat-tf-fit-legend-item" data-fit-series="${opts.series}" aria-pressed="false" title="点击只看此线；再点恢复全部">${swatch}${text}</button>`;
  }
  return `<span class="yhat-tf-fit-legend-item">${swatch}${text}</span>`;
}

function axisNum(n) {
  if (n == null || !Number.isFinite(n)) return "";
  const abs = Math.abs(n);
  if (abs !== 0 && (abs >= 10000 || abs < 0.001)) return n.toExponential(1);
  if (abs >= 100) return n.toFixed(0);
  if (abs >= 10) return n.toFixed(1);
  if (abs >= 1) return n.toFixed(2);
  return n.toFixed(3);
}

function axisX(n) {
  if (!Number.isFinite(n)) return "";
  if (Math.abs(n - Math.round(n)) < 1e-6) return String(Math.round(n));
  return axisNum(n);
}

function seriesScale(values) {
  const present = (values || []).filter((n) => n != null);
  if (!present.length) return null;
  let lo = Math.min(...present);
  let hi = Math.max(...present);
  if (lo === hi) {
    const pad = Math.abs(lo) > 1e-6 ? Math.abs(lo) * 0.08 : 1;
    lo -= pad;
    hi += pad;
  } else {
    const pad = (hi - lo) * 0.08;
    lo -= pad;
    hi += pad;
  }
  return { lo, hi, span: hi - lo || 1 };
}

/** 底轴刻度：首尾必留，中间按可用宽度摊开 */
function tickIndices(count, maxTicks) {
  if (count <= 1) return [0];
  const step = Math.max(1, Math.ceil((count - 1) / Math.max(1, maxTicks - 1)));
  const out = [];
  for (let i = 0; i < count; i += step) out.push(i);
  const last = count - 1;
  if (out[out.length - 1] !== last) out.push(last);
  return out;
}

function layoutOf(ctx, cssW, drawn, xs) {
  const primary = drawn[0];
  const secondary = drawn.length > 1 ? drawn[1] : null;
  const ticksOf = (scale) => [scale.hi, (scale.lo + scale.hi) / 2, scale.lo];
  const rightTicks = ticksOf(primary.scale);
  const leftTicks = secondary ? ticksOf(secondary.scale) : [];
  const rightLabels = rightTicks.map(axisNum);
  const leftLabels = leftTicks.map(axisNum);
  const padL = secondary
    ? Math.ceil(Math.max(24, ...leftLabels.map((text) => ctx.measureText(text).width)) + 8)
    : 6;
  const padR = Math.ceil(
    Math.max(26, ...rightLabels.map((text) => ctx.measureText(text).width)) + 8
  );
  const padT = 10;
  const padB = 22;
  const innerW = Math.max(1, cssW - padL - padR);
  const innerH = Math.max(1, CHART_H - padT - padB);
  const count = Math.max(
    primary.values.length,
    secondary?.values.length || 0,
    xs?.length || 0
  );
  const xOf = (index) => padL + (count <= 1 ? innerW / 2 : (index / (count - 1)) * innerW);
  const yOf = (scale, value) => padT + (1 - (value - scale.lo) / scale.span) * innerH;
  return {
    primary,
    secondary,
    rightTicks,
    leftTicks,
    rightLabels,
    leftLabels,
    padL,
    padR,
    padT,
    padB,
    innerW,
    innerH,
    count,
    xOf,
    yOf,
  };
}

function paint(canvas, state, hoverIndex = -1) {
  if (!canvas) return;
  const cssW = Math.round(canvas.clientWidth || canvas.parentElement?.clientWidth || 0);
  if (cssW < 2) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(CHART_H * dpr);
  canvas.style.height = `${CHART_H}px`;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, CHART_H);

  // 图例 solo：只画选中的那条；index 与图例胶囊一一对应
  const usable = state.drawn
    .map((item, index) => ({ ...item, index }))
    .filter((item) => item.scale);
  const solo = Number.isInteger(state.solo) ? state.solo : null;
  const drawn =
    solo != null && usable.some((item) => item.index === solo)
      ? usable.filter((item) => item.index === solo)
      : usable;
  if (!drawn.length) return;
  ctx.font = '11px "IBM Plex Mono", Manrope, "PingFang SC", sans-serif';

  const grid = cssToken("--line", "#e2e8f0");
  const ink3 = cssToken("--ink-3", "#64748b");
  const L = layoutOf(ctx, cssW, drawn, state.xs);
  canvas.__fitLayout = { padL: L.padL, innerW: L.innerW, count: L.count };

  // 竖网格（底轴刻度对齐）
  const xTicks = tickIndices(L.count, Math.max(3, Math.min(6, Math.floor(L.innerW / 90))));
  ctx.strokeStyle = grid;
  ctx.lineWidth = 1;
  ctx.setLineDash([]);
  xTicks.forEach((index) => {
    const x = Math.round(L.xOf(index)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(x, L.padT);
    ctx.lineTo(x, L.padT + L.innerH);
    ctx.stroke();
  });
  // 横网格（主指标刻度）
  L.rightTicks.forEach((tick) => {
    const y = Math.round(L.yOf(L.primary.scale, tick)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(L.padL, y);
    ctx.lineTo(L.padL + L.innerW, y);
    ctx.stroke();
  });

  // 轴框：底轴 + 右轴（有副指标时补左轴），不画上框
  const axisY = Math.round(L.padT + L.innerH) + 0.5;
  const axisRight = Math.round(L.padL + L.innerW) + 0.5;
  ctx.beginPath();
  ctx.moveTo(L.padL, axisY);
  ctx.lineTo(axisRight, axisY);
  ctx.moveTo(axisRight, L.padT);
  ctx.lineTo(axisRight, axisY);
  if (L.secondary) {
    const axisLeft = Math.round(L.padL) + 0.5;
    ctx.moveTo(axisLeft, L.padT);
    ctx.lineTo(axisLeft, axisY);
  }
  ctx.stroke();

  // 轴文字
  ctx.fillStyle = ink3;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  L.rightTicks.forEach((tick, i) => {
    ctx.fillText(L.rightLabels[i], L.padL + L.innerW + 5, L.yOf(L.primary.scale, tick));
  });
  if (L.secondary) {
    ctx.textAlign = "right";
    L.leftTicks.forEach((tick, i) => {
      ctx.fillText(L.leftLabels[i], L.padL - 5, L.yOf(L.secondary.scale, tick));
    });
  }

  // 底轴刻度文字
  const hoverX = hoverIndex >= 0 && hoverIndex < L.count ? L.xOf(hoverIndex) : null;
  ctx.textBaseline = "top";
  xTicks.forEach((index, i) => {
    if (index === hoverIndex) return;
    const raw = state.xs && index < state.xs.length ? Number(state.xs[index]) : index + 1;
    ctx.fillStyle = ink3;
    ctx.textAlign = i === 0 ? "left" : i === xTicks.length - 1 ? "right" : "center";
    ctx.fillText(axisX(raw), L.xOf(index), L.padT + L.innerH + 7);
  });

  // 折线
  for (const item of drawn) {
    const values = item.values || [];
    const denom = Math.max(1, L.count - 1);
    ctx.beginPath();
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.setLineDash([]);
    let moved = false;
    let dots = 0;
    values.forEach((value, index) => {
      if (value == null) {
        moved = false;
        return;
      }
      dots += 1;
      const x = L.padL + (L.count <= 1 ? L.innerW / 2 : (index / denom) * L.innerW);
      const y = L.yOf(item.scale, value);
      if (!moved) {
        ctx.moveTo(x, y);
        moved = true;
      } else ctx.lineTo(x, y);
    });
    ctx.stroke();
    if (dots === 1) {
      const index = values.findIndex((value) => value != null);
      const x = L.padL + (L.count <= 1 ? L.innerW / 2 : (index / denom) * L.innerW);
      ctx.fillStyle = item.color;
      ctx.beginPath();
      ctx.arc(x, L.yOf(item.scale, values[index]), 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // best 竖线：预训练 / 微调各一条
  const marks = (state.bests || []).filter(
    (mark) => Number.isInteger(mark.index) && mark.index >= 0 && mark.index < L.count
  );
  marks.forEach((mark) => {
    const x = L.xOf(mark.index);
    const label = mark.stage === "pre" || mark.stage === "ft" ? mark.stage : "best";
    ctx.save();
    ctx.strokeStyle = "#b45309";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 2]);
    ctx.beginPath();
    ctx.moveTo(x, L.padT);
    ctx.lineTo(x, L.padT + L.innerH);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#b45309";
    ctx.textBaseline = "top";
    ctx.textAlign = x > L.padL + L.innerW - 28 ? "right" : x < L.padL + 28 ? "left" : "center";
    ctx.fillText(label, x, L.padT + 2);
    ctx.restore();
  });

  // 悬停十字线：与净值图同款，竖线 + 各线圆点 + 底轴刻度高亮
  if (hoverX != null) {
    ctx.save();
    ctx.strokeStyle = ink3;
    ctx.globalAlpha = 0.5;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(hoverX, L.padT);
    ctx.lineTo(hoverX, L.padT + L.innerH);
    ctx.stroke();
    ctx.restore();
    drawn.forEach((item) => {
      const value = item.values?.[hoverIndex];
      if (value == null) return;
      ctx.fillStyle = item.color;
      ctx.beginPath();
      ctx.arc(hoverX, L.yOf(item.scale, value), 3, 0, Math.PI * 2);
      ctx.fill();
    });
    const raw =
      state.xs && hoverIndex < state.xs.length ? Number(state.xs[hoverIndex]) : hoverIndex + 1;
    ctx.fillStyle = cssToken("--ink", "#0f172a");
    ctx.textBaseline = "top";
    ctx.textAlign =
      hoverX > L.padL + L.innerW - 24 ? "right" : hoverX < L.padL + 24 ? "left" : "center";
    ctx.fillText(axisX(raw), hoverX, L.padT + L.innerH + 7);
  }
}

function attachHover(canvas) {
  if (canvas.__fitHoverBound) return;
  canvas.__fitHoverBound = true;
  canvas.__fitHoverIndex = -1;
  canvas.addEventListener("mousemove", (event) => {
    const state = canvas.__fitState;
    const L = canvas.__fitLayout;
    if (!state || !L) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 2) return;
    const px = event.clientX - rect.left;
    let index = -1;
    if (px >= L.padL && px <= L.padL + L.innerW) {
      const ratio = L.count <= 1 ? 0 : (px - L.padL) / L.innerW;
      index = Math.max(0, Math.min(L.count - 1, Math.round(ratio * (L.count - 1))));
    }
    if (index === canvas.__fitHoverIndex) return;
    canvas.__fitHoverIndex = index;
    paint(canvas, state, index);
  });
  canvas.addEventListener("mouseleave", () => {
    const state = canvas.__fitState;
    if (!state || canvas.__fitHoverIndex < 0) return;
    canvas.__fitHoverIndex = -1;
    paint(canvas, state, -1);
  });
}

function paintCanvas(canvas, series, xs, bests) {
  if (!canvas) return;
  const drawn = series.map((item) => ({ ...item, scale: seriesScale(item.values) }));
  if (!drawn.some((item) => item.scale)) return;
  // 轮询刷新时保留用户点下的 solo
  const prevSolo = canvas.__fitState?.solo;
  canvas.__fitState = {
    drawn,
    xs,
    bests,
    solo: Number.isInteger(prevSolo) && prevSolo < drawn.length ? prevSolo : null,
  };
  canvas.__fitHoverIndex = -1;
  attachHover(canvas);
  paint(canvas, canvas.__fitState);
}

/** 把 canvas 的 solo 状态同步到图例胶囊 */
function syncLegendState(board) {
  board.querySelectorAll("[data-curve]").forEach((canvas) => {
    const state = canvas.__fitState;
    const fig = canvas.closest("figure");
    if (!state || !fig) return;
    fig.querySelectorAll(".yhat-tf-fit-legend-item[data-fit-series]").forEach((el) => {
      const idx = Number(el.dataset.fitSeries);
      const soloed = state.solo === idx;
      el.classList.toggle("is-solo", soloed);
      el.classList.toggle("is-off", state.solo != null && !soloed);
      el.setAttribute("aria-pressed", soloed ? "true" : "false");
    });
  });
}

/** 图例点击：只看选中线，再点恢复全部（与仪表盘图例一致） */
function bindLegend(board) {
  if (board.__fitLegendBound) return;
  board.__fitLegendBound = true;
  board.addEventListener("click", (event) => {
    const item = event.target.closest?.(".yhat-tf-fit-legend-item[data-fit-series]");
    if (!item || !board.contains(item)) return;
    const fig = item.closest("figure");
    const canvas = fig?.querySelector("[data-curve]");
    const state = canvas?.__fitState;
    if (!state || state.drawn.length < 2) return;
    const index = Number(item.dataset.fitSeries);
    if (!Number.isInteger(index)) return;
    state.solo = state.solo === index ? null : index;
    canvas.__fitHoverIndex = -1;
    syncLegendState(board);
    paint(canvas, state, -1);
  });
}

/** @param {ParentNode|null|undefined} root 含 `[data-fit-curves]` 的运行台。 */
export function paintFitCurves(root, curve) {
  const board = root?.querySelector?.("[data-fit-curves]");
  if (!board) return;
  bindLegend(board);
  const steps = Array.isArray(curve?.steps) ? curve.steps : [];
  const epochs = Array.isArray(curve?.epochs) ? curve.epochs : [];
  const avg = column(steps, "avg");
  // Horizon·T：Holdout AUC / Brier；Arm·T：回归 mse + sign_hit · 排序 ndcg30 + sign_hit
  const htMode = epochs.some((row) => finite(row?.auc) != null || finite(row?.brier) != null);
  let primaryKey, secondaryKey;
  if (htMode) {
    primaryKey = "auc";
    secondaryKey = "brier";
  } else {
    primaryKey = epochs.some((row) => finite(row?.ndcg30) != null) ? "ndcg30" : "mse";
    secondaryKey = "sign_hit";
  }
  const primary = column(epochs, primaryKey);
  const secondary = column(epochs, secondaryKey);
  const showLoss = hasFinite(avg);
  const showHoldout = hasFinite(primary) || hasFinite(secondary);
  const bests = bestMarks(curve, epochs);
  const lossFig = board.querySelector('[data-curve="loss"]')?.closest("figure");
  const holdFig = board.querySelector("[data-curve-holdout]");
  if (lossFig) lossFig.hidden = !showLoss;
  if (holdFig) holdFig.hidden = !showHoldout;
  board.hidden = !(showLoss || showHoldout);
  if (board.hidden) return;
  const primaryColor = cssToken("--accent", "#1890ff");
  const secondaryColor = cssToken("--ok", "#059669");
  const lossCap = board.querySelector('[data-curve-caption="loss"]');
  if (lossCap && showLoss) {
    const step = finite(steps.length ? steps[steps.length - 1]?.step : null);
    const chips = [legendChip(primaryColor, `avg ${fmt(lastFinite(avg), 4)}`)];
    if (step != null) chips.push(legendChip("", `step ${String(step)}`));
    lossCap.innerHTML = chips.join("");
  }
  const holdCap = board.querySelector('[data-curve-caption="holdout"]');
  const holdCanvas = board.querySelector('[data-curve="holdout"]');
  if (showHoldout) {
    const chips = [];
    // 两条线都在时才允许点击只看一条
    const canSolo = hasFinite(primary) && hasFinite(secondary);
    if (hasFinite(primary)) {
      const label = primaryKey === "ndcg30" ? "NDCG" : primaryKey === "auc" ? "AUC" : "MSE";
      chips.push(
        legendChip(
          primaryColor,
          `${label} ${fmt(lastFinite(primary), 3)}`,
          canSolo ? { series: 0 } : {}
        )
      );
    }
    if (hasFinite(secondary)) {
      const label = secondaryKey === "brier" ? "Brier" : "SignHit";
      chips.push(
        legendChip(
          secondaryColor,
          `${label} ${fmt(lastFinite(secondary), 3)}`,
          canSolo ? { series: 1 } : {}
        )
      );
    }
    if (bests.length === 1) {
      chips.push(legendChip("", `best ep ${bests[0].ep}`, { dash: true }));
    } else if (bests.length > 1) {
      bests.forEach((mark) => {
        const stage = mark.stage === "pre" || mark.stage === "ft" ? mark.stage : "best";
        chips.push(legendChip("", `${stage} ep ${mark.ep}`, { dash: true }));
      });
    }
    if (holdCap) holdCap.innerHTML = chips.join("");
    if (holdCanvas) {
      const lines = htMode
        ? "右轴 Holdout AUC，左轴 Brier"
        : primaryKey === "ndcg30"
          ? "右轴 NDCG@30，左轴 SignHit"
          : "右轴 MSE，左轴 SignHit";
      holdCanvas.title = bests.length > 1
        ? `${lines}。竖线是预训练和微调各自的 best`
        : bests.length === 1
          ? `${lines}。竖线是 best epoch`
          : lines;
    }
  }
  const draw = () => {
    paintCanvas(
      board.querySelector('[data-curve="loss"]'),
      [{ color: primaryColor, values: avg }],
      steps.map((row) => row?.step)
    );
    const holdSeries = [{ color: primaryColor, values: primary }];
    if (hasFinite(secondary)) {
      holdSeries.push({ color: secondaryColor, values: secondary });
    }
    paintCanvas(
      holdCanvas,
      holdSeries,
      epochs.map((row) => row?.ep),
      bests
    );
  };
  watchBoard(board, draw);
  draw();
  syncLegendState(board);
}
