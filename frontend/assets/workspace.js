import {
  activeStatus, api, authenticate, badge, byId, displayTime, element, labelRun, message,
  isAShareReport, modelId, reportUrl, runWarnings, stageReason, stages, warningList,
} from "./shared.js?v=3";

import {comparison} from "./compare.js?v=1";

const state = {
  settings: null, health: null, security: null, run: null, stageMap: new Map(), source: null,
  terminalSync: null, configBusy: false, modelDirty: false, adding: false, lookupBusy: false,
  creating: false, stopping: false, rerun: null, connected: false, page: 1, filter: "",
  historyRequest: 0, runRequest: 0, findingRun: false,
};

const modelFeedback = byId("config-message");
const researchFeedback = byId("research-message");
const settingsDrawer = byId("model-settings");
const researchOptions = byId("research-options");
const modelPreset = byId("model-preset");

function showView(view) {
  for (const name of ["research", "compare", "history"]) {
    const current = name === view;
    byId(`${name}-view`).hidden = !current;
    const nav = byId(`nav-${name}`);
    if (current) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
}

const compare = comparison(() => showView("compare"));
function openCompare() {
  showView("compare");
  byId("compare-query").focus();
}
byId("nav-compare").addEventListener("click", openCompare);
byId("nav-followup").addEventListener("click", () => location.assign("/workspace/research"));
byId("quick-compare").addEventListener("click", openCompare);
byId("question-options").addEventListener("toggle", (event) => {
  byId("question-presets").hidden = !event.target.open;
});
for (const preset of document.querySelectorAll("[data-ask]")) {
  preset.addEventListener("click", () => {
    const input = byId("question");
    if (!input.value.includes(preset.dataset.ask)) {
      input.value = [input.value.trim(), preset.dataset.ask].filter(Boolean).join("\n").slice(0, input.maxLength);
    }
    updateResearchOptions();
    input.focus();
  });
}

function openSettings() {
  if (state.settings && !settingsDrawer.open) settingsDrawer.showModal();
}

byId("nav-research").addEventListener("click", () => {
  showView("research");
  byId("ticker").focus();
});
byId("nav-history").addEventListener("click", () => {
  showView("history");
  byId("history-title").focus();
});
byId("open-settings").addEventListener("click", openSettings);
byId("configure-model").addEventListener("click", openSettings);

const rates = [...document.querySelectorAll("[data-rate]")];
function valuationScenario() {
  const custom = rates.filter(input => input.value !== "");
  if (!custom.length) return undefined;
  return Object.fromEntries(custom.map(input => [input.dataset.rate, Number((Number(input.value) / 100).toFixed(6))]));
}
for (const input of rates) {
  input.addEventListener("invalid", () => {
    researchOptions.open = true;
    byId("scenario").open = true;
  });
}

function updateResearchOptions() {
  const count = document.querySelectorAll(".focus input:checked").length;
  const valueReviewEnabled = byId("value-investing-review")?.checked ?? true;
  const customized = count || !valueReviewEnabled || valuationScenario() || byId("language").value !== "zh" || byId("detail").value !== "standard";
  byId("focus-label").textContent = count ? `研究重点（${count}）` : "研究重点";
  byId("options-changed").hidden = !customized;
  const hasQuestion = Boolean(byId("question").value.trim());
  byId("question-label").textContent = hasQuestion ? "编辑研究问题" : "添加研究问题";
  byId("question-optional").hidden = hasQuestion;
}

researchOptions.addEventListener("change", updateResearchOptions);
document.addEventListener("click", ({target}) => {
  if (researchOptions.open && !researchOptions.contains(target)) researchOptions.open = false;
});
researchOptions.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && researchOptions.open) {
    researchOptions.open = false;
    byId("research-options-toggle").focus();
  }
});
byId("question").addEventListener("input", updateResearchOptions);
byId("question-options").addEventListener("toggle", ({currentTarget}) => {
  if (currentTarget.open && document.activeElement === byId("question-summary")) byId("question").focus();
});

function retiredDeepSeek(modelName) {
  return ["deepseek:deepseek-chat", "deepseek:deepseek-reasoner"].includes(modelName)
    && state.settings?.providers.some(({id, is_builtin}) => id === "deepseek" && is_builtin);
}

function rerunModel() {
  const model = modelId(state.rerun?.model);
  return retiredDeepSeek(model) ? "" : model;
}

function updateModelField() {
  const manual = !modelPreset.value;
  byId("model-custom").hidden = !manual;
  byId("model").required = manual;
}

function setModelOptions(presets, model = presets[0] || "") {
  modelPreset.replaceChildren(...presets.map((name) => new Option(name, name)), new Option("手动输入", ""));
  const preset = presets.includes(model);
  modelPreset.value = preset ? model : "";
  byId("model").value = preset ? "" : model;
  updateModelField();
}

