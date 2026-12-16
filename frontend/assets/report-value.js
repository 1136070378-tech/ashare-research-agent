/* Renderer for AI Berkshire 4-master value investing & quick veto review card. */

import {element} from "./shared.js?v=3";

const VERDICT_META = {
  pass: {label: "通过", tone: "ok"},
  grey_zone: {label: "灰色地带", tone: "warn"},
  reject: {label: "不通过", tone: "error"},
};

const QUALITY_STATUS = {
  pass: ["通过", "ok"],
  exempt: ["豁免通过", "ok"],
  fail: ["未通过", "error"],
  not_applicable: ["不适用", "neutral"],
  insufficient_data: ["数据不足", "warn"],
};

const VETO_STATUS = {
  clear: ["未触发", "ok"],
  warning: ["警示", "warn"],
  triggered: ["触发否决", "error"],
  unverified: ["未核验", "neutral"],
  not_applicable: ["不适用", "neutral"],
};

function stars(score) {
  const n = Math.max(0, Math.min(5, Math.round(Number(score) || 0)));
  return "★".repeat(n) + "☆".repeat(5 - n);
}

function pill(text, tone) {
  const span = element("span", text, "status value-pill");
  span.dataset.tone = tone;
  return span;
}

function evidenceTags(ids, registry) {
  if (!Array.isArray(ids) || !ids.length || !registry) return null;
  const wrap = element("div", undefined, "value-evidence-tags");
  let count = 0;
  for (const id of ids) {
    const item = registry[id];
    if (!item) continue;
    const rawVal = String(item.value || "");
    const shortVal = rawVal.length > 52 ? `${rawVal.slice(0, 51)}…` : rawVal;
    const tag = element("span", `${item.label}：${shortVal}`, "value-evidence-chip");
    const tip = [`${item.label}：${rawVal}`, item.period || "", item.source ? `来源：${item.source}` : ""].filter(Boolean).join("｜");
    if (tip) tag.title = tip;
    wrap.append(tag);
    count++;
  }
  return count ? wrap : null;
}

function buildMasterCards(perspectives, registry) {
  if (!Array.isArray(perspectives) || !perspectives.length) return null;
  const grid = element("div", undefined, "value-master-grid");
  for (const p of perspectives) {
    const card = element("article", undefined, "value-master-card");
    const head = element("div", undefined, "value-master-head");
    const titleBox = element("div");
    titleBox.append(element("strong", p.master_name || p.role));
    if (p.dimension) titleBox.append(element("span", ` · ${p.dimension}`, "muted"));
    const vm = VERDICT_META[p.verdict] || {label: "未知", tone: "neutral"};
    const right = element("div", undefined, "value-master-badges");
    right.append(element("span", `${stars(p.score)} ${p.score}/5`, "value-stars"), pill(vm.label, vm.tone));
    head.append(titleBox, right);
    card.append(head);

    if (p.core_judgment) card.append(element("p", p.core_judgment, "value-master-judgment"));
    if (p.moat_or_trend) card.append(element("p", `趋势判断：${p.moat_or_trend}`, "help"));

    if (Array.isArray(p.key_points) && p.key_points.length) {
      const ul = element("ul", undefined, "value-point-list");
      for (const pt of p.key_points) {
        const li = element("li");
        li.append(element("span", pt.text));
        const tags = evidenceTags(pt.evidence_ids, registry);
        if (tags) li.append(tags);
        ul.append(li);
      }
      card.append(ul);
    }

    if (Array.isArray(p.counterpoints) && p.counterpoints.length) {
      card.append(element("p", "反方与隐患", "value-subhead"));
      const ul = element("ul", undefined, "value-point-list value-counter-list");
      for (const cp of p.counterpoints) {
        const li = element("li");
        li.append(element("span", cp.text));
        const tags = evidenceTags(cp.evidence_ids, registry);
        if (tags) li.append(tags);
        ul.append(li);
      }
      card.append(ul);
    }

    if (p.master_question) {
      card.append(element("p", `核心追问：${p.master_question}`, "value-question"));
    }
    if (Array.isArray(p.data_gaps) && p.data_gaps.length) {
      card.append(element("p", `资料缺口：${p.data_gaps.join("；")}`, "help"));
    }
    grid.append(card);
  }
  return grid;
}

