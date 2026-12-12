import {element} from "./shared.js?v=2";

const captions = {
  zh: {
    control: "实际控制人", missingControl: "来源未提供可确认的实控人信息。",
    holders: "前十大股东", missingHolders: "本次未取得前十大股东数据。",
    rank: "排名", holder: "股东", shares: "持股（股）", percent: "占总股本",
    period: "报告期末", source: "东方财富 F10", checked: "采集日期",
    archivedOwnership: "这份历史研报生成时尚未采集股东快照。",
    cachedOwnership: "股东信息来自缓存，请核对采集日期。",
    periodFiling: "对应定期报告原文",
    notices: "治理公告", cninfo: "巨潮资讯", archivedSource: "研报保存的公告",
    count: "检查公告", noticeUnit: "份", cachedNotices: "本次使用缓存中的巨潮公告。",
    missingNotices: "本次未取得可核对的治理公告。",
    noEvents: "已检查的公告中未筛出治理事项。",
    priorNotices: "这份历史研报保存的相关公告",
    types: {pledge: "股份质押", control: "控制权变动", holdings: "持股变动", management: "管理层变动", buybacks: "股份回购"},
  },
  en: {
    control: "Ultimate controllers", missingControl: "No confirmed controller information was available.",
    holders: "Top 10 shareholders", missingHolders: "The top-shareholder snapshot was unavailable.",
    rank: "Rank", holder: "Shareholder", shares: "Shares held", percent: "% of total shares",
    period: "Period end", source: "EastMoney F10", checked: "Retrieved on",
    archivedOwnership: "No shareholder snapshot was collected when this report was created.",
    cachedOwnership: "Cached shareholder information. Check the retrieval date.",
    periodFiling: "Original periodic filing",
    notices: "Governance disclosures", cninfo: "CNINFO", archivedSource: "Disclosures saved in this report",
    count: "Disclosures checked", noticeUnit: "", cachedNotices: "The CNINFO disclosures are from cache.",
    missingNotices: "No verifiable governance disclosures were available.",
    noEvents: "No governance events were found in the disclosures checked.",
    priorNotices: "Related disclosures saved in this report",
    types: {pledge: "Share pledges", control: "Change of control", holdings: "Holding changes", management: "Management changes", buybacks: "Share buybacks"},
  },
};

const allowedHosts = new Set([
  "static.cninfo.com.cn", "data.eastmoney.com", "emweb.securities.eastmoney.com",
]);
const legacyTitle = /股东.*(?:增持|减持|权益变动|质押)|实际控制人.*变更|(?:董事|监事|总经理|高级管理人员).*(?:辞职|辞任|聘任|换届)|股份回购|回购(?:公司)?股份/;

export function isAshareReport(artifact) {
  return /^(?:(?:SS|SH|SZ|BJ)\.)?\d{6}(?:\.(?:SS|SH|SZ|BJ))?$|^(?:SS|SH|SZ|BJ)\d{6}$/i
    .test(artifact?.ticker ?? "");
}

function sourceLink(label, href) {
  let url;
  try { url = new URL(href); } catch { return element("span", label); }
  if (url.protocol !== "https:" || !allowedHosts.has(url.hostname) || url.username || url.password) {
    return element("span", label);
  }
  const anchor = element("a", label);
  anchor.href = url.href;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  return anchor;
}

function note(parent, text) {
  parent.append(element("p", text, "governance-note"));
}

function shareholderTable(holders, words, locale) {
  const wrapper = element("div", undefined, "governance-table-wrap");
  const table = element("table");
  const header = table.createTHead().insertRow();
  for (const name of [words.rank, words.holder, words.shares, words.percent]) {
    const th = element("th", name);
    th.scope = "col";
    header.append(th);
  }
  const amount = new Intl.NumberFormat(locale);
  const ratio = new Intl.NumberFormat(locale, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const body = table.createTBody();
  for (const {rank, name, shares, percent} of holders) {
    const row = body.insertRow();
    for (const value of [
      rank, name, Number.isFinite(shares) ? amount.format(shares) : "—",
      Number.isFinite(percent) ? ratio.format(percent) + "%" : "—",
    ]) row.append(element("td", value));
  }
  wrapper.append(table);
  return wrapper;
}

function noticeList(parent, records, words) {
  const list = element("ul", undefined, "governance-events");
  for (const {notice_date, category, title, link} of records) {
    const row = element("li");
    const stamp = element("time", notice_date);
    stamp.dateTime = notice_date;
    row.append(stamp);
    if (words.types[category]) row.append(element("span", words.types[category], "governance-event-type"));
    row.append(sourceLink(title, link));
    list.append(row);
  }
  parent.append(list);
}

export function renderAshareGovernance(container, artifact) {
  const english = artifact.meta?.language === "en";
  const words = captions[english ? "en" : "zh"];
  const data = artifact.outputs?.structured ?? {};
  const governance = data.ownership_governance?.market === "a_share" ? data.ownership_governance : null;
  const ownership = governance?.ownership;
  const section = element("div", undefined, "workspace-a-share-governance");
  if (!governance) note(section, words.archivedOwnership);
  section.append(element("h4", words.control));
  if (ownership?.controllers?.length) {
    section.append(element("p", ownership.controllers.join(english ? ", " : "、"), "governance-controller"));
  } else note(section, words.missingControl);

  section.append(element("h4", words.holders));
  if (ownership?.holders?.length) {
    note(section, words.period + " " + ownership.holder_date);
    section.append(shareholderTable(ownership.holders, words, english ? "en-US" : "zh-CN"));
  } else note(section, words.missingHolders);
  if (ownership) {
    const sources = element("p", undefined, "governance-note");
    sources.append(sourceLink(words.source, ownership.source_url));
    if (ownership.retrieved_at) sources.append(" · " + words.checked + " " + ownership.retrieved_at.slice(0, 10));
    if (governance.holder_filing) {
      sources.append(" · ", sourceLink(words.periodFiling, governance.holder_filing.link));
    }
    section.append(sources);
    if (governance.ownership_stale) note(section, words.cachedOwnership);
  }

  section.append(element("h4", words.notices));
  if (governance) {
    if (governance.inspected_count > 0) {
      const publisher = governance.disclosure_source === "cninfo" ? words.cninfo : words.archivedSource;
      const dates = [governance.oldest_inspected, governance.latest_inspected].join(english ? " to " : " 至 ");
      note(section, [publisher, words.count + " " + governance.inspected_count + words.noticeUnit, dates].join(" · "));
    }
    if (governance.disclosures_stale) note(section, words.cachedNotices);
    if (governance.events?.length) noticeList(section, governance.events, words);
    else note(section, governance.inspected_count ? words.noEvents : words.missingNotices);
  } else {
    const records = data.market_announcements?.records;
    const related = (Array.isArray(records) ? records : [])
      .filter((row) => row?.notice_date && typeof row.title === "string" && legacyTitle.test(row.title));
    if (related.length) {
      note(section, words.priorNotices);
      noticeList(section, related, words);
    } else note(section, words.missingNotices);
  }
  container.replaceChildren(section);
}
