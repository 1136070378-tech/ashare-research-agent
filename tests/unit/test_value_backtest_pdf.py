"""Deterministic regression test suite for:
1. AI Berkshire value-investing precheck, 4-master parallel committee, & enforcement
2. Causal A-share historical valuation quantile & T+1 strategy backtest
3. Artifact drift-gate isolation, contract C2/C7 safety, & pipeline step resolution
4. EastMoney pagination/no-mutation & Tencent adjustment-basis honesty
5. Frontend PDF export, print CSS, and report card wiring checks
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from finrobot.artifact.builders import build_equity_research_artifact
from finrobot.artifact.contract import enforce_artifact_contract
from finrobot.config import FinRobotSettings
from finrobot.engine.agents.value_committee import run_value_investing_committee
from finrobot.engine.compute.operators.report_drift import collect_numeric_leaves, detect_report_drift
from finrobot.engine.compute.operators.valuation_backtest import compute_valuation_backtest
from finrobot.engine.compute.operators.value_investing import (
    GATE_CATALOG,
    MIRROR_CATALOG,
    STANCE_CATALOG,
    VETO_CATALOG,
    build_value_investing_precheck,
    enforce_value_committee_review,
    sanitize_committee_prose,
)
from finrobot.engine.data.interface import DataResult, ProviderError
from finrobot.engine.data.providers.eastmoney_provider import EastMoneyProvider, parse_a_share
from finrobot.engine.data.types import DataType
from finrobot.engine.deps import FinRobotDeps
from finrobot.engine.models.a_share_governance import (
    AShareGovernance,
    AShareOwnershipSnapshot,
    GovernanceEvent,
)
from finrobot.engine.models.financial import (
    BalanceSheet,
    FinancialData,
    IncomeStatement,
    MarketData,
    ThesisResult,
    ValuationMetrics,
    ValuationSynthesis,
)
from finrobot.engine.models.valuation_backtest import (
    BacktestPriceBar,
    ValuationHistoryRow,
)
from finrobot.engine.models.value_investing import (
    ChecklistGate,
    EvidenceStatement,
    InversionRisk,
    MasterPerspective,
    MasterTension,
    MirrorTestResult,
    MirrorTestStatement,
    StanceAdvice,
    ValueCommitteeDraft,
    ValueYear,
    VetoCheckItem,
)
from finrobot.engine.pipelines.base import Pipeline, PipelineResult, PipelineStep
from finrobot.engine.pipelines.validators import (
    validate_valuation_backtest,
    validate_value_investing_review,
)
from finrobot.engine.primitives.industry import (
    AShareIndustryKind,
    classify_a_share_industry,
    is_balance_sheet_financial,
    is_bank,
)
from finrobot.research_options import ResearchRequirements

REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_financial_data(
    ticker: str = "600519.SS",
    price: float = 1500.0,
    shares: float = 1_256_000_000.0,
    trailing_1y_ret: float | None = 12.0,
) -> FinancialData:
    return FinancialData(
        ticker=ticker,
        company_name="贵州茅台",
        timestamp=datetime(2026, 4, 15, tzinfo=timezone.utc),
        reporting_currency="CNY",
        quote_currency="CNY",
        income=IncomeStatement(
            revenue=150_000_000_000.0,
            net_income=75_000_000_000.0,
            operating_income=100_000_000_000.0,
            gross_margin=0.91,
            operating_margin=0.66,
            capital_expenditure=5_000_000_000.0,
        ),
        balance=BalanceSheet(
            total_debt=0.0,
            total_cash=180_000_000_000.0,
        ),
        market=MarketData(
            current_price=price,
            market_cap=price * shares,
            shares_outstanding=shares,
            pe_ratio=25.0,
            trailing_1y_return_pct=trailing_1y_ret,
        ),
        valuation=ValuationMetrics(
            book_value_per_share=180.0,
        ),
    )


def _make_good_years(n: int = 5, *, include_dated_shares: bool = True) -> list[ValueYear]:
    out = []
    for idx in range(n):
        yr = 2020 + idx
        out.append(
            ValueYear(
                fiscal_date=date(yr, 12, 31),
                revenue=Decimal("100000000000") + Decimal(idx) * Decimal("10000000000"),
                gross_profit=Decimal("80000000000"),
                gross_margin=Decimal("0.80"),
                net_income_parent=Decimal("45000000000"),
                net_margin=Decimal("0.40"),
                return_on_equity=Decimal("0.28"),
                equity_parent=Decimal("160000000000"),
                operating_cash_flow=Decimal("50000000000"),
                capital_expenditure=Decimal("4000000000"),
                ebit=Decimal("60000000000"),
                interest_expense_gross=Decimal("100000000"),
                total_debt=Decimal("0"),
                total_cash=Decimal("100000000000"),
                shares_dated=Decimal("1256000000") if include_dated_shares else None,
            )
        )
    return out


def _make_synthetic_series(
    n_days: int = 900,
    *,
    start: date = date(2020, 1, 2),
    base_pe: float = 20.0,
    negative_pe_after: int | None = None,
) -> tuple[list[BacktestPriceBar], list[ValuationHistoryRow]]:
    bars: list[BacktestPriceBar] = []
    vals: list[ValuationHistoryRow] = []
    cur = start
    price = 100.0
    for i in range(n_days):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        # Deterministic smooth oscillation so quantiles cross Q1 (<=0.25) and Q4 (>=0.75)
        cycle = (i % 240) / 240.0
        # 0..0.5 rising, 0.5..1 falling
        wave = 1.0 - abs(2.0 * cycle - 1.0)  # 0 -> 1 -> 0
        price = 80.0 + 60.0 * wave + 0.015 * i
        pe = base_pe * (0.65 + 0.85 * wave)
        if negative_pe_after is not None and i >= negative_pe_after:
            pe = -15.0
        pb = 2.0 + 2.5 * wave
        bars.append(
            BacktestPriceBar(
                trade_date=cur,
                open=price,
                high=price * 1.01,
                low=price * 0.99,
                close=price,
                volume=1_000_000.0,
            )
        )
        vals.append(
            ValuationHistoryRow(
                trade_date=cur,
                pe_ttm=pe,
                pb_mrq=pb,
                total_market_cap=price * 1e9,
                total_shares=1e9,
            )
        )
        cur += timedelta(days=1)
    return bars, vals


def _make_sample_draft(overall: str = "pass", mirror_passed: bool = True) -> ValueCommitteeDraft:
    return ValueCommitteeDraft(
        one_line_verdict="商业模式清晰且盈利质量高，估值处于合理偏低区间。",
        overall_verdict=overall,  # type: ignore[arg-type]
        key_tensions=[
            MasterTension(
                topic="增长放缓 vs 现金回报",
                sides="巴菲特视角认可现金流与高 ROE vs 芒格视角警惕行业增速换挡",
                implication="需持续跟踪核心产品动销与提价能力。",
                evidence_ids=["quality.R1_ROE", "quality.R2_FCF_5Y"],
            )
        ],
        inversion_risks=[
            InversionRisk(
                failure_path="核心消费群体结构变化导致长期需求萎缩",
                likelihood="低",
                impact="重大",
                evidence_ids=["company.profile"],
            )
        ],
        six_gates=[
            ChecklistGate(
                gate_id=gid,
                name=gname,
                score=4,
                judgment="符合核心筛选标准。",
                evidence_ids=["company.profile"],
            )
            for gid, gname in GATE_CATALOG
        ],
        veto_checklist=[
            VetoCheckItem(
                veto_id=vid,
                label=vlabel,
                status="clear",
                evidence="核查未发现触发信号。",
                evidence_ids=["company.profile"],
            )
            for vid, vlabel in VETO_CATALOG
        ],
        mirror_test=MirrorTestResult(
            passed=mirror_passed,
            summary="五句话检验完成。",
            statements=[
                MirrorTestStatement(
                    statement_id=sid,
                    prompt_label=plabel,
                    statement="具备清晰的护城河与现金流逻辑。",
                    satisfied=mirror_passed,
                    evidence_ids=["company.profile"],
                )
                for sid, plabel in MIRROR_CATALOG
            ],
        ),
        stance_guidance=[
            StanceAdvice(
                profile=pid,
                label=plabel,
                action="按纪律分批跟踪配置。",
                condition="持续验证自由现金流与治理稳定。",
            )
            for pid, plabel in STANCE_CATALOG
        ],
        ai_vs_business_certainty_note="信息丰富度高不代表未来零风险，需关注渠道库存等一手信息。",
    )


def _make_perspective(role: str, score: int = 4, verdict: str = "pass") -> MasterPerspective:
    return MasterPerspective(
        role=role,  # type: ignore[arg-type]
        master_name=role,
        dimension="维度",
        score=score,
        verdict=verdict,  # type: ignore[arg-type]
        core_judgment="核心商业逻辑清晰。",
        key_points=[EvidenceStatement(text="盈利能力稳定。", evidence_ids=["quality.R1_ROE"])],
        counterpoints=[EvidenceStatement(text="需警惕估值波动。", evidence_ids=["company.profile"])],
        master_question="十年后竞争优势是否更宽？",
    )


# ── 1. Industry Classifier Isolation Tests ───────────────────────────────────


def test_a_share_industry_classifier_exact_and_isolated():
    assert classify_a_share_industry("银行") is AShareIndustryKind.BANK
    assert classify_a_share_industry("银行Ⅱ") is AShareIndustryKind.BANK
    assert classify_a_share_industry("银行II") is AShareIndustryKind.BANK
    assert classify_a_share_industry("银行行业") is AShareIndustryKind.BANK
    assert classify_a_share_industry("保险") is AShareIndustryKind.INSURER
    assert classify_a_share_industry("保险Ⅱ") is AShareIndustryKind.INSURER
    assert classify_a_share_industry("证券") is AShareIndustryKind.SECURITIES
    assert classify_a_share_industry("证券Ⅱ") is AShareIndustryKind.SECURITIES
    assert classify_a_share_industry("煤炭行业") is AShareIndustryKind.COMMODITY_CYCLICAL
    assert classify_a_share_industry("煤炭开采") is AShareIndustryKind.COMMODITY_CYCLICAL
    assert classify_a_share_industry("工业金属") is AShareIndustryKind.COMMODITY_CYCLICAL
    assert classify_a_share_industry("炼化及贸易") is AShareIndustryKind.COMMODITY_CYCLICAL
    # Substring false-positive protection
    assert classify_a_share_industry("银行IT服务") is AShareIndustryKind.OTHER
    assert classify_a_share_industry("银行IT服务Ⅱ") is AShareIndustryKind.OTHER
    assert classify_a_share_industry("非银金融") is AShareIndustryKind.UNKNOWN
    assert classify_a_share_industry(None) is AShareIndustryKind.UNKNOWN

    # Existing English routing predicates must remain untouched
    assert is_bank("银行") is False
    assert is_balance_sheet_financial("银行") is False
    assert is_bank("Banks - Regional") is True
    assert is_balance_sheet_financial("Insurance - Life") is True


# ── 2. Financial Quality & Nullable Veto Precheck Tests ──────────────────────


def test_missing_ocf_never_fabricates_negative_fcf_veto():
    years = [
        ValueYear(
            fiscal_date=date(2021 + i, 12, 31),
            revenue=Decimal("1000"),
            net_income_parent=Decimal("100"),
            operating_cash_flow=None,  # Missing OCF!
            capital_expenditure=Decimal("150"),
        )
        for i in range(3)
    ]
    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="测试公司",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=years,
        financials=_make_financial_data(),
    )
    r2 = next(r for r in pre.quality_screen.rules if r.rule_id == "R2_FCF_5Y")
    assert r2.status == "insufficient_data"
    assert pre.deterministic_vetoes["V2_NEG_FCF_3Y"].status == "unverified"
    assert pre.deterministic_vetoes["V2_NEG_FCF_3Y"].deterministic_locked is False


def test_negative_fcf_3y_narrowing_vs_worsening_and_forced_reject():
    narrowing = [
        ValueYear(
            fiscal_date=date(2022 + i, 12, 31),
            operating_cash_flow=Decimal("0"),
            capital_expenditure=cap,
        )
        for i, cap in enumerate([Decimal("100"), Decimal("40"), Decimal("5")])
    ]
    pre_narrow = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="改善公司",
        board_name="制造业",
        industry_kind=AShareIndustryKind.OTHER,
        years=narrowing,
        financials=_make_financial_data(),
    )
    assert pre_narrow.deterministic_vetoes["V2_NEG_FCF_3Y"].status == "warning"

    worsening = [
        ValueYear(
            fiscal_date=date(2022 + i, 12, 31),
            operating_cash_flow=Decimal("0"),
            capital_expenditure=cap,
        )
        for i, cap in enumerate([Decimal("100"), Decimal("120"), Decimal("150")])
    ]
    pre_worse = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="恶化公司",
        board_name="制造业",
        industry_kind=AShareIndustryKind.OTHER,
        years=worsening,
        financials=_make_financial_data(),
    )
    assert pre_worse.deterministic_vetoes["V2_NEG_FCF_3Y"].status == "triggered"
    assert pre_worse.deterministic_vetoes["V2_NEG_FCF_3Y"].deterministic_locked is True

    # Even if LLM draft tries to return "pass" and mark V2 clear, code enforces "reject"
    review = enforce_value_committee_review(
        precheck=pre_worse,
        perspectives=[_make_perspective(r) for r in ("dyp_business", "buffett_financial", "munger_inversion", "lilu_risk")],
        missing_roles=[],
        draft=_make_sample_draft(overall="pass", mirror_passed=True),
        canonical_verdict="BUY",
    )
    assert review.overall_verdict == "reject"
    v2 = next(v for v in review.veto_checklist if v.veto_id == "V2_NEG_FCF_3Y")
    assert v2.status == "triggered"
    assert "不通过" in review.one_line_verdict
    assert review.canonical_divergence_note != ""


def test_missing_dated_shares_returns_insufficient_data_for_dilution():
    years = _make_good_years(5, include_dated_shares=False)
    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=years,
        financials=_make_financial_data(),
    )
    r7 = next(r for r in pre.quality_screen.rules if r.rule_id == "R7_DILUTION")
    assert r7.status == "insufficient_data"


def test_financial_sector_exempts_cashflow_and_interest_rules():
    years = _make_good_years(5)
    pre = build_value_investing_precheck(
        ticker="600036.SS",
        company_name="招商银行",
        board_name="银行",
        industry_kind=AShareIndustryKind.BANK,
        years=years,
        financials=_make_financial_data("600036.SS"),
    )
    by_id = {r.rule_id: r for r in pre.quality_screen.rules}
    for rid in ("R2_FCF_5Y", "R3_INTEREST_COV", "R4_GROSS_MARGIN", "R5_OCF_NI"):
        assert by_id[rid].status == "not_applicable"
    assert by_id["R1_ROE"].status == "pass"


def test_committee_prose_sanitizes_malformed_currency_and_preserves_withhold():
    assert "[数值见证据表]" in sanitize_committee_prose("目标价 ¥12.34.56 不应通过")
    assert "[金额见证据表]" in sanitize_committee_prose("建议在 ¥1,500 元买入")

    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(),
    )
    vs_withheld = ValuationSynthesis(
        methods=[],
        current_price=1500.0,
        weighted_price=1500.0,
        upside_downside=0.0,
        valuation_withheld=True,
        confidence="low",
    )
    draft = _make_sample_draft(overall="pass", mirror_passed=True)
    draft.one_line_verdict = "建议 ¥12.34.56 目标价买入"
    review = enforce_value_committee_review(
        precheck=pre,
        perspectives=[_make_perspective(r) for r in ("dyp_business", "buffett_financial", "munger_inversion", "lilu_risk")],
        missing_roles=[],
        draft=draft,
        valuation_synthesis=vs_withheld,
    )
    assert "¥12.34.56" not in review.one_line_verdict
    assert all("暂缓公布" in s.valuation_reference for s in review.stance_guidance)


# ── 3. Backtest Strict Causality (Prefix Invariance), Samples & Execution ────


def test_backtest_prefix_invariance_with_future_earnings_crash():
    """Appending 300 days of future crash & negative PE must NEVER alter earlier choices/NAV."""
    bars_full, vals_full = _make_synthetic_series(n_days=1100, negative_pe_after=820)
    prefix_n = 800

    bt_prefix = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars_full[:prefix_n],
        valuation_rows=vals_full[:prefix_n],
        metric_requested="auto",
        industry_kind=AShareIndustryKind.OTHER,
    )
    bt_full = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars_full,
        valuation_rows=vals_full,
        metric_requested="auto",
        industry_kind=AShareIndustryKind.OTHER,
    )

    assert bt_prefix.available is True
    assert bt_full.available is True
    # Metric choice MUST remain pe_ttm despite future negative PE streak!
    assert bt_prefix.metric_used == "pe_ttm"
    assert bt_full.metric_used == "pe_ttm"
    assert bt_prefix.evaluation_start == bt_full.evaluation_start

    # Exact NAV & quantile match on shared dates
    prefix_map = {p.trade_date: p for p in bt_prefix.curve}
    full_map = {p.trade_date: p for p in bt_full.curve}
    shared_dates = set(prefix_map) & set(full_map)
    assert len(shared_dates) >= 2
    for d in shared_dates:
        assert prefix_map[d].strategy_nav == full_map[d].strategy_nav
        assert prefix_map[d].buy_hold_nav == full_map[d].buy_hold_nav
        assert prefix_map[d].quantile == full_map[d].quantile


def test_backtest_overlapping_vs_non_overlapping_counts_and_mixed_rejection():
    bars, vals = _make_synthetic_series(n_days=900)
    bt = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars,
        valuation_rows=vals,
        metric_requested="pe_ttm",
    )
    assert bt.available is True
    assert bt.data_basis == "vendor_historical"
    total_m_250 = sum(
        next(h.monthly_sampled_observations for h in b.horizons if h.horizon_days == 250)
        for b in bt.buckets
    )
    total_no_250 = sum(
        next(h.non_overlapping_observations for h in b.horizons if h.horizon_days == 250)
        for b in bt.buckets
    )
    # Monthly (20d stride) must have far more observations than non-overlapping (250d stride)
    assert total_m_250 > total_no_250
    assert total_no_250 <= 3  # ~650 evaluated days - 250 right-censored = ~400 days => at most 2 non-overlapping 250d windows

    # Mixed qfq + raw bars must be rejected honestly
    bt_mixed = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars,
        valuation_rows=vals,
        adjustment_basis="mixed",
    )
    assert bt_mixed.available is False
    assert bt_mixed.data_basis == "unavailable"


def test_backtest_limit_up_defers_buy_execution():
    bars, vals = _make_synthetic_series(n_days=320)
    # Keep PE elevated on days 250..254 so strategy stays flat (in_position=False) entering day 255
    for idx in range(250, 255):
        vals[idx] = ValuationHistoryRow(trade_date=vals[idx].trade_date, pe_ttm=45.0, pb_mrq=6.0)
    # Force day 255 to be ultra-low PE (Q1 buy signal), day 256 to be locked limit-up
    vals[255] = ValuationHistoryRow(trade_date=vals[255].trade_date, pe_ttm=1.0, pb_mrq=1.0)
    prev_c = bars[255].close
    locked_c = prev_c * 1.10
    bars[256] = BacktestPriceBar(
        trade_date=bars[256].trade_date,
        open=locked_c,
        high=locked_c,
        low=locked_c,
        close=locked_c,
        volume=1000.0,
    )
    # Keep signal active on day 256 so day 257 (tradable) fills
    vals[256] = ValuationHistoryRow(trade_date=vals[256].trade_date, pe_ttm=1.0, pb_mrq=1.0)

    bt = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars,
        valuation_rows=vals,
        metric_requested="pe_ttm",
    )
    assert bt.available is True
    assert bt.strategy is not None
    by_date = {p.trade_date: p for p in bt.curve}
    d256 = bars[256].trade_date.isoformat()
    d257 = bars[257].trade_date.isoformat()
    assert d256 in by_date and d257 in by_date
    assert by_date[d256].in_position is False
    assert by_date[d257].in_position is True


# ── 4. Artifact Drift Isolation & Contract C2/C7 Safety ──────────────────────


def test_report_drift_not_weakened_by_backtest_leaves(tmp_path):
    """Backtest numeric leaves (e.g. sample_count=120) must NOT whitelist orphan CNY 120."""
    fd = _make_financial_data(price=10.0, shares=1_000_000.0)
    bars, vals = _make_synthetic_series(n_days=400)
    bt = compute_valuation_backtest(ticker="600519.SS", price_bars=bars, valuation_rows=vals)

    thesis = ThesisResult(
        recommendation="HOLD",
        price_target=10.5,
        price_target_basis="Based on deterministic model.",
        catalysts=["Earnings grew 10% YoY"],
        risks=["Margin risk of 5%"],
        narrative="Current price is ¥10.00.",
    )
    vs = ValuationSynthesis(
        methods=[],
        current_price=10.0,
        weighted_price=10.5,
        upside_downside=0.05,
        target_low=9.5,
        target_high=11.5,
        confidence="medium",
    )
    result = PipelineResult(
        steps={
            "data_collection": "Price is ¥10.00.",
            "report": "## 摘要\n## 估值\n## 风险\n当前股价 ¥10.00，但正文错误编造了一个 CNY 120 金额。",
        },
        structured_data={
            "data_collection": fd,
            "valuation_synthesis": vs,
            "thesis": thesis,
            "valuation_backtest": bt,
        },
    )
    deps = FinRobotDeps(
        data_layer=None,  # type: ignore[arg-type]
        settings=FinRobotSettings(cache_db_path=str(tmp_path / "cache.db")),
    )
    artifact = build_equity_research_artifact(result, "600519.SS", deps)
    artifact = enforce_artifact_contract(artifact)

    # Backtest WAS persisted on the artifact...
    assert "valuation_backtest" in artifact.outputs.structured
    # ...AND the orphan CNY 120 in report_markdown WAS caught & redacted by drift guard!
    assert "CNY 120" not in (artifact.outputs.report_markdown or "")
    assert "[unverified amount redacted]" in (artifact.outputs.report_markdown or "")


# ── 5. EastMoney Pagination & Tencent Raw-Bar Metadata Tests ─────────────────


@pytest.mark.asyncio
async def test_tencent_raw_only_bars_never_claim_adjusted_true():
    provider = EastMoneyProvider()
    info = parse_a_share("600519.SS")
    assert info is not None

    async def fake_get_json(url: str, params=None):
        if "push2his.eastmoney.com" in url:
            raise ProviderError("eastmoney disconnected")
        return {
            "data": {
                "sh600519": {
                    # Only raw `day` bars returned — NO `qfqday`!
                    "day": [["2024-01-02", "1700", "1710", "1720", "1690", "10000"]],
                }
            }
        }

    provider._get_json = fake_get_json  # type: ignore[method-assign]
    res = await provider._fetch_price_range(info, start="2024-01-01", end="2024-01-10")
    assert res.data["adjusted"] is False
    assert res.data["adjustment_basis"] == "raw"
    assert res.data["source_provider"] == "tencent"
    assert any("未复权" in w for w in res.warnings)


@pytest.mark.asyncio
async def test_eastmoney_datacenter_does_not_mutate_params_and_rejects_conflicts():
    provider = EastMoneyProvider()
    info = parse_a_share("600519.SS")
    assert info is not None

    params_in = {"filter": '(SECURITY_CODE="600519")', "pageSize": 5}

    recent_date = (date.today() - timedelta(days=5)).isoformat()

    async def fake_get_json(url: str, params=None):
        return {
            "success": True,
            "result": {
                "pages": 1,
                "count": 2,
                "data": [
                    {
                        "SECURITY_CODE": "600519",
                        "TRADE_DATE": f"{recent_date} 00:00:00",
                        "PE_TTM": 25.0,
                        "PB_MRQ": 8.0,
                        "TOTAL_MARKET_CAP": 2e12,
                        "TOTAL_SHARES": 1.256e9,
                    },
                    {
                        "SECURITY_CODE": "600519",
                        "TRADE_DATE": f"{recent_date} 00:00:00",
                        "PE_TTM": 99.0,  # Conflicting duplicate!
                        "PB_MRQ": 8.0,
                        "TOTAL_MARKET_CAP": 2e12,
                        "TOTAL_SHARES": 1.256e9,
                    },
                ],
            },
        }

    provider._get_json = fake_get_json  # type: ignore[method-assign]
    await provider._datacenter("RPT_VALUEANALYSIS_DET", params_in)
    assert params_in["pageSize"] == 5  # Must not mutate caller dict!

    with pytest.raises(ProviderError, match="矛盾"):
        await provider._fetch_valuation_history(info, years=2)


# ── 6. Parallel Committee Fault Tolerance & Pipeline Step Resolution ─────────


@pytest.mark.asyncio
async def test_committee_partial_failure_and_synthesis_failure_preserve_precheck(monkeypatch, tmp_path):
    from finrobot.engine.agents import value_committee as vc

    worsening = [
        ValueYear(
            fiscal_date=date(2022 + i, 12, 31),
            operating_cash_flow=Decimal("0"),
            capital_expenditure=cap,
        )
        for i, cap in enumerate([Decimal("100"), Decimal("120"), Decimal("150")])
    ]
    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="测试公司",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=worsening,
        financials=_make_financial_data(),
    )

    class _FakeRes:
        def __init__(self, output):
            self.output = output

    call_count = {"n": 0}

    class _FakeAgent:
        def __init__(self, model, output_type, instructions, **kwargs):
            # Must NOT clamp max_tokens to a tiny value that starves reasoning models like deepseek-flash
            ms = kwargs.get("model_settings") or {}
            assert "max_tokens" not in ms or ms["max_tokens"] >= 4096
            self._output_type = output_type
            self._instructions = instructions

        async def run(self, prompt):
            call_count["n"] += 1
            if self._output_type is ValueCommitteeDraft:
                raise RuntimeError("synthesis timeout")
            # Fail 2 out of 4 specialists
            if "芒格" in self._instructions or "李录" in self._instructions:
                raise TimeoutError("specialist timeout")
            role = "dyp_business" if "段永平" in self._instructions else "buffett_financial"
            return _FakeRes(_make_perspective(role, score=4, verdict="pass"))

    monkeypatch.setattr(vc, "Agent", _FakeAgent)
    settings = FinRobotSettings(model_name="test", cache_db_path=str(tmp_path / "cache.db"))
    deps = FinRobotDeps(data_layer=None, settings=settings)  # type: ignore[arg-type]

    review = await run_value_investing_committee(deps=deps, precheck=pre)
    assert review.review_status == "partial"
    assert review.masters_completed == 2
    assert review.composite_denominator == 2
    assert review.composite_score == 4.0
    assert len(review.missing_roles) == 2
    # Deterministic hard veto MUST survive synthesis outage!
    assert review.overall_verdict == "reject"
    assert validate_value_investing_review(review).passed is True


def test_pipeline_resolve_steps_and_total_steps_toggle():
    dummy_steps = [
        PipelineStep(name="data_collection", agent=None, validator=lambda x: None),  # type: ignore[arg-type]
        PipelineStep(name="valuation_backtest", agent=None, validator=lambda x: None),  # type: ignore[arg-type]
        PipelineStep(name="value_investing_review", agent=None, validator=lambda x: None),  # type: ignore[arg-type]
        PipelineStep(name="report", agent=None, validator=lambda x: None),  # type: ignore[arg-type]
    ]
    pipe = Pipeline(steps=dummy_steps, artifact_builder=lambda r, t, d: None)  # type: ignore[arg-type]

    req_default = ResearchRequirements()
    assert req_default.value_investing_review is True
    assert len(pipe.resolve_steps(research_requirements=req_default)) == 4
    assert pipe.total_steps_for(research_requirements=req_default, has_artifact_store=True) == 4

    req_off = ResearchRequirements(value_investing_review=False)
    assert [s.name for s in pipe.resolve_steps(research_requirements=req_off)] == [
        "data_collection",
        "valuation_backtest",
        "report",
    ]
    assert pipe.total_steps_for(research_requirements=req_off, has_artifact_store=True) == 3

    req_off_with_q = ResearchRequirements(value_investing_review=False, question="关注现金流")
    assert pipe.total_steps_for(research_requirements=req_off_with_q, has_artifact_store=True) == 4


def test_runner_build_step_prompt_uses_bounded_summaries():
    bars, vals = _make_synthetic_series(n_days=400)
    bt = compute_valuation_backtest(ticker="600519.SS", price_bars=bars, valuation_rows=vals)
    pipe = Pipeline(steps=[])
    step = PipelineStep(name="thesis", agent=None, validator=lambda x: None)  # type: ignore[arg-type]
    prompt = pipe._build_step_prompt(
        step,
        "",
        "",
        {"valuation_backtest": bt},
        lang="zh",
    )
    assert "历史估值回测" in prompt
    assert '"strategy_nav"' not in prompt  # Must NOT dump 120 raw JSON NAV curve points!


# ── 7. Frontend PDF Export & Workspace Wiring Static Invariants ──────────────


def test_frontend_pdf_export_and_cards_wired():
    report_html = (REPO_ROOT / "frontend" / "report.html").read_text(encoding="utf-8")
    assert 'id="export-pdf"' in report_html
    assert "report-print.css" in report_html
    assert "report-print.js" in report_html
    report_js = (REPO_ROOT / "frontend" / "assets" / "report.js").read_text(encoding="utf-8")
    assert 'id="report-value"' in report_js
    assert 'id="report-backtest"' in report_js
    assert "renderValueInvestingReview" in report_js
    assert "renderValuationBacktest" in report_js
    assert 'element("thead")' in report_js
    assert "report-print.css" in report_js
    assert "OFFLINE_PRINT_SCRIPT" in report_js

    workspace_js = (REPO_ROOT / "frontend" / "assets" / "workspace.js").read_text(encoding="utf-8")
    assert "value_investing_review" in workspace_js
    assert "此环节未采集 A 股持股数据" not in workspace_js


# ── 8. Quality Screen Exemptions A/B/C, Cancellation & Route Integration ─────


def test_quality_screen_exemptions_a_b_c():
    # Exemption A (R1 ROE < 8% but <10y history, GM > 30%, recent 2y OCF > 0)
    # Exemption B (R6 Net Margin < 5% but GM > 30% and latest 2y net margin improving)
    years_ab = [
        ValueYear(
            fiscal_date=date(2022 + i, 12, 31),
            revenue=Decimal("1000"),
            gross_margin=Decimal("0.42"),
            net_margin=nm,
            return_on_equity=Decimal("0.04"),
            operating_cash_flow=Decimal("80"),
            capital_expenditure=Decimal("30"),
            net_income_parent=Decimal("30"),
        )
        for i, nm in enumerate([Decimal("0.01"), Decimal("0.02"), Decimal("0.04")])
    ]
    pre_ab = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="投入期科技",
        board_name="软件开发",
        industry_kind=AShareIndustryKind.OTHER,
        years=years_ab,
        financials=_make_financial_data(),
    )
    by_id_ab = {r.rule_id: r for r in pre_ab.quality_screen.rules}
    assert by_id_ab["R1_ROE"].status == "exempt"
    assert "豁免A" in (by_id_ab["R1_ROE"].exemption_applied or "")
    assert by_id_ab["R6_NET_MARGIN"].status == "exempt"
    assert "豁免B" in (by_id_ab["R6_NET_MARGIN"].exemption_applied or "")

    # Exemption C (high-turnover low-margin: GM < 15% & NM < 5%, but ROE > 20% & OCF/NI > 1.0)
    years_c = [
        ValueYear(
            fiscal_date=date(2021 + i, 12, 31),
            revenue=Decimal("10000"),
            gross_margin=Decimal("0.11"),
            net_margin=Decimal("0.03"),
            return_on_equity=Decimal("0.25"),
            operating_cash_flow=Decimal("400"),
            capital_expenditure=Decimal("50"),
            net_income_parent=Decimal("300"),
        )
        for i in range(4)
    ]
    pre_c = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="高周转零售",
        board_name="商业百货",
        industry_kind=AShareIndustryKind.OTHER,
        years=years_c,
        financials=_make_financial_data(),
    )
    by_id_c = {r.rule_id: r for r in pre_c.quality_screen.rules}
    assert by_id_c["R4_GROSS_MARGIN"].status == "exempt"
    assert "豁免C" in (by_id_c["R4_GROSS_MARGIN"].exemption_applied or "")
    assert by_id_c["R6_NET_MARGIN"].status == "exempt"
    assert "豁免C" in (by_id_c["R6_NET_MARGIN"].exemption_applied or "")


@pytest.mark.asyncio
async def test_committee_cancellation_propagates_with_zero_orphan_tasks(monkeypatch, tmp_path):
    from finrobot.engine.agents import value_committee as vc

    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="测试公司",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(),
    )

    started = 0
    cancelled = 0
    all_started = asyncio.Event()

    class _SlowAgent:
        def __init__(self, model, output_type, instructions, **kwargs):
            pass

        async def run(self, prompt):
            nonlocal started, cancelled
            started += 1
            if started >= 4:
                all_started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled += 1
                raise

    monkeypatch.setattr(vc, "Agent", _SlowAgent)
    deps = FinRobotDeps(
        data_layer=None,  # type: ignore[arg-type]
        settings=FinRobotSettings(model_name="test", cache_db_path=str(tmp_path / "cache.db")),
    )

    task = asyncio.create_task(run_value_investing_committee(deps=deps, precheck=pre))
    await asyncio.wait_for(all_started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert started == 4
    assert cancelled == 4


@pytest.mark.asyncio
async def test_valuation_backtest_route_caching_and_validation(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from finrobot.engine.data.cache import DataCache
    from finrobot.engine.models.valuation_backtest import ValuationBacktestResult
    from finrobot.routes import valuation as val_route
    from finrobot.engine.compute.coordinators import valuation_backtest as bt_coord

    bars, vals = _make_synthetic_series(n_days=400)
    ok_result = compute_valuation_backtest(ticker="600519.SS", price_bars=bars, valuation_rows=vals)
    bad_result = ValuationBacktestResult(
        ticker="000001.SZ",
        available=False,
        data_basis="unavailable",
        data_basis_note="样本不足",
        warnings=["样本不足"],
    )

    calls = {"ok": 0, "bad": 0}

    async def fake_run(data_layer, ticker, *, years=5, metric="auto"):
        if ticker == "600519.SS":
            calls["ok"] += 1
            return ok_result
        calls["bad"] += 1
        return bad_result

    monkeypatch.setattr(bt_coord, "run_valuation_backtest", fake_run)

    cache = DataCache(str(tmp_path / "route_cache.db"))

    class _FakeDataLayer:
        def __init__(self, c):
            self.cache = c

    class _FakeDeps:
        def __init__(self, dl):
            self.data_layer = dl

    app = FastAPI()
    app.state.engine_ready = True
    app.state.deps = _FakeDeps(_FakeDataLayer(cache))
    app.include_router(val_route.router)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Valid ticker -> 200 and cached on 2nd call
        r1 = await client.get("/api/valuation/backtest/600519.SS?metric=auto&years=5")
        assert r1.status_code == 200
        assert r1.json()["available"] is True
        r2 = await client.get("/api/valuation/backtest/600519.SS?metric=auto&years=5")
        assert r2.status_code == 200
        assert calls["ok"] == 1

        # 2. Unavailable result -> 200 and NOT cached (retries on 2nd call)
        r3 = await client.get("/api/valuation/backtest/000001.SZ?metric=auto&years=5")
        assert r3.status_code == 200
        assert r3.json()["available"] is False
        r4 = await client.get("/api/valuation/backtest/000001.SZ?metric=auto&years=5")
        assert r4.status_code == 200
        assert calls["bad"] == 2

        # 3. Malformed ticker -> 422
        r5 = await client.get("/api/valuation/backtest/not_a_ticker!!!")
        assert r5.status_code == 422


def test_legacy_artifact_compatibility_without_new_fields(tmp_path):
    fd = _make_financial_data(price=10.0, shares=1_000_000.0)
    thesis = ThesisResult(
        recommendation="HOLD",
        price_target=10.5,
        price_target_basis="Deterministic model.",
        catalysts=["Catalyst 1"],
        risks=["Risk 1"],
        narrative="Current price is ¥10.00.",
    )
    vs = ValuationSynthesis(
        methods=[],
        current_price=10.0,
        weighted_price=10.5,
        upside_downside=0.05,
        target_low=9.5,
        target_high=11.5,
        confidence="medium",
    )
    result = PipelineResult(
        steps={"data_collection": "ok", "report": "## 摘要\n## 估值\n## 风险\n当前股价 ¥10.00。"},
        structured_data={"data_collection": fd, "valuation_synthesis": vs, "thesis": thesis},
    )
    deps = FinRobotDeps(
        data_layer=None,  # type: ignore[arg-type]
        settings=FinRobotSettings(cache_db_path=str(tmp_path / "cache.db")),
    )
    artifact = enforce_artifact_contract(build_equity_research_artifact(result, "600519.SS", deps))
    assert "valuation_backtest" not in artifact.outputs.structured
    assert "value_investing_review" not in artifact.outputs.structured


# ── 9. Audit Regression Tests (P0 & P1 Hardening) ───────────────────────────


@pytest.mark.asyncio
async def test_committee_dossier_handles_populated_governance_and_catalysts(monkeypatch, tmp_path):
    """P0-A regression: sanitize_untrusted_text uses max_len (not max_chars) with real events."""
    from finrobot.engine.agents import value_committee as vc
    from finrobot.engine.models.financial import CatalystAnalysis, CatalystEvent

    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(),
    )
    gov = AShareGovernance(
        market="a_share",
        inspected_count=5,
        events=[
            GovernanceEvent(
                title="关于控股股东增持公司股份计划实施结果的公告" * 10,
                notice_date="2025-03-01",
                link="https://data.eastmoney.com/notices/detail/600519/1.html",
                category="holdings",
            )
        ],
    )
    cat = CatalystAnalysis(
        events=[
            CatalystEvent(
                headline="年度业绩快报显示归母净利润稳健增长" * 10,
                category="earnings",
                sentiment="positive",
                impact_score=4,
                reasoning="业绩超预期增长。",
            )
        ],
        overall_sentiment="bullish",
        key_catalysts=["业绩稳健"],
    )

    dossier = vc._build_evidence_dossier(pre, catalysts=cat, governance=gov)
    assert "<untrusted_disclosure>" in dossier
    assert "<untrusted_news>" in dossier


@pytest.mark.asyncio
async def test_eastmoney_dividends_converts_per_10_shares_and_sums_annual():
    """P0-B regression: PRETAX_BONUS_RMB is per 10 shares and must be summed per fiscal year."""
    provider = EastMoneyProvider()
    info = parse_a_share("600519.SS")
    assert info is not None

    async def fake_datacenter(report: str, params: dict, *, strict: bool = False):
        return [
            {"REPORT_DATE": "2024-12-31 00:00:00", "PRETAX_BONUS_RMB": 276.24, "ASSIGN_PROGRESS": "实施分配"},
            {"REPORT_DATE": "2024-06-30 00:00:00", "PRETAX_BONUS_RMB": 238.82, "ASSIGN_PROGRESS": "实施分配"},
            {"REPORT_DATE": "2023-12-31 00:00:00", "PRETAX_BONUS_RMB": 308.76, "ASSIGN_PROGRESS": "实施分配"},
            {"REPORT_DATE": "2025-06-30 00:00:00", "PRETAX_BONUS_RMB": 999.0, "ASSIGN_PROGRESS": "不分配不转增"},
        ]

    provider._datacenter = fake_datacenter  # type: ignore[method-assign]
    res = await provider._fetch_dividends(info)
    divs = res.data["annual_dividends"]
    assert res.data["per_share_unit"] == "CNY/share"
    by_yr = {d["year"]: d["dps"] for d in divs}
    assert by_yr["2024"] == pytest.approx(51.506, rel=1e-6)
    assert by_yr["2023"] == pytest.approx(30.876, rel=1e-6)
    assert "2025" not in by_yr

    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(price=1500.0),
        raw_dividend_per_share=Decimal(str(by_yr["2024"])),
    )
    assert pre.decimal_rigor.dividend_yield_pct == "3.43%"


def test_sanitize_prose_expansion_respects_model_max_length():
    """P0-C regression: expanding currency tokens into [金额见证据表] must never fail Pydantic max_length."""
    pre = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(),
    )
    # 400-char core_judgment containing currency tokens that expand by +5 chars each
    long_judgment = ("商业模式清晰，价格 ¥10 " + "稳定经营" * 95)[:400]
    p = _make_perspective("dyp_business", score=4, verdict="pass").model_copy(
        update={"core_judgment": long_judgment}
    )
    draft = _make_sample_draft(overall="pass", mirror_passed=False)
    draft = draft.model_copy(update={"one_line_verdict": ("目标 ¥10 " + "说明" * 116)[:240]})

    review = enforce_value_committee_review(
        precheck=pre,
        perspectives=[p],
        missing_roles=["巴菲特视角", "芒格视角", "李录视角"],
        draft=draft,
    )
    assert len(review.perspectives[0].core_judgment) <= 400
    assert review.overall_verdict == "grey_zone"
    # No raw English 'grey_zone' leaked in Chinese verdict summary, and BOTH override reasons kept!
    assert "grey_zone" not in review.one_line_verdict
    assert "灰色地带" in review.one_line_verdict
    assert len(review.verdict_override_reasons) >= 2


def test_backtest_honors_eval_start_date_and_leading_valuation_gap():
    """P0-D regression: eval_start_date controls evaluated span & leading valuation gaps don't break auto-metric."""
    bars, vals = _make_synthetic_series(n_days=1400, start=date(2018, 1, 2))
    # Remove first 280 valuation rows (leading gap) and make PE negative in the next 250 valuation rows
    vals_gapped = []
    for idx, row in enumerate(vals):
        if idx < 280:
            continue
        if 280 <= idx < 530:
            vals_gapped.append(ValuationHistoryRow(trade_date=row.trade_date, pe_ttm=-12.0, pb_mrq=row.pb_mrq))
        else:
            vals_gapped.append(row)

    target_start = bars[900].trade_date
    bt = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars,
        valuation_rows=vals_gapped,
        metric_requested="auto",
        requested_years=2,
        eval_start_date=target_start,
        industry_kind=AShareIndustryKind.OTHER,
    )
    assert bt.available is True
    assert bt.metric_used == "pb_mrq"
    assert bt.evaluation_start == target_start.isoformat()


