import assert from "node:assert/strict";
import test from "node:test";
import {additionalSources, supplementarySections} from "../frontend/assets/report-content.js";

const markdown = `# 示例研究报告
评级与报告日期。
## 摘要
摘要判断。
## 一、公司概览
公司业务。
## 同业比较
同行说明。
## 估值与关键假设
估值判断。
## 投资论点：催化剂与风险
支持因素与风险。
## 财务表现与盈利质量
现金回收变化。
## 数据局限与模型假设
利润口径的额外说明。
## 附录：估值合成原始判断（摘要）
重复的估值判断。`;

const artifact = thesis => ({outputs: {report_markdown: markdown, structured: {thesis}}});

test("only paragraphs already rendered by the native chapter are removed", () => {
  const a = artifact({narrative: "评级与报告日期。\n\n摘要判断。", company_overview: "公司业务。",
    key_takeaways: ["支持因素与风险。"], competitor_analysis: "同行说明。",
    valuation_overview: "估值判断。\n\n重复的估值判断。"});
  const original = JSON.stringify(a);
  const sections = supplementarySections(a);
  assert.deepEqual([...sections.keys()], ["financial", "data"]);
  assert.match(sections.get("financial"), /现金回收变化/);
  assert.match(sections.get("data"), /利润口径的额外说明/);
  assert.equal(JSON.stringify(a), original);
});

test("old reports without native narrative keep the Markdown fallback", () => {
  const sections = supplementarySections(artifact({company_overview: "   ", key_takeaways: ["", "   "]}));
  for (const topic of ["thesis", "overview", "competitive", "valuation", "financial", "data"]) {
    assert.ok(sections.has(topic), topic);
  }
  assert.match(sections.get("thesis"), /支持因素与风险/);
  assert.ok(!sections.has("catalysts"));
});

test("a computed sensitivity grid cannot suppress commentary on its assumptions", () => {
  const a = artifact({});
  a.outputs.report_markdown = "## 敏感性分析\n矩阵及参数解释。\n## 其他研究发现\n独有的研究内容。";
  a.outputs.structured.financial_modeling = {sensitivity_table: {implied_prices: [[10]]}};
  const sections = supplementarySections(a);
  assert.match(sections.get("sensitivity"), /矩阵及参数解释/);
  assert.match(sections.get("appendix"), /独有的研究内容/);
});

test("unique risks and downside assumptions survive partial native coverage", () => {
  const a = artifact({narrative:"主营业务稳定。", valuation_overview:"采用DCF估值。"});
  a.outputs.report_markdown = [
    "## 投资摘要","主营业务稳定。","## 风险提示","重大客户流失风险R7。",
    "## 估值","采用DCF估值。","","若需求转弱，估值情景V9。",
    "## DCF敏感性分析","增长率下调1个百分点。",
  ].join("\r\n");
  const sections = supplementarySections(a);
  assert.match(sections.get("thesis"), /重大客户流失风险R7/);
  assert.doesNotMatch(sections.get("thesis"), /投资摘要|主营业务稳定/);
  assert.match(sections.get("valuation"), /估值情景V9/);
  assert.doesNotMatch(sections.get("valuation"), /采用DCF估值/);
  assert.match(sections.get("sensitivity"), /下调1个百分点/);
});

test("similar figures and distinct bullets survive without damaging tables", () => {
  const a = artifact({risks:["外汇损失1亿元。"]});
  a.outputs.structured.ownership_governance = {};
  a.outputs.report_markdown = "## 风险提示\n- 外汇损失1亿元。\n- 外汇损失11亿元。\n## 治理\n|报告期|比例|\n|---|---|\n|2025|10%|";
  const sections = supplementarySections(a);
  assert.doesNotMatch(sections.get("thesis"), /损失1亿元/);
  assert.match(sections.get("thesis"), /损失11亿元/);
  assert.ok(sections.get("ownership").includes("|报告期|比例|\n|---|---|\n|2025|10%|"));
});

test("news supplements exclude event sources and repeated announcements", () => {
  const event = {headline: "分红公告", published: "2026-12-12T10:00:00", url: "https://example.com/a?id=1"};
  const news = {records: [
    {title: "另一标题", published: "2026-12-12", url: "https://example.com/a?utm_source=test&id=1#part"},
    {title: "新公告", published: "2026-12-12", url: "https://example.com/b?id=2"},
    {title: "分红公告", published: "2026-12-12", url: "https://another.example/a"},
  ]};
  const notices = {records: [
    {title: "新公告", notice_date: "2026-12-12", link: "https://example.com/b?id=2"},
    {title: "新公告", notice_date: "2026-12-11", link: "https://example.com/c?id=3"},
  ]};
  const extra = additionalSources(notices, news, {events: [event]});
  assert.deepEqual(extra.news.map(r => r.title), ["新公告"]);
  assert.deepEqual(extra.announcements.map(r => r.link), ["https://example.com/c?id=3"]);
});

test("empty source lists need no placeholder duplicate feed", () => {
  assert.deepEqual(additionalSources(null, null, null), {news: [], announcements: []});
  assert.equal(supplementarySections({}).size, 0);
});