function setProviderFields(model) {
  const provider = state.settings.providers.find(({id}) => id === byId("provider").value);
  setModelOptions(provider?.models || [], model);
  byId("api-key").value = "";
  byId("api-key").placeholder = provider?.key_set ? "已配置 · 留空保留" : "输入 API key";
  byId("key-status").textContent = provider?.key_set
    ? "此服务商已保存密钥，留空时继续使用。"
    : "此服务商尚未配置密钥。";
}

function showSettings(data) {
  state.settings = data;
  const providers = data.providers.filter(({kind}) => kind !== "test");
  byId("provider").replaceChildren(...providers.map(({id, label}) => new Option(label, id)));
  const [provider, ...model] = data.model_name.split(":");
  const savedProvider = providers.find(({id}) => id === provider);
  byId("open-settings").textContent = savedProvider && data.model_configured ? `${savedProvider.label} · 模型设置` : "模型设置";
  byId("open-settings").disabled = false;
  byId("provider").value = providers.some(({id}) => id === provider) ? provider : "deepseek";
  state.adding = false;
  byId("custom-provider").hidden = true;
  byId("add-provider").textContent = "添加兼容服务商";
  byId("provider").disabled = false;
  const retired = retiredDeepSeek(data.model_name);
  setProviderFields(savedProvider && model.length && !retired ? model.join(":") : undefined);
  message(byId("model-migration"), retired
    ? `已保存的 ${model.join(":")} 是已停用的官方模型 ID。请选择 Flash 或 Pro 并保存。`
    : "", "warn");
  byId("storage-mode").textContent = data.secret_storage_mode === "plaintext"
    ? "当前 SecretStore 使用受账户权限保护的本机文件，文件内容未加密。"
    : "当前 SecretStore 使用系统凭据存储。";
  state.modelDirty = false;
  updateControls();
}

function updateControls() {
  const health = state.health;
  const active = Boolean(health?.active_run || activeStatus(state.run?.status));
  const locked = active || state.creating || state.stopping || !state.connected;
  const operationsReady = health?.data_engine === "ready" && !state.stopping && state.connected;
  for (const control of byId("model-form").querySelectorAll("input, select, button")) {
    control.disabled = locked || state.configBusy || !health?.agents_ready;
  }
  const retired = retiredDeepSeek(state.settings?.model_name);
  const expectedModel = rerunModel();
  const modelMismatch = expectedModel && expectedModel !== state.settings?.model_name;
  byId("provider").disabled ||= state.adding;
  modelPreset.disabled ||= modelPreset.options.length === 1;
  byId("test-model").disabled ||= state.modelDirty || retired || !state.settings?.model_configured || !health?.model_configured;
  byId("lookup").disabled = !operationsReady || state.lookupBusy;
  const canStart = operationsReady && health.model_ready
    && !locked && !state.modelDirty && !state.configBusy && !retired && !modelMismatch && state.security;
  byId("submit-run").disabled = !canStart;
  byId("stop").disabled = state.stopping || !state.connected;
  const needsConfiguration = Boolean(health && (!health.model_configured || state.modelDirty || retired || modelMismatch));
  byId("configure-model").hidden = !state.connected || active || state.stopping || !needsConfiguration;
  byId("configure-model").textContent = retired ? "更新模型" : state.modelDirty ? "保存模型设置" : "配置模型";
  const hint = active ? "已有任务在运行" : state.connected && !needsConfiguration && !health?.model_ready
    ? "模型引擎尚未就绪" : "";
  message(byId("submit-hint"), hint);
}

function customProvider() {
  const id = byId("custom-id").value.trim().toLowerCase();
  const label = byId("custom-label").value.trim();
  if (!/^[a-z][a-z0-9_-]{1,39}$/.test(id) || !label) throw new Error("请填写有效的服务商 ID 和显示名称。");
  let url;
  try {
    url = new URL(byId("custom-url").value.trim());
  } catch {
    throw new Error("请填写有效的服务商 Base URL。");
  }
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
  if ((url.protocol !== "https:" && !(url.protocol === "http:" && local))
      || url.username || url.password || url.search || url.hash) {
    throw new Error("Base URL 请使用 HTTPS 或本机 HTTP，地址内勿填密钥、参数或片段。");
  }
  return {id, label, kind: "openai-compatible", base_url: url.toString().replace(/\/$/, ""), models: []};
}