function buildQualityTable(screen) {
  if (!screen || !Array.isArray(screen.rules) || !screen.rules.length) return null;
  const wrap = element("div", undefined, "value-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const col of ["去劣指标", "参考门槛", "实测值", "判定", "说明"]) {
    const th = element("th", col);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  for (const r of screen.rules) {
    const tr = element("tr");
    const [stLabel, stTone] = QUALITY_STATUS[r.status] || [r.status, "neutral"];
    const statusCell = element("td");
    statusCell.append(pill(stLabel, stTone));
    const noteText = [r.exemption_applied, r.note].filter(Boolean).join("；");
    tr.append(
      element("td", r.name),
      element("td", r.threshold),
      element("td", r.value_display),
      statusCell,
      element("td", noteText || "—"),
    );
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

function buildVetoTable(items) {
  if (!Array.isArray(items) || !items.length) return null;
  const wrap = element("div", undefined, "value-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const col of ["红线项目", "状态", "核查依据"]) {
    const th = element("th", col);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  for (const item of items) {
    const tr = element("tr", undefined, item.status === "triggered" ? "value-veto-triggered" : undefined);
    const [label, tone] = VETO_STATUS[item.status] || [item.status, "neutral"];
    const stCell = element("td");
    stCell.append(pill(label + (item.deterministic_locked ? " · 硬规则" : ""), tone));
    tr.append(element("td", item.label), stCell, element("td", item.evidence || "—"));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

function buildGatesTable(gates) {
  if (!Array.isArray(gates) || !gates.length) return null;
  const wrap = element("div", undefined, "value-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const col of ["买入前关卡", "评分", "核心判断"]) {
    const th = element("th", col);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  for (const g of gates) {
    const tr = element("tr");
    tr.append(
      element("td", g.name),
      element("td", `${stars(g.score)} ${g.score}/5`, "value-stars"),
      element("td", g.judgment),
    );
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

function buildInversionTable(risks) {
  if (!Array.isArray(risks) || !risks.length) return null;
  const wrap = element("div", undefined, "value-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const col of ["失败路径（逆向检验）", "发生概率", "冲击程度"]) {
    const th = element("th", col);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  for (const r of risks) {
    const tr = element("tr");
    tr.append(element("td", r.failure_path), element("td", r.likelihood), element("td", r.impact));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

function buildStanceTable(stances) {
  if (!Array.isArray(stances) || !stances.length) return null;
  const wrap = element("div", undefined, "value-table-wrap");
  const table = element("table");
  const thead = element("thead");
  const hrow = element("tr");
  for (const col of ["投资者风格", "纪律动作", "触发 / 观察条件"]) {
    const th = element("th", col);
    th.scope = "col";
    hrow.append(th);
  }
  thead.append(hrow);
  const tbody = element("tbody");
  for (const s of stances) {
    const tr = element("tr");
    const cond = [s.condition, s.valuation_reference].filter(Boolean).join(" ");
    tr.append(element("td", s.label), element("td", s.action), element("td", cond));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}

export function renderValueInvestingReview(section, container, review) {
  if (!review || typeof review !== "object" || Array.isArray(review) || !Object.keys(review).length) return;
  section.hidden = false;

  const frag = document.createDocumentFragment();
  const registry = review.evidence_registry || {};

  // 1. Verdict Banner
  const banner = element("div", undefined, "value-verdict-banner");
  const vm = review.overall_verdict
    ? (VERDICT_META[review.overall_verdict] || {label: review.overall_verdict, tone: "neutral"})
    : {label: "仅完成确定性初筛", tone: "warn"};
  const topRow = element("div", undefined, "value-banner-top");
  topRow.append(pill(vm.label, vm.tone));
  if (Number.isFinite(review.composite_score) && review.composite_denominator > 0) {
    topRow.append(
      element(
        "span",
        `综合评分 ${review.composite_score.toFixed(1)} / 5（${review.composite_denominator}/${review.masters_total || 4} 视角）`,
        "value-composite",
      ),
    );
  }
  if (review.info_richness_grade) {
    const finGap = Array.isArray(review.info_richness_reasons)
      && review.info_richness_reasons.some((r) => String(r).includes("不含银行/保险专项指标"));
    const gradeLabel = finGap
      ? `资料覆盖度 ${review.info_richness_grade} 级（不含金融专项指标）`
      : `信息丰富度 ${review.info_richness_grade} 级`;
    topRow.append(pill(gradeLabel, (review.info_richness_grade === "C" || finGap) ? "warn" : "neutral"));
  }
  banner.append(topRow);
  if (review.enforced_verdict_label) {
    banner.append(element("p", review.enforced_verdict_label, "value-verdict-label"));
  }
  if (review.one_line_verdict) {
    banner.append(element("p", review.one_line_verdict, "value-one-liner"));
  }
  if (Array.isArray(review.verdict_override_reasons) && review.verdict_override_reasons.length) {
    for (const reason of review.verdict_override_reasons) {
      banner.append(element("p", `规则复核：${reason}`, "help"));
    }
  }
  if (review.canonical_divergence_note) {
    banner.append(element("p", review.canonical_divergence_note, "value-divergence-note"));
  }
  frag.append(banner);

  // 2. Decimal Rigor Strip
  const rigor = review.decimal_rigor;
  if (rigor) {
    const items = [
      rigor.pe_ttm ? `PE ${rigor.pe_ttm}` : "",
      rigor.earnings_yield_pct ? `盈利收益率 ${rigor.earnings_yield_pct}` : "",
      rigor.pb_mrq ? `PB ${rigor.pb_mrq}` : "",
      rigor.roe_pct ? `ROE ${rigor.roe_pct}` : "",
      rigor.fcf_yield_pct ? `FCF Yield ${rigor.fcf_yield_pct}` : "",
      rigor.dividend_yield_pct ? `股息率 ${rigor.dividend_yield_pct}` : "",
    ].filter(Boolean);
    const rigorLine = [
      rigor.market_cap_note,
      items.length ? `估值与财务指标：${items.join(" · ")}` : "",
    ].filter(Boolean).join(" ｜ ");
    if (rigorLine) frag.append(element("p", rigorLine, "help"));
  }

  // 3. 4-Master Parallel Perspectives
  const cards = buildMasterCards(review.perspectives, registry);
  if (cards) {
    frag.append(element("h3", "四大师独立视角"), cards);
  }

  // 4. Core Tensions & Contradictions
  if (Array.isArray(review.key_tensions) && review.key_tensions.length) {
    frag.append(element("h3", "多视角核心分歧与张力"));
    const ul = element("ul", undefined, "value-tensions");
    for (const t of review.key_tensions) {
      const li = element("li");
      li.append(
        element("strong", `${t.topic}：`),
        element("span", `${t.sides} → ${t.implication}`),
      );
      ul.append(li);
    }
    frag.append(ul);
  }

  // 5. 8-Item Quick Veto Checklist
  const vetoTable = buildVetoTable(review.veto_checklist);
  if (vetoTable) {
    frag.append(
      element("h3", "快速否决清单（8 条一票否决红线）"),
      vetoTable,
    );
  }

  // 6. 7-Rule Quality Screen
  const qTable = buildQualityTable(review.quality_screen);
  if (qTable) {
    frag.append(element("h3", "去劣筛选（7 条硬指标与豁免规则）"));
    if (review.quality_screen?.summary) {
      frag.append(element("p", review.quality_screen.summary, "help"));
    }
    frag.append(qTable);
  }

  // 7. 6-Gate Buffett Checklist
  const gTable = buildGatesTable(review.six_gates);
  if (gTable) {
    frag.append(element("h3", "买入前六关 Checklist"), gTable);
  }

  // 8. Munger Inversion Risks
  const invTable = buildInversionTable(review.inversion_risks);
  if (invTable) {
    frag.append(element("h3", "芒格式逆向检验（失败路径）"), invTable);
  }

  // 9. 5-Sentence Mirror Test
  const mirror = review.mirror_test;
  if (mirror && Array.isArray(mirror.statements) && mirror.statements.length) {
    const box = element("div", undefined, "value-mirror-box");
    const mHead = element("div", undefined, "value-mirror-head");
    mHead.append(
      element("strong", "镜子测试（五句话检验）"),
      pill(mirror.passed ? "通过镜子测试" : "未通过镜子测试", mirror.passed ? "ok" : "warn"),
    );
    box.append(mHead);
    const ol = element("ol", undefined, "value-mirror-list");
    for (const st of mirror.statements) {
      const li = element("li");
      li.append(
        element("strong", `${st.prompt_label}（${st.satisfied ? "✓" : "✗"}）：`),
        element("span", st.statement),
      );
      ol.append(li);
    }
    box.append(ol);
    if (mirror.summary) box.append(element("p", mirror.summary, "help"));
    frag.append(box);
  }

  // 10. Risk-Profile Stance Guidance
  const stTable = buildStanceTable(review.stance_guidance);
  if (stTable) {
    frag.append(element("h3", "分层决策纪律建议"), stTable);
  }

  // 11. Info Richness vs Business Certainty & Warnings
  const footerNotes = [];
  if (review.ai_vs_business_certainty_note) {
    footerNotes.push(`AI 置信度 vs 商业确定性：${review.ai_vs_business_certainty_note}`);
  }
  if (Array.isArray(review.info_richness_reasons) && review.info_richness_reasons.length) {
    footerNotes.push(`信息丰富度依据（${review.info_richness_grade} 级）：${review.info_richness_reasons.join("；")}`);
  }
  for (const w of review.warnings || []) {
    if (w && !footerNotes.includes(w)) footerNotes.push(w);
  }
  if (footerNotes.length) {
    const ul = element("ul", undefined, "backtest-notes");
    for (const note of footerNotes) ul.append(element("li", note));
    frag.append(ul);
  }

  container.replaceChildren(frag);
}
