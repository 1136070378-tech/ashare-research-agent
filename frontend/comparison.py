"""A-share comparison over EastMoney annual filings or explicitly selected artifacts."""
from __future__ import annotations

import asyncio
import math
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, Field

from finrobot.engine.data.interface import ProviderError
from finrobot.engine.data.providers.eastmoney_provider import EastMoneyProvider, parse_a_share
from finrobot.engine.data.types import DataType
from finrobot.engine.primitives.industry import ashare_industry, is_balance_sheet_financial


class Selection(BaseModel):
    ticker: str = Field(min_length=1, max_length=32)
    artifact: str | None = Field(None, min_length=1, max_length=128)


class CompareRequest(BaseModel):
    stocks: Annotated[list[Selection], Field(min_length=2, max_length=5)]


FIELDS = ("revenue", "net_income", "operating_cash_flow", "capital_expenditure",
          "gross_margin", "operating_margin", "return_on_equity")


def number(v):
    return v if type(v) in (int, float) and math.isfinite(v) else None


def snapshot(artifact) -> tuple[dict, dict, str, list[str]]:
    raw = artifact.inputs.raw_data or {}
    history = artifact.outputs.structured.get("historical_metrics") or {}
    if history.get("currency") != "CNY" or history.get("data_source") != "eastmoney":
        raise ValueError("Missing comparable financials")
    years = {}
    missing = history.get("missing_amounts") or []
    for i, yr in enumerate(history.get("years") or []):
        row = {}
        for key in FIELDS:
            values = history.get(key) or []
            value = number(values[i]) if i < len(values) else None
            # Older historical extractors use 0 for missing absolute amounts.
            absent = key in missing[i] if i < len(missing) else key in FIELDS[:4] and value == 0
            row[key] = None if absent else value
        years[str(yr)] = row
    market = raw.get("market") or {}
    quote = {"company_name": raw.get("company_name"), "industry": market.get("industry")}
    if raw.get("quote_currency") == raw.get("reporting_currency") == "CNY":
        quote["pe_ratio"] = market.get("quote_pe_ttm") if market.get("quote_date") else market.get("pe_ratio")
        quote["pb_ratio"] = market.get("quote_pb_mrq")
        quote["trade_date"] = market.get("quote_date")
    notes = [] if missing else ["历史快照中无法区分缺失与真实零值的金额按缺失处理。"]
    if raw.get("quote_currency") != "CNY":
        notes.append("旧报告行情币种不同，仅比较人民币年报。")
    return years, quote, str(artifact.meta.created_at)[:10], notes


def live(payload: dict) -> tuple[dict, dict, str, list[str]]:
    quote = payload.get("valuation_snapshot") or {}
    years = {}
    for record in payload.get("yearly_data") or []:
        period = str(record.get("date") or "")
        if not period.endswith("-12-31") or record.get("financial_currency") != "CNY":
            continue
        years[period[:4]] = {key: number(record.get(key)) for key in FIELDS}
    return years, quote, quote.get("trade_date") or "", []


async def compare(body: CompareRequest, store) -> dict:
    tickers = [parse_a_share(stock.ticker) for stock in body.stocks]
    if any(not t or not t["code"].isascii() for t in tickers):
        raise HTTPException(400, "请输入有效的 A 股代码。")
    if len({t["code"] for t in tickers}) != len(tickers):
        raise HTTPException(400, "同一公司只能加入一次。")
    provider = EastMoneyProvider(timeout=8) if any(not s.artifact for s in body.stocks) else None
    slots = asyncio.Semaphore(2)

    async def read(stock: Selection, info: dict) -> dict:
        ticker = info["ticker"]
        try:
            if stock.artifact:
                saved = await store.get(stock.artifact)
                if (not saved or saved.type != "equity_research"
                        or parse_a_share(saved.ticker) != info):
                    return {"ticker": ticker, "error": "报告不存在或与代码不匹配，请重新选择。"}
                years, quote, date, notes = snapshot(saved)
            else:
                async with slots:
                    result = await asyncio.wait_for(provider.fetch(ticker, DataType.FINANCIALS, years=5), 15)
                years, quote, date, notes = live(result.data)
                if result.warnings:
                    notes.append("部分报表或行情未返回，缺失值不参与比较。")
            years = {y: r for y, r in years.items() if r["revenue"] is not None or r["net_income"] is not None}
            if not years:
                raise ValueError("No annual filings")
            name = quote.get("company_name")
            industry = ashare_industry(quote.get("industry"), name)
            financial = is_balance_sheet_financial(industry)
            for y, row in years.items():
                prev = years.get(str(int(y) - 1), {})
                for key in ("revenue", "net_income"):
                    base = prev.get(key)
                    row[key + "_growth"] = row[key] / base - 1 if base and base > 0 and row[key] is not None else None
                if financial:
                    for key in ("gross_margin", "operating_margin", "operating_cash_flow", "capital_expenditure"):
                        row[key] = None
                if row["revenue"] and row["revenue"] > 0 and row["net_income"] is not None:
                    row["profit_ratio"] = row["net_income"] / row["revenue"]
            return {"ticker": ticker, "name": name, "industry": industry, "financial": financial,
                    "years": years, "date": date, "artifact": stock.artifact, "notes": notes,
                    "trade_date": quote.get("trade_date"),
                    "pe": number(quote.get("pe_ratio")), "pb": number(quote.get("pb_ratio"))}
        except (OSError, TimeoutError, ProviderError, ValueError, TypeError, KeyError):
            return {"ticker": ticker, "error": "未取得可比较的人民币年报，请检查代码、来源或网络。"}

    try:
        rows = await asyncio.gather(*(read(s, t) for s, t in zip(body.stocks, tickers)))
    finally:
        if provider:
            await provider.aclose()
    valid = [set(r["years"]) for r in rows if "years" in r]
    common = sorted(set.intersection(*valid), reverse=True) if len(valid) >= 2 else []
    return {"rows": rows, "years": common}
