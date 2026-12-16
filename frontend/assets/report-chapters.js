import {element as el} from "./shared.js?v=2";
import {supplementarySections} from "./report-content.js?v=2";

const captions = {
  thesis:"投资判断与风险分析", overview:"业务与经营分析", competitive:"同业比较说明",
  financial:"财务分析与数据明细", valuation:"估值依据与测算明细", sensitivity:"敏感性测算说明",
  news:"事件分析", catalysts:"催化因素分析", technical:"技术指标与情景分析", ownership:"治理分析",
  data:"数据局限与口径说明",
  appendix:"其他分析与数据说明",
};

export function buildNarrative(container, artifact, renderMarkdown) {
  const groups = supplementarySections(artifact);
  const index = el("nav",undefined,"report-index");
  index.setAttribute("aria-label","研究补充");
  for (const [key,title] of Object.entries(captions)) {
    const body = groups.get(key);
    if (!body) continue;
    const detail = el("details",undefined,"report-text");
    detail.id = "analysis-"+key;
    detail.setAttribute("data-destination",key);
    const article = el("article",undefined,"report-format");
    renderMarkdown(article,body);
    detail.append(el("summary",title),article);
    const link = el("a", title);
    link.href="#"+detail.id;
    index.append(link);
    container.append(detail);
  }
  if (index.childElementCount) container.append(el("h2","研究补充索引","report-index-title"),index);
  const notes = container.querySelector("#analysis-appendix");
  if (notes) {
    notes.removeAttribute("data-destination");
    container.append(notes);
  }
  return groups;
}

