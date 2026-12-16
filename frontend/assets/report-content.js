// A chart or short thesis is not evidence that its chapter's prose was rendered.
// Compare complete paragraphs within their own topic, preserving numbers and units.
function paragraphs(...fields) {
  const text = fields.flat().filter(value => typeof value === "string");
  return new Set(text.flatMap(value => value.split(/\r?\n\s*\r?\n/))
    .map(value => value.replace(/\r\n/g, "\n").trim()).filter(Boolean));
}

function topic(heading) {
  const title = heading.replace(/^\s*(?:[一二三四五六七八九十百]+[、.]|\d+(?:\.\d+)*[、.．)]?\s+)\s*/, "");
  if (/^(?:执行|报告|研究)?摘要|^投资|^风险|^结论|^评级|^summary|^investment|^risks?\b|^conclusion/i.test(title)) return "thesis";
  if (/治理|股权|股东|ownership|governance/i.test(title)) return "ownership";
  if (/同业|同行|可比公司|竞争|peer|competit/i.test(title)) return "competitive";
  if (/^数据|^口径|^模型假设|^局限|^附录.*(?:数据|口径)|^data|^limitations?\b|^assumptions?\b/i.test(title)) return "data";
  if (/敏感性|sensitivity/i.test(title)) return "sensitivity";
  if (/^估值|^定价|^附录.*估值|^valuation|^DCF/i.test(title)) return "valuation";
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
    thesis: paragraphs(t.narrative, t.key_takeaways, t.risks),
    overview: paragraphs(t.company_overview),
    competitive: paragraphs(t.competitor_analysis),
    valuation: paragraphs(t.valuation_overview),
    news: paragraphs(t.news_summary),
    catalysts: paragraphs(t.catalysts),
  };
  const groups = new Map();
  let key = "thesis", code = false;
  const pending = [];
  let block = [];
  function flush() {
    const text = block.join("\n").trim();
    block = [];
    if (!text || existing[key]?.has(text.replace(/^[-*+]\s+/, ""))) return;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(...pending.filter(Boolean), text);
    pending.length = 0;
  }
  const markdown = artifact.outputs?.report_markdown || artifact.outputs?.summary_text || "";
  for (const line of markdown.split(/\r?\n/)) {
    if (/^\s*[`]{3}/.test(line)) {
      if (!code) flush();
      block.push(line);
      code = !code;
      if (!code) flush();
      continue;
    }
    if (code) { block.push(line); continue; }
    if (/^#\s+.*(?:股票研究报告|股票研报|个股研究报告|研究报告)\s*$/.test(line)) continue;
    const heading = /^\s*(#{1,6})\s+(.+)$/.exec(line);
    if (heading) {
      flush();
      const depth = heading[1].length;
      if (depth <= 2) key = topic(heading[2]);
      // Emit headings only when at least one of their paragraphs survives.
      pending.length = depth <= 2 ? 0 : depth - 1;
      pending[depth-1] = line.replace(/^(#{2,6}\s+)(?:[一二三四五六七八九十百]+[、.]|\d+(?:\.\d+)*[、.．)]?\s+)\s*/, "$1");
    } else if (!line.trim()) flush();
    else {
      if (/^\s*[-*+]\s+/.test(line)) flush();
      block.push(line);
    }
  }
  flush();
  return new Map([...groups].map(([key, blocks]) => [key, blocks.join("\n\n")]));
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
