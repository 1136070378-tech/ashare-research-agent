import {element as el} from "./shared.js?v=2";
import {amount, change, finite, number, percent, table} from "./metrics.js?v=1";

const labels = {revenue:"营业收入", net_income:"归母净利润", operating_cash_flow:"经营现金流净额",
  return_on_equity:"加权净资产收益率", operating_income:"营业利润", capital_expenditure:"资本开支", gross_margin:"毛利率", operating_margin:"营业利润率"};

function historyData(h) {
  const indices = (h.years || []).map((_,i)=>i).sort((i,j)=>h.years[i]-h.years[j]).slice(-5);
  const years = indices.map(i=>h.years[i]);
  function values(key) {
    return indices.map(i => {
      const v = h[key]?.[i];
      // A zero amount in a legacy snapshot may be an extractor placeholder.
      const missing = h.missing_amounts?.[i];
      const absent = missing ? missing.includes(key) : v === 0 && !key.endsWith("_margin") && key !== "return_on_equity";
      return finite(v) && !absent ? v : null;
    });
  }
  function growth(key) {
    const a = values(key);
    return years.at(-1) - years.at(-2) === 1 && a.at(-2)>0 && finite(a.at(-1)) ? a.at(-1)/a.at(-2)-1 : null;
  }
  return {years, values, growth};
}

function indicators(keys, values, growth) {
  const row = el("div",undefined,"kpi-strip");
  for (const key of keys) {
    const valuesList = values(key);
    const item = el("div",undefined,"kpi");
    const g = growth(key);
    item.append(el("span",labels[key]),el("strong",amount(valuesList.at(-1))),
      el("small",finite(g) ? "同比  " + change(g) : "缺少可比基期"));
    if (valuesList.length>1 && valuesList.every(v=>finite(v)&&v>0)) {
      const mini = el("div",undefined,"spark");
      mini.setAttribute("aria-hidden","true");
      for (const v of valuesList) {
        const column = el("i");
        column.style.height = (v / Math.max(...valuesList) * 100) + "%";
        column.title = amount(v) + " 亿元";
        mini.append(column);
      }
      if (amount(valuesList.at(-1)).length < 10) item.append(mini);
    }
    row.append(item);
  }
  return row;
}

function trend(years, keys, values) {
  const root = el("div",undefined,"cash-chart");
  const legend = el("div",undefined,"legend");
  const series = keys.map(k=>values(k));
  keys.forEach(key=>legend.append(el("span",labels[key])));
  const ns = "http://www.w3.org/2000/svg";
  function svg(tag, attributes, text) {
    const node = document.createElementNS(ns, tag);
    for (const [k,v] of Object.entries(attributes)) node.setAttribute(k,v);
    if (text !== undefined) node.textContent = text;
    return node;
  }
  const graph = svg("svg", {viewBox:"0 0 600 260",role:"img","aria-label":keys.map(k=>labels[k]).join("与")+"（亿元），详见下表"});
  const data = series.flat().filter(finite).map(v=>v/1e8);
  const lo = Math.min(0,...data), hi = Math.max(0,...data);
  const y = v=>215 - (v-lo)*194/(hi-lo || 1);
  for (let i=0; i<=4; i++) {
    const tick = lo + (hi-lo)*i/4;
    graph.append(svg("line",{x1:90,x2:596,y1:y(tick),y2:y(tick),stroke:"#dfe6f0"}),
      svg("text",{x:80,y:y(tick)+5,fill:"#526984","text-anchor":"end","font-size":14},number(tick,hi-lo<10?2:0)));
  }
  graph.append(svg("line",{x1:90,x2:596,y1:y(0),y2:y(0),stroke:"#8aa1bf"}));
  years.forEach((year,i)=>{
    const center = 90 + 506*(i+.5)/years.length;
    graph.append(svg("text",{x:center,y:244,fill:"#415a79","text-anchor":"middle","font-size":15},year));
    series.forEach((list,j)=>{
      const v = list[i];
      if (!finite(v)) return;
      const top = y(v/1e8);
      const column = svg("rect",{x:center-14+(j-(keys.length-1)/2)*33, y:Math.min(top,y(0)),
        width:28,height:Math.abs(top-y(0)),rx:3,fill:j ? "#165be7" : "#a4badd"});
      column.append(svg("title",{},year+" 年 · "+labels[keys[j]]+" "+amount(v)+" 亿元"));
      graph.append(column);
    });
  });
  root.append(legend,graph);
  return root;
}