// Also embedded in the offline HTML. Keep this function dependency-free.
// Never move or replace framework-owned charts. Each addition owns its DOM.
export function placeSections(root, notes) {
  const cover = root.querySelector("#cover");
  if (!cover) return;
  const expanded = new Set(Array.from(root.querySelectorAll("[data-report-insert] details[open]"),item=>item.id));
  for (const old of Array.from(root.querySelectorAll("[data-report-insert]"))) old.remove();
  const metadata = cover.firstElementChild;
  const identity = Array.from(cover.children).find(node => node !== metadata && node.tagName === "DIV");
  metadata?.setAttribute("data-report-cover", "metadata");
  identity?.setAttribute("data-report-cover", "identity");
  root.classList.toggle("historical-only",notes.hasAttribute("data-restricted"));
  const annual = notes.hasAttribute("data-annual");
  const appendix = root.querySelector('[data-testid="toc-workspace-report-notes"]');
  if (appendix?.lastChild?.nodeType === 3) appendix.lastChild.data = "研究补充";
  const labels = new Map([
    ["来源：10-K 文件 + 确定性预测模型","来源：报告保存的财务数据与现金流预测模型"],
    ["对比 SPX","基准以行情源披露为准"],["≈ Market Risk","接近市场波动"],
    ["≈ MARKET RISK","接近市场波动"],
    ["Football Field · 多方法三角互证","不同估值方法的结果与区间"],
    ["多空论证 · 估值依据 · 市场隐含","支持因素、风险与估值依据"],
    ["同业三视图","同业财务指标与估值倍数"],
    ["历史回顾与三年预测","历史表现与模型预测"],
    ["DCF 预测（代码计算）","现金流折现模型预测"],
    ["估值三角（足球场图）","各方法估值区间"],
    ["完整估值桥 →","估值分析 →"],["多空论证","支持因素与风险"],
    ["目标定价依据","估值依据"],["顶线 · 净销售额","营业收入"],
    ["底线 · GAAP","净利润"],["eastmoney","东方财富"],
    ["显式期假设 · 模型 vs 当下","预测期假设与实际表现"],["模型取值(依据)","模型取值及依据"],
    ["当下实际","报告期数据"],["EBITDA margin","EBITDA 利润率"],
    ["Comps (core P/E)","可比公司核心市盈率"],["NOPAT core · peer median","税后经营利润口径 · 同业中位数"],
    ["关键假设变动","折现率与永续增长率的影响"],
    ["方向判读 · 类别构成","事件方向与分类"],["原始数据 · 来源 · 审计轨迹","数据来源与计算口径"],
  ]);
  if (annual) {
    labels.set("TTM · 报告币种","年报 · 报告币种");
    labels.set("最新季度","报告期末");
  }
  for (const node of root.querySelectorAll("section[data-testid^=chapter-] *")) {
    if (node.childElementCount || node.closest("svg, .workspace-a-share-governance, button, a[href^=http]")) continue;
    const text = node.textContent.trim();
    let copy = labels.get(text);
    if (annual && node.closest(".financial-summary,#sensitivity,#data") && /^TTM(?:\s*·\s*\d{4}-\d\d)?$/.test(text)) copy=text.replace("TTM","年报");
    if (node.closest('#cover [data-testid="reverse-dcf-headline"]')) {
      if (text==="市价 · 报告时") copy="报告时股价";
      if (text==="现金流估值") copy="DCF 基准估值";
      if (text==="现金流公允区间") copy="DCF 估值区间";
      if (text==="市场隐含" && node.closest('[data-regime="reachable"]')) copy="股价隐含的年营收增速";
    }
    if (node.closest("#cover") && /^FAIRLY VALUED \(confidence=/i.test(text)) {
      copy = "报告时股价处于不同方法给出的估值区间内。各方法的结果不足以支持单一目标价。";
    }
    if (node.closest('[data-testid="valuation-review-echo"]')) {
      const localized = text.replace(/^~(-?[\d.]+%)\/yr$/,"约 $1").replace(/^(\d+)y$/,"$1 年");
      if (localized!==text) copy=localized;
    }
    if (node.closest("#sensitivity")) {
      const localized = text
        .replace(/\(trailing (\d+)yr EBITDA margin median\)/g,"（近 $1 年 EBITDA 利润率中位数）")
        .replace(/\(trailing (\d+)yr CapEx \/ revenue median\)/g,"（近 $1 年资本开支占营收比重中位数）")
        .replace(/of revenue \(no working-capital history available; generic industry benchmark applied\)/g,"的营收（缺少营运资本历史数据，采用行业参考值）");
      if (localized!==text) copy=localized;
    }
    if (copy && node.firstChild?.nodeType === 3) {
      const parts=Array.from(node.childNodes).filter(part=>part.nodeType===3);
      parts.forEach((part,i)=>{ part.data=i===0?copy:""; });
    }
  }
  // Preserve inline chart values, units and emphasis while editing fixed labels.
  for (const line of root.querySelectorAll('#cover [data-testid="reverse-dcf-headline"] *, #sensitivity p, #valuation [data-testid="reverse-dcf-mid"] *, #valuation [data-testid="valuation-review-echo"] *')) {
    const pricing = line.textContent.includes("的年营收增长定价");
    for (const part of Array.from(line.childNodes)) {
      if (part.nodeType!==3) continue;
      let value = part.data;
      if (pricing) value=value.replace("市场正在为","报告时股价隐含的年营收增速")
        .replace(/\s*的年营收增长定价，期限/,"，预测期为").replace("现金流模型可达上限","现金流折现估值");
      value=value.replace("DCF 锚定四个支点：","DCF 的主要假设包括")
        .replace("戈登终值资本化的是常态化稳态 FCF","戈登增长模型采用的稳态自由现金流为")
        .replace("——capex 归一到维护性水平、营运资本增量归一到永续增速；与仍背着成长期再投资的显式末年 FCF 不同。",
          "。该数值按维持经营所需的资本开支和永续增速下的营运资本需求计算，与仍包含扩张性投资的预测期末自由现金流有所区别。")
        .replace("市场付的价低于现金流经济学隐含的水平；隐含增长路径是关键变量。","结果对未来营收增速较为敏感。")
        .replace("这部分溢价押的是隐含增长,不是价值买点。","溢价反映了更高的隐含增长预期。")
        .replace("现价是模型现金流中枢价值的","报告时股价为现金流折现估值的")
        .replace("× ——"," 倍，").replace("× ;"," 倍。")
        .replace(/^(\d+)y$/,"$1 年").replace(/^~(?=-?\d)/,"约 ").replace("%/yr","%").replace(/^\.$/,"。").replace(/^, /,"，");
      if (part.data!==value) part.data=value;
    }
  }
  for (const node of Array.from(notes.querySelectorAll("[data-destination]"))) {
    const id=node.getAttribute("data-destination");
    const chapter=root.querySelector("#"+id);
    if (!chapter) continue;
    const block=document.createElement("div");
    block.className="workspace-report-supplements";
    block.setAttribute("data-report-insert",id);
    if (node.id && expanded.has(node.id)) node.open=true;
    block.append(node);
    if (id === "cover" && identity) {
      // The added company title precedes the native ticker / rating row. Keep
      // the summary and annual figures after it, in both visual and DOM order.
      const heading = node.querySelector("h1");
      if (heading) {
        const title = document.createElement("div");
        title.className = "report-cover-title";
        title.setAttribute("data-report-insert", "cover-title");
        title.append(heading);
        chapter.insertBefore(title, identity);
      }
      chapter.insertBefore(block, identity.nextSibling);
    }
    else if (node.hasAttribute("data-lead")) chapter.insertBefore(block,chapter.firstElementChild?.nextSibling || null);
    else chapter.append(block);
  }
  const summary = notes.querySelector(".print-summary");
  if (summary) {
    summary.setAttribute("data-report-insert","overview");
    const toc = summary.querySelector("nav");
    const names = {thesis:"投资论点",overview:"公司概览",competitive:"竞争格局",financial:"财务分析",
      valuation:"估值与审查",sensitivity:"敏感性分析",news:"新闻与事件",catalysts:"催化剂信号",
      technical:"技术分析",data:"财务数据与核查",ownership:"股权与治理"};
    for (const section of root.querySelectorAll('section[data-testid^="chapter-"]')) {
      if (!names[section.id]) continue;
      const link = document.createElement("a");
      link.href = "#"+section.id;
      link.textContent = String(toc.children.length+2).padStart(2,"0")+"　"+names[section.id];
      toc.append(link);
    }
    cover.append(summary);
  }
  // Only label charts that actually exist. Leave the interactive SVG intact.
  let count = 0;
  for(const figure of root.querySelectorAll(".card:has(.recharts-responsive-container),.cash-chart,.backtest-chart-wrap")) {
    figure.dataset.figure = "图 "+(++count);
  }
  for (const anchor of notes.querySelectorAll(".report-index a")) {
    anchor.onclick=()=>{
      const target=document.getElementById(anchor.getAttribute("href").slice(1));
      if (target) target.open=true;
    };
  }
  const linked=document.getElementById(location.hash.slice(1));
  if (linked?.classList.contains("report-text")) {
    linked.open=true;
    linked.scrollIntoView();
  }
}

export function reportActions(artifact, intro) {
  const compare=document.getElementById("compare-report"), copy=document.getElementById("copy-summary");
  if (!copy) return;
  document.title=(artifact.inputs?.raw_data?.company_name || artifact.ticker)+" · 研究报告";
  if (compare) {
    compare.hidden=!artifact.id || new URLSearchParams(location.search).has("legacy");
    if (!compare.hidden) compare.href="/workspace?"+new URLSearchParams({view:"compare",ticker:artifact.ticker,id:artifact.id});
  }

  copy.hidden=!intro;
  copy.onclick=async ()=>{
    const text=[document.title,artifact.ticker,...Array.from(intro.querySelectorAll("p:not(.report-source)"),p=>p.textContent)];
    for (const kpi of intro.querySelectorAll(".kpi")) text.push(Array.from(kpi.children,child=>child.textContent).join(" "));
    const source=intro.querySelector(".report-source");
    if (source) text.push(source.textContent);
    try {
      await navigator.clipboard.writeText(text.join("\n"));
      copy.textContent="已复制";
    } catch { copy.textContent="请手动选择摘要"; }
    setTimeout(()=>copy.textContent="复制摘要",2000);
  };
}
