const missingAmount = /\[(?:target withheld|unverified amount redacted)\]/i;
const targetBasisLine = /^\s*(?:\*\*)?单点目标价被如实隐去的理由[^\n]*POINT TARGET WITHHELD[^\n]*$/i;

function cleanProse(text) {
  if (!text) return text;
  return text
    .replace(/怎样理解估值[？?]?/g, "估值依据与差异")
    .replace(/下一份财报看什么[？?]?/g, "后续财报观察指标")
    .replace(/利润变化有现金流支撑吗[？?]?/g, "利润与经营现金流的变化")
    .replace(/为什么最高估值是最低估值的 ([\d.]+) 倍[？?]?/g, "估值分歧及其成因")
    .replace(/市场自身隐含了什么[？?]?/g, "股价隐含的增长预期")
    .replace(/为何不发布加权点价/g, "未采用加权目标价的原因")
    .replace(/（必须保留）|，必须显性呈现|（必读）/g, "")
    .replace(/权威现价/g, "报告时股价")
    .replace(/市场付的价低于现金流经济学隐含的水平/g, "股价低于现金流折现估值")
    .replace(/(?<=[，；])\s*A segment revenue breakdown was not available for this issuer; see the latest annual report for business-line detail/gi, "本次未获取分业务营收，详见公司最新年报")
    .replace(/(?<=[，；])\s*geographic revenue breakdown was not available/gi, "本次未获取分地区营收")
    .replace(/(?<=[\u3400-\u9fff（、，]\s*)impact\s+(\d+)/gi, "影响评分 $1")
    .split("\n").map((line) => {
    if (targetBasisLine.test(line)) return "";
    if (!missingAmount.test(line)) return line;
    // Keep table columns aligned. In prose, a sentence with a removed value
    // can no longer support its claim, even if other numbers in it are valid.
    if (/^\s*\|.*\|\s*$/.test(line)) {
      return line.split("|").map((cell) => missingAmount.test(cell) ? " — " : cell).join("|");
    }
    return line.split(/(?<=[。！？；;]|[.!?](?=\s+[A-Z]))/u)
      .filter((sentence) => !missingAmount.test(sentence)).join("").trim()
      .replace(/；$/, "。").replace(/;$/, ".");
  }).join("\n").trim();
}

const disclaimerTitle = /^(?:\d+[.、)]\s*)?(?:免责声明|免责与边界声明|(?:investment\s+)?disclaimer)$/i;
const labelledDisclaimer = /^(\*\*|__)(?:免责声明|免责与边界声明|(?:investment\s+)?disclaimer)(?:[:：]\1|\1(?=\s*[:：]|\s*$))/i;

function withoutReportDisclaimer(markdown) {
  if (!markdown) return markdown;
  let disclaimerLevel = 0;
  let skipParagraph = false;
  const retained = [];
  for (const line of markdown.split(/\r?\n/)) {
    const heading = /^\s*(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      if (disclaimerLevel && level > disclaimerLevel) continue;
      disclaimerLevel = disclaimerTitle.test(heading[2].replace(/^(\*\*|__)(.+)\1$/, "$2")) ? level : 0;
      skipParagraph = false;
    }
    if (disclaimerLevel) continue;

    if (labelledDisclaimer.test(line.trim())) {
      skipParagraph = true;
      continue;
    }
    if (skipParagraph && line.trim()) continue;
    skipParagraph = false;
    retained.push(line);
  }
  const text = retained.join("\n").trimEnd();
  return retained.length === markdown.split(/\r?\n/).length
    ? markdown
    : text.replace(/(?:^|\n)\s*(?:-{3,}|\*{3,}|_{3,})\s*$/, "").trimEnd();
}

function cleanNarrative(value, displayMoney) {
  if (typeof value === "string") return displayMoney(cleanProse(value));
  if (Array.isArray(value)) return value.map((item) => cleanNarrative(item, displayMoney)).filter((item) => item !== "");
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, cleanNarrative(item, displayMoney)]));
  }
  return value;
}

function targetBasis(text, english) {
  if (!/^POINT TARGET WITHHELD\b/i.test(text)) return text;
  if (/post-acquisition transition/i.test(text)) {
    return english ? "The acquisition is still being integrated. No single target price is shown."
      : "并购后仍在整合期，暂不公布单点目标价。";
  }
  if (/residual-income band/i.test(text)) {
    return english ? "The residual-income model does not support a single target price."
      : "剩余收益法暂无法支持单点目标价。";
  }
  return english ? "Valuation methods differ widely, so the report shows a range."
    : "各估值方法的结果分歧较大，本报告仅给出估值区间。";
}

function auditFinding(finding, english) {
  if (finding.check !== "ev_bridge_unverified") return finding;
  const component = /\bpreferred stock not reported\b/i.test(finding.evidence) ? ["preferred stock", "优先股"]
    : /\bnoncontrolling interest not reported\b/i.test(finding.evidence) ? ["noncontrolling interest", "少数股东权益"]
    : null;
  if (!component) return finding;
  return {
    ...finding,
    evidence: english ? `The data source did not report ${component[0]}. Excluding it may understate EV and related multiples.`
      : `数据源未披露${component[1]}，企业价值估算按零计入，相关估值倍数可能偏低。`,
  };
}

