/** 运行台日志着色，与模型中心同一套：指标名、数值。 */

function escConsole(s) {
  return String(s).replace(/[&<>]/g, (c) => (c === "&" ? "&amp;" : c === "<" ? "&lt;" : "&gt;"));
}

const KEY_VALUE =
  /\b([A-Za-z_][A-Za-z0-9_]*)(=|:)\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|nan|None)/g;

function highlightKeyValues(line) {
  KEY_VALUE.lastIndex = 0;
  let html = "";
  let i = 0;
  for (const m of line.matchAll(KEY_VALUE)) {
    html += escConsole(line.slice(i, m.index));
    const gap = m[0].slice(m[1].length, m[0].length - m[3].length);
    html += `<span class="ytf-k">${escConsole(m[1])}</span>${escConsole(gap)}<span class="ytf-m">${escConsole(m[3])}</span>`;
    i = m.index + m[0].length;
  }
  html += escConsole(line.slice(i));
  return html;
}

function highlightLogLine(line) {
  if (/^(?:L_lightgbm|L_lambdarank|T_transformer|R_ridge)\b/.test(line)) {
    const painted = line.replace(/^(\S+)((?:\s+(?:-?\d+(?:\.\d+)?|nan))+)\s*$/, (_, head, nums) => (
      escConsole(head) + nums.replace(
        /-?\d+(?:\.\d+)?|nan/g,
        (n) => `<span class="ytf-m">${escConsole(n)}</span>`
      )
    ));
    if (painted !== line) return painted;
  }
  return highlightKeyValues(line);
}

export function highlightConsoleLog(text) {
  return String(text ?? "").split("\n").map(highlightLogLine).join("\n");
}

/** 原文不变时不重写，避免轮询把滚动条拽回顶部。 */
export function paintConsoleLog(el, text) {
  if (!el) return;
  const raw = String(text ?? "");
  const stick = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  if (!raw) {
    el.textContent = "";
    return;
  }
  if (el.textContent !== raw) el.innerHTML = highlightConsoleLog(raw);
  if (stick) el.scrollTop = el.scrollHeight;
}