@pytest.mark.asyncio
async def test_tencent_end_before_start_and_empty_valuation_history_raise():
    """P0-E & P1-1 & P1-2 regressions."""
    provider = EastMoneyProvider()
    info = parse_a_share("600519.SS")
    assert info is not None

    with pytest.raises(ProviderError, match="日期无效"):
        await provider._kline_range_tencent_with_meta(info, start="2025-05-10", end="2025-05-01")

    async def fake_empty_dc(report: str, params: dict, *, strict: bool = False):
        return [], 0, 0

    provider._datacenter_page = fake_empty_dc  # type: ignore[method-assign]
    with pytest.raises(ProviderError, match="未返回"):
        await provider._fetch_valuation_history(info, years=5)

    async def fake_bad_kline(url: str, params=None):
        return {
            "data": {
                "klines": [
                    "bad-date,10,10,10,10,100",
                    "2025-01-02,10,-,10,10,100",
                    "2025-01-03,10,10.5,11,9.8,1000",
                ]
            }
        }

    provider._get_json = fake_bad_kline  # type: ignore[method-assign]
    res = await provider._fetch_price_range(info, start="2025-01-01", end="2025-01-10")
    assert len(res.data["bars"]) == 1
    assert res.data["bars"][0]["date"] == "2025-01-03"