const financialFields = {
  revenue: "营收", total_cash: "现金及等价物", net_income: "净利润", total_debt: "总债务",
  gross_profit: "毛利润", operating_income: "营业利润", operating_cash_flow: "经营现金流",
};
const providers = {eastmoney: "东方财富", yfinance: "雅虎财经"};

function warningCopy(text) {
  const discrepancy = /^Data discrepancy: (\w+) differs by (\d+(?:\.\d+)?%) \(([^:]+): (.+) vs ([^:]+): (.+)\)\. Threshold: [\d.]+%\.$/.exec(text);
  if (discrepancy && Object.hasOwn(financialFields, discrepancy[1])) {
    const [, field, diff, first, firstValue, second, secondValue] = discrepancy;
    return `${financialFields[field]}的数据源差异为 ${diff}（${providers[first] ?? first} ${firstValue}，${providers[second] ?? second} ${secondValue}）。`;
  }
  const divergence = /^(.+?) valuation \((.+?)\) diverges ([\d.]+%) from the cross-method median \((.+?)\) — wide method spread; treat the point estimate with caution\.$/.exec(text);
  if (divergence) {
    const [, method, price, diff, median] = divergence;
    return `${method === "Comps (P/E)" ? "可比市盈率" : method}估值（${price}）与各方法中位数（${median}）相差 ${diff}。`;
  }
  const rerating = /^comps_pe: pricing the target at the peer median implies its own core P\/E must expand from ([\d.]+)× to ([\d.]+)×/.exec(text);
  if (rerating) return `按同行中位数估值，公司的核心市盈率需从 ${rerating[1]} 倍升至 ${rerating[2]} 倍。该假设仍需验证。`;
  if (/^Step peer_analysis degraded .*Median EV\/EBITDA/.test(text)) return "同业样本不足以计算有效的 EV/EBITDA 中位数，同行估值结果仅供参考。";
  if (/^total_debt, total_cash not available/.test(text)) return "数据源未提供债务总额和现金余额，企业价值及相关估值倍数无法计算。";
  if (/^no sample could compute a multiple/.test(text)) return "历史样本不足，未计算历史估值倍数区间。";
  const unsupported = /^\[NARRATIVE-NUMERIC\] (\d+) narrative field/.exec(text);
  if (unsupported) return unsupported[1]+" 项文字判断缺少直接的数值支持。";
  if (/^sniper directional trade withheld: no publishable price target to anchor\b/.test(text)) return "";
  return text;
}

// Keep explicitly identified currencies in historical prose. The compact
// suffix conversion changes the scale and unit together, without rounding.
const yuanAmount = /(?<![\w¥￥$])([-−]?(?:\bCNY\s+|[¥￥]))([-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?:[ \t]*(万亿元?|亿元?|万元?|元|[kmbt](?![a-zA-Z])))?/gi;
const yuanMagnitude = {
  K: [3, "元"], M: [2, "万元"], B: [1, "亿元"], T: [0, "万亿元"],
};

function yuanText(value) {
  return value.replace(yuanAmount, (_, prefix, digits, unit = "元") => {
    const negative = /^[-−]/.test(prefix) || /^[-−]/.test(digits);
    const unsigned = digits.replace(/^[-−]/, "");
    const magnitude = yuanMagnitude[unit.toUpperCase()];
    if (!magnitude) return `${negative ? "-" : ""}${unsigned} ${unit.endsWith("元") ? unit : unit + "元"}`;
    const [shift, label] = magnitude;
    const [whole, fraction = ""] = unsigned.replaceAll(",", "").split(".");
    const moved = whole + fraction.slice(0, shift).padEnd(shift, "0");
    const grouped = moved.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const decimals = fraction.slice(shift).replace(/0+$/, "");
    return `${negative ? "-" : ""}${grouped}${decimals ? "." + decimals : ""} ${label}`;
  });
}

export function workspaceReportCopy(artifact) {
  const {outputs, meta} = artifact;
  const english = meta?.language === "en";
  const structured = {...outputs.structured};
  const snapshot = artifact.inputs?.raw_data ?? {};
  const currency = structured.currency ?? {};
  const yuanReport = (currency.quote_currency ?? snapshot.quote_currency) === "CNY"
    && (currency.reporting_currency ?? snapshot.reporting_currency) === "CNY";
  const displayMoney = yuanReport ? (text) => text == null ? text : yuanText(text) : (text) => text;
  if (structured.thesis) {
    structured.thesis = cleanNarrative(structured.thesis, displayMoney);
    structured.thesis.price_target_basis = targetBasis(structured.thesis.price_target_basis, english);
  }
  const audit = structured.numeric_audit;
  if (Array.isArray(audit?.findings)) {
    structured.numeric_audit = {...audit, findings: audit.findings.map((item) => auditFinding(item, english))};
  }
  return {
    ...artifact,
    outputs: {
      ...outputs,
      structured,
      llm_narrative: cleanNarrative(outputs.llm_narrative, displayMoney),
      report_markdown: displayMoney(cleanProse(withoutReportDisclaimer(outputs.report_markdown))),
      warnings: outputs.warnings?.map((warning) => displayMoney(english ? warning : warningCopy(warning))).filter(Boolean),
    },
  };
}