// Build additions only. The original interactive document owns every chapter and chart.
export function reportInsights(a, {showAnnualTable = true} = {}) {
  const {outputs, ticker} = a;
  const s = outputs.structured, raw = a.inputs?.raw_data || {}, market = raw.market || {};
  const name = raw.company_name || ticker, h = s.historical_metrics || {};
  const v = s.valuation_synthesis || {}, model = s.financial_modeling || {}, inputs = model.inputs || {};
  const audit = s.numeric_audit || {};
  const industry = market.industry || "";
  const financial = v.financial_sector || /银行$|保险$|人寿$|人保$|财险$|^中国平安$|^中国太保$/.test(name)
    || (!industry.includes("非银行") && /银行[业股ⅡⅢ]?$|城商行$|农商行$|国有大行$|股份行$/.test(industry))
    || (/保险|寿险|财险|人寿/.test(industry) && !/经纪|代理|中介|服务|软件/.test(industry));
  const wrongModel = financial && Boolean(s.financial_modeling || v.methods?.some(m=>m.name === "dcf"));
  const legacyRates = /US Treasury/.test(inputs.assumption_provenance?.risk_free_rate || "");
  const cny = (s.currency?.quote_currency || raw.quote_currency) === "CNY" && (s.currency?.reporting_currency || raw.reporting_currency) === "CNY";
  const blocked = wrongModel || !cny || s.valuation_withheld || v.valuation_withheld
    || audit.withhold_valuation || ["withheld","blocked"].includes(audit.artifact_status);
  const methods = blocked ? [] : (v.methods || []).filter(m=>finite(m.mid) && m.mid>0);
  const {years,values,growth} = historyData(h);
  const year = years.at(-1);
  const keys = (financial ? ["revenue","net_income"] : ["revenue","net_income","operating_cash_flow"])
    .filter(k=>finite(values(k).at(-1)) && h.currency === "CNY" && h.data_source === "eastmoney");
  const annual = keys.length > 0;
  const cover = el("div", undefined, "report-intro");
  cover.append(el("h1",name));
  const facts = [];
  if (annual) {
    const growthKeys = keys.filter(k=>finite(growth(k)));
    const describe = key => {
      const rate = growth(key);
      return labels[key] + (rate === 0 ? "同比持平" : (rate>0?"同比增长 ":"同比下降 ")+percent(Math.abs(rate)));
    };
    if (growthKeys.length) {
      const pair = growthKeys.includes("operating_cash_flow") && growthKeys.includes("net_income")
        ? ["net_income","operating_cash_flow"] : growthKeys.slice(0,2);
      const [first,second] = pair.map(growth);
      let line = pair.map(describe).join("，");
      if (first*second>0) {
        line = labels[pair[0]]+"与"+labels[pair[1]]+"同比分别"+(first>0?"增长 ":"下降 ")
          +percent(Math.abs(first))+" 和 "+percent(Math.abs(second));
      }
      facts.push(year+" 年，"+line+"。");
    }
  }
  if (facts.length) cover.append(el("p",facts.join(""),"report-lead"));
  const caveats = [];
  if (wrongModel) caveats.push("这份历史报告对金融机构使用了普通企业现金流折现法，原评级与目标价缺乏适用依据。下文保留当时的测算记录。");
  if (!cny) caveats.push("历史估值与人民币年报的币种口径不一致，金额不可直接比较。");
  if (legacyRates && cny && !wrongModel) caveats.push("历史折现模型采用美国市场参数，估值结果有待复核。");
  if (audit.withhold_valuation || ["withheld","blocked"].includes(audit.artifact_status)) caveats.push("估值未通过数值校验，相关结果仅供核查。");
  if (caveats.length) cover.append(el("p",caveats.join(""),"report-caution"));
  if (annual) {
    cover.append(indicators(keys,values,growth),
      el("p",year+" 年报　·　人民币亿元　·　东方财富"+(years.length>1?"　·　各指标按独立刻度展示 "+years[0]+"—"+year+" 年趋势":""),"report-source"));
  }
  let comparison;
  if (years.length > 1 && keys.includes("net_income") && keys.includes("operating_cash_flow")) {
    comparison = el("div", undefined,"cash-comparison");
    comparison.append(el("h3","归母净利润与经营现金流"),trend(years,["net_income","operating_cash_flow"],values));
    comparison.append(el("p","单位为亿元。经营现金流采用合并报表口径，归母净利润已扣除少数股东损益。","report-source"));
    if (showAnnualTable) {
      const detail = el("details");
      const items = Object.keys(labels).filter(k=>values(k).some(finite));
      detail.append(el("summary","年度财务指标"),table(["财年",...years],items.map(k=>[labels[k],
        ...values(k).map(v=>k.endsWith("_margin") || k==="return_on_equity" ? percent(v) : amount(v))])));
      comparison.append(detail);
    }
  }
  const assumption = el("div",undefined,"report-assumptions");
  if (!blocked && model.inputs) {
    const rates = [["无风险利率",inputs.risk_free_rate],["股权风险溢价",inputs.equity_risk_premium],
      ["永续增长率",inputs.terminal_growth_rate]].filter(([,v])=>finite(v));
    if (rates.length) {
      const origin = legacyRates ? "历史模型采用美国市场参数。" : Object.values(inputs.assumption_provenance || {}).join(" ").includes("人民币情景假设") ? "部分参数采用人民币静态情景值。" : "";
      assumption.append(el("p","折现模型假设　"+rates.map(([key,v])=>key+" "+percent(v,2)).join("，")+"。"+origin,"report-source"));
    }
    const source = methods.find(m=>m.name==="dcf")?.source || "";
    if (source.includes("placeholder")) assumption.append(el("p","历史 DCF 区间按中值上下浮动 20% 生成，未反映模型对参数的敏感程度。","report-caution"));
    if (source.startsWith("DCF scenarios")) assumption.append(el("p","DCF 区间取自折现率与永续增长率的相邻组合，不代表统计置信区间。","report-source"));
    if (source.startsWith("DCF base only")) assumption.append(el("p","缺少有效的双向敏感性情景，仅有基准估值。","report-source"));
  }
  return {cover, comparison, assumption, blocked, annualBasis:raw.provenance?.period_basis==="annual"};
}
