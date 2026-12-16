import {api, byId as $, element as el, message, isAShareReport, reportUrl} from "./shared.js?v=2";
import {amount, bars, change, finite, multiple, number, percent, table} from "./metrics.js?v=1";

const metrics = [
  ["revenue", "营收（亿元）", amount], ["revenue_growth", "营收同比", change],
  ["net_income", "归母净利润（亿元）", amount], ["net_income_growth", "归母净利润同比", change],
  ["profit_ratio", "归母净利润 / 营收", percent], ["gross_margin", "毛利率", percent],
  ["return_on_equity", "加权 ROE", percent], ["operating_cash_flow", "经营现金流净额（亿元）", amount],
  ["capital_expenditure", "资本开支（亿元）", amount],
];

export function comparison(show) {
  const picked = new Map();
  const input = $("compare-query"), matches = $("compare-matches"), start = $("compare-start");
  const output = $("compare-output"), feedback = $("compare-message");
  let timer, lookup, request;
  const note = (text, tone) => message(feedback, text, tone);
  const button = (text, fn) => {
    const b = el("button", text);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  };
  function resetSearch() {
    clearTimeout(timer);
    lookup?.abort();
    matches.hidden = true;
    matches.replaceChildren();
  }
  function refresh() {
    request?.abort();
    request = null;
    output.replaceChildren();
    start.disabled = picked.size < 2;
    start.textContent = "开始对比";
    note("已选 " + picked.size + " / 5 家" + (picked.size < 2 ? "，至少选择两家" : ""));
    const chips = $("compare-picked");
    chips.replaceChildren();
    for (const [code, stock] of picked) {
      const name = stock.name ? stock.name + " " + code : stock.ticker;
      const chip = button(name + (stock.artifact ? " · 报告" : " · 在线") + "  ×", () => {
        picked.delete(code);
        refresh();
      });
      chip.setAttribute("aria-label", "移除 " + name);
      chips.append(chip);
    }
  }
  function add(list) {
    const staged = new Map();
    for (const item of list) {
      const match = /^(?:(?:SH|SS|SZ|BJ)\.?)?(\d{6})(?:\.(?:SH|SS|SZ|BJ))?$/i.exec(item.ticker);
      if (!match) return note("请输入六位股票代码，或从下拉列表中选择公司。", "warn");
      if (picked.has(match[1]) || staged.has(match[1])) return note("已选择 " + match[1] + "，如需更换数据来源，请先移除。", "warn");
      staged.set(match[1], item);
    }
    if (staged.size + picked.size > 5) return note("最多对比 5 家公司。", "warn");
    for (const [code, item] of staged) picked.set(code, item);
    input.value = "";
    resetSearch();
    refresh();
  }
  input.addEventListener("input", () => {
    resetSearch();
    const q = input.value.trim();
    if (!q || /[,，、;；\s]/.test(q)) return;
    timer = setTimeout(async () => {
      const controller = lookup = new AbortController();
      try {
        const data = await api("/api/search/symbols?market=ashare&q=" + encodeURIComponent(q), {signal: controller.signal});
        if (controller.signal.aborted) return;
        for (const result of data.results || []) {
          const li = el("li");
          li.append(button(result.name + "  ·  " + result.symbol, () => add([{ticker:result.symbol, name:result.name}])));
          matches.append(li);
        }
        matches.hidden = !matches.childElementCount;
      } catch (error) {
        if (!controller.signal.aborted) note("名称搜索暂不可用，可直接输入股票代码。", "warn");
      }
    }, 260);
  });
  $("compare-form").addEventListener("submit", event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!/\d{6}/.test(text) && matches.childElementCount === 1) return matches.querySelector("button").click();
    add(text.split(/[,，、;；\s]+/).map(ticker => ({ticker: ticker.toUpperCase()})));
  });
  document.addEventListener("click", e => { if (!$("compare-form").contains(e.target)) resetSearch(); });
  input.addEventListener("keydown", e => {
    if (e.key === "Escape") resetSearch();
    if (e.key === "ArrowDown") matches.querySelector("button")?.focus();
  });
  $("compare-reset").addEventListener("click", () => {
    picked.clear();
    input.value = "";
    resetSearch();
    refresh();
  });
  start.addEventListener("click", async () => {
    const controller = request = new AbortController();
    start.disabled = true;
    start.textContent = "正在对比…";
    note("正在读取财务数据并核对财年…");
    output.replaceChildren();
    try {
      const data = await api("/api/local/compare", {method:"POST", signal:controller.signal,
        data:{stocks:[...picked.values()].map(({ticker, artifact}) => ({ticker, artifact}))}});
      if (controller.signal.aborted) return;
      const count = data.rows.filter(row => row.years).length;
      note(count + " 家可用" + (count < picked.size ? "，其余公司请查看下方说明。" : ""));
      renderComparison(output, data);
    } catch (error) {
      if (!controller.signal.aborted) note(error.message, "error");
    } finally {
      if (request === controller) {
        start.disabled = false;
        start.textContent = "重新对比";
      }
    }
  });
  const addReport = row => {
    show();
    add([{name:row.company, ticker:row.ticker, artifact:row.artifact}]);
  };
  refresh();
  return {
    addReport,
    suggest(rows) {
      const saved = $("compare-saved");
      saved.replaceChildren();
      const seen = new Set();
      for (const row of rows) {
        if (!row.artifact || !isAShareReport(row.ticker) || seen.has(row.ticker) || row.pipeline !== "research") continue;
        if (!seen.size) saved.append(el("span","从最近报告添加"));
        const chip = button("+ " + (row.company || row.ticker), () => addReport(row));
        chip.title = row.ticker + "  " + row.time?.slice(0,10);
        saved.append(chip);
        seen.add(row.ticker);
        if (seen.size >= 5) break;
      }
    }
  };
}

