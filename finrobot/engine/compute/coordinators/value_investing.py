"""Async DataLayer coordinator building nullable ``ValueYear`` inputs & precheck.

Reads raw multi-year annual rows from ``DataLayer`` WITHOUT passing through
``historical_extractor``'s zero-coercion path, and pairs dated historical
``TOTAL_SHARES`` from ``VALUATION_HISTORY`` so Rule 7 (share dilution) never
falsely compares repeated present-day shares against themselves.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from finrobot.engine.compute.operators.value_investing import build_value_investing_precheck
from finrobot.engine.data.ashare import is_a_share
from finrobot.engine.data.interface import ProviderError
from finrobot.engine.data.layer import DataLayer
from finrobot.engine.data.types import DataType
from finrobot.engine.models.a_share_governance import AShareGovernance
from finrobot.engine.models.financial import (
    CatalystAnalysis,
    FinancialData,
    PeerComps,
    ValuationSynthesis,
)
from finrobot.engine.models.valuation_backtest import ValuationBacktestResult
from finrobot.engine.models.value_investing import ValueInvestingPrecheck, ValueYear
from finrobot.engine.primitives.industry import (
    AShareIndustryKind,
    classify_a_share_industry,
    is_balance_sheet_financial,
    is_bank,
)

logger = logging.getLogger(__name__)


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _parse_date(raw: Any) -> date | None:
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _nearest_dated_shares(
    fiscal_date: date,
    val_rows: list[tuple[date, Decimal]],
    max_gap_days: int = 20,
) -> Decimal | None:
    """Find genuine historical TOTAL_SHARES on or just before ``fiscal_date``."""
    best: Decimal | None = None
    best_gap = max_gap_days + 1
    for d, shares in val_rows:
        gap = (fiscal_date - d).days
        if 0 <= gap <= max_gap_days and gap < best_gap:
            best = shares
            best_gap = gap
    return best


async def prepare_value_investing_precheck(
    *,
    data_layer: DataLayer,
    ticker: str,
    financials: FinancialData | None,
    peers: PeerComps | None = None,
    valuation_synthesis: ValuationSynthesis | None = None,
    governance: AShareGovernance | None = None,
    catalysts: CatalystAnalysis | None = None,
    backtest: ValuationBacktestResult | None = None,
    has_consensus: bool = False,
    price_history_points: int = 0,
    price_as_of_date: date | None = None,
) -> ValueInvestingPrecheck:
    """Gather nullable multi-year statements & independent raw snapshot for screening."""
    warnings: list[str] = []
    board_name: str | None = None
    company_name: str = (financials.company_name if financials and financials.company_name else "") or ticker
    a_share_ticker = is_a_share(ticker)

    # 1. Recover independent raw snapshot fields (pre-reconciliation) from cache/provider
    raw_price: Decimal | None = _dec(financials.market.current_price) if financials else None
    raw_shares: Decimal | None = None
    raw_market_cap: Decimal | None = None
    raw_valuation_date: date | None = None
    raw_dps: Decimal | None = None
    raw_pb: Decimal | None = None
    raw_roe: Decimal | None = None
    raw_ocf: Decimal | None = None
    raw_capex: Decimal | None = None
    quote_ccy = (financials.quote_currency if financials else "CNY").upper()

    try:
        raw_fin = await data_layer.fetch(DataType.FINANCIALS, ticker)
        if raw_fin.provider != "none" and isinstance(raw_fin.data, dict):
            raw_shares = _dec(raw_fin.data.get("raw_total_shares"))
            raw_market_cap = _dec(raw_fin.data.get("raw_market_cap"))
            raw_valuation_date = _parse_date(raw_fin.data.get("raw_valuation_date"))
            raw_pb = _dec(raw_fin.data.get("pb_ratio"))
            raw_roe = _dec(raw_fin.data.get("return_on_equity"))
            raw_rep_ccy = str(
                raw_fin.data.get("financial_currency")
                or raw_fin.data.get("reporting_currency")
                or quote_ccy
            ).upper()
            # Only carry raw cash-flow figures when currency matches quote_ccy (avoid ADR FX mixup)
            if raw_rep_ccy == quote_ccy:
                raw_ocf = _dec(raw_fin.data.get("operating_cash_flow"))
                raw_capex = _dec(raw_fin.data.get("capital_expenditure"))
            if raw_fin.data.get("raw_board_name"):
                board_name = str(raw_fin.data["raw_board_name"]).strip() or None
            if raw_fin.data.get("company_name"):
                company_name = str(raw_fin.data["company_name"]).strip() or company_name
    except (ProviderError, ValueError, KeyError) as exc:
        logger.debug("raw financials snapshot unavailable for value precheck (%s): %s", ticker, exc)

    if board_name is None and backtest is not None and backtest.board_name:
        board_name = backtest.board_name
    if board_name is None and financials is not None and financials.market.industry:
        board_name = financials.market.industry

    # 2. Fetch dated historical shares from VALUATION_HISTORY (for honest Rule 7 dilution)
    dated_shares_series: list[tuple[date, Decimal]] = []
    if a_share_ticker:
        try:
            # Matches valuation_backtest's default fetch_years=8 so SQLite cache is shared
            vh = await data_layer.fetch(DataType.VALUATION_HISTORY, ticker, years=8)
            if vh.provider != "none" and isinstance(vh.data, dict):
                if board_name is None and vh.data.get("board_name"):
                    board_name = str(vh.data["board_name"]).strip() or None
                if (not company_name or company_name == ticker) and vh.data.get("company_name"):
                    company_name = str(vh.data["company_name"]).strip() or company_name
                for row in vh.data.get("rows") or []:
                    if not isinstance(row, dict):
                        continue
                    td = _parse_date(row.get("trade_date"))
                    sh = _dec(row.get("total_shares"))
                    if td is not None and sh is not None and sh > 0:
                        dated_shares_series.append((td, sh))
        except (ProviderError, ValueError, KeyError) as exc:
            logger.debug("valuation_history shares lookup skipped for %s: %s", ticker, exc)

        # Latest completed full-year annual dividend per share (already converted to CNY/share)
        try:
            div_res = await data_layer.fetch(DataType.DIVIDENDS, ticker)
            if div_res.provider != "none" and isinstance(div_res.data, dict):
                annual_divs = div_res.data.get("annual_dividends")
                if isinstance(annual_divs, list) and annual_divs:
                    curr_year_str = str(datetime.now(tz=timezone(timedelta(hours=8))).year)
                    completed = [
                        row for row in annual_divs
                        if isinstance(row, dict) and str(row.get("year") or "") < curr_year_str
                    ]
                    chosen = completed[0] if completed else annual_divs[0]
                    if isinstance(chosen, dict):
                        raw_dps = _dec(chosen.get("dps"))
        except (ProviderError, ValueError, KeyError):
            pass

    # 3. Fetch raw nullable yearly financial rows (10y request so Exemption A <10y check is truthful)
    requested_history_years = 10
    value_years: list[ValueYear] = []
    try:
        yearly_results = await data_layer.fetch_historical(
            DataType.FINANCIALS, ticker, years=requested_history_years
        )
        for res in yearly_results:
            d = res.data if isinstance(res.data, dict) else {}
            fy = _parse_date(d.get("fiscal_year") or d.get("date"))
            if fy is None:
                continue
            # Never trust repeated present-day share counts for historical dilution!
            if d.get("shares_outstanding_is_current_snapshot"):
                shares_dated = _nearest_dated_shares(fy, dated_shares_series)
            else:
                shares_dated = _nearest_dated_shares(fy, dated_shares_series) or _dec(
                    d.get("shares_outstanding")
                )

            eq_parent = _dec(d.get("total_parent_equity"))
            if eq_parent is None:
                eq_parent = _dec(d.get("total_equity"))

            op_inc = _dec(d.get("operating_income"))
            int_gross = _dec(d.get("interest_expense_gross"))
            # Under CAS (EastMoney), OPERATE_PROFIT is after FINANCE_EXPENSE (including interest),
            # so add back gross interest expense to obtain pre-interest EBIT.
            is_cas = (res.provider == "eastmoney") or (d.get("source_provider") == "eastmoney")
            if is_cas and op_inc is not None and int_gross is not None and int_gross > 0:
                ebit_val: Decimal | None = op_inc + int_gross
            else:
                ebit_val = op_inc

            value_years.append(
                ValueYear(
                    fiscal_date=fy,
                    available_at=_parse_date(d.get("notice_date")),
                    revenue=_dec(d.get("revenue")),
                    gross_profit=_dec(d.get("gross_profit")),
                    gross_margin=_dec(d.get("gross_margin")),
                    net_income_parent=_dec(d.get("net_income")),
                    net_margin=_dec(d.get("net_margin")),
                    return_on_equity=_dec(d.get("return_on_equity")),
                    equity_parent=eq_parent,
                    operating_cash_flow=_dec(d.get("operating_cash_flow")),
                    capital_expenditure=_dec(d.get("capital_expenditure")),
                    ebit=ebit_val,
                    interest_expense_gross=int_gross,
                    total_debt=_dec(d.get("total_debt")),
                    total_cash=_dec(d.get("total_cash")),
                    shares_dated=shares_dated,
                    currency=str(d.get("financial_currency") or quote_ccy),
                    source=res.provider,
                )
            )
    except (ProviderError, ValueError, KeyError) as exc:
        logger.info("yearly raw financials unavailable for value precheck (%s): %s", ticker, exc)
        warnings.append("未能拉取多年度原始年报序列，去劣硬指标将按数据不足处理。")

    industry_kind: AShareIndustryKind = classify_a_share_industry(board_name)
    if industry_kind in (AShareIndustryKind.OTHER, AShareIndustryKind.UNKNOWN):
        eng_ind = financials.market.industry if financials else board_name
        eng_sec = financials.market.sector if financials else None
        if is_bank(eng_ind, eng_sec):
            industry_kind = AShareIndustryKind.BANK
        elif is_balance_sheet_financial(eng_ind, eng_sec):
            industry_kind = AShareIndustryKind.INSURER

    return build_value_investing_precheck(
        ticker=ticker,
        company_name=company_name,
        board_name=board_name,
        industry_kind=industry_kind,
        years=value_years,
        financials=financials,
        raw_price=raw_price,
        raw_shares=raw_shares,
        raw_market_cap=raw_market_cap,
        raw_valuation_date=raw_valuation_date,
        price_as_of_date=price_as_of_date,
        raw_dividend_per_share=raw_dps,
        raw_pb=raw_pb,
        raw_roe=raw_roe,
        raw_ocf=raw_ocf,
        raw_capex=raw_capex,
        requested_history_years=requested_history_years,
        peers=peers,
        valuation_synthesis=valuation_synthesis,
        governance=governance,
        catalysts=catalysts,
        backtest=backtest,
        has_consensus=has_consensus,
        price_history_points=price_history_points,
        extra_warnings=warnings,
    )