def test_backtest_st_board_thresholds_and_missing_valuation_clears_pending():
    """P1-4 & P1-5 regressions."""
    from finrobot.engine.compute.operators.valuation_backtest import _limit_threshold_for_ticker

    assert _limit_threshold_for_ticker("300001.SZ", "*ST创业") == 0.19
    assert _limit_threshold_for_ticker("688001.SS", "*ST科创") == 0.19
    assert _limit_threshold_for_ticker("830001.BJ", "*ST北交") == 0.285
    assert _limit_threshold_for_ticker("SH688001", "正常科创") == 0.19
    assert _limit_threshold_for_ticker("SH600001", "*ST主板") == 0.047

    bars, vals = _make_synthetic_series(n_days=320)
    for idx in range(250, 255):
        vals[idx] = ValuationHistoryRow(trade_date=vals[idx].trade_date, pe_ttm=45.0, pb_mrq=6.0)
    # Day 255 triggers Q1 BUY; day 256 is locked limit-up AND valuation turns negative PE (q_t=None)
    vals[255] = ValuationHistoryRow(trade_date=vals[255].trade_date, pe_ttm=1.0, pb_mrq=1.0)
    locked_c = bars[255].close * 1.10
    bars[256] = BacktestPriceBar(
        trade_date=bars[256].trade_date,
        open=locked_c,
        high=locked_c,
        low=locked_c,
        close=locked_c,
        volume=1000.0,
    )
    vals[256] = ValuationHistoryRow(trade_date=vals[256].trade_date, pe_ttm=-5.0, pb_mrq=1.0)
    vals[257] = ValuationHistoryRow(trade_date=vals[257].trade_date, pe_ttm=45.0, pb_mrq=6.0)

    bt = compute_valuation_backtest(
        ticker="600519.SS",
        price_bars=bars,
        valuation_rows=vals,
        metric_requested="pe_ttm",
    )
    assert bt.available is True
    by_date = {p.trade_date: p for p in bt.curve}
    # Pending BUY must be cancelled on day 256 (q_t is None), so day 257 must stay flat!
    assert by_date[bars[256].trade_date.isoformat()].in_position is False
    assert by_date[bars[257].trade_date.isoformat()].in_position is False


