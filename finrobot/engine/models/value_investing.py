"""Typed domain models for the AI Berkshire value-investing analysis layer.

Adapted in methodology from xbtlin/ai-berkshire (MIT License):
- 7-rule quality screen with 3 exemptions
- 4-master parallel research perspectives (Duan Yongping, Buffett, Munger, Li Lu)
- 6-gate Buffett checklist, 8-item Quick Veto red lines, and 5-sentence Mirror Test
- Evidence-ID grounded narrative to avoid unverified numeric drift in artifacts.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

InfoRichnessGrade = Literal["A", "B", "C"]
ValueVerdict = Literal["pass", "grey_zone", "reject"]
ReviewStatus = Literal["complete", "partial", "unavailable"]
QualityRuleStatus = Literal["pass", "fail", "exempt", "not_applicable", "insufficient_data"]
VetoStatus = Literal["clear", "warning", "triggered", "unverified", "not_applicable"]
MasterRole = Literal["dyp_business", "buffett_financial", "munger_inversion", "lilu_risk"]

QualityRuleId = Literal[
    "R1_ROE",
    "R2_FCF_5Y",
    "R3_INTEREST_COV",
    "R4_GROSS_MARGIN",
    "R5_OCF_NI",
    "R6_NET_MARGIN",
    "R7_DILUTION",
]
VetoRuleId = Literal[
    "V1_BUSINESS_UNCLEAR",
    "V2_NEG_FCF_3Y",
    "V3_INTEGRITY_GOVERNANCE",
    "V4_MOAT_EROSION",
    "V5_GREATER_FOOL",
    "V6_SOLVENCY_RUIN",
    "V7_FOMO_HERDING",
    "V8_MIRROR_200_CHARS",
]
ChecklistGateId = Literal[
    "G1_CIRCLE",
    "G2_BUSINESS",
    "G3_MOAT",
    "G4_MANAGEMENT",
    "G5_MARGIN_OF_SAFETY",
    "G6_DISCIPLINE",
]
MirrorStatementId = Literal[
    "M1_BUSINESS",
    "M2_MOAT",
    "M3_MANAGEMENT",
    "M4_VALUATION",
    "M5_DOWNSIDE",
]
StanceProfileId = Literal["aggressive", "balanced", "conservative"]


class ValueYear(BaseModel):
    """Nullable, provenance-aware annual financial record for quality & veto checks.

    Unlike ``HistoricalMetrics`` (which coerces missing lines to 0.0 for DCF
    seeding), every field stays ``None`` when absent so screening never fabricates
    negative FCF or zero dilution from missing rows.
    """

    fiscal_date: date
    available_at: date | None = None
    revenue: Decimal | None = None
    gross_profit: Decimal | None = None
    gross_margin: Decimal | None = None
    net_income_parent: Decimal | None = None
    net_margin: Decimal | None = None
    return_on_equity: Decimal | None = None
    equity_parent: Decimal | None = None
    operating_cash_flow: Decimal | None = None
    capital_expenditure: Decimal | None = None
    ebit: Decimal | None = None
    interest_expense_gross: Decimal | None = None
    total_debt: Decimal | None = None
    total_cash: Decimal | None = None
    shares_dated: Decimal | None = None
    currency: str = "CNY"
    source: str = ""


class EvidenceItem(BaseModel):
    """Single frozen, deterministic fact registered for citation by committee agents."""

    id: str
    label: str
    value: str
    period: str = ""
    source: str = ""


class EvidenceStatement(BaseModel):
    """Qualitative claim anchored to verified evidence IDs (no self-authored numbers)."""

    text: str = Field(min_length=1, max_length=600)
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class DecimalRigorCheck(BaseModel):
    """Exact Decimal verification record (inspired by ai-berkshire financial_rigor)."""

    market_cap_status: Literal["pass", "warning", "fail", "unavailable"] = "unavailable"
    market_cap_deviation_pct: str | None = None
    market_cap_note: str = ""
    pe_ttm: str | None = None
    earnings_yield_pct: str | None = None
    pb_mrq: str | None = None
    roe_pct: str | None = None
    fcf_yield_pct: str | None = None
    dividend_yield_pct: str | None = None
    currency: str = "CNY"


class QualityRuleResult(BaseModel):
    """Evaluation outcome for one of the 7 quality-screen hard rules."""

    rule_id: QualityRuleId
    name: str
    threshold: str
    value_display: str
    status: QualityRuleStatus
    exemption_applied: str | None = None
    valid_years: int = 0
    note: str = ""


class QualityScreenResult(BaseModel):
    """Aggregate 7-rule quality screen summary."""

    rules: list[QualityRuleResult] = Field(default_factory=list)
    passed_count: int = 0
    failed_count: int = 0
    exempt_count: int = 0
    insufficient_count: int = 0
    not_applicable_count: int = 0
    summary: str = ""


class VetoCheckItem(BaseModel):
    """Single item in the 8-rule Quick Veto red-line checklist."""

    veto_id: VetoRuleId
    label: str
    status: VetoStatus
    deterministic_locked: bool = False
    evidence: str = ""
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class ValueInvestingPrecheck(BaseModel):
    """Complete deterministic precheck fed read-only into all 4 master agents."""

    ticker: str
    company_name: str = ""
    board_name: str | None = None
    industry_kind: str = "unknown"
    info_richness_grade: InfoRichnessGrade = "B"
    info_richness_reasons: list[str] = Field(default_factory=list)
    decimal_rigor: DecimalRigorCheck
    quality_screen: QualityScreenResult
    deterministic_vetoes: dict[VetoRuleId, VetoCheckItem] = Field(default_factory=dict)
    evidence_registry: dict[str, EvidenceItem] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class MasterPerspective(BaseModel):
    """Structured analytical judgment from one of the 4 master perspectives."""

    role: MasterRole
    master_name: str
    dimension: str
    score: int = Field(ge=1, le=5)
    verdict: ValueVerdict
    core_judgment: str = Field(min_length=1, max_length=400)
    moat_or_trend: str = Field(default="", max_length=240)
    key_points: list[EvidenceStatement] = Field(default_factory=list, max_length=6)
    counterpoints: list[EvidenceStatement] = Field(default_factory=list, max_length=5)
    master_question: str = Field(default="", max_length=240)
    data_gaps: list[str] = Field(default_factory=list, max_length=5)


class MasterTension(BaseModel):
    """Explicit contradiction / debate point across master perspectives."""

    topic: str = Field(min_length=1, max_length=120)
    sides: str = Field(min_length=1, max_length=320)
    implication: str = Field(min_length=1, max_length=240)
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class InversionRisk(BaseModel):
    """Munger-style failure scenario ('how could this business die?')."""

    failure_path: str = Field(min_length=1, max_length=260)
    likelihood: Literal["高", "中", "低"]
    impact: Literal["致命", "重大", "中等"]
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class ChecklistGate(BaseModel):
    """One of Buffett's 6 pre-buy checklist gates."""

    gate_id: ChecklistGateId
    name: str
    score: int = Field(ge=1, le=5)
    judgment: str = Field(min_length=1, max_length=260)
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class MirrorTestStatement(BaseModel):
    """One of the 5 Mirror Test statements."""

    statement_id: MirrorStatementId
    prompt_label: str
    statement: str = Field(min_length=1, max_length=220)
    satisfied: bool
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class MirrorTestResult(BaseModel):
    """5-sentence Mirror Test outcome."""

    passed: bool
    summary: str = Field(default="", max_length=260)
    statements: list[MirrorTestStatement] = Field(default_factory=list, max_length=5)


