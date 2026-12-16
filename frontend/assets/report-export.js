import {api, element as el} from "./shared.js?v=3";

function endpoint(artifact, kind) {
  const params = new URLSearchParams(location.search);
  const legacy = params.get("legacy") === "1" || params.get("id") === "workspace-legacy";
  const id = legacy ? "workspace-legacy" : artifact.id;
  return "/api/local/reports/" + encodeURIComponent(id) + "/" + kind;
}

// The version picker reuses the toolbar. Invalidate prior renders before
// awaiting the price audit, even on a new version with the same route.
let activeRender;
export function beginReport(container, artifact) {
  const route = location.pathname + location.search;
  const params = new URLSearchParams(location.search);
  const id = params.get("id");
  if (params.get("legacy") !== "1" && id && id !== "workspace-legacy" && id !== artifact.id) {
    return () => false;
  }
  const current = () => activeRender === current && container.isConnected &&
    route === location.pathname + location.search;
  activeRender = current;
  const follow = document.getElementById("follow-report");
  if (follow) {
    const key = params.get("legacy") === "1" || id === "workspace-legacy" ? "workspace-legacy" : artifact.id;
    follow.hidden = !key || !/^((?:SH|SS|BJ|SZ)\.?)?\d{6}(?:\.(?:SH|SS|BJ|SZ))?$/i.test(artifact.ticker || "");
    if (!follow.hidden) follow.href = "/workspace/research?id=" + encodeURIComponent(key);
  }
  for (const key of ["copy-summary", "compare-report", "export-word", "word-error"]) {
    const item = document.getElementById(key);
    if (item) {
      item.hidden = true;
      item.onclick = null;
    }
  }
  return current;
}

export function enableWord(artifact, current) {
  const button = document.getElementById("export-word");
  const message = document.getElementById("word-error");
  if (!button) return;
  button.hidden = false;
  button.disabled = false;
  button.textContent = "导出 Word";
  button.onclick = async () => {
    if (!current()) return;
    message.hidden = true;
    button.disabled = true;
    button.textContent = "生成中…";
    try {
      const response = await fetch(endpoint(artifact, "word"), {cache:"no-store"});
      if (!response.ok) {
        const body = await response.json().catch(()=>({}));
        throw new Error(body.detail || "请检查本机工作台与报告状态。");
      }
      const file = await response.blob();
      if (!current()) return;
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      link.download = [artifact.inputs?.raw_data?.company_name, artifact.ticker,
        artifact.meta?.created_at?.slice(0,10),"研究报告"].filter(Boolean).join("_").replace(/[\\/:*?"<>|]/g,"_")+".docx";
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    } catch (error) {
      if (!current()) return;
      message.textContent = "Word 导出失败，" + error.message;
      message.hidden = false;
    } finally {
      if (current()) {
        button.disabled = false;
        button.textContent = "导出 Word";
      }
    }
  };
}

export async function auditSection(artifact) {
  const section = el("section", undefined, "panel report-price-audit");
  section.append(el("h2","正文价格核查"));
  section.append(el("p","按原文显示精度，比对当时快照中的股价与本报告单点目标价。仅检查明确标注的价格，不验证行情来源。","report-source"));
  try {
    const rows = await api(endpoint(artifact, "audit"), {signal:AbortSignal.timeout(2200)});
    if (!Array.isArray(rows)) throw new Error("invalid audit");
    if (!rows.length) {
      section.append(el("p","原文没有可识别的现价或目标价陈述。"));
      return section;
    }
    const table = el("table");
    const header = table.createTHead().insertRow();
    for (const name of ["原文行号","指标","正文片段","快照参考值","核查结果"]) header.append(el("th",name));
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      for (const key of ["line","label","text","expected","status"]) tr.append(el("td",row[key]));
      if (["不一致","披露冲突","需复核"].includes(row.status)) tr.className = "audit-alert";
    }
    const wrap = el("div",undefined,"table-scroll");
    wrap.append(table);
    section.append(wrap,el("p","核对字段　"+[...new Set(rows.map(row=>row.path))].join("、"),"report-source"));
  } catch {
    section.append(el("p","未取得核查结果，请在本地工作台重新打开报告。","report-caution"));
  }
  return section;
}

// The original online cover retains its interactive controls. Print a compact
// synopsis and chapter links underneath it, without recomputing valuations.
export function printSummary(artifact, blocked) {
  const raw = artifact.inputs?.raw_data || {};
  const s = artifact.outputs.structured;
  const thesis = s.thesis || {};
  const price = s.valuation_synthesis?.current_price ?? raw.market?.current_price;
  const currency = s.currency?.quote_currency || raw.quote_currency;
  const source = artifact.inputs?.data_source;
  const dcf = s.financial_modeling;
  const rate = value => Number.isFinite(value) ? (value * 100).toFixed(2) + "%" : "未记录";
  const coverage = el("section",undefined,"print-summary");
  const facts = el("dl");
  const values = [
    ["报告时股价",Number.isFinite(price) ? price.toFixed(2)+" "+(currency === "CNY" ? "元" : currency || "币种待核实") : "未记录"],
    ["数据采集",artifact.inputs?.data_fetched_at?.slice(0,10) || "未记录"],
    ["数据来源",source === "eastmoney" ? "东方财富" : source || "未记录"],
    ["行情日期",raw.market?.quote_date?.slice(0,10) || "未记录"],
  ];
  if (!blocked && dcf) {
    values.push(["加权平均资本成本",rate(dcf.wacc)],["永续增长率",rate(dcf.inputs?.terminal_growth_rate)]);
  }
  for (const [label,value] of values) {
    const cell = el("div");
    cell.append(el("dt",label),el("dd",value));
    facts.append(cell);
  }
  coverage.append(facts);
  if (blocked) coverage.append(el("p","本页暂不列示估值结论。原文和模型数据仅供核查。","report-caution"));
  for(const [label,text] of blocked ? [] : [
    ["核心判断",thesis.key_takeaways?.[0] || thesis.narrative],
    ["主要风险",thesis.risks?.[0]],
  ]) {
    if (typeof text!=="string" || !text.trim()) continue;
    const p = el("p",text.length>160 ? text.slice(0,158)+"…（详见投资论点）" : text);
    p.prepend(el("strong",label+"　"));
    coverage.append(p);
  }
  coverage.append(el("h2","研报目录"),el("nav",undefined,"print-contents"));
  return coverage;
}
