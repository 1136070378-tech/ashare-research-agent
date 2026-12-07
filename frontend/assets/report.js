import {api, badge, byId, detailLabels, displayTime, displayWarnings, element, focusLabels, message, modelId, warningList} from "./shared.js";

const gapLabels = {
  cash_profit_periods_unavailable: "缺少同一财年、同一口径下可配对的经营现金流与净利润。",
  valuation_withheld: "标准报告已暂缓给出目标估值，定制分析未引用该估值结果。",
  growth_sensitivity_unavailable: "缺少可引用的增长率敏感性情景。",
  peer_data_unavailable: "本次报告缺少可用于同行比较的结构化数据。",
  no_verified_evidence: "现有报告中没有可引用的结构化证据。",
  no_verified_findings: "现有数据无法判断，模型没有给出通过校验的回答。",
  unverified_findings_removed: "含未核实数字或无有效证据引用的段落已省略。",
  focused_analysis_failed: "定制步骤未能完成，可继续查看标准研报。",
};
const evidenceLabels = {
  Revenue: "收入", "Net income": "净利润", "Gross profit": "毛利润", "Operating income": "营业利润",
  "Operating cash flow": "经营现金流", "Capital expenditure": "资本支出", "Gross margin (ratio)": "毛利率",
  "Operating margin (ratio)": "营业利润率", "Operating cash flow versus net income": "经营现金流与净利润关系",
  "DCF implied price": "DCF 隐含价格", "Implied price": "隐含价格",
  "DCF terminal growth (ratio)": "DCF 永续增长率", "DCF WACC (ratio)": "DCF 加权平均资本成本",
  "Comparable company": "可比公司", "Peer median P/E": "可比公司市盈率中位数",
  "Peer median EV/EBITDA": "可比公司 EV/EBITDA 中位数", "Reported limitation": "报告缺失项",
};
const relationLabels = {above: "高于", below: "低于", "equal to": "等于"};

function inline(node, text) {
  // Render a limited set of Markdown spans. Report text is never inserted as HTML.
  const tokens = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)/g;
  let i = 0;
  for (const token of text.matchAll(tokens)) {
    node.append(document.createTextNode(text.slice(i, token.index)));
    if (token[1]) node.append(element("strong", token[1]));
    else if (token[2]) node.append(element("code", token[2]));
    else {
      let url;
      try { url = new URL(token[4]); } catch { /* plain label for unverifiable links */ }
      if (url && ["https:", "http:"].includes(url.protocol) && !url.username && !url.password) {
        const link = element("a", token[3]);
        link.href = url.href;
        link.rel = "noopener noreferrer";
        link.target = "_blank";
        node.append(link);
      } else node.append(document.createTextNode(token[3]));
    }
    i = token.index + token[0].length;
  }
  node.append(document.createTextNode(text.slice(i)));
}

function tableBlock(lines) {
  const outer = element("div", undefined, "table-scroll");
  const table = element("table");
  const fields = (line) => line.trim().replace(/^\||\|$/g, "").split("|");
  for (let i = 0; i < lines.length; i++) {
    if (i === 1) continue;
    const row = element("tr");
    for (const value of fields(lines[i])) {
      const cell = element(i === 0 ? "th" : "td");
      inline(cell, value.trim());
      row.append(cell);
    }
    table.append(row);
  }
  outer.append(table);
  return outer;
}

function renderMarkdown(parent, markdown) {
  const lines = markdown.split(/\r?\n/);
  let list;
  for (let i = 0; i < lines.length; i++) {
    const text = lines[i].trim();
    const heading = /^(#{1,6})\s+(.+)$/.exec(text);
    const bullet = /^(?:[-*]|\d+\.)\s+(.+)$/.exec(text);
    const listType = /^\d/.test(text) ? "ol" : "ul";
    if (bullet) {
      if (!list || list.tagName.toLowerCase() !== listType) {
        list = element(listType);
        parent.append(list);
      }
      const li = element("li");
      inline(li, bullet[1]);
      list.append(li);
      continue;
    }
    list = null;
    if (!text) continue;
    if (text.includes("|") && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || "")) {
      const table = [text, lines[++i]];
      while (lines[i + 1]?.trim().includes("|")) table.push(lines[++i]);
      parent.append(tableBlock(table));
      continue;
    }
    if (/^[-*_]{3,}$/.test(text)) {
      parent.append(element("hr"));
      continue;
    }
    const node = element(heading ? `h${Math.min(6, heading[1].length + 1)}` : text.startsWith(">") ? "blockquote" : "p");
    inline(node, heading ? heading[2] : text.replace(/^>\s?/, ""));
    parent.append(node);
  }
}