byId("provider").addEventListener("change", () => {
  setProviderFields();
  state.modelDirty = true;
  message(modelFeedback, "");
  updateControls();
});
modelPreset.addEventListener("change", () => {
  updateModelField();
  state.modelDirty = true;
  message(modelFeedback, "");
  updateControls();
  if (!modelPreset.value) byId("model").focus();
});
byId("model-form").addEventListener("input", () => {
  state.modelDirty = true;
  message(modelFeedback, "");
  updateControls();
});
byId("add-provider").addEventListener("click", () => {
  if (state.adding) {
    showSettings(state.settings);
    return;
  }
  state.adding = true;
  state.modelDirty = true;
  byId("custom-provider").hidden = false;
  byId("add-provider").textContent = "取消添加";
  setModelOptions([]);
  byId("api-key").value = "";
  byId("api-key").placeholder = "输入 API key";
  byId("key-status").textContent = "密钥将保存在 FinRobot 的本机密钥存储中。";
  updateControls();
  byId("custom-id").focus();
});
byId("model-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const typedKey = byId("api-key").value.trim();
  state.configBusy = true;
  updateControls();
  try {
    const model = modelPreset.value || byId("model").value.trim();
    if (!model) throw new Error("请填写模型 ID。");
    let provider = byId("provider").value;
    const update = {};
    if (state.adding) {
      const custom = customProvider();
      const current = await api("/api/settings");
      if (current.providers.some(({id}) => id === custom.id)) throw new Error("该服务商 ID 已存在。");
      provider = custom.id;
      update.custom_providers = [...current.custom_providers, custom];
    }
    update.model_name = `${provider}:${model}`;
    if (retiredDeepSeek(update.model_name)) throw new Error("此 DeepSeek 模型 ID 已停用，请选择 Flash 或 Pro。");
    if (typedKey) update.provider_keys = {[provider]: typedKey};
    const saved = await api("/api/settings", {method: "PUT", data: update});
    showSettings(saved);
    await refreshStatus();
    message(modelFeedback, saved.model_configured ? "配置已保存。可测试连接。" : "设置已保存，请为该服务商补充密钥。", saved.model_configured ? "ok" : "warn");
  } catch (error) {
    message(modelFeedback, error.message, "error");
  } finally {
    byId("api-key").value = "";
    state.configBusy = false;
    updateControls();
  }
});

byId("test-model").addEventListener("click", async () => {
  state.configBusy = true;
  message(modelFeedback, "正在发送测试请求…");
  updateControls();
  try {
    const [provider, ...model] = state.settings.model_name.split(":");
    const test = await api("/api/settings/test-provider", {
      method: "POST", data: {provider_id: provider, model_id: model.join(":")},
    });
    const description = {
      ok: "连接成功，模型已响应。", no_key: "服务商缺少 API key。", no_model: "未选择模型。",
      auth: "服务商拒绝认证，请检查密钥和权限。", connect: "连接失败或超时，请检查网络。",
      not_found: "找不到该模型，请核对模型 ID 和服务商。", http: "服务商返回请求错误。",
      unknown: "测试未通过。",
    }[test.code] || "测试未通过。";
    message(modelFeedback, description + (test.detail ? `\n${test.detail}` : ""), test.ok ? "ok" : "error");
  } catch (error) {
    message(modelFeedback, error.message, "error");
  } finally {
    state.configBusy = false;
    updateControls();
  }
});

const tickerInput = byId("ticker");
const suggestionList = byId("stock-suggestions");
const searchFeedback = byId("stock-search-message");
const stockCode = /^(?:(?:SH|SS|SZ|BJ)\.)?[0-9]{6}(?:\.(?:SH|SS|SZ|BJ))?$|^(?:SH|SS|SZ|BJ)[0-9]{6}$/i;
let suggestions = [];
let activeSuggestion = -1;
let suggestionTimer;
let searchRequest;
let lookupRequest;

function closeSuggestions() {
  clearTimeout(suggestionTimer);
  searchRequest?.abort();
  searchRequest = null;
  suggestions = [];
  activeSuggestion = -1;
  suggestionList.replaceChildren();
  suggestionList.hidden = true;
  tickerInput.setAttribute("aria-expanded", "false");
  tickerInput.removeAttribute("aria-activedescendant");
  message(searchFeedback, "");
}

function selectSuggestion(index) {
  const stock = suggestions[index];
  if (!stock) return;
  tickerInput.value = stock.symbol;
  closeSuggestions();
  tickerInput.focus();
  if (!byId("lookup").disabled) lookup();
}

function highlightSuggestion(index) {
  activeSuggestion = index;
  [...suggestionList.children].forEach((option, i) => {
    option.setAttribute("aria-selected", String(i === index));
  });
  const option = suggestionList.children[index];
  tickerInput.setAttribute("aria-activedescendant", option.id);
  option.scrollIntoView({block: "nearest"});
}

