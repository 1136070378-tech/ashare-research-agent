export const byId = (id) => document.getElementById(id);
export const activeStatus = (status) => status === "created" || status === "running";
export const focusLabels = {
  profitability: "盈利能力", cash_flow: "现金流", valuation: "估值", risk: "风险", competition: "行业竞争",
};
export const detailLabels = {standard: "标准", concise: "简洁", detailed: "详细"};
export const stages = {
  data_collection: "数据采集与校验", catalyst_analysis: "新闻与公告",
  peer_analysis: "同行对比", financial_modeling: "财务建模与估值",
  ownership_governance_analysis: "持股与公司治理", technical_analysis: "历史行情与风险模拟",
  valuation_backtest: "历史估值与策略回测", value_investing_review: "价值投资四大师审查",
  thesis: "投资逻辑与风险归纳", report: "标准研报整理", focused_research: "基于已取得数据回答关注问题",
};

export async function api(path, {method = "GET", data, headers, signal} = {}) {
  const response = await fetch(path, {
    method, signal, credentials: "same-origin", cache: "no-store",
    headers: {...(data === undefined ? {} : {"Content-Type": "application/json"}), ...headers},
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    let detail = typeof body.detail === "string" ? body.detail : `请求失败（HTTP ${response.status}）`;
    if (response.status === 401) detail = "本机会话已失效，请重新双击启动脚本打开工作台。";
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return body;
}

export async function authenticate() {
  const ticket = window.location.hash.slice(1);
  if (!ticket) return;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  if (/^[\w-]{43}$/.test(ticket)) {
    await api("/api/local/session", {method: "POST", headers: {"X-Access-Code": ticket}});
  }
}

export function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function message(node, text, tone = "neutral") {
  node.textContent = text || "";
  node.hidden = !text;
  node.dataset.tone = tone;
}

export function badge(node, text, tone) {
  node.textContent = text;
  node.dataset.tone = tone;
}

export function warningList(node, items) {
  const warnings = [...new Set(items.filter(Boolean))];
  node.replaceChildren(...warnings.map((warning) => element("li", warning)));
  node.hidden = warnings.length === 0;
}

export function labelRun(status, hasNotes = false) {
  if (status === "completed" && hasNotes) return ["已完成 · 有说明", "warn"];
  return {
    created: ["等待", "neutral"], running: ["运行中", "live"], completed: ["完成", "ok"],
    failed: ["失败", "error"], cancelled: ["已取消", "neutral"],
  }[status] || ["任务状态未记录", "neutral"];
}

export const isAShareReport = (ticker) => /^\d{6}(?:\.(?:SS|SH|SZ|BJ))?$/i.test(ticker || "");

const legacySecError = /^Data unavailable \([^()]+ \/ (?:filings_10[kq]|filings_8k|xbrl_facts|insider_trades|institutional_holdings|proxy_statement|schedule_13|ceo_certification)\):/i;

export function stageReason(value) {
  const reason = String(value || "").replace(
    /^executor error \(non-recoverable, degrading and continuing\): \w+: /, ""
  );
  if (reason === "No catalyst events found") return "可用资讯中未识别到达到筛选标准的催化事件。";
  if (reason === "A-share news and exchange announcements are unavailable.") return "新闻和公告数据源都暂不可用。";
  if (/^peer screen for .+ produced no eligible peers/.test(reason)) {
    return "没有找到符合筛选条件的可比公司，本次未使用同行倍数。";
  }
  if (/^peer candidates unavailable/.test(reason)) return "暂未取得同行候选数据，本次未使用同行倍数。";
  const thinPeers = /^Need at least 3 peers, got (\d+)$/.exec(reason);
  if (thinPeers) {
    return `取得 ${thinPeers[1]} 家可用同行，低于估值所需的 3 家样本。`;
  }
  if (/^A-share news sources were unavailable/.test(reason)) return "新闻来源暂不可用，见已取得的交易所公告。";
  if (/^A-share exchange announcements were unavailable/.test(reason)) return "交易所公告暂不可用，见已取得的新闻。";
  if (reason === "The model did not classify all available A-share news and announcements.") {
    return "模型只完成了部分近期资讯的分类，催化事件筛选结果覆盖有限。";
  }
  if (/^FMP analyst-estimates returned (?:empty|no consensus rows)/.test(reason)) return "本次估值流程未取得机构一致预期。";
  return reason;
}

export function displayWarnings(items, ticker) {
  const warnings = [];
  const evFields = new Set();
  const internalWithhold = items.some((item) => item?.startsWith("[CONTRACT/C7/internal]"))
    && !items.some((item) => /^\[CONTRACT\/C\w*\]/.test(item || ""));
  let legacySec = false;
  for (const item of items.filter(Boolean)) {
    if (isAShareReport(ticker) && legacySecError.test(item)) {
      legacySec = true;
      continue;
    }
    if (/^\[CONTRACT\/[^\]]+\/internal\]/.test(item)) continue;
    if (item.startsWith("[CONTRACT/withheld]")) {
      if (!internalWithhold) warnings.push("报告校验暂缓发布目标价，估值章保留各方法的分析结果。");
      continue;
    }
    if (isAShareReport(ticker) && item.startsWith("[DATA-CAPABILITY/caveat] FMP API key unavailable")) continue;
    const peerPrefix = "Peers excluded from the comp set (each with its reason below): ";
    if (item.startsWith(peerPrefix)) {
      const drops = item.slice(peerPrefix.length).split(/; (?=[\w.-]+: )/)
        .filter((entry) => !/: ranked below the \d+-peer comp-set cap/.test(entry));
      if (drops.length) warnings.push(`部分同行未纳入估值：${drops.join("；")}`);
      continue;
    }
    const ev = /^\[NUMERIC-AUDIT\/review\] enterprise_value \(ev_bridge_unverified\): .+?: (preferred stock|noncontrolling interest) not reported/.exec(item);
    if (ev) {
      evFields.add(ev[1] === "preferred stock" ? "优先股" : "少数股东权益");
      continue;
    }
    const spread = /^DCF valuation \(([$¥])([\d.,]+)\) diverges (\d+)% from the cross-method median \(([$¥])([\d.,]+)\)/.exec(item);
    if (spread) {
      const unit = (symbol) => symbol === "¥" ? "元" : "美元";
      warnings.push(`DCF 估值为 ${spread[2]} ${unit(spread[1])}，与各方法中位数 ${spread[5]} ${unit(spread[4])} 相差 ${spread[3]}%，点估值需谨慎解读。`);
      continue;
    }
    if (item.startsWith("sniper directional trade withheld: no publishable price target")) {
      warnings.push("本次暂缓发布目标价，技术分析仅展示支撑位和阻力位。");
      continue;
    }
    const drift = /^\[REPORT-DRIFT\/(redacted|review)\] (\d+)\/\d+ .*\(([^()]*)\) —/.exec(item);
    if (drift) {
      warnings.push(drift[1] === "redacted"
        ? `正文有 ${drift[2]} 处金额无法与数据核对，已遮盖（${drift[3]}）。`
        : `正文有 ${drift[2]} 处金额与数据存在差异，已保留供复核（${drift[3]}）。`);
      continue;
    }
    const failed = /^Step (\w+) degraded \(validation failed\): (.+)$/.exec(item);
    warnings.push(failed ? `${stages[failed[1]] || failed[1]}：${stageReason(failed[2])}` : stageReason(item));
  }
  if (evFields.size) warnings.push(`财报快照缺少${[...evFields].join("和")}。企业价值暂按这些项目为零计算，相关倍数可能偏低。`);
  if (legacySec) warnings.push("旧报告记录了美股 SEC 披露查询。该模块不适用于这只 A 股。");
  return [...new Set(warnings)];
}

export function runWarnings(data) {
  const failures = (data.failed_validations || []).map(({step, error}) =>
    `Step ${step} degraded (validation failed): ${error}`);
  return displayWarnings([...(data.warnings || []), ...failures], data.ticker);
}

export const displayTime = (value) => value ? new Date(value).toLocaleString("zh-CN", {hour12: false}) : "未记录";
export const modelId = (model) => model ? `${model.provider}:${model.model}` : "";
export const reportUrl = (id) => `/workspace/report?id=${encodeURIComponent(id)}`;