class StanceAdvice(BaseModel):
    """Qualitative risk-profile posture (never introduces custom target prices)."""

    profile: StanceProfileId
    label: str
    action: str = Field(min_length=1, max_length=220)
    condition: str = Field(min_length=1, max_length=260)
    valuation_reference: str = ""


class ValueCommitteeDraft(BaseModel):
    """Typed output schema produced by the Team Lead synthesis LLM before code enforcement."""

    one_line_verdict: str = Field(min_length=1, max_length=240)
    overall_verdict: ValueVerdict
    key_tensions: list[MasterTension] = Field(default_factory=list, max_length=5)
    inversion_risks: list[InversionRisk] = Field(default_factory=list, max_length=5)
    six_gates: list[ChecklistGate] = Field(default_factory=list, max_length=6)
    veto_checklist: list[VetoCheckItem] = Field(default_factory=list, max_length=8)
    mirror_test: MirrorTestResult
    stance_guidance: list[StanceAdvice] = Field(default_factory=list, max_length=3)
    ai_vs_business_certainty_note: str = Field(min_length=1, max_length=400)


class ValueInvestingReview(BaseModel):
    """Final persisted value-investing committee review attached to equity artifacts."""

    review_status: ReviewStatus = "unavailable"
    masters_completed: int = 0
    masters_total: int = 4
    missing_roles: list[str] = Field(default_factory=list)
    overall_verdict: ValueVerdict | None = None
    enforced_verdict_label: str = ""
    verdict_override_reasons: list[str] = Field(default_factory=list)
    one_line_verdict: str = ""
    composite_score: float | None = None
    composite_denominator: int = 0
    info_richness_grade: InfoRichnessGrade = "B"
    info_richness_reasons: list[str] = Field(default_factory=list)
    ai_vs_business_certainty_note: str = ""
    canonical_divergence_note: str = ""
    decimal_rigor: DecimalRigorCheck
    quality_screen: QualityScreenResult
    perspectives: list[MasterPerspective] = Field(default_factory=list)
    key_tensions: list[MasterTension] = Field(default_factory=list)
    inversion_risks: list[InversionRisk] = Field(default_factory=list)
    six_gates: list[ChecklistGate] = Field(default_factory=list)
    veto_checklist: list[VetoCheckItem] = Field(default_factory=list)
    mirror_test: MirrorTestResult | None = None
    stance_guidance: list[StanceAdvice] = Field(default_factory=list)
    evidence_registry: dict[str, EvidenceItem] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    def to_prompt_summary(self) -> str:
        """Bounded, non-monetary deterministic summary safe for thesis & report prompts."""
        verdict_map = {"pass": "通过", "grey_zone": "灰色地带", "reject": "不通过"}
        v_text = verdict_map.get(self.overall_verdict or "", "暂不可用")
        score_text = (
            f"{self.composite_score:.1f}/5（{self.composite_denominator}/{self.masters_total} 视角）"
            if self.composite_score is not None and self.composite_denominator > 0
            else "未评分"
        )
        triggered = [v.label for v in self.veto_checklist if v.status == "triggered"]
        lines = [
            f"价值投资四大师审查（状态：{self.review_status}；信息丰富度：{self.info_richness_grade} 级；综合结论：{v_text}；综合评分：{score_text}）：",
            f"- 7 条去劣硬指标：{self.quality_screen.summary}",
        ]
        if triggered:
            lines.append(f"- 触发快速否决红线：{'；'.join(triggered)}")
        if self.one_line_verdict:
            lines.append(f"- 核心审查结论：{self.one_line_verdict}")
        if self.key_tensions:
            tensions_str = "；".join(f"{t.topic}（{t.sides}）" for t in self.key_tensions[:3])
            lines.append(f"- 视角分歧：{tensions_str}")
        if self.canonical_divergence_note:
            lines.append(f"- 与估值综合评级对照：{self.canonical_divergence_note}")
        return "\n".join(lines)