function queueSuggestions(delay = 280) {
  closeSuggestions();
  const query = tickerInput.value.trim();
  if (query.length < 2 && !/\p{Script=Han}/u.test(query)) return;

  suggestionTimer = setTimeout(async () => {
    const request = new AbortController();
    searchRequest = request;
    message(searchFeedback, "正在搜索 A 股…");
    try {
      const searchUrl = "/api/search/symbols?market=ashare&q=" + encodeURIComponent(query);
      const result = await api(searchUrl, {signal: request.signal});
      if (request.signal.aborted) return;
      suggestions = result.results;
      const options = suggestions.map((stock, index) => {
        const option = element("li");
        option.id = "stock-option-" + index;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.append(element("span", stock.name), element("span", stock.symbol, "stock-code"));
        option.addEventListener("click", () => selectSuggestion(index));
        return option;
      });
      suggestionList.replaceChildren(...options);
      suggestionList.hidden = !options.length;
      tickerInput.setAttribute("aria-expanded", String(Boolean(options.length)));
      message(searchFeedback, options.length || stockCode.test(query)
        ? "" : "没有找到匹配的 A 股，请试试其他名称或代码。");
    } catch {
      if (!request.signal.aborted) message(searchFeedback, "暂时无法搜索股票，可输入代码直接验证。", "error");
    } finally {
      if (searchRequest === request) searchRequest = null;
    }
  }, delay);
}

suggestionList.addEventListener("mousedown", (event) => event.preventDefault());
tickerInput.addEventListener("blur", closeSuggestions);
tickerInput.addEventListener("compositionstart", closeSuggestions);
tickerInput.addEventListener("compositionend", () => queueSuggestions());
tickerInput.addEventListener("input", (event) => {
  lookupRequest?.abort();
  lookupRequest = null;
  state.lookupBusy = false;
  state.security = null;
  state.rerun = null;
  message(byId("rerun-note"), "");
  message(byId("security"), "");
  updateControls();
  if (!event.isComposing) queueSuggestions();
});
tickerInput.addEventListener("keydown", (event) => {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key === "Escape") {
    if (!suggestionList.hidden) event.preventDefault();
    closeSuggestions();
    return;
  }
  if (suggestions.length && ["ArrowDown", "ArrowUp"].includes(event.key)) {
    event.preventDefault();
    let next = activeSuggestion + (event.key === "ArrowDown" ? 1 : -1);
    if (activeSuggestion < 0 && event.key === "ArrowUp") next = suggestions.length - 1;
    highlightSuggestion((next + suggestions.length) % suggestions.length);
    return;
  }
  if (event.key === "Enter" && !state.security) {
    event.preventDefault();
    if (activeSuggestion >= 0) selectSuggestion(activeSuggestion);
    else if (!byId("lookup").disabled) lookup();
  }
});

async function lookup() {
  const ticker = tickerInput.value.trim();
  if (!ticker) {
    message(byId("security"), "请输入股票名称或代码。", "error");
    tickerInput.focus();
    return;
  }
  if (!stockCode.test(ticker)) {
    tickerInput.focus();
    if (suggestions.length === 1) selectSuggestion(0);
    else if (suggestions.length) highlightSuggestion(0);
    else queueSuggestions(0);
    return;
  }
  closeSuggestions();
  lookupRequest?.abort();
  const request = new AbortController();
  lookupRequest = request;
  state.security = null;
  state.lookupBusy = true;
  message(byId("security"), "正在查询东方财富…");
  updateControls();
  try {
    const lookupUrl = "/api/local/security?ticker=" + encodeURIComponent(ticker);
    const company = await api(lookupUrl, {signal: request.signal});
    if (request.signal.aborted || tickerInput.value.trim() !== ticker) return;
    state.security = company;
    tickerInput.value = company.ticker;
    const exchange = {SSE: "上交所", SZSE: "深交所", BSE: "北交所"}[company.exchange];
    message(byId("security"), "✓ " + company.company + " · " + (exchange || company.exchange) + "已核验", "ok");
  } catch (error) {
    if (!request.signal.aborted && tickerInput.value.trim() === ticker) {
      message(byId("security"), error.message, "error");
    }
  } finally {
    if (lookupRequest === request) {
      lookupRequest = null;
      state.lookupBusy = false;
      updateControls();
    }
  }
}

byId("lookup").addEventListener("click", lookup);
byId("research-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (byId("submit-run").disabled) return;
  state.creating = true;
  message(researchFeedback, "正在检查模型连接并提交任务…");
  updateControls();
  try {
    const expected = rerunModel() || state.settings.model_name;
    const result = await api("/api/runs", {method: "POST", data: {
      pipeline_type: state.rerun?.pipeline || "research",
      ticker: state.security.ticker,
      language: byId("language").value,
      expected_model: expected,
      ...(state.rerun?.artifact ? {source_artifact_id: state.rerun.artifact} : {}),
      ...(!state.rerun?.pipeline || state.rerun.pipeline === "research" ? {research_requirements: {
        valuation: valuationScenario(),
        detail: byId("detail").value,
        focus: [...document.querySelectorAll(".focus input:checked")].map(({value}) => value),
        question: byId("question").value.trim(),
        value_investing_review: byId("value-investing-review")?.checked ?? true,
      }} : {}),
    }});
    state.rerun = null;
    message(byId("rerun-note"), "");
    message(researchFeedback, "");
    await attachRun(result.run_id);
    showView("research");
    byId("execution-title").focus();
    loadHistory({refreshRecent: true});
  } catch (error) {
    message(researchFeedback, error.message, "error");
    refreshStatus().catch(showDisconnect);
  } finally {
    state.creating = false;
    updateControls();
  }
});

