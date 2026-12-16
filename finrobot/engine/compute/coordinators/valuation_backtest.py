"""Async DataLayer coordinator for historical A-share valuation backtest.

Shared by both ``GET /api/valuation/backtest/{ticker}`` and the
``equity_research`` pipeline's deterministic ``valuation_backtest`` step.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from finrobot.engine.compute.operators.valuation_backtest import compute_valuation_backtest
from finrobot.engine.data.ashare import is_a_share
from finrobot.engine.data.interface import ProviderError
from finrobot.engine.data.layer import DataLayer
from finrobot.engine.data.providers.eastmoney_provider import parse_a_share
from finrobot.engine.data.types import DataType
from finrobot.engine.models.valuation_backtest import (
    BacktestAdjustmentBasis,
    BacktestMetricRequest,
    BacktestPriceBar,
    CorporateActionEvent,
    ValuationBacktestResult,
    ValuationHistoryRow,
)
from finrobot.engine.primitives.industry import AShareIndustryKind, classify_a_share_industry

logger = logging.getLogger(__name__)


def _years_ago(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, month=2, day=28)


async def run_valuation_backtest(
    data_layer: DataLayer,
    ticker: str,
    *,
    years: int = 5,
    metric: BacktestMetricRequest = "auto",
    board_name_hint: str | None = None,
    company_name_hint: str | None = None,
) -> ValuationBacktestResult:
    """Fetch vendor historical valuations + adjusted daily OHLCV and run causal backtest."""
    parsed_ticker = parse_a_share(ticker)
    if not is_a_share(ticker) or parsed_ticker is None:
        return ValuationBacktestResult(
            available=False,
            ticker=ticker,
            metric_requested=metric,
            data_basis="unavailable",
            data_basis_note="历史估值分位回测当前仅支持 A 股标的（基于东方财富历史日频估值数据）。",
            requested_years=years,
            warnings=[],
        )

    canonical_ticker = parsed_ticker["ticker"]

    # Fetch requested evaluated span + 3-year rolling lookback buffer
    fetch_years = max(4, min(int(years) + 3, 12))
    today = datetime.now(tz=timezone(timedelta(hours=8))).date()
    start_d = _years_ago(today, fetch_years)
    eval_start_d = _years_ago(today, max(1, int(years)))
    end_excl = today + timedelta(days=1)

    # Use canonical years-only kwargs so value_investing shares the exact same SQLite cache slot.
    # Fetch unadjusted ("raw") daily bars + implemented corporate actions (cash dividends &
    # bonus/transfer shares) so the operator computes exact multiplicative gross total returns
    # instead of EastMoney's additive QFQ dividend-subtraction series.
    val_task = data_layer.fetch(
        DataType.VALUATION_HISTORY,
        canonical_ticker,
        years=fetch_years,
    )
    price_task = data_layer.fetch_price_range_payload(
        canonical_ticker, start_d.isoformat(), end_excl.isoformat(), interval="1d", adjust="raw"
    )
    div_task = data_layer.fetch(DataType.DIVIDENDS, canonical_ticker)
    val_res, price_res, div_res = await asyncio.gather(
        val_task, price_task, div_task, return_exceptions=True
    )

    extra_warnings: list[str] = []
    if isinstance(price_res, BaseException):
        # Fallback to standard QFQ range if raw fetch failed
        try:
            price_res = await data_layer.fetch_price_range_payload(
                canonical_ticker, start_d.isoformat(), end_excl.isoformat(), interval="1d"
            )
            extra_warnings.append("未复权行情拉取失败，回退至前复权（qfq）序列计算收益。")
        except Exception as fallback_exc:
            logger.info("backtest price_range failed for %s: %s", canonical_ticker, fallback_exc)
            return ValuationBacktestResult(
                available=False,
                ticker=canonical_ticker,
                metric_requested=metric,
                data_basis="unavailable",
                data_basis_note="历史行情数据获取失败，无法执行估值回测。",
                requested_years=years,
                warnings=[f"历史行情获取失败：{type(fallback_exc).__name__}"],
            )

    raw_bars, price_meta = price_res
    if isinstance(val_res, BaseException) or val_res.provider == "none":
        err_msg = (
            str(val_res)
            if isinstance(val_res, BaseException)
            else str(val_res.data.get("error") or "历史估值不可用")
        )
        logger.info("backtest valuation_history failed for %s: %s", canonical_ticker, err_msg)
        return ValuationBacktestResult(
            available=False,
            ticker=canonical_ticker,
            metric_requested=metric,
            data_basis="unavailable",
            data_basis_note="历史估值数据暂不可用，无法执行估值回测。",
            requested_years=years,
            warnings=["东财历史日频估值数据获取失败或暂无记录。"],
        )

    val_data: dict[str, Any] = val_res.data if isinstance(val_res.data, dict) else {}
    if val_res.from_stale_cache:
        extra_warnings.append("历史估值序列来自过期缓存，请核对最新估值日期。")
    extra_warnings.extend(val_res.warnings or [])
    extra_warnings.extend(price_meta.get("warnings") or [])

    # Prefer EastMoney's Chinese BOARD_NAME over hints that may carry English yfinance industry strings
    em_board = str(val_data.get("board_name")).strip() if val_data.get("board_name") else None
    board_name = em_board or board_name_hint
    company_name = company_name_hint or (
        str(val_data.get("company_name")).strip() if val_data.get("company_name") else None
    )
    industry_kind: AShareIndustryKind = classify_a_share_industry(board_name)

    parsed_val_rows: list[ValuationHistoryRow] = []
    for item in val_data.get("rows") or []:
        if not isinstance(item, dict) or not item.get("trade_date"):
            continue
        try:
            parsed_val_rows.append(
                ValuationHistoryRow(
                    trade_date=date.fromisoformat(str(item["trade_date"])[:10]),
                    pe_ttm=item.get("pe_ttm"),
                    pb_mrq=item.get("pb_mrq"),
                    total_market_cap=item.get("total_market_cap"),
                    total_shares=item.get("total_shares"),
                )
            )
        except (TypeError, ValueError):
            continue

    parsed_bars: list[BacktestPriceBar] = [
        BacktestPriceBar(
            trade_date=b.date,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
        )
        for b in raw_bars
    ]

    parsed_actions: list[CorporateActionEvent] = []
    if not isinstance(div_res, BaseException) and getattr(div_res, "provider", "none") != "none":
        div_data = div_res.data if isinstance(div_res.data, dict) else {}
        for act in div_data.get("corporate_actions") or []:
            if not isinstance(act, dict) or not act.get("ex_dividend_date"):
                continue
            try:
                parsed_actions.append(
                    CorporateActionEvent(
                        ex_dividend_date=date.fromisoformat(str(act["ex_dividend_date"])[:10]),
                        cash_dividend_per_share=float(act.get("cash_dividend_per_share") or 0.0),
                        split_ratio=float(act.get("split_ratio") or 1.0),
                    )
                )
            except (TypeError, ValueError):
                continue
    elif isinstance(div_res, BaseException):
        extra_warnings.append("分红送转事件拉取失败，未复权序列未计入分红再投资。")

    raw_adj = price_meta.get("adjustment_basis")
    if raw_adj in ("total_return", "qfq", "raw", "mixed", "unknown"):
        adj_basis: BacktestAdjustmentBasis = raw_adj
    elif price_meta.get("source_provider") == "yfinance" and price_meta.get("adjusted") is True:
        adj_basis = "total_return"
    elif price_meta.get("adjusted") is True:
        adj_basis = "qfq"
    elif price_meta.get("adjusted") is False:
        adj_basis = "raw"
    else:
        adj_basis = "unknown"

    return compute_valuation_backtest(
        ticker=canonical_ticker,
        price_bars=parsed_bars,
        valuation_rows=parsed_val_rows,
        metric_requested=metric,
        requested_years=years,
        eval_start_date=eval_start_d,
        industry_kind=industry_kind,
        board_name=board_name,
        company_name=company_name,
        data_basis="vendor_historical",
        adjustment_basis=adj_basis,
        price_source=price_meta.get("source_provider"),
        valuation_source=val_res.provider,
        corporate_actions=parsed_actions,
        extra_warnings=extra_warnings,
    )