def test_value_investing_v2_gaps_v3_costco_v6_indebted_loss_warning_lock_and_runner_fatal():
    """P1-6, P1-8, P1-9, P1-10, P1-11 & P2-3 regressions."""
    from finrobot.engine.pipelines.runner import _is_recoverable_exception

    # P1-6: fatal quota/billing error must NEVER be retried by runner
    assert _is_recoverable_exception(RuntimeError("402 Payment Required: insufficient_quota")) is False

    # P1-8: non-consecutive negative FCF years (2020, 2021, 2024) must NOT lock V2 triggered
    gapped_years = [
        ValueYear(fiscal_date=date(2020, 12, 31), operating_cash_flow=Decimal("0"), capital_expenditure=Decimal("100")),
        ValueYear(fiscal_date=date(2021, 12, 31), operating_cash_flow=Decimal("0"), capital_expenditure=Decimal("120")),
        ValueYear(fiscal_date=date(2024, 12, 31), operating_cash_flow=Decimal("0"), capital_expenditure=Decimal("150")),
    ]
    pre_gap = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="缺年公司",
        board_name="制造业",
        industry_kind=AShareIndustryKind.OTHER,
        years=gapped_years,
        financials=_make_financial_data(),
    )
    assert pre_gap.deterministic_vetoes["V2_NEG_FCF_3Y"].status == "unverified"
    assert pre_gap.deterministic_vetoes["V2_NEG_FCF_3Y"].deterministic_locked is False

    # P1-9: "Costco Wholesale" must NOT false-trigger A-share ST warning
    pre_cost = build_value_investing_precheck(
        ticker="COST",
        company_name="Costco Wholesale",
        board_name="Discount Stores",
        industry_kind=AShareIndustryKind.OTHER,
        years=_make_good_years(5),
        financials=_make_financial_data(ticker="COST"),
    )
    assert pre_cost.deterministic_vetoes["V3_INTEGRITY_GOVERNANCE"].status == "unverified"

    # P1-10: heavily indebted loss-maker triggers V6 warning; negative equity cites valid balance.parent_equity
    loss_debt = [
        ValueYear(
            fiscal_date=date(2024, 12, 31),
            revenue=Decimal("1000"),
            gross_margin=Decimal("0.35"),
            net_margin=Decimal("-0.49"),
            net_income_parent=Decimal("-50"),
            equity_parent=Decimal("10"),
            total_debt=Decimal("500"),
            total_cash=Decimal("10"),
        ),
        ValueYear(
            fiscal_date=date(2023, 12, 31),
            revenue=Decimal("1000"),
            gross_margin=Decimal("0.35"),
            net_margin=Decimal("-0.50"),
            net_income_parent=Decimal("-60"),
            equity_parent=Decimal("20"),
            total_debt=Decimal("400"),
            total_cash=Decimal("10"),
        ),
    ]
    pre_loss = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="亏损高债",
        board_name="制造业",
        industry_kind=AShareIndustryKind.OTHER,
        years=loss_debt,
        financials=_make_financial_data(),
    )
    assert pre_loss.deterministic_vetoes["V6_SOLVENCY_RUIN"].status == "warning"
    # P2-3: Exemption B must NOT exempt deeply negative net margin (-50% -> -49%)
    r6 = next(r for r in pre_loss.quality_screen.rules if r.rule_id == "R6_NET_MARGIN")
    assert r6.status == "fail"

    # P1-11: LLM cannot downgrade deterministic V6 warning to "unverified"
    draft = _make_sample_draft(overall="grey_zone", mirror_passed=True)
    draft = draft.model_copy(
        update={
            "veto_checklist": [
                v.model_copy(update={"status": "unverified"}) if v.veto_id == "V6_SOLVENCY_RUIN" else v
                for v in draft.veto_checklist
            ]
        }
    )
    rev = enforce_value_committee_review(
        precheck=pre_loss,
        perspectives=[_make_perspective(r) for r in ("dyp_business", "buffett_financial", "munger_inversion", "lilu_risk")],
        missing_roles=[],
        draft=draft,
    )
    v6_final = next(v for v in rev.veto_checklist if v.veto_id == "V6_SOLVENCY_RUIN")
    assert v6_final.status == "warning"

    # Negative equity cites registered balance.parent_equity (zero dangling evidence_ids)
    neg_eq = [ValueYear(fiscal_date=date(2024, 12, 31), equity_parent=Decimal("-100"))]
    pre_neg = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="负净资产",
        board_name="制造业",
        industry_kind=AShareIndustryKind.OTHER,
        years=neg_eq,
        financials=_make_financial_data(),
    )
    assert "balance.parent_equity" in pre_neg.evidence_registry
    assert pre_neg.deterministic_vetoes["V6_SOLVENCY_RUIN"].evidence_ids == ["balance.parent_equity"]