function formatElapsed() {
  if (!state.run) return;
  const elapsed = Math.max(0, Math.floor(state.run.duration_s ?? (
    (Date.parse(state.run.completed_at || new Date()) - Date.parse(state.run.created_at)) / 1000
  )));
  const minutes = Math.floor(elapsed / 60);
  byId("elapsed").textContent = Number.isFinite(elapsed) ? `已用 ${minutes} 分 ${elapsed % 60} 秒` : "";
}

function renderRun() {
  const current = state.run;
  if (!current) return;
  byId("execution").hidden = false;
  byId("run-content").hidden = false;
  byId("run-ticker").textContent = current.ticker;
  const warnings = runWarnings(current);
  badge(byId("run-status"), ...labelRun(current.status, warnings.length > 0));
  byId("cancel").hidden = !activeStatus(current.status);
  byId("cancel").disabled = state.stopping || !state.connected;
  const path = current.artifacts?.find(({file_path}) => file_path?.startsWith("/api/artifacts/"))?.file_path;
  byId("completed-report").hidden = !path;
  if (path) byId("completed-report").href = reportUrl(path.slice("/api/artifacts/".length));
  const failure = current.error === "interrupted by server restart" ? "任务因服务重启而中断。" : current.error;
  message(byId("run-message"), failure, "error");
  warningList(byId("run-warnings"), warnings);
  const timeline = Array.from(state.stageMap.values()).sort((a, b) => a.step - b.step);
  byId("timeline").replaceChildren(...timeline.map((stage) => {
    const row = element("li");
    const title = element("strong", stages[stage.name] || stage.name);
    const sub = stage.duration_s == null ? "" : ` · ${stage.duration_s} 秒`;
    const marker = element("span", undefined, "status");
    const stageLabel = stage.done ? (stage.degraded ? "带缺失" : "完成")
      : !activeStatus(current.status) ? "中断" : stage.attempt ? `重试 ${stage.attempt}` : "进行中";
    const tone = stage.done && !stage.degraded ? "ok"
      : stage.degraded || stage.attempt ? "warn" : "live";
    badge(marker, stageLabel + sub, tone);
    row.append(title, marker);
    if (stage.error) row.append(element("span", stageReason(stage.error), "help"));
    return row;
  }));
  formatElapsed();
  updateControls();
  updateDiagnostic();
}

async function syncTerminal(id, source) {
  if (state.terminalSync === id) return;
  state.terminalSync = id;
  try {
    const result = await api(`/api/runs/${encodeURIComponent(id)}`);
    if (state.run?.run_id !== id) return;
    state.run = result;
    if (!activeStatus(result.status)) {
      source.close();
      if (state.health?.active_run === id) state.health.active_run = null;
      loadHistory({refreshRecent: true});
      refreshStatus().catch(showDisconnect);
    }
    renderRun();
  } catch (error) {
    message(byId("run-message"), error.message, "warn");
  } finally {
    if (state.terminalSync === id) state.terminalSync = null;
  }
}

async function attachRun(id) {
  const request = ++state.runRequest;
  const detail = await api(`/api/runs/${encodeURIComponent(id)}`);
  if (request !== state.runRequest) return;
  state.source?.close();
  state.run = detail;
  state.stageMap.clear();
  renderRun();
  const source = new EventSource(`/api/runs/${encodeURIComponent(id)}/events`);
  state.source = source;
  for (const type of ["run.started", "step.started", "step.retry", "step.completed", "run.completed", "run.failed", "run.cancelled"]) {
    source.addEventListener(type, (event) => {
      if (state.source !== source) return;
      const payload = JSON.parse(event.data);
      if (type === "run.started" && state.run.status === "created") state.run.status = "running";
      if (type.startsWith("step.")) {
        const previous = state.stageMap.get(payload.step);
        state.stageMap.set(payload.step, {
          ...previous, ...payload, error: payload.error || "",
          done: type === "step.completed",
        });
      }
      if (["run.completed", "run.failed", "run.cancelled"].includes(type)) syncTerminal(id, source);
      else renderRun();
    });
  }
  source.onopen = () => {
    if (activeStatus(state.run?.status)) message(byId("run-message"), "");
  };
  source.onerror = () => {
    if (state.source === source && activeStatus(state.run?.status)) {
      message(byId("run-message"), "进度连接暂时中断，正在重连。", "warn");
      syncTerminal(id, source);
    } else source.close();
  };
}