export function renderComparison(output, {rows, years}) {
  const valid = rows.filter(r => r.years);
  for (const r of rows.filter(r => r.error)) output.append(el("p", r.ticker + " · " + r.error, "message"));
  if (valid.length < 2) return;
  if (!years.length) {
    output.append(el("p", "所选公司没有共同财年，请改选报告或使用在线数据。", "message"));
    return;
  }
  const names = valid.map(r => r.name || r.ticker);
  const panel = el("section", undefined, "panel");
  const controls = el("div",undefined,"panel-head");
  const year = el("select"), metric = el("select");
  year.setAttribute("aria-label","共同财年");
  metric.setAttribute("aria-label","图表指标");
  for (const y of years) year.add(new Option(y + " 财年", y));
  year.value = years[0];
  controls.append(el("h2","经营表现"),year);
  panel.append(controls);
  const lead = el("p",undefined,"compare-lead");
  const chart = el("div"), grid = el("div");
  panel.append(lead,metric,chart,grid);
  output.append(panel);
  const label = (r, i) => {
    const cell = el("div",names[i]);
    cell.append(el("small",r.ticker));
    return cell;
  };
  const headers = ["财务指标", ...valid.map(label)];
  function update() {
    const records = valid.map(r => r.years[year.value]);
    const available = metrics.filter(([key]) => records.some(row => finite(row[key])));
    const lastKey = metric.value;
    metric.replaceChildren();
    for (const [key, title] of available) metric.add(new Option(title, key));
    metric.value = available.some(([key]) => key === lastKey) ? lastKey : available[0][0];
    const facts = [];
    for (const [key, title, fmt] of available.slice(0,4)) {
      const values = records.map(r => r[key]);
      if (!values.every(finite)) continue;
      const max = Math.max(...values), min = Math.min(...values);
      if (max === min || values.filter(v => v === max).length > 1) continue;
      const desc = title.replace("（亿元）","");
      facts.push(names[values.indexOf(max)] + "的" + desc + "最高，为 " + fmt(max) + (fmt === amount ? " 亿元" : "") + "。");
      if (facts.length === 2) break;
    }
    lead.textContent = year.value + " 年，" + (facts.join("") || "部分指标缺失或相同，请结合下表逐项核对。");
    if (valid.some(r => !r.industry) || new Set(valid.map(r => r.industry)).size > 1) {
      lead.textContent += "行业不同或行业信息不完整，规模与利润率不宜直接用来判断优劣。";
    }
    grid.replaceChildren(table(headers, available.map(([key,title,fmt]) => [title,...records.map(r=>fmt(r[key]))])));
    metric.onchange = () => {
      const [key,,fmt] = available.find(m => m[0] === metric.value);
      chart.replaceChildren(bars(records.map((r,i) => ({label:names[i], value:r[key]})), fmt));
    };
    metric.onchange();
  }
  year.onchange = update;
  update();
  panel.append(el("p","金额为人民币。同比仅在相邻财年齐全且基数为正时计算。横线表示缺失或不适用。","help"));
  const source = el("section", undefined, "panel");
  source.append(el("h2","行情与来源"),el("p","行情独立于上方财年。历史报告保留生成时的行情，交易日不同或缺失时，估值仅供核对。","help"));
  const origins = valid.map(r => {
    const node = el(r.artifact ? "a" : "span", r.artifact ? "打开历史报告" : "东方财富");
    if (r.artifact) node.href = reportUrl(r.artifact);
    return node;
  });
  source.append(table(["数据口径",...names],[
    ["行业",...valid.map(r=>r.industry || "未确认")],
    ["来源",...origins],["报告保存日",...valid.map(r=>r.artifact ? r.date : "—")],
    ["行情交易日",...valid.map(r=>r.trade_date || "未记录")],
    ["市盈率（TTM）",...valid.map(r=>multiple(r.pe))],["市净率（MRQ）",...valid.map(r=>multiple(r.pb))],
  ]));
  for (const note of new Set(valid.flatMap(r=>r.notes))) source.append(el("p",note,"help"));
  if (valid.some(r=>r.financial)) source.append(el("p","银行和保险公司不展示通用企业现金流、资本开支和毛利率。","help"));
  output.append(source);
}