@pytest.mark.asyncio
async def test_workspace_assets_serve_no_cache_header():
    """Frontend P1-1 regression: /workspace-assets/ serves Cache-Control: no-cache."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from frontend.local_web import install_local_web

    app = FastAPI()
    install_local_web(app)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/workspace-assets/report-print.js")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-cache"


def test_eastmoney_financial_industry_mapping_and_bank_peer_validation():
    """A10/A11: generic Banks/Insurance labels + financial_sector-scoped peer validation."""
    from finrobot.engine.data.providers.eastmoney_provider import _canonical_financial_industry
    from finrobot.engine.models.financial import CompanyFinancials, PeerComps
    from finrobot.engine.pipelines.validators import validate_peer_comps

    assert _canonical_financial_industry("银行Ⅱ") == ("Banks", "Financial Services")
    assert _canonical_financial_industry("保险Ⅱ") == ("Insurance", "Financial Services")
    assert _canonical_financial_industry("证券Ⅱ") == ("Financial - Capital Markets", "Financial Services")
    assert _canonical_financial_industry("白酒Ⅱ") == (None, None)
    assert _canonical_financial_industry("银行IT服务") == (None, None)
    assert is_bank(*_canonical_financial_industry("银行Ⅱ")) is True
    assert is_balance_sheet_financial(*_canonical_financial_industry("银行Ⅱ")) is True
    assert is_balance_sheet_financial(*_canonical_financial_industry("保险Ⅱ")) is True

    def _bank(ticker: str) -> CompanyFinancials:
        return CompanyFinancials(
            ticker=ticker,
            revenue=3e11,
            net_income=1.5e11,
            market_cap=1e12,
            pe_ratio=7.0,
            pb_ratio=0.9,
        )

    bank_comps = PeerComps(
        target=_bank("600036.SS"),
        peers=[_bank("601328.SS"), _bank("601658.SS"), _bank("601988.SS")],
        median_ev_ebitda=None,
        median_pe=7.2,
        median_pb=0.68,
        financial_sector=True,
    )
    assert validate_peer_comps(bank_comps).passed is True

    # Non-financial issuer missing EV/EBITDA must FAIL even if median_pb/pe are present
    non_fin = bank_comps.model_copy(update={"financial_sector": False})
    assert validate_peer_comps(non_fin).passed is False

    # Non-financial AAPL with negative/zero medians must NEVER pass
    aapl_bad = bank_comps.model_copy(
        update={"financial_sector": False, "median_pb": -1.0, "median_pe": 0.0}
    )
    assert validate_peer_comps(aapl_bad).passed is False

    # Even financial_sector=True must reject non-positive P/B or P/E
    fin_bad = bank_comps.model_copy(update={"median_pb": -0.5})
    assert validate_peer_comps(fin_bad).passed is False

    missing_both = bank_comps.model_copy(update={"median_pb": None})
    assert validate_peer_comps(missing_both).passed is False


# ── Plan-1 Audit Regression Tests (A1–A19) ──────────────────────────────────


def test_backtest_multiplicative_total_return_and_eval_start_and_transitions():
    """A12/A13/A15/A17: multiplicative TR beats additive QFQ, strict eval_start, exact transitions."""
    from finrobot.engine.models.valuation_backtest import CorporateActionEvent

    # Construct 400 raw sessions where price stays 40.0 except a 2.0/share ex-dividend drop on day 300
    # (raw drops 40 -> 38 on ex-div day; true multiplicative TR return on ex-div day is (38 + 2)/40 - 1 = 0%)
    bars: list[BacktestPriceBar] = []
    vals: list[ValuationHistoryRow] = []
    cur = date(2023, 1, 3)
    ex_date: date | None = None
    for i in range(400):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        if i == 300:
            ex_date = cur
        raw_c = 40.0 if i < 300 else 38.0
        # Oscillate PB smoothly so Q1 buys and Q4 sells
        pb = 0.70 if 260 <= i < 290 else (1.40 if 320 <= i < 350 else 1.00)
        bars.append(
            BacktestPriceBar(
                trade_date=cur,
                open=raw_c,
                high=raw_c,
                low=raw_c,
                close=raw_c,
                volume=1_000_000.0,
            )
        )
        vals.append(ValuationHistoryRow(trade_date=cur, pe_ttm=8.0, pb_mrq=pb))
        cur += timedelta(days=1)

    assert ex_date is not None
    res = compute_valuation_backtest(
        ticker="600036.SS",
        price_bars=bars,
        valuation_rows=vals,
        metric_requested="auto",
        industry_kind=AShareIndustryKind.BANK,
        adjustment_basis="raw",
        corporate_actions=[
            CorporateActionEvent(
                ex_dividend_date=ex_date,
                cash_dividend_per_share=2.0,
                split_ratio=1.0,
            )
        ],
    )
    assert res.available is True
    assert res.adjustment_basis == "total_return"
    assert not any("未计入" in w for w in res.warnings)
    assert res.metric_used == "pb_mrq"
    assert "银行" in res.metric_selection_reason
    assert "bank" not in res.metric_selection_reason
    # With 2.0 dividend fully offsetting the 40->38 drop, B&H total return is ~ -0.075% (entry cost only),
    # NOT -5.0% raw price drop!
    assert res.buy_hold is not None
    assert abs(res.buy_hold.total_return - (-0.00075)) < 1e-4

    # A15: Downsampled curve preserves session_index and exact transition dates
    assert all(pt.session_index is not None for pt in res.curve)
    in_pos_dates = [pt.trade_date for pt in res.curve if pt.in_position]
    assert len(in_pos_dates) > 0
    # First entry happens T+1 after day 260 (first Q1 day after warmup 250)
    expected_entry = bars[261].trade_date.isoformat()
    assert in_pos_dates[0] == expected_entry

    # A17: Small-sample warning emitted when < 3 completed trades and Q3 label is neutral
    assert any("完整择时交易" in w for w in res.warnings)
    q3_bucket = next(b for b in res.buckets if b.bucket == "Q3")
    assert q3_bucket.label == "中性偏高区"

    # A13: Unconditional eval_start_date enforcement (must NOT silently fall back to older start!)
    too_late = bars[-5].trade_date
    res_late = compute_valuation_backtest(
        ticker="600036.SS",
        price_bars=bars,
        valuation_rows=vals,
        eval_start_date=too_late,
        industry_kind=AShareIndustryKind.BANK,
    )
    assert res_late.available is False


def test_value_committee_completeness_veto_and_prose_hardening():
    """A1/A2/A3/A4/A5/A6/A7/A8: strict enforcement, Chinese target sanitizer, V2/V3/R1-R7 bank rules."""
    from finrobot.engine.agents.value_committee import _format_perspectives_for_synthesis
    from finrobot.engine.models.a_share_governance import AShareHolder
    from finrobot.engine.models.financial import CompanyFinancials, PeerComps, ValuationMethod

    # A4: Chinese postfix target price & withheld upside scrubbing
    s1 = sanitize_committee_prose("确认通过，目标价99元，合理价值74.72–101.09，每股分红 2.02 元，PB 0.91x")
    assert "目标价99元" not in s1
    assert "74.72" not in s1
    assert "每股分红 2.02 元" in s1
    assert "PB 0.91x" in s1
    s2 = sanitize_committee_prose("当前隐含上行+74.4%值得关注", withhold_upside=True)
    assert "74.4%" not in s2

    # A7: Single-year history must NOT pass multi-year R1_ROE / R2_FCF_5Y / R7_DILUTION
    one_year = _make_good_years(1)
    pre_1y = build_value_investing_precheck(
        ticker="600519.SS",
        company_name="贵州茅台",
        board_name="白酒",
        industry_kind=AShareIndustryKind.OTHER,
        years=one_year,
        financials=_make_financial_data(),
    )
    r_map_1y = {r.rule_id: r for r in pre_1y.quality_screen.rules}
    assert r_map_1y["R1_ROE"].status == "insufficient_data"
    assert r_map_1y["R2_FCF_5Y"].status == "insufficient_data"
    assert r_map_1y["R7_DILUTION"].status == "insufficient_data"

    # A5/A6/A8/A1: Bank precheck with routine director approval vs departure + PB peer median + top holders + withheld VS
    gov_routine_only = AShareGovernance(
        market="a_share",
        ownership=AShareOwnershipSnapshot(
            source_url="https://example.com",
            retrieved_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
            holder_date="2026-09-30",
            controllers=[],
            holders=[
                AShareHolder(rank=1, name="香港中央结算(代理人)有限公司", shares=4556754519, percent=18.07),
                AShareHolder(rank=2, name="招商局轮船有限公司", shares=3289470337, percent=13.04),
            ],
        ),
        inspected_count=38,
        events=[
            GovernanceEvent(
                title="招商银行关于董事任职资格核准及董事会专门委员会成员调整的公告",
                notice_date="2026-09-23",
                link="https://static.cninfo.com.cn/finalpage/2026-09-23/1225577460.PDF",
                category="management",
            ),
        ],
    )
    withheld_vs = ValuationSynthesis(
        methods=[
            ValuationMethod(name="comps_pb", low=25.13, mid=29.56, high=33.99, confidence=0.5, source="peer P/B"),
            ValuationMethod(name="residual_income", low=74.72, mid=87.90, high=101.09, confidence=0.6, source="RI"),
        ],
        weighted_price=54.73,
        current_price=42.85,
        upside_downside=None,
        confidence="low",
        anchor_method="residual_income",
        target_low=74.72,
        target_high=101.09,
        valuation_withheld=True,
        financial_sector=True,
    )
    peers = PeerComps(
        target=CompanyFinancials(ticker="600036.SS", revenue=3e11, net_income=1.5e11, market_cap=1e12, pe_ratio=7.2, pb_ratio=0.91),
        peers=[
            CompanyFinancials(ticker="601328.SS", revenue=2.6e11, net_income=9.5e10, market_cap=7e11, pe_ratio=7.8, pb_ratio=0.66),
        ],
        median_pe=7.74,
        median_pb=0.68,
        financial_sector=True,
    )
    pre_bank = build_value_investing_precheck(
        ticker="600036.SS",
        company_name="招商银行",
        board_name="银行Ⅱ",
        industry_kind=AShareIndustryKind.BANK,
        years=_make_good_years(5),
        financials=_make_financial_data("600036.SS", price=42.85, shares=25_220_000_000.0),
        peers=peers,
        governance=gov_routine_only,
        valuation_synthesis=withheld_vs,
    )
    # A5: Routine qualification approval alone does NOT trigger V3 warning
    assert "V3_INTEGRITY_GOVERNANCE" not in pre_bank.deterministic_vetoes
    # A6: V2 is neutral not_applicable (not green clear), zero raw English "bank"
    assert pre_bank.deterministic_vetoes["V2_NEG_FCF_3Y"].status == "not_applicable"
    assert "bank" not in pre_bank.deterministic_vetoes["V2_NEG_FCF_3Y"].evidence
    r2_bank = next(r for r in pre_bank.quality_screen.rules if r.rule_id == "R2_FCF_5Y")
    assert "bank" not in r2_bank.note and "银行" in r2_bank.note
    # A8 + Evidence enrichment: PB peer median, top holders, nominee note, bank risk caveat
    assert "0.68x" in pre_bank.evidence_registry["peers.summary"].value
    assert "招商局轮船有限公司" in pre_bank.evidence_registry["governance.summary"].value
    assert "名义持有人" in pre_bank.evidence_registry["governance.summary"].value
    assert any("不良率" in r for r in pre_bank.info_richness_reasons)
    # A1: Withheld valuation does NOT leak 74.72–101.09 or +74.4%
    assert "74.4%" not in pre_bank.evidence_registry["valuation.synthesis"].value
    assert "74.72" not in pre_bank.evidence_registry["valuation.synthesis"].value

    # A2: Incomplete Lead draft (0 gates, 0 stances, 7 unverified vetoes) CANNOT be complete/pass
    persps = [
        MasterPerspective(
            role=role,
            master_name=name,
            dimension="dim",
            score=4,
            verdict="pass",
            core_judgment="目标价99元隐含上行+74.4%",
            key_points=[EvidenceStatement(text="好公司", evidence_ids=["bogus.id", "peers.summary"])],
            counterpoints=[],
            master_question="追问",
        )
        for role, name in [
            ("dyp_business", "段永平视角"),
            ("buffett_financial", "巴菲特视角"),
            ("munger_inversion", "芒格视角"),
            ("lilu_risk", "李录视角"),
        ]
    ]
    # A3: Specialist prompt passed to Team Lead strips bogus IDs and target phrases first
    synth_prompt = _format_perspectives_for_synthesis(persps, [], pre_bank, "DOSSIER", withhold_upside=True)
    assert "bogus.id" not in synth_prompt
    assert "目标价99元" not in synth_prompt
    assert "74.4%" not in synth_prompt

    incomplete_draft = ValueCommitteeDraft(
        one_line_verdict="确认通过，目标价99元",
        overall_verdict="pass",
        key_tensions=[],
        inversion_risks=[],
        six_gates=[],
        veto_checklist=[],
        mirror_test=MirrorTestResult(
            passed=True,
            summary="ok",
            statements=[
                MirrorTestStatement(
                    statement_id=sid, prompt_label=lbl, statement="ok", satisfied=True, evidence_ids=["peers.summary"]
                )
                for sid, lbl in MIRROR_CATALOG
            ],
        ),
        stance_guidance=[],
        ai_vs_business_certainty_note="ok",
    )
    enforced = enforce_value_committee_review(
        precheck=pre_bank,
        perspectives=persps,
        missing_roles=[],
        draft=incomplete_draft,
        valuation_synthesis=withheld_vs,
    )
    assert enforced.review_status == "partial"
    assert enforced.overall_verdict == "grey_zone"
    assert "目标价99元" not in enforced.one_line_verdict
    assert validate_value_investing_review(enforced).passed is True
    # Validator must explicitly block forged complete/pass with missing gates or unverified vetoes
    forged = enforced.model_copy(update={"review_status": "complete", "overall_verdict": "pass"})
    assert validate_value_investing_review(forged).passed is False


@pytest.mark.asyncio
async def test_eastmoney_dividends_filters_proposals_dedupes_and_emits_corporate_actions():
    """A9/A12: Proposals excluded from annual_dps, duplicate rows deduped, corporate_actions emitted."""
    provider = EastMoneyProvider()
    fake_rows = [
        # Board proposal (NOT implemented — must go to pending_proposals only)
        {
            "REPORT_DATE": "2026-06-30 00:00:00",
            "EX_DIVIDEND_DATE": None,
            "ASSIGN_PROGRESS": "董事会决议通过",
            "PRETAX_BONUS_RMB": 10.43,
            "BONUS_IT_RATIO": None,
            "IT_RATIO": None,
            "IMPL_PLAN_PROFILE": "10派10.43元(含税)",
        },
        # Duplicate proposal row — must also stay out of realized annual_dps
        {
            "REPORT_DATE": "2026-06-30 00:00:00",
            "EX_DIVIDEND_DATE": None,
            "ASSIGN_PROGRESS": "董事会决议通过",
            "PRETAX_BONUS_RMB": 10.43,
            "BONUS_IT_RATIO": None,
            "IT_RATIO": None,
            "IMPL_PLAN_PROFILE": "10派10.43元(含税)",
        },
        # Implemented FY2025 final + duplicate row (must deduplicate!)
        {
            "REPORT_DATE": "2025-12-31 00:00:00",
            "EX_DIVIDEND_DATE": "2026-07-10 00:00:00",
            "ASSIGN_PROGRESS": "实施分配",
            "PRETAX_BONUS_RMB": 10.03,
            "BONUS_IT_RATIO": 0.0,
            "IT_RATIO": 0.0,
            "IMPL_PLAN_PROFILE": "10派10.03元",
        },
        {
            "REPORT_DATE": "2025-12-31 00:00:00",
            "EX_DIVIDEND_DATE": "2026-07-10 00:00:00",
            "ASSIGN_PROGRESS": "实施分配",
            "PRETAX_BONUS_RMB": 10.03,
            "BONUS_IT_RATIO": 0.0,
            "IT_RATIO": 0.0,
            "IMPL_PLAN_PROFILE": "10派10.03元",
        },
        # Implemented FY2025 interim
        {
            "REPORT_DATE": "2025-06-30 00:00:00",
            "EX_DIVIDEND_DATE": "2026-01-16 00:00:00",
            "ASSIGN_PROGRESS": "实施分配",
            "PRETAX_BONUS_RMB": 10.13,
            "BONUS_IT_RATIO": 0.0,
            "IT_RATIO": 0.0,
            "IMPL_PLAN_PROFILE": "10派10.13元",
        },
    ]
    provider._datacenter = AsyncMock(return_value=fake_rows)  # type: ignore[method-assign]
    info = parse_a_share("600036.SS")
    assert info is not None
    res = await provider._fetch_dividends(info)
    assert res.data["annual_dps"] == {"2025": 2.016}
    assert "2026" not in res.data["annual_dps"]
    assert len(res.data["pending_proposals"]) == 1
    assert len(res.data["corporate_actions"]) == 2
    assert res.data["corporate_actions"][0]["ex_dividend_date"] == "2026-01-16"
    assert res.data["corporate_actions"][1]["ex_dividend_date"] == "2026-07-10"


def test_frontend_print_hardening():
    """A18/A19: no duplicate transcript print, partial readiness disclosure, honest print button."""
    report_html = (REPO_ROOT / "frontend/report.html").read_text(encoding="utf-8")
    report_js = (REPO_ROOT / "frontend/assets/report.js").read_text(encoding="utf-8")
    print_js = (REPO_ROOT / "frontend/assets/report-print.js").read_text(encoding="utf-8")
    print_css = (REPO_ROOT / "frontend/assets/report-print.css").read_text(encoding="utf-8")

    assert "导出 PDF / 打印" in report_html
    # The merged report builds chapter text dynamically. Only the legacy duplicate stays closed.
    assert 'id="report-transcript"' not in report_html
    assert "buildNarrative(content,artifact,renderMarkdown)" in report_js
    assert "data-print-skip-auto-open" in print_js and "data-print-skip-auto-open" in report_js
    assert "report-transcript" in print_js
    assert "report-transcript" in report_js
    assert "partialReason" in print_js
    assert "#report-transcript:not([open])" in print_css
    assert ".value-master-head," in print_css
    assert ".value-master-card,\n  .value-verdict-banner" not in print_css


@pytest.mark.asyncio
async def test_tencent_raw_fallback_uses_six_field_param_and_returns_raw_basis():
    """Tencent fqkline/get requires an empty 6th field (trailing comma) for unadjusted raw bars."""
    provider = EastMoneyProvider()
    seen_params: list[str] = []

    async def _fake_get_json(url: str, params: dict | None = None):
        assert params is not None
        seen_params.append(str(params.get("param") or ""))
        return {
            "code": 0,
            "data": {
                "sh600036": {
                    "day": [
                        ["2024-07-09", "33.99", "34.47", "34.55", "33.72", "621037"],
                        ["2024-07-10", "34.47", "34.68", "35.00", "34.45", "726314"],
                    ]
                }
            },
        }

    provider._get_json = _fake_get_json  # type: ignore[method-assign]
    info = parse_a_share("600036.SS")
    assert info is not None
    rows, basis, warns = await provider._kline_range_tencent_with_meta(
        info, start="2024-07-09", end="2024-07-10", interval="1d", adjust="raw"
    )
    assert len(rows) == 2
    assert basis == "raw"
    assert warns == []
    assert seen_params and seen_params[0].endswith(",")
    assert len(seen_params[0].split(",")) == 6