byId("cancel").addEventListener("click", async () => {
  if (!window.confirm("确认取消当前分析？已发出的模型请求可能已经计费。")) return;
  try {
    const id = state.run.run_id;
    await api(`/api/runs/${encodeURIComponent(id)}/cancel`, {method: "POST"});
    if (state.source) syncTerminal(id, state.source);
  } catch (error) {
    message(byId("run-message"), error.message, "error");
  }
});

byId("stop").addEventListener("click", async () => {
  let confirmed = Boolean(state.health?.active_run || activeStatus(state.run?.status));
  let question = confirmed ? "仍有分析正在运行。确认取消任务并停止本机服务？" : "确认停止本机服务？";
  if (!window.confirm(question)) return;
  try {
    try {
      await api("/api/local/stop", {method: "POST", data: {confirm_active: confirmed}});
    } catch (error) {
      if (error.status !== 409) throw error;
      question = "有分析任务刚刚启动。确认取消任务并停止本机服务？";
      if (!window.confirm(question)) return;
      confirmed = true;
      await api("/api/local/stop", {method: "POST", data: {confirm_active: confirmed}});
    }
    state.stopping = true;
    settingsDrawer.close();
    state.source?.close();
    badge(byId("web-state"), "服务正在停止", "warn");
    badge(byId("engine-state"), "服务正在停止", "warn");
    message(byId("connection"), "服务正在停止。再次使用时请双击启动脚本。");
    updateControls();
    const waitForExit = setInterval(async () => {
      try {
        await api("/health");
      } catch {
        clearInterval(waitForExit);
        badge(byId("web-state"), "服务已停止", "neutral");
        badge(byId("engine-state"), "服务已停止", "neutral");
        message(byId("connection"), "服务已停止。再次使用时请双击启动脚本。");
      }
    }, 1500);
    setTimeout(() => clearInterval(waitForExit), 15000);
  } catch (error) {
    message(byId("connection"), error.message, "error");
  }
});

function rerun(row) {
  showView("research");
  byId("ticker").value = row.ticker;
  state.security = null;
  state.rerun = row;
  byId("language").value = row.language || "zh";
  byId("detail").value = row.requirements?.detail || "standard";
  byId("question").value = row.requirements?.question || "";
  for (const input of rates) {
    const rate = row.requirements?.valuation?.[input.dataset.rate];
    input.value = Number.isFinite(rate) ? (100 * rate).toFixed(2) : "";
  }
  byId("scenario").open = Boolean(valuationScenario());
  byId("question-options").open = Boolean(byId("question").value);
  researchOptions.open = false;
  for (const checkbox of document.querySelectorAll(".focus input")) {
    checkbox.checked = row.requirements?.focus?.includes(checkbox.value) || false;
  }
  if (byId("value-investing-review")) {
    byId("value-investing-review").checked = row.requirements?.value_investing_review ?? true;
  }
  updateResearchOptions();
  const wanted = rerunModel();
  if (retiredDeepSeek(modelId(row.model))) {
    if (retiredDeepSeek(state.settings?.model_name)) openSettings();
    message(byId("rerun-note"), "已填入原研究设置。原 DeepSeek 模型已停用，重新分析将使用当前配置的模型。", "warn");
  } else if (wanted && wanted !== state.settings?.model_name) {
    if ([...byId("provider").options].some(({value}) => value === row.model.provider)) {
      byId("provider").value = row.model.provider;
      setProviderFields(row.model.model);
      state.modelDirty = true;
    }
    openSettings();
    message(byId("rerun-note"), `请先保存原模型 ${wanted}，再开始新任务。`, "warn");
  } else {
    message(byId("rerun-note"), wanted
      ? "已填入原研究设置。重新分析会创建新记录。"
      : "原模型未记录，将使用当前模型。缺少的研究设置采用页面默认值。", "warn");
  }
  byId("research-title").scrollIntoView({block: "center"});
  lookup();
}

async function deleteHistory(row, kind, button) {
  const id = kind === "run" ? row.id : row.artifact;
  const label = kind === "legacy" ? "旧导出及其配套报告文件"
    : kind === "run" ? "任务、进度记录及其关联报告" : "已保存的报告";
  if (!window.confirm(`永久删除 ${row.ticker || ""} 的${label}？`)) return;
  button.disabled = true;
  try {
    const result = await api(`/api/local/history/${kind}/${encodeURIComponent(id)}`, {method: "DELETE"});
    if (kind === "run" && state.run?.run_id === id) {
      state.runRequest++;
      state.source?.close();
      state.source = null;
      state.run = null;
      state.stageMap.clear();
      byId("execution").hidden = true;
      updateDiagnostic();
      updateControls();
    }
    if ((kind === "run" && state.rerun?.id === id)
        || (row.artifact && state.rerun?.artifact === row.artifact)) {
      state.rerun = null;
      message(byId("rerun-note"), "");
    }
    await loadHistory({backfill: true, refreshRecent: true});
    message(byId("history-message"), result.files_deleted
      ? `已删除历史记录及 ${result.files_deleted} 个相关文件。` : "已删除历史记录。", "ok");
  } catch (error) {
    message(byId("history-message"), error.message, "error");
  } finally {
    button.disabled = false;
  }
}