function showFocus(meta) {
  const requirements = meta.research_requirements;
  if (!requirements) return;
  byId("report-focus").hidden = false;
  const list = byId("requirements");
  for (const [name, value] of [
    ["语言与篇幅", `${meta.language === "en" ? "英文" : "中文"} · ${detailLabels[requirements.detail] || "标准"}`],
    ["研究重点", requirements.focus.map((focus) => focusLabels[focus] || focus).join("、")],
    ["补充问题", requirements.question],
  ]) {
    if (value) list.append(element("dt", name, "muted"), element("dd", value));
  }
  if (!meta.focused_analysis) return;
  const findings = byId("findings");
  const analysis = meta.focused_analysis;
  const ordered = element("ol", undefined, "findings");
  for (const finding of analysis.findings) {
    const row = element("li");
    row.append(element("p", finding.text));
    const references = element("ul", undefined, "evidence");
    for (const id of new Set(finding.evidence)) {
      const item = analysis.evidence[id];
      if (!item) continue;
      const label = meta.language === "zh" ? evidenceLabels[item.label] || item.label : item.label;
      const value = meta.language === "zh" && relationLabels[item.value] ? relationLabels[item.value] : item.value;
      references.append(element("li", `${label} · ${value}${item.unit ? " " + item.unit : ""} · ${item.source}`));
    }
    row.append(references);
    ordered.append(row);
  }
  if (ordered.childElementCount) findings.append(ordered);
  const gaps = element("ul", undefined, "warnings");
  warningList(gaps, analysis.gaps.map((gap) => gapLabels[gap] || gap));
  if (!gaps.hidden) {
    findings.append(element("h3", "数据缺口"), gaps);
  }
}

function showSources(list, records, hostname) {
  if (!Array.isArray(records) || !records.length) return false;
  for (const {title, source, date, link} of records) {
    const row = element("li");
    let url;
    try { url = new URL(link); } catch { /* keep the title without a link */ }
    if (url && ["https:", "http:"].includes(url.protocol) && !url.username && !url.password
        && (!hostname || url.hostname === hostname)) {
      const anchor = element("a", title);
      anchor.href = url.href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      row.append(anchor);
    } else row.append(element("span", title));
    const metadata = [date, source].filter(Boolean).join(" · ");
    if (metadata) row.append(element("span", `　${metadata}`, "muted"));
    list.append(row);
  }
  list.hidden = false;
  return true;
}

const dateOnly = (stamp) => stamp ? String(stamp).slice(0, 10) : "";

function showNewsAndAnnouncements(snapshot, news, catalysts) {
  const events = catalysts?.events || [];
  const reviewed = catalysts?.items_reviewed;
  const available = news?.items_available;
  if (Number.isInteger(reviewed)) {
    const coverage = available > reviewed
      ? `近 30 日获取 ${available} 条有日期的新闻和公告，其中 ${reviewed} 条完成分类，筛出 ${events.length} 个催化事件。`
      : reviewed
        ? `近 30 日检查 ${reviewed} 条有日期的新闻和公告，筛出 ${events.length} 个催化事件。`
        : "本次可用来源未返回近 30 日内有日期的新闻或公告。";
    message(byId("report-news-coverage"), coverage);
    byId("report-announcements").hidden = false;
  }
  const foundEvents = showSources(byId("catalyst-list"), events.map((item) => ({
    title: item.headline, link: item.url, date: dateOnly(item.published),
  })));
  const foundNews = showSources(byId("news-list"), news?.records?.map((item) => ({
    title: item.title, link: item.url, source: item.source, date: dateOnly(item.published),
  })));
  const foundNotices = showSources(byId("announcement-list"), snapshot?.records?.map((item) => ({
    title: item.title, link: item.link, source: item.type, date: item.notice_date,
  })), "data.eastmoney.com");
  byId("report-catalyst-heading").hidden = !foundEvents;
  byId("report-news-heading").hidden = !foundNews;
  byId("report-announcement-note").hidden = !foundNotices;
  if (foundEvents || foundNews || foundNotices) byId("report-announcements").hidden = false;
}

