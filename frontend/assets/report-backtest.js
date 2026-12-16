/* Renderer for historical A-share valuation quantile & strategy backtest card. */

import {element} from "./shared.js?v=3";

const SVG_NS = "http://www.w3.org/2000/svg";
const ADJUSTMENT_LABELS = {
  total_return: "乘法全收益（裸价 + 已实施分红/送转再投资）",
  qfq: "前复权（qfq）",
  raw: "未复权（raw）",
  mixed: "混合复权",
  unknown: "未知",
};

function svgEl(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function fmtPct(v, signed = true) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  const pct = (v * 100).toFixed(1);
  return signed && v > 0 ? `+${pct}%` : `${pct}%`;
}

function fmtNum(v, digits = 2, suffix = "") {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${v.toFixed(digits)}${suffix}`;
}

function buildNavChart(curve) {
  if (!Array.isArray(curve) || curve.length < 2) return null;

  const width = 720;
  const height = 240;
  const padL = 52;
  const padR = 18;
  const padT = 26;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const vals = [];
  for (const pt of curve) {
    if (Number.isFinite(pt.strategy_nav)) vals.push(pt.strategy_nav);
    if (Number.isFinite(pt.buy_hold_nav)) vals.push(pt.buy_hold_nav);
  }
  if (!vals.length) return null;

  let minV = Math.min(...vals, 1.0);
  let maxV = Math.max(...vals, 1.0);
  if (maxV - minV < 0.05) {
    minV = Math.max(0, minV - 0.05);
    maxV += 0.05;
  } else {
    const margin = (maxV - minV) * 0.08;
    minV = Math.max(0, minV - margin);
    maxV += margin;
  }

  // Plot x-axis proportionally by trading session_index (or date timestamp fallback),
  // never uniformly by downsampled array index, so trade transition dates align accurately.
  const hasSessionIdx = curve.every((pt) => typeof pt.session_index === "number" && Number.isFinite(pt.session_index));
  const rawXs = hasSessionIdx
    ? curve.map((pt) => pt.session_index)
    : curve.map((pt, idx) => {
        const ts = Date.parse(String(pt.trade_date || "").slice(0, 10));
        return Number.isFinite(ts) ? ts : idx;
      });
  const minX = Math.min(...rawXs);
  const maxX = Math.max(...rawXs);
  const spanX = maxX > minX ? maxX - minX : 1;
  const xAt = (i) => padL + ((rawXs[i] - minX) / spanX) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / (maxV - minV)) * plotH;

  const svg = svgEl("svg", {
    class: "backtest-svg",
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "估值择时策略与买入持有净值对比曲线",
  });

  // Light shaded background bands where strategy is in position
  let runStart = null;
  for (let i = 0; i < curve.length; i++) {
    const active = Boolean(curve[i].in_position);
    if (active && runStart === null) runStart = i;
    const isEnd = i === curve.length - 1;
    if (runStart !== null && (!active || isEnd)) {
      const endIdx = active && isEnd ? i : i - 1;
      const x1 = xAt(runStart);
      const x2 = Math.min(width - padR, Math.max(x1 + 2, xAt(endIdx)));
      svg.append(svgEl("rect", {
        x: x1.toFixed(1),
        y: padT,
        width: Math.max(0, x2 - x1).toFixed(1),
        height: plotH,
        fill: "#e7f6ef",
        opacity: "0.75",
      }));
      runStart = null;
    }
  }

  // Horizontal grid lines & Y-axis ticks
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const v = minV + (i / ticks) * (maxV - minV);
    const y = yAt(v);
    svg.append(svgEl("line", {
      x1: padL, y1: y.toFixed(1), x2: width - padR, y2: y.toFixed(1),
      stroke: "#e4e4e7", "stroke-width": "1",
    }));
    svg.append(svgEl("text", {
      x: padL - 6, y: (y + 3.5).toFixed(1), "text-anchor": "end",
      fill: "#616167", "font-size": "11", "font-family": "ui-monospace, Consolas, monospace",
    }, v.toFixed(2)));
  }

  // Baseline NAV = 1.0 reference line
  const y1 = yAt(1.0);
  svg.append(svgEl("line", {
    x1: padL, y1: y1.toFixed(1), x2: width - padR, y2: y1.toFixed(1),
    stroke: "#a1a1aa", "stroke-width": "1", "stroke-dasharray": "3 3",
  }));

  // Build segmented SVG paths skipping any non-finite points cleanly
  const toPathD = (key) => {
    const cmds = [];
    let open = false;
    for (let i = 0; i < curve.length; i++) {
      const v = curve[i][key];
      if (typeof v === "number" && Number.isFinite(v)) {
        cmds.push(`${open ? "L" : "M"}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`);
        open = true;
      } else {
        open = false;
      }
    }
    return cmds.join(" ");
  };

  // Buy & Hold (dashed dark slate — distinguishable in grayscale)
  const bhPath = toPathD("buy_hold_nav");
  if (bhPath) {
    svg.append(svgEl("path", {
      fill: "none",
      stroke: "#616167",
      "stroke-width": "1.8",
      "stroke-dasharray": "5 4",
      d: bhPath,
    }));
  }

  // Valuation Timing Strategy (solid deep green)
  const stratPath = toPathD("strategy_nav");
  if (stratPath) {
    svg.append(svgEl("path", {
      fill: "none",
      stroke: "#1b664b",
      "stroke-width": "2.4",
      d: stratPath,
    }));
  }

  // X-axis date labels (start, mid, end)
  const labelIdxs = [...new Set([0, Math.floor((curve.length - 1) / 2), curve.length - 1])];
  for (const idx of labelIdxs) {
    const anchor = idx === 0 ? "start" : idx === curve.length - 1 ? "end" : "middle";
    svg.append(svgEl("text", {
      x: xAt(idx).toFixed(1), y: height - 10, "text-anchor": anchor,
      fill: "#616167", "font-size": "11", "font-family": "ui-monospace, Consolas, monospace",
    }, String(curve[idx].trade_date || "").slice(0, 10)));
  }

  // Inline SVG Legend at top (generous spacing for bold CJK fonts)
  svg.append(svgEl("line", {x1: padL, y1: 12, x2: padL + 22, y2: 12, stroke: "#1b664b", "stroke-width": "2.4"}));
  svg.append(svgEl("text", {x: padL + 28, y: 16, fill: "#18181b", "font-size": "11.5", "font-weight": "600"}, "估值分位择时（Q1 买 / Q4 卖）"));
  svg.append(svgEl("line", {x1: padL + 240, y1: 12, x2: padL + 262, y2: 12, stroke: "#616167", "stroke-width": "1.8", "stroke-dasharray": "5 4"}));
  svg.append(svgEl("text", {x: padL + 268, y: 16, fill: "#353539", "font-size": "11.5"}, "同期买入持有"));
  svg.append(svgEl("rect", {x: padL + 372, y: 6, width: 14, height: 11, fill: "#e7f6ef", stroke: "#d5e8dd"}));
  svg.append(svgEl("text", {x: padL + 392, y: 16, fill: "#616167", "font-size": "11"}, "持仓区间"));

  const wrap = element("figure", undefined, "backtest-chart-wrap");
  wrap.append(svg);
  return wrap;
}

function buildKpiTable(bt) {
  const s = bt.strategy;
  const bh = bt.buy_hold;
  if (!s || !bh) return null;
  const wrap = element("div", undefined, "backtest-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const label of ["策略指标", "估值分位择时（Q1 买 / Q4 卖）", "同期买入持有"]) {
    const th = element("th", label);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  const rows = [
    ["累计收益率", fmtPct(s.total_return), fmtPct(bh.total_return)],
    ["年化收益率（CAGR）", fmtPct(s.annualized_return), fmtPct(bh.annualized_return)],
    ["最大回撤", fmtPct(s.max_drawdown, false), fmtPct(bh.max_drawdown, false)],
    ["年化夏普比率（Rf=2%）", fmtNum(s.sharpe_ratio, 2), fmtNum(bh.sharpe_ratio, 2)],
    ["在市时间占比", fmtPct(s.time_in_market_pct, false), "100.0%"],
    [
      "已完成交易笔数 / 扣费胜率",
      s.completed_trades >= 3
        ? `${s.completed_trades} 笔 / ${fmtPct(s.trade_win_rate, false)}${s.open_position_at_end ? "（期末持仓）" : ""}`
        : s.completed_trades > 0
          ? `${s.completed_trades} 笔（样本较少，${Math.round((s.trade_win_rate || 0) * s.completed_trades)}/${s.completed_trades} 盈利）${s.open_position_at_end ? "（期末持仓）" : ""}`
          : `0 笔${s.open_position_at_end ? "（期末持仓）" : ""}`,
      "持有不动",
    ],
  ];
  for (const [k, v1, v2] of rows) {
    const tr = element("tr");
    tr.append(element("td", k), element("td", v1), element("td", v2));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

function buildBucketTable(buckets, currentBucket) {
  if (!Array.isArray(buckets) || !buckets.length) return null;
  const wrap = element("div", undefined, "backtest-table-wrap");
  const table = element("table");
  const head = table.createTHead().insertRow();
  for (const label of ["分位","采样方式","60 日","120 日","250 日"]) {
    const th = element("th",label);
    th.scope = "col";
    head.append(th);
  }
  function format(h, independent) {
    if (!h) return "—";
    const n = independent ? h.non_overlapping_observations : h.monthly_sampled_observations;
    const win = independent ? h.win_rate_non_overlapping : h.win_rate_monthly;
    const median = independent ? h.median_return_non_overlapping : h.median_return_monthly;
    if (!n) return "无样本";
    const positives = independent ? h.positive_count_non_overlapping : h.positive_count_monthly;
    const count = positives ?? (Number.isFinite(win) ? Math.round(win*n) : "—");
    const rate = n < 3 ? `${count}/${n} 正（样本少）` : `${fmtPct(win,false)}（n=${n}）`;
    return `${rate} / ${fmtPct(median)}`;
  }
  for (const b of buckets) {
    const body = table.createTBody();
    const byDays = new Map((b.horizons || []).map(h=>[h.horizon_days,h]));
    for (const independent of [false,true]) {
      const row = body.insertRow();
      if (b.bucket === currentBucket) row.className = "backtest-current-row";
      if (!independent) {
        const label = element("td",b.bucket+" "+b.label+"（"+b.range_label+"）"+(b.bucket===currentBucket?" · 当前":""));
        label.rowSpan = 2;
        row.append(label);
      }
      row.append(element("td",independent ? "不重叠" : "月度"));
      for (const days of [60,120,250]) row.append(element("td",format(byDays.get(days),independent)));
    }
  }
  wrap.append(table);
  return wrap;
}

export function renderValuationBacktest(section, container, bt) {
  if (!bt || typeof bt !== "object" || Array.isArray(bt) || !Object.keys(bt).length) return;
  section.hidden = false;

  if (!bt.available) {
    const reason = (Array.isArray(bt.warnings) && bt.warnings[0])
      || bt.data_basis_note
      || "本次未生成可用的历史估值回测结果。";
    container.replaceChildren(element("p", reason, "help"));
    return;
  }

  const frag = document.createDocumentFragment();
  const metricLabel = bt.metric_used === "pb_mrq" ? "PB(MRQ)" : "PE(TTM)";

  const adjLabel = bt.adjustment_basis ? (ADJUSTMENT_LABELS[bt.adjustment_basis] || bt.adjustment_basis) : "";
  const metaLine = [
    `估值指标：${metricLabel}`,
    bt.evaluation_start && bt.evaluation_end ? `评估区间：${bt.evaluation_start} 至 ${bt.evaluation_end}（${bt.evaluated_days} 交易日）` : "",
    bt.valuation_as_of ? `估值截至：${bt.valuation_as_of}` : "",
    bt.return_series_end && bt.return_series_end !== bt.valuation_as_of ? `行情截至：${bt.return_series_end}` : "",
    Number.isFinite(bt.current_multiple) && Number.isFinite(bt.current_quantile)
      ? `最新 ${metricLabel} ${fmtNum(bt.current_multiple, 2, "×")}（滚动第 ${(bt.current_quantile * 100).toFixed(1)}% 分位）`
      : "",
    adjLabel ? `收益口径：${adjLabel}` : "",
  ].filter(Boolean).join(" · ");
  frag.append(element("p", metaLine, "help"));

  if (bt.current_zone_summary) {
    frag.append(element("p", bt.current_zone_summary, "backtest-highlight"));
  }

  const chart = buildNavChart(bt.curve);
  if (chart) frag.append(chart);

  const kpi = buildKpiTable(bt);
  if (kpi) {
    frag.append(element("h3", "估值分位择时策略 vs 买入持有"), kpi);
  }

  const bucketTable = buildBucketTable(bt.buckets, bt.current_bucket);
  if (bucketTable) {
    frag.append(
      element("h3", "各历史估值分位区间后验持有收益分布"),
      element("p", "每格为胜率（样本数）与收益中位数。月度采样每 20 个交易日取一次，不重叠采样按完整持有期取样。少于 3 个样本时列正收益次数。", "help"),
      bucketTable,
    );
  }

  const notes = [];
  if (bt.price_source) notes.push("行情来源　"+bt.price_source);
  if (bt.valuation_source) notes.push("估值来源　"+bt.valuation_source);
  if (bt.data_basis_note) notes.push(bt.data_basis_note);
  if (bt.metric_selection_reason) notes.push(`指标选择：${bt.metric_selection_reason}`);
  if (bt.cost_assumptions?.execution_note) notes.push(bt.cost_assumptions.execution_note);
  if (bt.cost_assumptions?.limit_rule_note) {
    notes.push(
      `模拟费率：买入 ${bt.cost_assumptions.buy_cost_bps} bps / 卖出 ${bt.cost_assumptions.sell_cost_bps} bps；${bt.cost_assumptions.limit_rule_note}`,
    );
  }
  for (const w of bt.warnings || []) {
    if (w && !notes.includes(w)) notes.push(w);
  }
  if (notes.length) {
    const ul = element("ul", undefined, "backtest-notes");
    for (const line of notes) ul.append(element("li", line));
    frag.append(ul);
  }

  container.replaceChildren(frag);
}
