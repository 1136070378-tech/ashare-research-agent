// The interactive chapters already render the thesis fields and computed data.
// Markdown supplies missing commentary, rather than a second copy of a chapter.
const hasText = value => typeof value === "string" && Boolean(value.trim());
const hasItems = value => Array.isArray(value) && value.length > 0;

function topic(heading) {
  const title = heading.replace(/^\s*(?:[一二三四五六七八九十百]+[、.]|\d+(?:\.\d+)*[、.．)]?\s+)\s*/, "");
  if (/^(?:执行|报告|研究)?摘要|^投资|^风险|^结论|^评级|^summary|^investment|^risks?\b|^conclusion/i.test(title)) return "thesis";
  if (/治理|股权|股东|ownership|governance/i.test(title)) return "ownership";
  if (/同业|同行|可比公司|竞争|peer|competit/i.test(title)) return "competitive";
  if (/^数据|^口径|^模型假设|^局限|^附录.*(?:数据|口径)|^data|^limitations?\b|^assumptions?\b/i.test(title)) return "data";
  if (/^估值|^定价|^附录.*估值|^valuation|^DCF/i.test(title)) return "valuation";
  if (/敏感性|sensitivity/i.test(title)) return "sensitivity";
  if (/技术面|技术分析|交易面|动量|蒙特卡洛|technical|momentum/i.test(title)) return "technical";
  if (/新闻|公告|消息面|信息面|news/i.test(title)) return "news";
  if (/催化|事件|catalyst/i.test(title)) return "catalysts";
  if (/财务|盈利能力|现金流量|financial/i.test(title)) return "financial";
  if (/公司概|公司介|业务|overview|profile/i.test(title)) return "overview";
  return "appendix";
}

export function supplementarySections(artifact) {
  const s = artifact.outputs?.structured || {};
  const t = s.thesis || {};
  const existing = {
    thesis: hasText(t.narrative) || (Array.isArray(t.key_takeaways) && t.key_takeaways.some(hasText)),
    overview: hasText(t.company_overview),
    competitive: hasText(t.competitor_analysis),
    valuation: hasText(t.valuation_overview),
    news: hasText(t.news_summary),
    catalysts: hasItems(t.catalysts) || hasItems(s.catalyst_analysis?.events),
    ownership: Boolean(s.ownership_governance),
    sensitivity: Boolean(s.financial_modeling?.sensitivity_table?.implied_prices?.length),
  };
  const groups = new Map();
  let key = "thesis", code = false;
  const markdown = artifact.outputs?.report_markdown || artifact.outputs?.summary_text || "";
  for (const line of markdown.split(/\r?\n/)) {
    if (/^\s*```/.test(line)) code = !code;
    const heading = !code && /^\s*##\s+(.+)$/.exec(line);
    if (heading) key = topic(heading[1]);
    if (existing[key]) continue;
    if (/^#\s+.*(?:股票研究报告|股票研报|个股研究报告|研究报告)\s*$/.test(line)) continue;
    const formatted = line.replace(/^(#{2,6}\s+)(?:[一二三四五六七八九十百]+[、.]|\d+(?:\.\d+)*[、.．)]?\s+)\s*/, "$1");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(formatted);
  }
  return new Map([...groups].map(([key, lines]) => [key, lines.join("\n").trim()])
    .filter(([, body]) => body.replace(/^#{1,6} .*$/gm, "").trim()));
}

function sourceKeys(record) {
  const keys = [];
  const link = record.url || record.link;
  try {
    const url = new URL(link);
    url.hash = "";
    for (const key of [...url.searchParams.keys()]) {
      if (/^utm_/i.test(key)) url.searchParams.delete(key);
    }
    url.searchParams.sort();
    keys.push("url:" + url.href);
  } catch { /* A headline and date still identify records with a missing URL. */ }
  const title = record.headline || record.title;
  const date = String(record.published || record.notice_date || "").slice(0, 10);
  if (title && date) keys.push("title:" + title.replace(/[\s\p{P}]/gu, "") + ":" + date);
  return keys;
}

export function additionalSources(announcements, news, catalysts) {
  const seen = new Set((catalysts?.events || []).flatMap(sourceKeys));
  function unique(records) {
    return (records || []).filter(record => {
      const keys = sourceKeys(record);
      const duplicate = keys.some(key => seen.has(key));
      for (const key of keys) seen.add(key);
      return !duplicate;
    });
  }
  return {news: unique(news?.records), announcements: unique(announcements?.records)};
}