function historyRow(row, legacy = false) {
  const tr = element("tr");
  const status = element("span", undefined, "status");
  const warnings = runWarnings(row);
  const failed = warnings.length > 0;
  if (legacy) badge(status, "旧导出", failed ? "warn" : "neutral");
  else if (!row.status) badge(status, failed ? "已存报告 · 有说明" : "已存报告", failed ? "warn" : "neutral");
  else badge(status, ...labelRun(row.status, failed));
  const stateCell = element("td");
  stateCell.append(status);
  if (failed || row.error) {
    const detail = element("details");
    const list = element("ul", undefined, "warnings");
    warningList(list, [...warnings, row.error === "interrupted by server restart" ? "任务因服务重启而中断。" : row.error]);
    detail.append(element("summary", "查看原因"), list);
    stateCell.append(detail);
  }
  const actions = element("td", undefined, "actions");
  const more = element("details", undefined, "history-actions");
  const buttons = element("div");
  more.append(element("summary", "更多"), buttons);
  if (row.artifact || legacy) {
    const link = element("a", "打开报告");
    link.href = legacy ? "/workspace/report?legacy=1" : reportUrl(row.artifact);
    actions.append(link);
    if (!legacy && isAShareReport(row.ticker) && row.pipeline === "research") {
      const add = element("button", "加入对比", "button quiet");
      add.type = "button";
      add.addEventListener("click", () => compare.addReport(row));
      actions.append(add);
    }
  }
  if (!legacy && row.ticker && (row.pipeline === "research" || row.id)) {
    const repeat = element("button", "重用设置", "button quiet");
    repeat.type = "button";
    repeat.addEventListener("click", () => rerun(row));
    buttons.append(repeat);
  }
  if (row.id) {
    const inspect = element("button", "任务详情", "button quiet");
    inspect.type = "button";
    inspect.addEventListener("click", async () => {
      try {
        await attachRun(row.id);
        showView("research");
        byId("execution-title").focus();
      } catch (error) {
        message(byId("history-message"), error.message, "error");
      }
    });
    buttons.append(inspect);
  }
  if (!activeStatus(row.status) && (row.id || row.artifact)) {
    const remove = element("button", "删除", "button quiet danger");
    remove.type = "button";
    const kind = legacy ? "legacy" : row.id ? "run" : "report";
    remove.addEventListener("click", () => deleteHistory(row, kind, remove));
    buttons.append(remove);
  }
  if (buttons.childElementCount) actions.append(more);
  const security = element("td", row.company || row.ticker || "—");
  if (row.company && row.ticker) security.append(element("small", row.ticker, "stock-code"));
  tr.append(security, element("td", displayTime(row.time)),
    element("td", modelId(row.model) || "未记录"), stateCell, actions);
  return tr;
}

function historyRecords(data) {
  return [...data.runs, ...data.reports].sort((a, b) => Date.parse(b.time) - Date.parse(a.time));
}

function renderRecent(rows) {
  compare.suggest(rows);
  const records = new Map();
  for (const row of rows) {
    if (isAShareReport(row.ticker) && !records.has(row.ticker)) records.set(row.ticker, row);
  }
  const latest = Array.from(records.values()).slice(0, 3);
  byId("sidebar-recent").hidden = !latest.length;
  byId("recent-history").replaceChildren(...latest.map((row) => {
    const item = element("li");
    const control = element(row.artifact ? "a" : "button", undefined, "recent-entry");
    if (row.artifact) control.href = reportUrl(row.artifact);
    else {
      control.type = "button";
      control.addEventListener("click", async () => {
        try {
          await attachRun(row.id);
          showView("research");
          byId("execution-title").focus();
        } catch (error) {
          message(byId("connection"), error.message, "error");
        }
      });
    }
    const [status, tone] = labelRun(row.status || "completed");
    control.title = `${row.company || row.ticker} · ${status}`;
    control.dataset.tone = tone;
    control.append(element("span", row.company || row.ticker));
    if (row.company) control.append(element("span", row.ticker, "stock-code"));
    item.append(control);
    return item;
  }));
}

