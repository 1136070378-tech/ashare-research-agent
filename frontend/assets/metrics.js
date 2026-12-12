import {element as el} from "./shared.js?v=2";

export const finite = Number.isFinite;
export const number = (value, digits = 2) => finite(value)
  ? value.toLocaleString("zh-CN", {minimumFractionDigits: digits, maximumFractionDigits: digits}) : "—";
export const amount = value => finite(value) ? number(value / 1e8) : "—";
export const percent = (value, digits = 1) => finite(value) ? number(100 * value, digits) + "%" : "—";
export const change = value => finite(value) ? (value > 0 ? "+" : "") + percent(value) : "—";
export const multiple = value => finite(value) ? number(value) + "×" : "—";
export function table(headers, data) {
  const wrap = el("div", undefined, "table-scroll");
  const grid = el("table");
  const head = el("thead"), body = el("tbody");
  const line = (values, tag) => {
    const tr = el("tr");
    for (const value of values) {
      const cell = el(tag);
      cell.append(value ?? "—");
      tr.append(cell);
    }
    return tr;
  };
  head.append(line(headers, "th"));
  for (const row of data) body.append(line(row, "td"));
  grid.append(head, body);
  wrap.append(grid);
  return wrap;
}

// Bar lengths share one linear axis, including zero even for mixed signs.
export function bars(entries, format) {
  const wrap = el("div", undefined, "metric-bars");
  const values = entries.map(o => o.value).filter(finite);
  if (!values.length) return el("p", "这一指标暂无可用数据。", "help");
  const min = Math.min(0, ...values), max = Math.max(0, ...values);
  const scale = 100 / (max - min || 1);
  for (const {label, value} of entries) {
    const line = el("div", undefined, "metric-line");
    const track = el("div", undefined, "metric-track");
    track.setAttribute("aria-hidden", "true");
    if (finite(value)) {
      const mark = el("i", undefined, value < 0 ? "negative" : value === max ? "peak" : "");
      mark.style.left = (Math.min(0, value) - min) * scale + "%";
      mark.style.width = Math.abs(value) * scale + "%";
      track.append(mark);
    }
    if (min < 0) {
      const axis = el("b");
      axis.style.left = -min * scale + "%";
      track.append(axis);
    }
    line.append(el("span", label), track, el("strong", format(value)));
    wrap.append(line);
  }
  return wrap;
}