function showPeers(snapshot, candidates) {
  const validated = Array.isArray(snapshot?.peers) && snapshot.peers.length > 0;
  const peers = validated ? snapshot.peers : candidates?.peers;
  if (!Array.isArray(peers) || !peers.length) return;
  if (!validated) {
    byId("report-peers-heading").textContent = "候选同行";
    byId("peer-ev-heading").hidden = true;
    const date = candidates.trade_date ? `（${candidates.trade_date}）` : "";
    message(byId("report-peers-note"), `东方财富同行快照${date}，市盈率为 TTM 口径，供对照参考。`);
  }
  const multiple = (value) => Number.isFinite(value) ? `${value.toFixed(2)}×` : "—";
  for (const peer of peers) {
    const row = element("tr");
    for (const value of [peer.name || "—", peer.ticker, multiple(peer.pe_ratio)]) {
      row.append(element("td", value));
    }
    if (validated) row.append(element("td", multiple(peer.ev_ebitda)));
    byId("peer-rows").append(row);
  }
  byId("report-peers").hidden = false;
}

function showConsensus(snapshot) {
  if (!Array.isArray(snapshot?.estimates)) return;
  byId("report-consensus").hidden = false;
  const note = byId("report-consensus-note");
  if (!snapshot.estimates.length) {
    message(note, "本次未从同花顺 F10 取得可用的年度每股收益一致预期。", "warn");
    return;
  }
  message(note, "预测值采用来源公布的人民币口径，作为研报参考。");
  const source = byId("report-consensus-source");
  try {
    const url = new URL(snapshot.source_url);
    if (url.protocol === "https:" && url.hostname === "basic.10jqka.com.cn") {
      const link = element("a", "同花顺 F10");
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      source.append(link);
    }
  } catch { /* show the snapshot without a source link */ }
  const stamp = snapshot.as_of ? `来源统计截至 ${snapshot.as_of}` : `采集时间 ${displayTime(snapshot.fetched_at)}`;
  source.append(document.createTextNode(`  ${stamp}`));
  source.hidden = false;
  byId("consensus-rows").replaceChildren(...snapshot.estimates.map((entry) => {
    const row = element("tr");
    row.append(element("td", entry.year), element("td", entry.eps), element("td", entry.institution_count));
    return row;
  }));
  byId("report-consensus-table").hidden = false;
}

async function getReport() {
  const params = new URLSearchParams(location.search);
  const isLegacy = params.get("legacy") === "1";
  const id = params.get("id");
  if (!isLegacy && !id) {
    message(byId("report-load"), "缺少报告编号，请从研究历史打开报告。", "error");
    return;
  }
  try {
    const artifact = await api(isLegacy ? "/api/local/legacy" : `/api/artifacts/${encodeURIComponent(id)}`);
    const {meta, inputs, outputs} = artifact;
    const company = inputs.raw_data.company_name;
    const title = [company, artifact.ticker].filter(Boolean).join(" · ") || "研究报告";
    const reference = outputs.structured.a_share_eps_consensus;
    const warnings = displayWarnings([
      ...outputs.warnings, ...artifact.compute_version.formula_warnings, ...(reference?.warnings || []),
    ], artifact.ticker);
    byId("report-title").textContent = title;
    document.title = `${title} · A 股 AI 研报平台`;
    badge(byId("report-status"), isLegacy ? "旧导出" : warnings.length ? "已存报告 · 有说明" : "已存报告", warnings.length ? "warn" : "ok");
    const currency = outputs.structured.currency || {};
    const values = [
      `生成时间 ${displayTime(meta.created_at)}`,
      `模型 ${modelId(meta.model_snapshot) || "未记录"}`,
      `数据来源 ${inputs.data_source || "未记录"}`,
      `行情币种 ${currency.quote_currency || inputs.raw_data.quote_currency || "未记录"}`,
      `财务币种 ${currency.reporting_currency || inputs.raw_data.reporting_currency || "未记录"}`,
    ];
    byId("report-meta").replaceChildren(...values.map((value) => element("span", value)));
    warningList(byId("report-warnings"), warnings);
    byId("coverage-warnings").hidden = warnings.length === 0;
    if (!isLegacy && artifact.ticker) {
      const link = byId("original-report");
      link.href = `/stocks/${encodeURIComponent(artifact.ticker)}/runs/${encodeURIComponent(id)}`;
      link.hidden = false;
    }
    showNewsAndAnnouncements(outputs.structured.market_announcements, outputs.structured.a_share_news,
      outputs.structured.catalyst_analysis);
    showPeers(outputs.structured.peer_analysis, outputs.structured.a_share_peer_candidates);
    showConsensus(reference);
    showFocus(meta);
    const body = byId("report-body");
    body.lang = meta.language === "en" ? "en" : "zh-CN";
    byId("report-body-heading").textContent = outputs.report_markdown ? "标准研报" : "报告摘要";
    renderMarkdown(body, outputs.report_markdown || outputs.summary_text || "这条历史记录没有保存正文。");
    byId("report").hidden = false;
    message(byId("report-load"), "");
  } catch (error) {
    message(byId("report-load"), error.message, "error");
  }
}
getReport();