async function loadHistory({backfill = false, refreshRecent = false} = {}) {
  const request = ++state.historyRequest;
  try {
    const data = await api(`/api/local/history?page=${state.page}&ticker=${encodeURIComponent(state.filter)}`);
    if (request !== state.historyRequest) return;
    const rows = historyRecords(data);
    if (backfill && !rows.length && state.page > 1) {
      state.page--;
      return loadHistory({refreshRecent});
    }
    const visible = rows.map((row) => historyRow(row));
    if (data.legacy && state.page === 1) visible.push(historyRow(data.legacy, true));
    byId("history-rows").replaceChildren(...visible);
    byId("pagination").hidden = !data.more && state.page === 1;
    byId("prev-page").disabled = state.page === 1;
    byId("next-page").disabled = !data.more;
    byId("page-number").textContent = `第 ${state.page} 页`;
    message(byId("history-message"), data.legacy_error || (!visible.length ? "当前筛选没有研究记录。" : ""), data.legacy_error ? "warn" : "neutral");
    if (!state.filter && state.page === 1) {
      renderRecent(rows);
    } else if (refreshRecent) {
      const latest = await api("/api/local/history").catch(() => null);
      if (latest && request === state.historyRequest) renderRecent(historyRecords(latest));
    }
  } catch (error) {
    if (request !== state.historyRequest) return;
    byId("history-rows").replaceChildren();
    byId("pagination").hidden = true;
    message(byId("history-message"), error.message, "error");
  }
}
byId("history-filter").addEventListener("submit", (event) => {
  event.preventDefault();
  state.filter = byId("history-ticker").value.trim();
  state.page = 1;
  loadHistory();
});
for (const [id, delta] of [["prev-page", -1], ["next-page", 1]]) {
  byId(id).addEventListener("click", () => {
    state.page += delta;
    loadHistory();
  });
}

function updateDiagnostic() {
  const health = state.health;
  const run = state.run;
  byId("diagnostic").textContent = [
    `网页服务：${state.connected ? "已连接" : "未连接"}`,
    `数据引擎：${health?.data_engine || "未知"}`,
    `模型状态：${health?.model_configured ? "已配置" : "未配置"}`,
    `任务 ID：${run?.run_id || "无"}`,
    `任务状态：${run?.status || "无"}`,
    `最近阶段：${stages[[...state.stageMap.values()].at(-1)?.name] || "无"}`,
    `报告提示：${run ? runWarnings(run).length : 0}`,
  ].join("\n");
}
byId("copy-diagnostic").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(byId("diagnostic").textContent);
    byId("copy-status").textContent = "已复制";
  } catch {
    byId("copy-status").textContent = "浏览器未授予剪贴板权限，可选中上方文字复制。";
  }
});

function showDisconnect(error) {
  if (state.stopping) return;
  state.connected = false;
  badge(byId("web-state"), "服务未连接", "error");
  badge(byId("engine-state"), "服务未连接", "error");
  message(byId("connection"), error.status === 401 ? error.message
    : "暂时无法连接本机服务。若已关闭启动窗口，请重新双击启动脚本。", "warn");
  updateControls();
  updateDiagnostic();
}

async function refreshStatus() {
  if (state.stopping) return;
  const health = await api("/api/local/status");
  state.connected = true;
  state.health = health;
  badge(byId("web-state"), "网页服务 · 已连接", "ok");
  badge(byId("engine-state"), ...({
    ready: ["引擎就绪", "ok"], starting: ["引擎正在启动", "live"],
    unavailable: ["引擎不可用", "error"],
  }[health.data_engine] || ["引擎状态未知", "neutral"]));
  const retired = retiredDeepSeek(state.settings?.model_name);
  const modelLabel = retired ? "模型 · 待更新" : !health.model_configured ? "模型 · 待配置"
    : health.model_ready ? "模型 · 已配置" : "模型 · 已配置，尚未就绪";
  badge(byId("model-state"), modelLabel, health.model_ready && !retired ? "ok" : "warn");
  byId("stop").hidden = !health.managed;
  message(byId("connection"), "");
  updateControls();
  updateDiagnostic();
  if (health.active_run && !state.findingRun && !state.creating && !activeStatus(state.run?.status)) {
    state.findingRun = true;
    try {
      await attachRun(health.active_run);
    } finally {
      state.findingRun = false;
    }
  }
}

async function start() {
  try {
    await authenticate();
    const settings = await api("/api/settings");
    showSettings(settings);
    updateResearchOptions();
    await refreshStatus();
    byId("workspace-content").hidden = false;
    const params = new URLSearchParams(location.search);
    if (params.get("view") === "compare") {
      openCompare();
      const ticker = params.get("ticker");
      if (isAShareReport(ticker) && params.get("id")) compare.addReport({ticker, artifact: params.get("id")});
    } else if (params.get("view") === "history") showView("history");
    if (settings.startup_error) message(modelFeedback, "已有模型配置无法加载，请检查服务商与模型 ID 后重新保存。", "warn");
    loadHistory();
    setInterval(() => refreshStatus().catch(showDisconnect), 2500);
    setInterval(formatElapsed, 1000);
  } catch (error) {
    showDisconnect(error);
  }
}
start();
