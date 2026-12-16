import {beginReport, enableWord, auditSection, printSummary} from "./report-export.js";
import {reportInsights} from "./report-insights.js?v=2";
import {buildNarrative, placeSections, reportActions} from "./report-chapters.js?v=8";
import {additionalSources} from "./report-content.js?v=2";
import {displayTime, element, focusLabels, detailLabels, message, warningList} from "./shared.js?v=3";
import {isAshareReport, renderAshareGovernance} from "./report-governance.js?v=2";
import {renderValueInvestingReview} from "./report-value.js?v=4";
import {renderValuationBacktest} from "./report-backtest.js?v=4";

const gapLabels = {
  cash_profit_periods_unavailable: "缺少同一财年、同一口径下可配对的经营现金流与净利润。",
  valuation_withheld: "现有数据不足以支持目标估值。",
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
  const thead = element("thead");
  const tbody = element("tbody");
  for (let i = 0; i < lines.length; i++) {
    if (i === 1) continue;
    const row = element("tr");
    for (const value of fields(lines[i])) {
      const cell = element(i === 0 ? "th" : "td");
      if (i === 0) cell.scope = "col";
      inline(cell, value.trim());
      row.append(cell);
    }
    (i === 0 ? thead : tbody).append(row);
  }
  table.append(thead, tbody);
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

function showFocus(byId, meta) {
  const requirements = meta.research_requirements;
  if (!requirements || !(requirements.focus?.length || requirements.question || meta.focused_analysis)) return;
  byId("report-focus").hidden = false;
  const list = byId("requirements");
  for (const [name, value] of [
    ["语言与篇幅", `${meta.language === "en" ? "英文" : "中文"} · ${detailLabels[requirements.detail] || "标准"}`],
    ["研究重点", (requirements.focus || []).map((focus) => focusLabels[focus] || focus).join("、")],
    ["研究要求原文", requirements.question],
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

function showNewsAndAnnouncements(byId, snapshot, news, catalysts) {
  const events = catalysts?.events || [];
  const extra = additionalSources(snapshot, news, catalysts);
  const reviewed = catalysts?.items_reviewed;
  const available = news?.items_available;
  if (Number.isInteger(reviewed)) {
    const coverage = available > reviewed
      ? `近 30 日获取 ${available} 条有日期的新闻和公告，其中 ${reviewed} 条完成分类，筛出 ${events.length} 个催化事件。`
      : reviewed
        ? `近 30 日检查 ${reviewed} 条有日期的新闻和公告，筛出 ${events.length} 个催化事件。`
        : "本次可用来源未返回近 30 日内有日期的新闻或公告。";
    message(byId("report-news-coverage"), coverage);
  }
  const foundNews = showSources(byId("news-list"), extra.news.map((item) => ({
    title: item.title, link: item.url, source: item.source, date: dateOnly(item.published),
  })));
  const foundNotices = showSources(byId("announcement-list"), extra.announcements.map((item) => ({
    title: item.title, link: item.link, source: item.type, date: item.notice_date,
  })), "data.eastmoney.com");
  byId("report-news-heading").hidden = !foundNews;
  byId("report-announcement-note").hidden = !foundNotices;
  if (foundNews || foundNotices || available > reviewed) byId("report-announcements").hidden = false;
}

function showPeers(byId, snapshot, candidates) {
  const validated = Array.isArray(snapshot?.peers) && snapshot.peers.length > 0;
  const peers = candidates?.peers;
  if (validated || !Array.isArray(peers) || !peers.length) return;
  const date = candidates.trade_date ? `（${candidates.trade_date}）` : "";
  message(byId("report-peers-note"), `东方财富同行快照${date}，市盈率为 TTM 口径，供对照参考。`);
  const multiple = (value) => Number.isFinite(value) ? `${value.toFixed(2)}×` : "—";
  for (const peer of peers) {
    const row = element("tr");
    for (const value of [peer.name || "—", peer.ticker, multiple(peer.pe_ratio)]) {
      row.append(element("td", value));
    }
    byId("peer-rows").append(row);
  }
  byId("report-peers").hidden = false;
}

function showConsensus(byId, snapshot) {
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


function showContractNotice(byId, structured, warnings) {
  const section = byId("report-contract-notice");
  if (!section) return;
  const isWithheld = structured?.valuation_withheld === true
    || structured?.valuation_synthesis?.valuation_withheld === true;
  const contractClauses = (Array.isArray(warnings) ? warnings : [])
    .map((w) => /^\[CONTRACT\/(C\d+[a-z]?)\]\s+(.+)$/i.exec(String(w || "").trim()))
    .filter(Boolean);
  if (!isWithheld && !contractClauses.length) return;
  const basis = String(structured?.thesis?.price_target_basis || "").trim();
  const isFairlyValued = /^FAIRLY VALUED/i.test(basis);
  const summaryNode = byId("report-contract-summary");
  if (summaryNode) {
    if (isFairlyValued) {
      message(summaryNode, "当前股价落在估值合理区间内，本报告暂不锚定单点目标价；方向性判断与区间参考仍保留。");
    } else if (contractClauses.some((m) => m[1].toLowerCase() === "c1b")) {
      message(
        summaryNode,
        "多方法估值分歧超出 2× 互证上限，输出合同（C1b）已暂缓发布单点目标价；方向性评级保留，正文及附表中的分项估值与区间仅作研究对照。",
        "warn",
      );
    } else if (isWithheld) {
      message(
        summaryNode,
        "本报告已按风控与估值互证规则暂缓发布单点目标价；方向性评级保留，以下估值方法与区间仅作参考，请勿作为单一目标价使用。",
        "warn",
      );
    } else {
      message(summaryNode, "本报告触发输出合同复核提示，请结合以下说明审慎解读估值结论。", "warn");
    }
  }
  const list = byId("report-contract-list");
  if (list && contractClauses.length) {
    warningList(list, contractClauses.map((m) => `[${m[1]}] ${m[2]}`));
  }
  section.hidden = false;
}


export function renderReportSupplements(container, artifact) {
  if (container.id !== "workspace-report-notes") return populateReport(container, artifact);
  const current = beginReport(container, artifact);
  if (!current()) return;
  // The React host starts rendering without awaiting the resulting Promise.
  return populateReport(container, artifact, current).catch(error => {
    if (!current()) return;
    container.textContent = "未能加载研究补充，请刷新报告。";
    console.error(error);
  });
}

async function populateReport(container, artifact, current) {
  const template = document.createElement("template");
  template.innerHTML = `
      <section class="panel wide" id="report-contract-notice" hidden>
        <h2>估值披露说明</h2>
        <p id="report-contract-summary"></p>
        <ul id="report-contract-list" hidden></ul>
      </section>
      <section class="panel wide" id="report-announcements" hidden>
        <h2>其他新闻与公告来源</h2>
        <p id="report-news-coverage" class="help" hidden></p>
        <h3 id="report-news-heading" hidden>近期新闻</h3>
        <ul id="news-list" hidden></ul>
        <p id="report-announcement-note" class="help" hidden>本次取得的交易所公告，点击标题可查看来源。</p>
        <ul id="announcement-list"></ul>
      </section>
      <section class="panel wide" id="report-peers" hidden>
        <h2 id="report-peers-heading">候选同行</h2>
        <p id="report-peers-note" class="help" hidden></p>
        <div class="table-scroll">
          <table>
            <thead><tr><th>公司</th><th>股票代码</th><th>市盈率</th></tr></thead>
            <tbody id="peer-rows"></tbody>
          </table>
        </div>
      </section>
      <section class="panel wide" id="report-consensus" hidden>
        <h2>机构 EPS 一致预期</h2>
        <p id="report-consensus-source" class="help" hidden></p>
        <p id="report-consensus-note" class="help"></p>
        <div id="report-consensus-table" class="table-scroll" hidden>
          <table>
            <thead><tr><th>财年</th><th>预测每股收益（人民币元）</th><th>机构数</th></tr></thead>
            <tbody id="consensus-rows"></tbody>
          </table>
        </div>
      </section>
      <section class="panel wide" id="report-focus" hidden>
        <h2>专题分析</h2>
        <dl id="requirements"></dl>
        <div id="findings"></div>
      </section>
      <section class="panel wide" id="report-value" hidden>
        <h2>价值投资四大师审查</h2>
        <div id="value-content"></div>
      </section>
      <section class="panel wide" id="report-backtest" hidden>
        <h2>历史估值与策略回测</h2>
        <div id="backtest-content"></div>
      </section>
  `;
  const content = template.content;
  const byId = (id) => content.getElementById(id);
  const {meta, outputs} = artifact;
  const {structured} = outputs;
  showContractNotice(byId, structured, outputs.warnings);
  showFocus(byId, meta);
  showNewsAndAnnouncements(byId, structured.market_announcements, structured.a_share_news, structured.catalyst_analysis);
  showPeers(byId, structured.peer_analysis, structured.a_share_peer_candidates);
  showConsensus(byId, structured.a_share_eps_consensus);
  const renderErrors = [];
  try {
    renderValueInvestingReview(byId("report-value"), byId("value-content"), structured.value_investing_review);
  } catch (err) {
    renderErrors.push("价值投资审查");
    console.error("Failed to render value_investing_review:", err);
  }
  try {
    renderValuationBacktest(byId("report-backtest"), byId("backtest-content"), structured.valuation_backtest);
  } catch (err) {
    renderErrors.push("历史估值回测");
    console.error("Failed to render valuation_backtest:", err);
  }
  const equity = isAshareReport(artifact) && artifact.type === "equity_research";
  const chinese = equity && meta.language !== "en";
  const markdown = outputs.report_markdown || outputs.summary_text;
  const online = container.id === "workspace-report-notes";
  const root = document.getElementById("root");
  container.removeAttribute("data-annual");
  container.removeAttribute("data-restricted");
  let intro;
  if (chinese) {
    const sections = buildNarrative(content,artifact,renderMarkdown);
    const financialText = sections.get("financial") || "";
    const hasFinancialTable = /^\s*\|?.+\|.+\n\s*\|?\s*:?-{2,}/m.test(financialText);
    const {cover, comparison, assumption, blocked, annualBasis} = reportInsights(artifact, {showAnnualTable: !hasFinancialTable});
    intro = cover;
    if (blocked) container.setAttribute("data-restricted","");
    if (annualBasis) container.setAttribute("data-annual","");
    function add(node, chapter, lead = false) {
      if (!node || node.hidden || !node.childElementCount) return;
      node.setAttribute("data-destination", chapter);
      if (lead) node.setAttribute("data-lead","");
      content.append(node);
    }
    add(cover, "cover", true);
    content.append(printSummary(artifact, blocked));
    add(await auditSection(artifact), "data");
    if (online && !current()) return;
    add(byId("report-contract-notice"), "thesis", true);
    add(byId("report-focus"), "thesis", true);
    add(comparison, "financial");
    add(assumption, "valuation", true);
    add(byId("report-consensus"), "valuation");
    add(byId("report-peers"), "competitive");
    add(byId("report-value"), "valuation");
    add(byId("report-backtest"), "valuation");
    const announcements = byId("report-announcements");
    if (!announcements.hidden) {
      const records = element("details");
      const heading = announcements.querySelector("h2");
      records.append(element("summary",heading.textContent));
      heading.remove();
      records.append(announcements);
      add(records,"news");
    }
  } else if (markdown) {
    const transcript = element("details",undefined,"report-text");
    const body = element("article", undefined, "report-format");
    body.lang = meta.language === "en" ? "en" : "zh-CN";
    renderMarkdown(body,markdown);
    transcript.append(element("summary",meta.language === "en" ? "Research notes" : "分析正文"),body);
    content.append(transcript);
  }
  if (renderErrors.length) content.append(element("p", "未能显示：" + renderErrors.join("、"), "report-caution"));
  container.replaceChildren(content);
  if (online) {
    if (equity) reportActions(artifact,intro);
    if (chinese) enableWord(artifact, current);
    if (chinese && root) placeSections(root,container);
  }
  if (container.isConnected && typeof window !== "undefined") {
    const rawData = artifact.inputs?.raw_data;
    const company = typeof rawData?.company_name === "string" ? rawData.company_name.trim() : "";
    const detail = {
      ticker: artifact.ticker || "",
      company,
      createdAt: meta?.created_at || "",
      isAShare: isAshareReport(artifact),
      type: artifact.type || "",
      renderErrors,
      hasValueReview: Boolean(structured.value_investing_review),
      hasBacktest: Boolean(structured.valuation_backtest),
    };
    window.__workspaceReportMeta = detail;
    window.dispatchEvent(new CustomEvent("workspace-report:supplements-ready", {detail}));
  }
}



// The interactive export mounts asynchronously, without the local web service.
function mountExport(place) {
  const root = document.getElementById("root");
  const notes = document.querySelector(".report-export-notes");
  const warning = document.createElement("p");
  warning.className = "report-caution";
  warning.textContent = "主报告尚未加载。如持续显示此提示，请返回工作台重新导出。";
  notes.before(warning);
  const observer = new MutationObserver(attach);
  function attach() {
    if (!root.querySelector("#cover")) return;
    observer.disconnect();
    place(root,notes);
    warning.remove();
  }
  observer.observe(root,{childList:true, subtree:true});
  attach();
}

const OFFLINE_PRINT_SCRIPT = `<script>(function(){var s=null;function p(){if(s)return;var d=Array.from(document.querySelectorAll("details"));s=d.map(function(n){return[n,n.open]});d.forEach(function(n){if(!n.hidden&&n.id!=="report-transcript"&&!n.hasAttribute("data-print-skip-auto-open"))n.open=true})}function r(){if(!s)return;s.forEach(function(x){if(x[0].isConnected)x[0].open=x[1]});s=null}window.addEventListener("beforeprint",p);window.addEventListener("afterprint",r)})();</script>`;

export async function styleReportExport(html, artifact) {
  const [themeReply, printReply] = await Promise.all([
    fetch(new URL("report-theme.css?v=7", import.meta.url)),
    fetch(new URL("report-print.css?v=4", import.meta.url)),
  ]);
  if (!themeReply.ok || !printReply.ok) throw new Error("无法读取报告导出样式。");
  const theme = await themeReply.text();
  const printCss = await printReply.text();
  const notes = element("aside", undefined, "workspace-report-supplements report-export-notes");
  await renderReportSupplements(notes, artifact);
  let governance = "";
  if (isAshareReport(artifact) && artifact.type === "equity_research") {
    const template = document.createElement("template");
    template.id = "workspace-a-share-governance";
    renderAshareGovernance(template.content, artifact);
    governance = template.outerHTML;
  }
  const combinedCss = theme + "\n" + printCss;
  const mount = isAshareReport(artifact) && artifact.type === "equity_research" && artifact.meta.language !== "en"
    ? "<script>(" + mountExport.toString() + ")(" + placeSections.toString() + ");</script>"
    : "";
  return html
    .replace("</body>", () => mount + "</body>")
    .replace("<html lang=", "<html data-workspace-report lang=")
    .replace('<meta name="generator" content="FinRobot" />', '<meta name="generator" content="A 股 AI 研报" />')
    .replace("</head>", () => "<style>" + combinedCss + "</style></head>")
    .replace('<div id="root"></div>', () => '<div id="root"></div>' + governance + notes.outerHTML + OFFLINE_PRINT_SCRIPT);
}
