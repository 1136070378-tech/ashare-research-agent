"""Pure deterministic Decimal precheck and post-enforcement for value investing review.

Zero I/O, zero LLM calls, Python stdlib + Pydantic only.
Implements:
1. Exact Decimal rigor verification (market cap from independent raw inputs,
   valuation ratios) using ``localcontext(prec=28, rounding=ROUND_HALF_EVEN)``.
2. Exact 7-rule Quality Screen + 3 Exemptions (A/B/C) with strict ``None != 0``
   and A-share financial-sector applicability gating.
3. Deterministic pre-checks for objective Quick Veto red lines (V2/V3/V6/V7).
4. Evidence registry construction for Evidence-ID grounded committee output.
5. Deterministic post-enforcement & prose sanitization so committee outputs can
   never trip ``contract.py`` C2/C3/C7 or override canonical valuation targets.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from typing import Any, Sequence

from finrobot.engine.data.ashare import is_a_share

from finrobot.engine.models.a_share_governance import AShareGovernance
from finrobot.engine.models.financial import (
    CatalystAnalysis,
    FinancialData,
    PeerComps,
    ValuationSynthesis,
)
from finrobot.engine.models.valuation_backtest import ValuationBacktestResult
from finrobot.engine.models.value_investing import (
    ChecklistGate,
    ChecklistGateId,
    DecimalRigorCheck,
    EvidenceItem,
    EvidenceStatement,
    InfoRichnessGrade,
    InversionRisk,
    MasterPerspective,
    MasterTension,
    MirrorStatementId,
    MirrorTestResult,
    MirrorTestStatement,
    QualityRuleId,
    QualityRuleResult,
    QualityScreenResult,
    ReviewStatus,
    StanceAdvice,
    StanceProfileId,
    ValueCommitteeDraft,
    ValueInvestingPrecheck,
    ValueInvestingReview,
    ValueVerdict,
    ValueYear,
    VetoCheckItem,
    VetoRuleId,
    VetoStatus,
)
from finrobot.engine.primitives.industry import AShareIndustryKind, is_a_share_financial_kind

# Canonical metadata for fixed checklist structures
VETO_CATALOG: tuple[tuple[VetoRuleId, str], ...] = (
    ("V1_BUSINESS_UNCLEAR", "说不清楚这家公司怎么赚钱"),
    ("V2_NEG_FCF_3Y", "连续 3 年自由现金流为负且看不到改善"),
    ("V3_INTEGRITY_GOVERNANCE", "管理层或治理存在重大诚信污点"),
    ("V4_MOAT_EROSION", "竞争优势正在被不可逆侵蚀"),
    ("V5_GREATER_FOOL", "需要靠下一个接盘者出更高价赚钱（博傻）"),
    ("V6_SOLVENCY_RUIN", "存在极端偿债/归零风险（高杠杆、负净资产或退市警示）"),
    ("V7_FOMO_HERDING", "买入理由主要是跟风或短期暴涨（FOMO）"),
    ("V8_MIRROR_200_CHARS", "无法用简明核心逻辑完成镜子测试"),
)

GATE_CATALOG: tuple[tuple[ChecklistGateId, str], ...] = (
    ("G1_CIRCLE", "第一关：能力圈（商业模式清晰度）"),
    ("G2_BUSINESS", "第二关：好生意（盈利与现金流特征）"),
    ("G3_MOAT", "第三关：护城河（竞争壁垒深度与趋势）"),
    ("G4_MANAGEMENT", "第四关：管理层与公司治理"),
    ("G5_MARGIN_OF_SAFETY", "第五关：估值与安全边际"),
    ("G6_DISCIPLINE", "第六关：决策纪律与逆向校验"),
)

MIRROR_CATALOG: tuple[tuple[MirrorStatementId, str], ...] = (
    ("M1_BUSINESS", "1. 生意本质"),
    ("M2_MOAT", "2. 护城河与趋势"),
    ("M3_MANAGEMENT", "3. 管理层与治理"),
    ("M4_VALUATION", "4. 安全边际"),
    ("M5_DOWNSIDE", "5. 下行风险底线"),
)

STANCE_CATALOG: tuple[tuple[StanceProfileId, str], ...] = (
    ("aggressive", "激进型"),
    ("balanced", "稳健型"),
    ("conservative", "保守型"),
)

_VERDICT_LABELS: dict[ValueVerdict, str] = {
    "pass": "通过（符合价值投资审查标准）",
    "grey_zone": "灰色地带（存在关键分歧或证据不足，需进一步核查）",
    "reject": "不通过（触发否决红线或未满足价值投资纪律）",
}

_VERDICT_SHORT_LABELS: dict[ValueVerdict, str] = {
    "pass": "通过",
    "grey_zone": "灰色地带",
    "reject": "不通过",
}

_QUALITY_STATUS_ZH: dict[str, str] = {
    "pass": "通过",
    "exempt": "豁免通过",
    "fail": "未通过",
    "not_applicable": "不适用",
    "insufficient_data": "数据不足",
}

_INDUSTRY_ZH: dict[AShareIndustryKind, str] = {
    AShareIndustryKind.BANK: "银行",
    AShareIndustryKind.INSURER: "保险",
    AShareIndustryKind.SECURITIES: "券商",
    AShareIndustryKind.COMMODITY_CYCLICAL: "强周期",
    AShareIndustryKind.OTHER: "一般行业",
    AShareIndustryKind.UNKNOWN: "未分类",
}

# Narrow management disclosure classification so routine regulatory approvals of
# director qualifications do not falsely trigger governance red flags.
_ROUTINE_MGMT_RE = re.compile(
    r"(?:任职资格核准|专门委员会成员调整|选举.*(?:董事|监事)|聘任|换届|联席公司秘书|职工代表监事)"
)
_RISK_MGMT_RE = re.compile(
    r"(?:离任|辞职|免职|解聘|被查|立案|调查|处分|处罚|警示函|监管措施|违规|失信|被执行|留置|非标)"
)

# Strip currency-anchored figures, malformed double decimals, or custom target-price
# phrases (including Chinese postfix "目标价99元" / "合理价值74.72–101.09") from committee
# prose so committee prose can never trip contract.py C2 or invent targets.
_DOUBLE_DECIMAL_RE = re.compile(r"[¥$]\s?\d[\d,]*\.\d{2}\d*\.\d+")
_CURRENCY_AMOUNT_RE = re.compile(
    r"(?:(?<!\w)(?:CNY|RMB|USD|HKD)\s*|[¥￥$]\s?)"
    r"[-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:\s*(?:万亿元?|亿元?|万元?|元|[KMBT](?![a-zA-Z])))?",
    re.IGNORECASE,
)
_TARGET_PHRASE_RE = re.compile(
    r"(?:目标价|公允价值?|合理价(?:值|区间)?|买入价|卖出价|内在价值)\s*"
    r"(?:约|为|区间|看高至|在|[:：])?\s*"
    r"\d{1,4}(?:,\d{3})*(?:\.\d+)?"
    r"(?:\s*[-–—~至]\s*\d{1,4}(?:,\d{3})*(?:\.\d+)?)?"
    r"\s*(?:元|港元|美元|块)?(?:/股)?",
    re.IGNORECASE,
)
_WITHHELD_UPSIDE_RE = re.compile(
    r"(?:隐含(?:上行|下行|空间|涨幅)|上行空间)\s*(?:约|为|达|[:：])?\s*[+-]?\d+(?:\.\d+)?%",
    re.IGNORECASE,
)


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v if v.is_finite() else None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _q2(d: Decimal) -> str:
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def _fmt_pct_dec(ratio: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN
        return f"{_q2(ratio * Decimal('100'))}%"


def _fmt_amount_compact(amount: Decimal, currency: str = "CNY") -> str:
    ccy = (currency or "CNY").upper()
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN
        abs_v = amount.copy_abs()
        if ccy in ("CNY", "RMB"):
            if abs_v >= Decimal("1e12"):
                return f"{_q2(amount / Decimal('1e12'))} 万亿元"
            if abs_v >= Decimal("1e8"):
                return f"{_q2(amount / Decimal('1e8'))} 亿元"
            if abs_v >= Decimal("1e4"):
                return f"{_q2(amount / Decimal('1e4'))} 万元"
            return f"{_q2(amount)} 元"
        if abs_v >= Decimal("1e12"):
            return f"{_q2(amount / Decimal('1e12'))}T {ccy}"
        if abs_v >= Decimal("1e9"):
            return f"{_q2(amount / Decimal('1e9'))}B {ccy}"
        if abs_v >= Decimal("1e6"):
            return f"{_q2(amount / Decimal('1e6'))}M {ccy}"
        return f"{_q2(amount)} {ccy}"


def sanitize_committee_prose(
    text: str,
    *,
    max_len: int | None = None,
    withhold_upside: bool = False,
) -> str:
    """Ensure model prose contains no malformed amounts, custom targets, or length overflows."""
    cleaned = _DOUBLE_DECIMAL_RE.sub("[数值见证据表]", text or "")
    cleaned = _TARGET_PHRASE_RE.sub("[估值参考见主研报]", cleaned)
    if withhold_upside:
        cleaned = _WITHHELD_UPSIDE_RE.sub("[单点目标价已暂缓，不引用隐含空间]", cleaned)
    cleaned = _CURRENCY_AMOUNT_RE.sub("[金额见证据表]", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_len is not None and max_len > 0 and len(cleaned) > max_len:
        cleaned = (cleaned[: max_len - 1].rstrip() + "…") if max_len > 1 else cleaned[:max_len]
    return cleaned


def _is_a_share_st_name(company_name: str, ticker: str) -> tuple[bool, bool]:
    """Return ``(is_any_st_or_delisting, is_delisting_star_st)`` strictly for A-share names."""
    if not company_name or not is_a_share(ticker):
        return False, False
    clean = company_name.strip().upper().replace(" ", "")
    is_delist = bool(
        re.match(r"^(?:\*S?\*?ST|S\*ST|退市)", clean) or clean.endswith("退")
    )
    is_any = is_delist or bool(re.match(r"^(?:S?ST)", clean))
    return is_any, is_delist


def _compute_decimal_rigor(
    *,
    financials: FinancialData | None,
    years: Sequence[ValueYear] = (),
    raw_price: Decimal | None,
    raw_shares: Decimal | None,
    raw_market_cap: Decimal | None,
    raw_valuation_date: date | None = None,
    price_as_of_date: date | None = None,
    raw_dividend_per_share: Decimal | None,
    raw_pb: Decimal | None = None,
    raw_roe: Decimal | None = None,
    raw_ocf: Decimal | None = None,
    raw_capex: Decimal | None = None,
    currency: str,
) -> DecimalRigorCheck:
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN

        mc_status: str = "unavailable"
        mc_dev_str: str | None = None
        mc_note = "上游已做股本/市值对账，缺少独立同日三元组（股价、原始股本、原始市值）用于二次验算。"

        cross_day_quote = (
            raw_valuation_date is not None
            and price_as_of_date is not None
            and raw_valuation_date != price_as_of_date
        )

        if (
            raw_price is not None
            and raw_shares is not None
            and raw_market_cap is not None
            and raw_price > 0
            and raw_shares > 0
            and raw_market_cap > 0
        ):
            calc_cap = raw_price * raw_shares
            dev_pct = ((calc_cap - raw_market_cap).copy_abs() / raw_market_cap) * Decimal("100")
            mc_dev_str = _q2(dev_pct)
            if dev_pct <= Decimal("1"):
                mc_status = "pass"
                mc_note = f"独立十进制验算通过（股价×总股本偏差 {mc_dev_str}% ≤ 1%）。"
            elif dev_pct <= Decimal("5"):
                mc_status = "warning"
                mc_note = f"独立十进制验算轻度偏差 {mc_dev_str}%（1%–5%，可能因跨日行情或股本变动）。"
            elif cross_day_quote:
                mc_status = "warning"
                mc_note = (
                    f"行情快照日（{price_as_of_date}）与估值表日期（{raw_valuation_date}）不一致，"
                    f"股价×总股本与市值快照偏差 {mc_dev_str}%（尚未完成同日对账消歧）。"
                )
            else:
                mc_status = "fail"
                mc_note = f"独立十进制验算偏差 {mc_dev_str}% > 5%，请核查股本或单位口径。"

        price = raw_price or (_dec(financials.market.current_price) if financials else None)
        latest_y = max(years, key=lambda y: y.fiscal_date) if years else None
        pe_str: str | None = None
        ey_str: str | None = None
        pb_str: str | None = None
        roe_str: str | None = None
        fcf_y_str: str | None = None
        div_y_str: str | None = None

        if financials is not None:
            pe_val = _dec(financials.market.pe_ratio)
            if pe_val is not None and pe_val > 0:
                pe_str = f"{_q2(pe_val)}x"
                ey_str = f"{_q2((Decimal('1') / pe_val) * Decimal('100'))}%"

        # Prefer genuine PB_MRQ over stale annual book_value_per_share
        if raw_pb is not None and raw_pb > 0:
            pb_str = f"{_q2(raw_pb)}x"
        elif financials is not None:
            bvps = _dec(financials.valuation.book_value_per_share)
            if price is not None and price > 0 and bvps is not None and bvps > 0:
                pb_val = price / bvps
                pb_str = f"{_q2(pb_val)}x"

        roe = raw_roe
        if roe is None and latest_y is not None:
            if latest_y.return_on_equity is not None:
                roe = latest_y.return_on_equity
            elif (
                latest_y.net_income_parent is not None
                and latest_y.equity_parent is not None
                and latest_y.equity_parent > 0
            ):
                roe = latest_y.net_income_parent / latest_y.equity_parent
        if roe is not None:
            roe_str = _fmt_pct_dec(roe)

        # Only compute FCF yield when cash-flow currency matches quote/market-cap currency
        same_ccy_fin = (
            financials is None
            or financials.reporting_currency.upper() == financials.quote_currency.upper()
        )
        same_ccy_year = (
            latest_y is not None and latest_y.currency.upper() == (currency or "CNY").upper()
        )
        ocf = raw_ocf if raw_ocf is not None else (latest_y.operating_cash_flow if same_ccy_year and latest_y else None)
        capex = raw_capex
        if capex is None and financials is not None and same_ccy_fin:
            capex = _dec(financials.income.capital_expenditure)
        if capex is None and same_ccy_year and latest_y is not None:
            capex = latest_y.capital_expenditure
        mcap = raw_market_cap or (_dec(financials.market.market_cap) if financials else None)
        if ocf is not None and capex is not None and mcap is not None and mcap > 0:
            fcf = ocf - capex.copy_abs()
            fcf_y_str = _fmt_pct_dec(fcf / mcap)
        if price is not None and price > 0 and raw_dividend_per_share is not None and raw_dividend_per_share >= 0:
            div_y_str = _fmt_pct_dec(raw_dividend_per_share / price)

        return DecimalRigorCheck(
            market_cap_status=mc_status,  # type: ignore[arg-type]
            market_cap_deviation_pct=mc_dev_str,
            market_cap_note=mc_note,
            pe_ttm=pe_str,
            earnings_yield_pct=ey_str,
            pb_mrq=pb_str,
            roe_pct=roe_str,
            fcf_yield_pct=fcf_y_str,
            dividend_yield_pct=div_y_str,
            currency=currency,
        )


def _evaluate_quality_screen(
    *,
    years: Sequence[ValueYear],
    industry_kind: AShareIndustryKind,
    requested_history_years: int = 10,
    currency: str = "CNY",
) -> QualityScreenResult:
    """Evaluate the 7 quality-screen hard rules + 3 exemptions with Decimal arithmetic."""
    ordered = sorted(years, key=lambda y: y.fiscal_date)
    is_fin = is_a_share_financial_kind(industry_kind)
    recent_5 = ordered[-5:]

    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN

        # Helper series (strictly preserving None)
        roes: list[Decimal] = []
        for y in ordered[-10:]:
            if y.return_on_equity is not None:
                roes.append(y.return_on_equity)
            elif (
                y.net_income_parent is not None
                and y.equity_parent is not None
                and y.equity_parent > 0
            ):
                roes.append(y.net_income_parent / y.equity_parent)

        gross_margins: list[Decimal] = []
        for y in recent_5:
            if y.gross_margin is not None:
                gross_margins.append(y.gross_margin)
            elif y.gross_profit is not None and y.revenue is not None and y.revenue > 0:
                gross_margins.append(y.gross_profit / y.revenue)

        net_margins: list[Decimal] = []
        for y in ordered[-10:]:
            if y.net_margin is not None:
                net_margins.append(y.net_margin)
            elif y.net_income_parent is not None and y.revenue is not None and y.revenue > 0:
                net_margins.append(y.net_income_parent / y.revenue)

        ocfs_recent2 = [y.operating_cash_flow for y in ordered[-2:] if y.operating_cash_flow is not None]
        latest_gm = gross_margins[-1] if gross_margins else None
        avg_roe = (sum(roes, Decimal("0")) / Decimal(len(roes))) if roes else None
        avg_gm = (sum(gross_margins, Decimal("0")) / Decimal(len(gross_margins))) if gross_margins else None
        avg_nm = (sum(net_margins, Decimal("0")) / Decimal(len(net_margins))) if net_margins else None

        # Precompute cumulative OCF/NI ratio over profitable years (resistant to tiny-NI outliers)
        prof_ocf_sum = Decimal("0")
        prof_ni_sum = Decimal("0")
        prof_years_count = 0
        loss_years_count = 0
        for y in recent_5:
            if y.operating_cash_flow is None or y.net_income_parent is None:
                continue
            if y.net_income_parent <= 0:
                loss_years_count += 1
                continue
            prof_ocf_sum += y.operating_cash_flow
            prof_ni_sum += y.net_income_parent
            prof_years_count += 1
        avg_ocf_ni = (
            (prof_ocf_sum / prof_ni_sum)
            if (prof_years_count >= 1 and prof_ni_sum > 0 and prof_years_count >= loss_years_count)
            else None
        )

        # Exemption C check: high-turnover low-margin (ROE > 20% AND OCF/NI > 1.0)
        exemption_c_ok = (
            not is_fin
            and avg_roe is not None
            and avg_roe > Decimal("0.20")
            and avg_ocf_ni is not None
            and avg_ocf_ni > Decimal("1.0")
        )

        rules: list[QualityRuleResult] = []

        # ── R1: Multi-year average ROE >= 8% (require >= 3 fiscal years to pass) ──
        if avg_roe is None:
            rules.append(
                QualityRuleResult(
                    rule_id="R1_ROE",
                    name="多年平均 ROE",
                    threshold="≥ 8%",
                    value_display="数据不足",
                    status="insufficient_data",
                    valid_years=0,
                    note="缺少可比年度 ROE 与归母净资产记录。",
                )
            )
        elif len(roes) < 3:
            rules.append(
                QualityRuleResult(
                    rule_id="R1_ROE",
                    name="多年平均 ROE",
                    threshold="≥ 8%（至少 3 年）",
                    value_display=f"{_fmt_pct_dec(avg_roe)}（仅 {len(roes)} 年）",
                    status="insufficient_data",
                    valid_years=len(roes),
                    note=f"仅取得 {len(roes)} 个年报期，不足多年均值最低 3 年覆盖门槛，不直接判为通过。",
                )
            )
        elif avg_roe >= Decimal("0.08"):
            rules.append(
                QualityRuleResult(
                    rule_id="R1_ROE",
                    name="多年平均 ROE",
                    threshold="≥ 8%",
                    value_display=_fmt_pct_dec(avg_roe),
                    status="pass",
                    valid_years=len(roes),
                    note=f"基于近 {len(roes)} 个年报期算术均值。",
                )
            )
        else:
            # Exemption A: genuinely <10y history (from a >=10y request) + GM > 30% + latest 2y OCF > 0
            ex_a = (
                requested_history_years >= 10
                and len(ordered) < 10
                and not is_fin
                and latest_gm is not None
                and latest_gm > Decimal("0.30")
                and len(ocfs_recent2) == 2
                and all(v > 0 for v in ocfs_recent2)
            )
            rules.append(
                QualityRuleResult(
                    rule_id="R1_ROE",
                    name="多年平均 ROE",
                    threshold="≥ 8%",
                    value_display=_fmt_pct_dec(avg_roe),
                    status="exempt" if ex_a else "fail",
                    exemption_applied="豁免A（投入期：高毛利>30%且近2年经营现金流为正）" if ex_a else None,
                    valid_years=len(roes),
                    note=f"近 {len(roes)} 年均值低于 8%。",
                )
            )

        # ── R2: Cumulative FCF (up to 5y) >= 0 (require >= 3 fiscal years to pass) ──
        kind_zh = _INDUSTRY_ZH.get(industry_kind, "金融")
        if is_fin:
            rules.append(
                QualityRuleResult(
                    rule_id="R2_FCF_5Y",
                    name="近 5 年累计自由现金流",
                    threshold="≥ 0",
                    value_display="金融业不适用",
                    status="not_applicable",
                    note=f"{kind_zh}商业模式以资产负债表资金运作为主，经营现金流不适用常规 FCF 检验。",
                )
            )
        else:
            fcf_vals: list[Decimal] = []
            for y in recent_5:
                if y.operating_cash_flow is not None and y.capital_expenditure is not None:
                    fcf_vals.append(y.operating_cash_flow - y.capital_expenditure.copy_abs())
            if not fcf_vals:
                rules.append(
                    QualityRuleResult(
                        rule_id="R2_FCF_5Y",
                        name="近 5 年累计自由现金流",
                        threshold="≥ 0",
                        value_display="数据不足",
                        status="insufficient_data",
                        note="缺少可配对的年度经营现金流与资本开支数据。",
                    )
                )
            elif len(fcf_vals) < 3:
                cum_fcf = sum(fcf_vals, Decimal("0"))
                rules.append(
                    QualityRuleResult(
                        rule_id="R2_FCF_5Y",
                        name="近 5 年累计自由现金流",
                        threshold="≥ 0（至少 3 年）",
                        value_display=f"{_fmt_amount_compact(cum_fcf, currency)}（仅 {len(fcf_vals)} 年）",
                        status="insufficient_data" if cum_fcf >= 0 else "fail",
                        valid_years=len(fcf_vals),
                        note=f"仅取得 {len(fcf_vals)} 个完整配对财年（不足近 5 年累计最低 3 年覆盖门槛）。",
                    )
                )
            else:
                cum_fcf = sum(fcf_vals, Decimal("0"))
                rules.append(
                    QualityRuleResult(
                        rule_id="R2_FCF_5Y",
                        name="近 5 年累计自由现金流",
                        threshold="≥ 0",
                        value_display=_fmt_amount_compact(cum_fcf, currency),
                        status="pass" if cum_fcf >= 0 else "fail",
                        valid_years=len(fcf_vals),
                        note=f"基于 {len(fcf_vals)} 个完整配对财年累计（未以 0 填补缺失年份）。",
                    )
                )

        # ── R3: Interest Coverage (EBIT / Gross Interest >= 2x) ──────────────
        if is_fin:
            rules.append(
                QualityRuleResult(
                    rule_id="R3_INTEREST_COV",
                    name="利息覆盖倍数（EBIT/利息）",
                    threshold="≥ 2.0x",
                    value_display="金融业不适用",
                    status="not_applicable",
                    note="银行/保险/证券以利差与资本金经营，不适用非金融利息覆盖检验。",
                )
            )
        else:
            latest_y = ordered[-1] if ordered else None
            ebit = latest_y.ebit if latest_y else None
            int_exp = latest_y.interest_expense_gross if latest_y else None
            if ebit is None or int_exp is None:
                rules.append(
                    QualityRuleResult(
                        rule_id="R3_INTEREST_COV",
                        name="利息覆盖倍数（EBIT/利息）",
                        threshold="≥ 2.0x",
                        value_display="数据不足",
                        status="insufficient_data",
                        note="未披露单独的利息费用（FE_INTEREST_EXPENSE）或营业利润，未拿含汇兑的财务费用替代。",
                    )
                )
            elif int_exp <= 0:
                rules.append(
                    QualityRuleResult(
                        rule_id="R3_INTEREST_COV",
                        name="利息覆盖倍数（EBIT/利息）",
                        threshold="≥ 2.0x",
                        value_display="无正利息负担",
                        status="pass" if ebit > 0 else "fail",
                        valid_years=1,
                        note="最新年报利息费用 ≤ 0。",
                    )
                )
            else:
                cov = ebit / int_exp
                rules.append(
                    QualityRuleResult(
                        rule_id="R3_INTEREST_COV",
                        name="利息覆盖倍数（EBIT/利息）",
                        threshold="≥ 2.0x",
                        value_display=f"{_q2(cov)}x",
                        status="pass" if cov >= Decimal("2.0") else "fail",
                        valid_years=1,
                        note=f"基于 {latest_y.fiscal_date.year} 年报 EBIT 与利息费用。",
                    )
                )

        # ── R4: Long-term Gross Margin >= 15% ────────────────────────────────
        if is_fin:
            rules.append(
                QualityRuleResult(
                    rule_id="R4_GROSS_MARGIN",
                    name="长期毛利率",
                    threshold="≥ 15%",
                    value_display="金融业不适用",
                    status="not_applicable",
                    note="金融行业无传统销售成本与毛利率口径。",
                )
            )
        elif avg_gm is None:
            rules.append(
                QualityRuleResult(
                    rule_id="R4_GROSS_MARGIN",
                    name="长期毛利率",
                    threshold="≥ 15%",
                    value_display="数据不足",
                    status="insufficient_data",
                    note="多年度毛利率数据缺失。",
                )
            )
        elif avg_gm >= Decimal("0.15"):
            rules.append(
                QualityRuleResult(
                    rule_id="R4_GROSS_MARGIN",
                    name="长期毛利率",
                    threshold="≥ 15%",
                    value_display=_fmt_pct_dec(avg_gm),
                    status="pass",
                    valid_years=len(gross_margins),
                    note=f"近 {len(gross_margins)} 年均值。",
                )
            )
        else:
            rules.append(
                QualityRuleResult(
                    rule_id="R4_GROSS_MARGIN",
                    name="长期毛利率",
                    threshold="≥ 15%",
                    value_display=_fmt_pct_dec(avg_gm),
                    status="exempt" if exemption_c_ok else "fail",
                    exemption_applied="豁免C（高周转薄利模式：ROE>20%且 OCF/NI>1.0）" if exemption_c_ok else None,
                    valid_years=len(gross_margins),
                    note=f"近 {len(gross_margins)} 年均值低于 15%。",
                )
            )

        # ── R5: 5Y avg OCF / Net Income >= 0.7 ───────────────────────────────
        if is_fin:
            rules.append(
                QualityRuleResult(
                    rule_id="R5_OCF_NI",
                    name="净现比（OCF / 净利润）",
                    threshold="≥ 0.70",
                    value_display="金融业不适用",
                    status="not_applicable",
                    note="金融业客户存贷款及保费现金流波动大，不适用常规净现比。",
                )
            )
        elif avg_ocf_ni is None:
            note = (
                f"近 5 年亏损财年偏多（亏损 {loss_years_count} 年、盈利 {prof_years_count} 年），无法计算可靠盈利净现比。"
                if loss_years_count > 0
                else "缺少可配对的经营现金流与归母净利润。"
            )
            rules.append(
                QualityRuleResult(
                    rule_id="R5_OCF_NI",
                    name="净现比（OCF / 净利润）",
                    threshold="≥ 0.70",
                    value_display="数据不足",
                    status="insufficient_data",
                    note=note,
                )
            )
        else:
            extra = f"（另有 {loss_years_count} 个亏损年未计入）" if loss_years_count else ""
            rules.append(
                QualityRuleResult(
                    rule_id="R5_OCF_NI",
                    name="净现比（OCF / 净利润）",
                    threshold="≥ 0.70",
                    value_display=_q2(avg_ocf_ni),
                    status="pass" if avg_ocf_ni >= Decimal("0.70") else "fail",
                    valid_years=prof_years_count,
                    note=f"基于 {prof_years_count} 个盈利财年累计 OCF / 累计净利润{extra}。",
                )
            )

        # ── R6: Long-term Net Margin >= 5% ───────────────────────────────────
        if avg_nm is None:
            rules.append(
                QualityRuleResult(
                    rule_id="R6_NET_MARGIN",
                    name="长期净利率",
                    threshold="≥ 5%",
                    value_display="数据不足",
                    status="insufficient_data",
                    note="缺少多年度净利率记录。",
                )
            )
        elif avg_nm >= Decimal("0.05"):
            rules.append(
                QualityRuleResult(
                    rule_id="R6_NET_MARGIN",
                    name="长期净利率",
                    threshold="≥ 5%",
                    value_display=_fmt_pct_dec(avg_nm),
                    status="pass",
                    valid_years=len(net_margins),
                    note=f"基于近 {len(net_margins)} 年均值。",
                )
            )
        else:
            ex_b = (
                not is_fin
                and latest_gm is not None
                and latest_gm > Decimal("0.30")
                and len(net_margins) >= 2
                and net_margins[-1] > Decimal("0")
                and (net_margins[-1] >= Decimal("0.05") or net_margins[-1] > net_margins[-2])
            )
            if ex_b:
                st, ex_label = "exempt", "豁免B（主动低净利：毛利率>30%且近2年净利率回升/达标）"
            elif exemption_c_ok:
                st, ex_label = "exempt", "豁免C（高周转薄利模式：ROE>20%且 OCF/NI>1.0）"
            else:
                st, ex_label = "fail", None
            rules.append(
                QualityRuleResult(
                    rule_id="R6_NET_MARGIN",
                    name="长期净利率",
                    threshold="≥ 5%",
                    value_display=_fmt_pct_dec(avg_nm),
                    status=st,  # type: ignore[arg-type]
                    exemption_applied=ex_label,
                    valid_years=len(net_margins),
                    note=f"近 {len(net_margins)} 年均值低于 5%。",
                )
            )

        # ── R7: Multi-year Share Dilution <= 20% ─────────────────────────────
        dated_shares = [
            (y.fiscal_date, y.shares_dated)
            for y in recent_5
            if y.shares_dated is not None and y.shares_dated > 0
        ]
        if len(dated_shares) < 2:
            rules.append(
                QualityRuleResult(
                    rule_id="R7_DILUTION",
                    name="多年总股本稀释",
                    threshold="≤ 20%",
                    value_display="数据不足",
                    status="insufficient_data",
                    valid_years=len(dated_shares),
                    note="缺少至少两个历史日期的真实总股本快照（已拒绝使用重复的当日股本）。",
                )
            )
        else:
            d0, s0 = dated_shares[0]
            d1, s1 = dated_shares[-1]
            span_y = d1.year - d0.year
            growth = (s1 - s0) / s0
            if span_y < 2 and growth <= Decimal("0.20"):
                rules.append(
                    QualityRuleResult(
                        rule_id="R7_DILUTION",
                        name="多年总股本稀释",
                        threshold="≤ 20%（跨度 ≥ 2 年）",
                        value_display=f"{'+' if growth > 0 else ''}{_fmt_pct_dec(growth)}（跨度 {max(1, span_y)} 年）",
                        status="insufficient_data",
                        valid_years=len(dated_shares),
                        note=f"历史总股本快照仅覆盖 {d0.year} 至 {d1.year}（跨度不足 2 年），暂不直接判为多年未稀释。",
                    )
                )
            else:
                rules.append(
                    QualityRuleResult(
                        rule_id="R7_DILUTION",
                        name="多年总股本稀释",
                        threshold="≤ 20%",
                        value_display=f"{'+' if growth > 0 else ''}{_fmt_pct_dec(growth)}",
                        status="pass" if growth <= Decimal("0.20") else "fail",
                        valid_years=len(dated_shares),
                        note=f"对比 {d0.year} 至 {d1.year}（跨度 {max(1, span_y)} 年）历史总股本变化（未区分送转拆股与增发，超标请核查并购/转增公告）。",
                    )
                )

    passed = sum(1 for r in rules if r.status == "pass")
    failed = sum(1 for r in rules if r.status == "fail")
    exempt = sum(1 for r in rules if r.status == "exempt")
    insuff = sum(1 for r in rules if r.status == "insufficient_data")
    na = sum(1 for r in rules if r.status == "not_applicable")
    summary = (
        f"通过 {passed} 项、豁免 {exempt} 项、未通过 {failed} 项"
        f"（不适用 {na} 项、数据不足 {insuff} 项）。"
    )
    return QualityScreenResult(
        rules=rules,
        passed_count=passed,
        failed_count=failed,
        exempt_count=exempt,
        insufficient_count=insuff,
        not_applicable_count=na,
        summary=summary,
    )


def _compute_info_richness(
    *,
    years: Sequence[ValueYear],
    peers: PeerComps | None,
    governance: AShareGovernance | None,
    catalysts: CatalystAnalysis | None,
    backtest: ValuationBacktestResult | None,
    has_consensus: bool,
    is_financial: bool = False,
) -> tuple[InfoRichnessGrade, list[str]]:
    score = 0
    reasons: list[str] = []
    n_years = len(years)
    if n_years >= 5:
        score += 2
        reasons.append(f"具备 {n_years} 年年报序列")
    elif n_years >= 3:
        score += 1
        reasons.append(f"具备 {n_years} 年年报序列（中等）")
    else:
        reasons.append(f"仅取得 {n_years} 年年报（历史偏短）")

    peer_n = len(peers.peers) if peers and peers.peers else 0
    if peer_n >= 3:
        score += 1
        reasons.append(f"通过校验可比同行 {peer_n} 家")
    else:
        reasons.append("可比同行覆盖偏少")

    if governance is not None and governance.inspected_count > 0:
        score += 1
        reasons.append(f"已检视治理公告 {governance.inspected_count} 份")
    else:
        reasons.append("缺少治理公告覆盖")

    if catalysts is not None and (catalysts.events or catalysts.items_reviewed):
        score += 1
        reasons.append("具备近期新闻/公告催化覆盖")
    if backtest is not None and backtest.available:
        score += 1
        reasons.append(f"具备 {backtest.evaluated_days} 交易日历史估值回测")
    if has_consensus:
        score += 1
        reasons.append("具备同花顺机构 EPS 一致预期")
    if is_financial:
        reasons.append("注：通用覆盖度不含银行/保险专项指标（不良率、拨备覆盖率、净息差、核心一级资本充足率）")

    if score >= 5:
        return "A", reasons
    if score >= 3:
        return "B", reasons
    return "C", reasons


def _build_deterministic_vetoes(
    *,
    ticker: str,
    company_name: str,
    years: Sequence[ValueYear],
    industry_kind: AShareIndustryKind,
    governance: AShareGovernance | None,
    financials: FinancialData | None,
    backtest: ValuationBacktestResult | None,
    price_history_points: int,
    currency: str = "CNY",
) -> dict[VetoRuleId, VetoCheckItem]:
    ordered = sorted(years, key=lambda y: y.fiscal_date)
    is_fin = is_a_share_financial_kind(industry_kind)
    a_share_ticker = is_a_share(ticker)
    out: dict[VetoRuleId, VetoCheckItem] = {}

    # V2: 3 consecutive negative FCF years WITHOUT narrowing improvement
    kind_zh = _INDUSTRY_ZH.get(industry_kind, "金融")
    if is_fin:
        out["V2_NEG_FCF_3Y"] = VetoCheckItem(
            veto_id="V2_NEG_FCF_3Y",
            label=dict(VETO_CATALOG)["V2_NEG_FCF_3Y"],
            status="not_applicable",
            deterministic_locked=True,
            evidence=f"金融板块（{kind_zh}）不适用常规 FCF 否决条款，须另行核查资产质量、拨备覆盖率与资本充足率。",
            evidence_ids=["quality.R2_FCF_5Y"],
        )
    else:
        tail3 = ordered[-3:]
        consecutive_complete = (
            len(tail3) == 3
            and tail3[1].fiscal_date.year == tail3[0].fiscal_date.year + 1
            and tail3[2].fiscal_date.year == tail3[1].fiscal_date.year + 1
            and all(
                y.operating_cash_flow is not None and y.capital_expenditure is not None
                for y in tail3
            )
        )
        if consecutive_complete:
            last3 = [
                (y.fiscal_date.year, y.operating_cash_flow - y.capital_expenditure.copy_abs())  # type: ignore[operator,union-attr]
                for y in tail3
            ]
            if all(val < 0 for _, val in last3):
                # Narrowing improvement check: strictly improving each year AND latest gap < 50% of earliest
                improving = last3[2][1] > last3[1][1] > last3[0][1] and last3[2][1] > last3[0][1] * Decimal("0.5")
                years_desc = "、".join(f"{yr}年{_fmt_amount_compact(v, currency)}" for yr, v in last3)
                if improving:
                    out["V2_NEG_FCF_3Y"] = VetoCheckItem(
                        veto_id="V2_NEG_FCF_3Y",
                        label=dict(VETO_CATALOG)["V2_NEG_FCF_3Y"],
                        status="warning",
                        deterministic_locked=False,
                        evidence=f"近 3 年 FCF 均为负（{years_desc}），但负缺口呈收窄改善趋势，列为重点警示。",
                        evidence_ids=["quality.R2_FCF_5Y"],
                    )
                else:
                    out["V2_NEG_FCF_3Y"] = VetoCheckItem(
                        veto_id="V2_NEG_FCF_3Y",
                        label=dict(VETO_CATALOG)["V2_NEG_FCF_3Y"],
                        status="triggered",
                        deterministic_locked=True,
                        evidence=f"近 3 年自由现金流持续为负且未见明显改善（{years_desc}），触发确定性红线。",
                        evidence_ids=["quality.R2_FCF_5Y"],
                    )
            else:
                out["V2_NEG_FCF_3Y"] = VetoCheckItem(
                    veto_id="V2_NEG_FCF_3Y",
                    label=dict(VETO_CATALOG)["V2_NEG_FCF_3Y"],
                    status="clear",
                    deterministic_locked=True,
                    evidence="近 3 个连续完整财年未出现连续 3 年自由现金流为负。",
                    evidence_ids=["quality.R2_FCF_5Y"],
                )
        else:
            valid_cnt = sum(
                1 for y in ordered if y.operating_cash_flow is not None and y.capital_expenditure is not None
            )
            out["V2_NEG_FCF_3Y"] = VetoCheckItem(
                veto_id="V2_NEG_FCF_3Y",
                label=dict(VETO_CATALOG)["V2_NEG_FCF_3Y"],
                status="unverified",
                deterministic_locked=False,
                evidence=f"最近 3 个连续财年缺少完整配对的 OCF/CapEx（累计有效 {valid_cnt} 年），无法核验连续 3 年负 FCF 红线。",
                evidence_ids=["quality.R2_FCF_5Y"],
            )

    # V3: Integrity / governance signals (strict A-share ST prefix matching — never match 'Costco' etc.)
    is_st_any, is_st_delist = _is_a_share_st_name(company_name, ticker)
    if is_st_any:
        out["V3_INTEGRITY_GOVERNANCE"] = VetoCheckItem(
            veto_id="V3_INTEGRITY_GOVERNANCE",
            label=dict(VETO_CATALOG)["V3_INTEGRITY_GOVERNANCE"],
            status="warning",
            deterministic_locked=False,
            evidence=f"证券简称含风险警示标识（{company_name}），须结合公告核查是否存在诚信或持续经营瑕疵。",
            evidence_ids=["governance.summary"],
        )
    elif governance is None or governance.inspected_count == 0:
        unverified_msg = (
            "本次未取得可核查的巨潮治理公告，无法确认管理层治理记录无污点。"
            if a_share_ticker
            else "本次未取得结构化治理公告记录，须结合定期报告与代理声明核查管理层治理。"
        )
        out["V3_INTEGRITY_GOVERNANCE"] = VetoCheckItem(
            veto_id="V3_INTEGRITY_GOVERNANCE",
            label=dict(VETO_CATALOG)["V3_INTEGRITY_GOVERNANCE"],
            status="unverified",
            deterministic_locked=False,
            evidence=unverified_msg,
            evidence_ids=["governance.summary"],
        )
    else:
        risk_events = []
        routine_mgmt_count = 0
        for e in governance.events:
            if e.category in ("pledge", "control", "holdings"):
                risk_events.append(e)
            elif e.category == "management":
                title = e.title or ""
                if _RISK_MGMT_RE.search(title) or not _ROUTINE_MGMT_RE.search(title):
                    risk_events.append(e)
                else:
                    routine_mgmt_count += 1
        if risk_events:
            cats = sorted({e.category for e in risk_events})
            routine_note = f"（另 {routine_mgmt_count} 项为常规任职资格核准/委员会调整，已不计入红线警示）" if routine_mgmt_count else ""
            out["V3_INTEGRITY_GOVERNANCE"] = VetoCheckItem(
                veto_id="V3_INTEGRITY_GOVERNANCE",
                label=dict(VETO_CATALOG)["V3_INTEGRITY_GOVERNANCE"],
                status="warning",
                deterministic_locked=False,
                evidence=f"近期治理公告检出 {len(risk_events)} 项需关注变动（类别：{', '.join(cats)}）{routine_note}，须结合离任/变动原因核查。",
                evidence_ids=["governance.summary"],
            )

    # V6: Severe solvency / ruin risk
    latest_y = ordered[-1] if ordered else None
    latest_eq = latest_y.equity_parent if latest_y else None
    if is_st_delist:
        out["V6_SOLVENCY_RUIN"] = VetoCheckItem(
            veto_id="V6_SOLVENCY_RUIN",
            label=dict(VETO_CATALOG)["V6_SOLVENCY_RUIN"],
            status="triggered",
            deterministic_locked=True,
            evidence=f"标的当前处于退市风险警示状态（{company_name}），存在显著归零/退市风险。",
            evidence_ids=["governance.summary"],
        )
    elif latest_eq is not None and latest_eq <= 0:
        out["V6_SOLVENCY_RUIN"] = VetoCheckItem(
            veto_id="V6_SOLVENCY_RUIN",
            label=dict(VETO_CATALOG)["V6_SOLVENCY_RUIN"],
            status="triggered",
            deterministic_locked=True,
            evidence=f"最新年报归母净资产为非正值（{_fmt_amount_compact(latest_eq, currency)}），存在资不抵债风险。",
            evidence_ids=["balance.parent_equity"],
        )
    elif (
        not is_fin
        and latest_y is not None
        and latest_y.total_debt is not None
        and latest_y.total_debt > 0
        and latest_y.net_income_parent is not None
    ):
        if latest_y.net_income_parent <= 0 and (
            latest_y.total_cash is None or latest_y.total_debt > latest_y.total_cash
        ):
            out["V6_SOLVENCY_RUIN"] = VetoCheckItem(
                veto_id="V6_SOLVENCY_RUIN",
                label=dict(VETO_CATALOG)["V6_SOLVENCY_RUIN"],
                status="warning",
                deterministic_locked=False,
                evidence=(
                    f"最新年度归母净利润为非正值且存在净有息负债（有息负债 {_fmt_amount_compact(latest_y.total_debt, currency)}），"
                    "须重点评估债务再融资与极端周期偿付风险。"
                ),
                evidence_ids=["quality.R3_INTEREST_COV"],
            )
        elif latest_y.net_income_parent > 0 and latest_y.total_debt > latest_y.net_income_parent * Decimal("5"):
            out["V6_SOLVENCY_RUIN"] = VetoCheckItem(
                veto_id="V6_SOLVENCY_RUIN",
                label=dict(VETO_CATALOG)["V6_SOLVENCY_RUIN"],
                status="warning",
                deterministic_locked=False,
                evidence="有息负债超过最新年度归母净利润的 5 倍，须重点评估债务再融资与极端周期风险。",
                evidence_ids=["quality.R3_INTEREST_COV"],
            )

    # V7: Momentum / FOMO warning (trailing_1y_return_pct is in percentage points, e.g. 60.0 = +60%)
    ret_1y = financials.market.trailing_1y_return_pct if financials else None
    high_val_zone = backtest is not None and backtest.available and backtest.current_quantile is not None and backtest.current_quantile >= 0.75
    if (
        ret_1y is not None
        and price_history_points >= 180
        and ret_1y > 60.0
        and high_val_zone
    ):
        out["V7_FOMO_HERDING"] = VetoCheckItem(
            veto_id="V7_FOMO_HERDING",
            label=dict(VETO_CATALOG)["V7_FOMO_HERDING"],
            status="warning",
            deterministic_locked=False,
            evidence=f"近 1 年累计涨幅达 {ret_1y:+.1f}% 且估值处于历史高估区（≥75% 分位），须严防追高与情绪驱动。",
            evidence_ids=["backtest.current_zone"],
        )

    return out


def build_value_investing_precheck(
    *,
    ticker: str,
    company_name: str,
    board_name: str | None,
    industry_kind: AShareIndustryKind,
    years: Sequence[ValueYear],
    financials: FinancialData | None,
    raw_price: Decimal | None = None,
    raw_shares: Decimal | None = None,
    raw_market_cap: Decimal | None = None,
    raw_valuation_date: date | None = None,
    price_as_of_date: date | None = None,
    raw_dividend_per_share: Decimal | None = None,
    raw_pb: Decimal | None = None,
    raw_roe: Decimal | None = None,
    raw_ocf: Decimal | None = None,
    raw_capex: Decimal | None = None,
    requested_history_years: int = 10,
    peers: PeerComps | None = None,
    valuation_synthesis: ValuationSynthesis | None = None,
    governance: AShareGovernance | None = None,
    catalysts: CatalystAnalysis | None = None,
    backtest: ValuationBacktestResult | None = None,
    has_consensus: bool = False,
    price_history_points: int = 0,
    extra_warnings: Sequence[str] = (),
) -> ValueInvestingPrecheck:
    """Assemble the complete deterministic precheck + frozen evidence registry."""
    currency = financials.quote_currency if financials else "CNY"
    a_share_ticker = is_a_share(ticker)
    snap_source = "东方财富快照" if a_share_ticker else "行情与财报快照"
    annual_source = "东方财富年报" if a_share_ticker else "多年度财报"
    rigor = _compute_decimal_rigor(
        financials=financials,
        years=years,
        raw_price=raw_price,
        raw_shares=raw_shares,
        raw_market_cap=raw_market_cap,
        raw_valuation_date=raw_valuation_date,
        price_as_of_date=price_as_of_date,
        raw_dividend_per_share=raw_dividend_per_share,
        raw_pb=raw_pb,
        raw_roe=raw_roe,
        raw_ocf=raw_ocf,
        raw_capex=raw_capex,
        currency=currency,
    )
    quality = _evaluate_quality_screen(
        years=years,
        industry_kind=industry_kind,
        requested_history_years=requested_history_years,
        currency=currency,
    )
    grade, grade_reasons = _compute_info_richness(
        years=years,
        peers=peers,
        governance=governance,
        catalysts=catalysts,
        backtest=backtest,
        has_consensus=has_consensus,
        is_financial=is_a_share_financial_kind(industry_kind),
    )
    det_vetoes = _build_deterministic_vetoes(
        ticker=ticker,
        company_name=company_name,
        years=years,
        industry_kind=industry_kind,
        governance=governance,
        financials=financials,
        backtest=backtest,
        price_history_points=price_history_points,
        currency=currency,
    )

    # Build frozen evidence registry referenced by ID in LLM outputs
    registry: dict[str, EvidenceItem] = {}

    def _reg(eid: str, label: str, value: str, period: str = "", source: str = "") -> None:
        registry[eid] = EvidenceItem(id=eid, label=label, value=value, period=period, source=source)

    kind_zh = _INDUSTRY_ZH.get(industry_kind, industry_kind.value)
    _reg(
        "company.profile",
        "公司与行业",
        f"{company_name or ticker}（{ticker}，板块：{board_name or '未披露'}，分类：{kind_zh}）",
        source=snap_source,
    )
    _reg("rigor.market_cap", "市值独立验算", rigor.market_cap_note, source="Decimal 独立乘法验算")
    if rigor.pe_ttm:
        _reg(
            "rigor.pe_ttm",
            "PE(TTM) / 盈利收益率",
            f"{rigor.pe_ttm}（盈利收益率 {rigor.earnings_yield_pct}）",
            source="数据源估值快照（非独立重算）",
        )
    if rigor.pb_mrq:
        pb_label = "市净率 PB(MRQ)" if (raw_pb is not None and raw_pb > 0) else "市净率 PB（年报 BVPS 估算）"
        pb_src = "东财 PB(MRQ) 估值表" if (raw_pb is not None and raw_pb > 0) else "年报 BVPS 估算（非 MRQ）"
        _reg("rigor.pb_mrq", pb_label, rigor.pb_mrq, source=pb_src)
    if rigor.roe_pct:
        _reg("rigor.roe", "最新年度 ROE", rigor.roe_pct, source=annual_source)
    if rigor.fcf_yield_pct:
        _reg("rigor.fcf_yield", "自由现金流收益率", rigor.fcf_yield_pct, source="Decimal 核算")
    if rigor.dividend_yield_pct:
        _reg("rigor.dividend_yield", "股息率（已实施年度分红）", rigor.dividend_yield_pct, source="东方财富分红" if a_share_ticker else "分红历史")

    ordered_years = sorted(years, key=lambda y: y.fiscal_date)
    latest_y = ordered_years[-1] if ordered_years else None
    if latest_y is not None and latest_y.equity_parent is not None:
        _reg(
            "balance.parent_equity",
            "最新年度归母净资产",
            _fmt_amount_compact(latest_y.equity_parent, latest_y.currency or currency),
            period=str(latest_y.fiscal_date.year),
            source=annual_source,
        )

    for rule in quality.rules:
        st_zh = _QUALITY_STATUS_ZH.get(rule.status, rule.status)
        _reg(
            f"quality.{rule.rule_id}",
            f"去劣规则：{rule.name}",
            f"{rule.value_display}（门槛 {rule.threshold}，判定：{st_zh}{'；' + rule.exemption_applied if rule.exemption_applied else ''}）",
            period=f"{rule.valid_years}年" if rule.valid_years else "",
            source="多年度年报 Decimal 核算",
        )

    if valuation_synthesis is not None:
        if valuation_synthesis.valuation_withheld:
            method_bits = "、".join(
                f"{m.name} {m.mid:.2f}" for m in valuation_synthesis.methods[:4]
            )
            val_desc = (
                f"主研报单点目标价已暂缓公布（置信度 {valuation_synthesis.confidence}，不引用隐含上行空间）；"
                f"分项方法参考：{method_bits or '见主研报'}"
            )
        else:
            wp = valuation_synthesis.weighted_price
            up = valuation_synthesis.upside_downside
            val_desc = (
                f"锚定方法 {valuation_synthesis.anchor_method or '综合'}，置信度 {valuation_synthesis.confidence}，"
                f"隐含空间 {up * 100:+.1f}%"
                if up is not None
                else f"置信度 {valuation_synthesis.confidence}（{valuation_synthesis.anchor_method or '综合'}）"
            )
            if wp is not None and valuation_synthesis.target_low and valuation_synthesis.target_high:
                val_desc += f"，估值区间 {valuation_synthesis.target_low:.2f}–{valuation_synthesis.target_high:.2f} {currency}"
        _reg("valuation.synthesis", "确定性估值综合", val_desc, source="估值综合引擎")

    if peers is not None and peers.peers:
        p_names = ", ".join(p.ticker for p in peers.peers[:6])
        pe_m = f"{peers.median_pe:.1f}x" if peers.median_pe else "缺失"
        pb_m = f"{peers.median_pb:.2f}x" if peers.median_pb else "缺失"
        _reg(
            "peers.summary",
            "可比同行对比",
            f"纳入 {len(peers.peers)} 家同行（{p_names}），同行中位 PE {pe_m}、同行中位 PB {pb_m}",
            source="同行对比步骤",
        )

    if governance is not None:
        if governance.ownership and governance.ownership.controllers:
            ctrl = "、".join(governance.ownership.controllers)
        else:
            ctrl = "数据源未列出实控人（可能为无实际控制人，须核对定期报告）"
        holders_part = ""
        if governance.ownership and governance.ownership.holders:
            top_h = []
            for h in governance.ownership.holders[:5]:
                pct_s = f"{h.percent:.2f}%" if h.percent is not None else "比例未披露"
                nominee_note = "（名义持有人）" if "中央结算" in h.name else ""
                top_h.append(f"{h.name}{nominee_note} {pct_s}")
            holders_part = f"；前五大股东（截至 {governance.ownership.holder_date or '最新季报'}）：{'、'.join(top_h)}"
        ev_cnt = len(governance.events)
        ev_types = "、".join(sorted({e.category for e in governance.events})) if governance.events else "无"
        _reg(
            "governance.summary",
            "股权与治理公告",
            f"实控人：{ctrl}{holders_part}；已检视公告 {governance.inspected_count} 份，筛出治理事件 {ev_cnt} 项（{ev_types}）",
            source="东方财富 F10 / 巨潮资讯",
        )
    else:
        _reg("governance.summary", "股权与治理公告", "本次未取得治理公告快照", source="数据缺失")

    if catalysts is not None:
        _reg(
            "catalysts.summary",
            "近期新闻与公告催化",
            f"整体情绪 {catalysts.overall_sentiment}（净分 {catalysts.net_sentiment:+.2f}），筛出催化事件 {len(catalysts.events)} 项",
            source="新闻与交易所公告",
        )

    if backtest is not None and backtest.available:
        _reg(
            "backtest.current_zone",
            "历史估值分位回测",
            backtest.current_zone_summary or f"评估 {backtest.evaluated_days} 个交易日，指标 {backtest.metric_used}",
            period=f"{backtest.evaluation_start}..{backtest.evaluation_end}",
            source=f"历史估值回测（{backtest.data_basis}）",
        )

    return ValueInvestingPrecheck(
        ticker=ticker,
        company_name=company_name,
        board_name=board_name,
        industry_kind=industry_kind.value,
        info_richness_grade=grade,
        info_richness_reasons=grade_reasons,
        decimal_rigor=rigor,
        quality_screen=quality,
        deterministic_vetoes=det_vetoes,
        evidence_registry=registry,
        warnings=list(extra_warnings),
    )


def enforce_value_committee_review(
    *,
    precheck: ValueInvestingPrecheck,
    perspectives: Sequence[MasterPerspective],
    missing_roles: Sequence[str],
    draft: ValueCommitteeDraft | None,
    canonical_verdict: str | None = None,
    valuation_synthesis: ValuationSynthesis | None = None,
    extra_warnings: Sequence[str] = (),
) -> ValueInvestingReview:
    """Apply deterministic sanitization, coverage tracking, and hard verdict overrides."""
    valid_ids = set(precheck.evidence_registry)
    warnings: list[str] = [*precheck.warnings, *extra_warnings]
    is_target_withheld = bool(
        valuation_synthesis is not None and valuation_synthesis.valuation_withheld
    )

    def _clean_ids(ids: Sequence[str]) -> list[str]:
        return [eid for eid in dict.fromkeys(ids) if eid in valid_ids][:6]

    def _clean_prose(text: str, *, max_len: int | None = None) -> str:
        return sanitize_committee_prose(
            text, max_len=max_len, withhold_upside=is_target_withheld
        )

    def _clean_stmt(s: EvidenceStatement) -> EvidenceStatement:
        return EvidenceStatement(
            text=_clean_prose(s.text, max_len=600) or "依据证据表记录。",
            evidence_ids=_clean_ids(s.evidence_ids),
        )

    # Deduplicate and sanitize surviving specialist perspectives
    seen_roles: set[str] = set()
    clean_perspectives: list[MasterPerspective] = []
    for p in perspectives:
        if p.role in seen_roles:
            continue
        seen_roles.add(p.role)
        clean_perspectives.append(
            MasterPerspective(
                role=p.role,
                master_name=p.master_name,
                dimension=p.dimension,
                score=p.score,
                verdict=p.verdict,
                core_judgment=_clean_prose(p.core_judgment, max_len=400) or p.core_judgment[:400],
                moat_or_trend=_clean_prose(p.moat_or_trend, max_len=240),
                key_points=[_clean_stmt(pt) for pt in p.key_points[:6]],
                counterpoints=[_clean_stmt(cp) for cp in p.counterpoints[:5]],
                master_question=_clean_prose(p.master_question, max_len=240),
                data_gaps=[
                    g_clean
                    for g in p.data_gaps[:5]
                    if (g_clean := _clean_prose(g, max_len=240))
                ],
            )
        )

    masters_completed = len(clean_perspectives)
    composite_score = (
        round(sum(p.score for p in clean_perspectives) / masters_completed, 1)
        if masters_completed > 0
        else None
    )

    # Build complete 8-item veto list preserving deterministic locks
    draft_veto_map: dict[VetoRuleId, VetoCheckItem] = {}
    if draft is not None:
        for item in draft.veto_checklist:
            if item.veto_id not in draft_veto_map:
                draft_veto_map[item.veto_id] = item

    final_vetoes: list[VetoCheckItem] = []
    for vid, vlabel in VETO_CATALOG:
        det = precheck.deterministic_vetoes.get(vid)
        llm_v = draft_veto_map.get(vid)
        if det is not None and (det.deterministic_locked or det.status == "triggered"):
            # Deterministic hard lock wins unconditionally (LLM cannot downgrade triggered -> clear)
            final_vetoes.append(
                det.model_copy(update={"evidence_ids": _clean_ids(det.evidence_ids)})
            )
        elif llm_v is not None:
            status: VetoStatus = llm_v.status
            if det is not None and det.status == "warning" and status in ("clear", "unverified"):
                status = "warning"
            elif det is not None and det.status == "unverified" and status == "clear":
                status = "unverified"
            evidence = _clean_prose(llm_v.evidence, max_len=400)
            if det is not None and det.evidence and det.evidence not in evidence:
                evidence = f"{det.evidence} {evidence}".strip()
            final_vetoes.append(
                VetoCheckItem(
                    veto_id=vid,
                    label=vlabel,
                    status=status,
                    deterministic_locked=False,
                    evidence=evidence or (det.evidence if det else "已核查。"),
                    evidence_ids=_clean_ids([*(det.evidence_ids if det else []), *llm_v.evidence_ids]),
                )
            )
        elif det is not None:
            final_vetoes.append(
                det.model_copy(update={"evidence_ids": _clean_ids(det.evidence_ids)})
            )
        else:
            final_vetoes.append(
                VetoCheckItem(
                    veto_id=vid,
                    label=vlabel,
                    status="unverified",
                    deterministic_locked=False,
                    evidence="委员会综合未返回该项定性评估，暂标为未核验。",
                    evidence_ids=[],
                )
            )

    # Clean mirror test (guarantee 5 unique statements if draft provided)
    final_mirror: MirrorTestResult | None = None
    if draft is not None and draft.mirror_test is not None:
        m_map = {s.statement_id: s for s in draft.mirror_test.statements}
        stmts: list[MirrorTestStatement] = []
        for sid, plabel in MIRROR_CATALOG:
            src = m_map.get(sid)
            if src is not None:
                stmts.append(
                    MirrorTestStatement(
                        statement_id=sid,
                        prompt_label=plabel,
                        statement=_clean_prose(src.statement, max_len=220) or "证据不足，暂无法完整陈述。",
                        satisfied=src.satisfied,
                        evidence_ids=_clean_ids(src.evidence_ids),
                    )
                )
            else:
                stmts.append(
                    MirrorTestStatement(
                        statement_id=sid,
                        prompt_label=plabel,
                        statement="缺少足够证据完成该句陈述。",
                        satisfied=False,
                        evidence_ids=[],
                    )
                )
        passed_mirror = bool(draft.mirror_test.passed) and all(s.satisfied for s in stmts)
        final_mirror = MirrorTestResult(
            passed=passed_mirror,
            summary=_clean_prose(draft.mirror_test.summary, max_len=260)
            or ("五句镜子测试全部满足。" if passed_mirror else "五句镜子测试存在未满足项，按纪律不可直接通过。"),
            statements=stmts,
        )

    # Clean 6 gates
    final_gates: list[ChecklistGate] = []
    if draft is not None:
        g_map = {g.gate_id: g for g in draft.six_gates}
        for gid, gname in GATE_CATALOG:
            g = g_map.get(gid)
            if g is not None:
                final_gates.append(
                    ChecklistGate(
                        gate_id=gid,
                        name=gname,
                        score=g.score,
                        judgment=_clean_prose(g.judgment, max_len=260) or "见四大师分项分析。",
                        evidence_ids=_clean_ids(g.evidence_ids),
                    )
                )

    # Clean tensions & inversion risks
    final_tensions = [
        MasterTension(
            topic=_clean_prose(t.topic, max_len=120) or t.topic[:120],
            sides=_clean_prose(t.sides, max_len=320) or t.sides[:320],
            implication=_clean_prose(t.implication, max_len=240) or t.implication[:240],
            evidence_ids=_clean_ids(t.evidence_ids),
        )
        for t in (draft.key_tensions[:5] if draft else [])
    ]
    final_inversions = [
        InversionRisk(
            failure_path=_clean_prose(r.failure_path, max_len=260) or r.failure_path[:260],
            likelihood=r.likelihood,
            impact=r.impact,
            evidence_ids=_clean_ids(r.evidence_ids),
        )
        for r in (draft.inversion_risks[:5] if draft else [])
    ]

    # Clean 3 stance profiles — attach canonical range ONLY when target is NOT withheld
    val_ref = ""
    if valuation_synthesis is not None:
        if valuation_synthesis.valuation_withheld:
            val_ref = "主研报单点目标价已暂缓公布（不含自设目标价，请结合分项方法与定性纪律判断）。"
        elif valuation_synthesis.target_low and valuation_synthesis.target_high:
            val_ref = (
                f"参考主研报估值区间（不含自设目标价）："
                f"{valuation_synthesis.target_low:.2f}–{valuation_synthesis.target_high:.2f}"
            )

    final_stances: list[StanceAdvice] = []
    if draft is not None:
        st_map = {s.profile: s for s in draft.stance_guidance}
        for pid, plabel in STANCE_CATALOG:
            st = st_map.get(pid)
            if st is not None:
                final_stances.append(
                    StanceAdvice(
                        profile=pid,
                        label=plabel,
                        action=_clean_prose(st.action, max_len=220) or st.action[:220],
                        condition=_clean_prose(st.condition, max_len=260) or st.condition[:260],
                        valuation_reference=val_ref,
                    )
                )

    # Strict synthesis completeness check: a review is "complete" ONLY when all 4
    # specialists AND all required Lead catalogs (6 gates, 3 stances, 5 mirror statements,
    # and every non-deterministic veto) were genuinely returned.
    incomplete_sections: list[str] = []
    if draft is not None:
        if len(final_gates) < len(GATE_CATALOG):
            incomplete_sections.append(f"买入前六关仅返回 {len(final_gates)}/6 项")
        if len(final_stances) < len(STANCE_CATALOG):
            incomplete_sections.append(f"三档投资立场仅返回 {len(final_stances)}/3 项")
        mirror_ids_supplied = (
            {s.statement_id for s in draft.mirror_test.statements}
            if draft.mirror_test is not None
            else set()
        )
        if len(mirror_ids_supplied) < len(MIRROR_CATALOG):
            incomplete_sections.append(f"镜子测试仅返回 {len(mirror_ids_supplied)}/5 句")
        missing_vetoes_from_lead = [
            vid
            for vid, _ in VETO_CATALOG
            if vid not in draft_veto_map and vid not in precheck.deterministic_vetoes
        ]
        if missing_vetoes_from_lead:
            incomplete_sections.append(f"快速否决清单漏填 {len(missing_vetoes_from_lead)} 项")
        if incomplete_sections:
            warnings.append(
                "委员会综合输出结构不完整（" + "；".join(incomplete_sections) + "），已降级为部分完成状态。"
            )

    draft_complete = draft is not None and not incomplete_sections
    if draft_complete and masters_completed == 4:
        review_status: ReviewStatus = "complete"
    elif masters_completed >= 1 or draft is not None:
        review_status = "partial"
    else:
        review_status = "unavailable"

    # ── Deterministic Verdict Precedence ─────────────────────────────────────
    override_reasons: list[str] = []
    triggered_vetoes = [v for v in final_vetoes if v.status == "triggered"]
    unverified_vetoes = [v for v in final_vetoes if v.status == "unverified"]

    verdict: ValueVerdict | None
    if triggered_vetoes:
        verdict = "reject"
        if draft is None or draft.overall_verdict != "reject":
            override_reasons.append(
                f"触发 {len(triggered_vetoes)} 条快速否决红线（{'、'.join(v.label for v in triggered_vetoes)}），代码强制裁定为「不通过」。"
            )
    elif draft is None:
        verdict = None
        override_reasons.append("四大师综合步骤未能完成，保留确定性去劣指标与红线预检，不输出委员会综合裁决。")
    else:
        verdict = draft.overall_verdict
        if draft.overall_verdict == "pass":
            # Evaluate ALL discipline gates without short-circuiting so every reason is surfaced
            if final_mirror is not None and not final_mirror.passed:
                override_reasons.append("镜子测试存在未满足项，按纪律由「通过」降级为「灰色地带」。")
            if precheck.info_richness_grade == "C":
                override_reasons.append("信息丰富度为 C 级（资料稀缺），按诚实留白纪律由「通过」降级为「灰色地带」。")
            if review_status != "complete":
                detail_note = (
                    "；".join(incomplete_sections)
                    if incomplete_sections
                    else f"仅完成 {masters_completed}/4 位大师视角"
                )
                override_reasons.append(
                    f"审查结构未完整闭环（{detail_note}），按完整性纪律由「通过」降级为「灰色地带」。"
                )
            if len(unverified_vetoes) >= 2:
                override_reasons.append(
                    f"快速否决清单尚有 {len(unverified_vetoes)} 项处于「未核验」状态，按保守纪律由「通过」降级为「灰色地带」。"
                )
            if precheck.quality_screen.failed_count >= 2:
                override_reasons.append(
                    f"7 条去劣硬指标有 {precheck.quality_screen.failed_count} 项未通过（未豁免），由「通过」降级为「灰色地带」。"
                )
            if override_reasons:
                verdict = "grey_zone"

    enforced_label = (
        _VERDICT_LABELS[verdict]
        if verdict is not None
        else "委员会综合暂不可用（已保留确定性初筛与红线记录）"
    )

    if override_reasons and verdict == "reject":
        one_line = f"按快速否决红线纪律裁定为「不通过」：{'；'.join(v.label for v in triggered_vetoes)}。"
    elif draft is not None:
        one_line = _clean_prose(draft.one_line_verdict, max_len=240)
        if override_reasons and verdict is not None:
            short_zh = _VERDICT_SHORT_LABELS.get(verdict, verdict)
            one_line = f"【代码规则复核：{short_zh}】{one_line}"
    else:
        one_line = f"确定性去劣初筛完成（{precheck.quality_screen.summary}），多视角综合暂不可用。"

    # Explicit reconciliation note whenever value verdict and canonical valuation call diverge
    divergence_note = ""
    if verdict is not None and canonical_verdict in ("BUY", "HOLD", "SELL"):
        if canonical_verdict == "BUY" and verdict == "reject":
            divergence_note = (
                "提示：主研报基于估值综合给出 BUY，但价值投资委员会因红线/长期质量纪律裁定「不通过」——"
                "前者衡量当前价格相对模型估值的折价，后者衡量生意与治理是否满足长期价值投资门槛，两者视角不同，请重点核查触发红线。"
            )
        elif canonical_verdict == "SELL" and verdict == "pass":
            divergence_note = (
                "提示：价值投资委员会认为生意质量与护城河「通过」，但主研报估值综合显示当前定价偏贵（SELL）——"
                "好公司同样需要等待合理安全边际。"
            )
        elif canonical_verdict == "BUY" and verdict == "grey_zone":
            divergence_note = (
                "提示：主研报估值综合给出 BUY，但价值投资委员会因关键分歧或证据缺口评为「灰色地带」，"
                "建议在核实争议项后再决定仓位。"
            )

    certainty_note = (
        sanitize_committee_prose(draft.ai_vs_business_certainty_note)
        if draft is not None
        else f"当前信息丰富度评级为 {precheck.info_richness_grade} 级。资料多寡仅代表 AI 检索覆盖度，不代表商业模式的真实投资确定性。"
    )

    return ValueInvestingReview(
        review_status=review_status,
        masters_completed=masters_completed,
        masters_total=4,
        missing_roles=list(missing_roles),
        overall_verdict=verdict,
        enforced_verdict_label=enforced_label,
        verdict_override_reasons=override_reasons,
        one_line_verdict=one_line,
        composite_score=composite_score,
        composite_denominator=masters_completed,
        info_richness_grade=precheck.info_richness_grade,
        info_richness_reasons=precheck.info_richness_reasons,
        ai_vs_business_certainty_note=certainty_note,
        canonical_divergence_note=divergence_note,
        decimal_rigor=precheck.decimal_rigor,
        quality_screen=precheck.quality_screen,
        perspectives=clean_perspectives,
        key_tensions=final_tensions,
        inversion_risks=final_inversions,
        six_gates=final_gates,
        veto_checklist=final_vetoes,
        mirror_test=final_mirror,
        stance_guidance=final_stances,
        evidence_registry=precheck.evidence_registry,
        warnings=list(dict.fromkeys(w for w in warnings if w)),
    )
