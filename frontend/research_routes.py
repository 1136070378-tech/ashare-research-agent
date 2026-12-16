"""Local research tools. Read-only artifacts, transient PDFs and explicit opt-in for a model."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
from datetime import date, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from finrobot.engine.data.ashare import a_share_code
from finrobot.engine.data.interface import ProviderError
from finrobot.engine.data.providers.eastmoney_provider import EastMoneyProvider, parse_a_share
from finrobot.warning_text import redact_persisted_values
from frontend.report_exports import load_snapshot

_REPORT = Annotated[str, Field(min_length=1, max_length=180)]
_API = "/api/local/research"
_PDF_LIMIT = 8 * 1024 * 1024
_BODY_LIMIT = 4 * _PDF_LIMIT + 65536  # 24 MiB decoded, plus base64 overhead and metadata
_Number = Annotated[FiniteFloat, Field(strict=True)]


class _PDF(BaseModel):
    name: str = Field(min_length=1, max_length=160, pattern=r"^[^/\\\x00-\x1f]+$")
    content: str = Field(min_length=1, max_length=4 * ((_PDF_LIMIT + 2) // 3))


class _Documents(BaseModel):
    report: _REPORT | None = None
    ticker: str | None = Field(None, pattern=r"^[0-9]{6}$")
    files: list[_PDF] = Field(min_length=1, max_length=8)


class _Actual(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Literal["revenue", "eps", "price"]
    year: int = Field(ge=1900, le=2200)
    value: _Number
    source: str = Field(min_length=1, max_length=200)
    disclosed_at: date
    basis: Literal["营业总收入", "营业收入", "基本每股收益", "不复权收盘价"]
    trade_date: date | None = None
    ticker: str | None = Field(None, max_length=16)
    currency: Literal["CNY"] = "CNY"


class _Review(BaseModel):
    report: _REPORT
    later: _REPORT | None = None
    verified_revenue_basis: Literal["营业总收入", "营业收入"] | None = None
    actuals: list[_Actual] = Field(default_factory=list, max_length=50)


class _Reverse(BaseModel):
    report: _REPORT
    price: _Number | None = Field(None, gt=0, le=1e7)
    growth: _Number | None = Field(None, ge=-.5, le=1)


def _listing(key, ticker, created_at):
    # Review pairs are identified by exchange and local calendar day, even
    # when the stored timestamps use different offsets or an old, naive time.
    info = parse_a_share(ticker) if isinstance(ticker, str) and ticker.isascii() else None
    if not info:
        return None
    cn = timezone(timedelta(hours=8))
    local = created_at.astimezone(cn) if created_at.tzinfo else created_at.replace(tzinfo=cn)
    return {"id": key, "ticker": ticker, "code": info["code"], "security": info["ticker"],
            "day": local.date().isoformat(), "time": local.isoformat()}


def _response(data: dict) -> JSONResponse:
    return JSONResponse(redact_persisted_values(data), headers={"Cache-Control": "no-store"})


def _decode(body: bytearray):
    try:
        data = _Documents.model_validate_json(body)
        files = [(item.name, base64.b64decode(item.content, validate=True)) for item in data.files]
    except (ValidationError, ValueError, binascii.Error) as exc:
        raise HTTPException(422, "请上传 1–8 份有效的 PDF，每份不超过 8 MiB。") from exc
    if len(set(name for name, _ in files)) != len(files):
        raise HTTPException(422, "存在同名文件，请重命名后再试。")
    if any(len(raw) > _PDF_LIMIT for _, raw in files) or sum(len(raw) for _, raw in files) > 3 * _PDF_LIMIT:
        raise HTTPException(413, "每份公告最多 8 MiB，合计最多 24 MiB。")
    if any(not raw.lstrip().startswith(b"%PDF-") for _, raw in files):
        raise HTTPException(422, "文件内容不是 PDF，请重新选择。")
    return data.report, data.ticker, files


async def _run(function, *args, **kwargs):
    try:
        return await asyncio.to_thread(function, *args, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:300]) from exc


async def _reflect(settings, review: dict) -> str:
    """No document text, ticker, user-supplied sources or model tools are passed to the model."""
    from pydantic_ai import Agent

    fields = ("metric", "year", "forecast", "actual", "baseline", "error_pct", "baseline_error_pct")
    metrics = []
    for i, row in enumerate(review["rows"], 1):
        if row["status"] == "已核对":
            metrics.append({"row": i, **{key: row.get(key) for key in fields}})
    agent: Agent[None, str] = Agent(
        settings.create_model(),
        instructions=(
            "你是财务预测复核员，只根据传入的表格作答。row 是表中行号，error_pct 是绝对百分比误差，"
            "revenue 单位为元，eps、price 单位为元/股。eps 是机构预测，price 可能是估值参照，"
            "不视为本系统的盈利预测。用中文在 300 字内说明哪一行高估或低估、"
            "能否优于基准、哪些解释仅是假设、下一期需要什么证据。每条判断标明行号。"
            "禁止编造原因、混合指标计算胜率或提出买卖建议。"
        ),
    )
    result = await agent.run(json.dumps(metrics, allow_nan=False))
    return result.output.strip()[:3000]


def install_research(router: APIRouter, legacy_loader) -> None:
    async def report(request: Request, key: str):
        data = await load_snapshot(request, key, legacy_loader)
        ticker = data.get("ticker")
        if not isinstance(ticker, str) or not ticker.isascii() or not a_share_code(ticker):
            raise HTTPException(422, "请选择 A 股个股研究快照。")
        return data

    @router.get("/workspace/research", include_in_schema=False)
    async def page():
        return FileResponse(Path(__file__).with_name("research.html"), headers={"Cache-Control": "no-cache"})

    @router.get(_API + "/reports")
    async def reports(request: Request, offset: int = Query(0, ge=0, le=1_000_000)):
        store = request.app.state.artifact_store
        rows = await store.list_by_ticker(type="equity_research", include_archived=True, limit=101, offset=offset)
        items = [item for row in rows[:100] if a_share_code(row.ticker)
                 and (item := _listing(row.id, row.ticker, row.created_at))]
        if not offset:
            old, _ = await asyncio.to_thread(legacy_loader)
            if old and old.type == "equity_research" and a_share_code(old.ticker):
                item = _listing("workspace-legacy", old.ticker, old.meta.created_at)
                if item and not await store.exists(old.id):
                    items.append(item)
        return _response({"items": items, "more": len(rows) > 100})

    @router.get(_API + "/filings")
    async def filings(request: Request, ticker: str = Query(pattern=r"^[0-9]{6}$"),
                      baseline: str | None = Query(None, max_length=180)):
        from frontend.research_notices import report_date_of

        cutoff = ""
        if baseline:
            old = await report(request, baseline)
            if a_share_code(old["ticker"]) != ticker:
                raise HTTPException(422, "证券代码与基准研报不一致。")
            cutoff = report_date_of(old)
            if not cutoff:
                raise HTTPException(422, "基准日期缺失，请取消关联后查询。")
        info = parse_a_share(ticker)
        if not info:
            raise HTTPException(422, "请输入有效的 A 股代码。")
        provider = EastMoneyProvider(timeout=8)
        try:
            rows = await asyncio.wait_for(provider.fetch_filings(info, limit=40), timeout=14)
        except (ProviderError, OSError, ValueError, TimeoutError, ImportError) as exc:
            raise HTTPException(502, "公告列表暂不可用，仍可直接上传本地 PDF。") from exc
        finally:
            await provider.aclose()
        seen = set()
        items = []
        for row in rows:
            link, stamp = row.get("link"), row.get("notice_date")
            if not link or link in seen or not str(link).startswith(
                    f"https://data.eastmoney.com/notices/detail/{ticker}/"):
                continue
            seen.add(link)
            try:
                stamp = date.fromisoformat(stamp).isoformat()
            except (TypeError, ValueError):
                stamp = ""
            if cutoff and stamp and stamp < cutoff:
                continue
            items.append({"title": row.get("title", ""), "date": stamp, "link": link,
                          "same_day": bool(cutoff and stamp == cutoff)})
        return _response({"items": sorted(items, key=lambda x: x["date"], reverse=True), "cutoff": cutoff})

    @router.post(_API + "/notices")
    async def notices(request: Request):
        from frontend.research_notices import analyze_notices

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _BODY_LIMIT:
                raise HTTPException(413, "公告过大，请分批分析。")
            body.extend(chunk)
        key, ticker, files = await asyncio.to_thread(_decode, body)
        del body
        artifact = await report(request, key) if key else None
        if artifact:
            code = a_share_code(artifact["ticker"])
            if ticker and code != ticker:
                raise HTTPException(422, "股票代码与基准研报不一致。")
            ticker = code
        try:
            result = await _run(analyze_notices, files, ticker=ticker, artifact=artifact)
        except (RuntimeError, ImportError) as exc:
            raise HTTPException(503, "无法解析 PDF，请确认已安装 pypdf>=6.8 并使用可复制文本的原始公告。") from exc
        return _response(result)

    async def evaluate(request: Request, body: _Review):
        from frontend.research_review import analyze_review

        old = await report(request, body.report)
        new = await report(request, body.later) if body.later else None
        records = [item.model_dump(mode="json", exclude_none=True) for item in body.actuals]
        return await _run(analyze_review, old, later=new, actuals=records,
                          verified_revenue_basis=body.verified_revenue_basis)

    @router.post(_API + "/review")
    async def review(request: Request, body: _Review):
        return _response(await evaluate(request, body))

    @router.post(_API + "/reflect")
    async def reflect(request: Request, body: _Review, confirm: bool = False):
        if not confirm:
            raise HTTPException(400, "请先确认将核对结果发给已配置的模型。")
        result = await evaluate(request, body)
        if not result["summary"]["matched"]:
            raise HTTPException(422, "尚无已核对的预测，暂不能生成 AI 复盘。")
        state = request.app.state
        settings = state.deps.settings
        if not state.agents_ready or not settings.is_model_configured:
            raise HTTPException(503, "请先在工作台完成模型设置，或使用本地复盘结果。")
        if state.run_semaphore.locked():
            raise HTTPException(409, "已有分析任务运行中，请在完成后重试。")
        async with state.run_semaphore:
            try:
                text = await asyncio.wait_for(_reflect(settings, result), timeout=60)
            except Exception as exc:
                raise HTTPException(502, "模型复盘失败，请检查配置。本地核对结果仍可使用。") from exc
        return _response({"reflection": text, "model": settings.model_name})

    @router.post(_API + "/reverse")
    async def reverse(request: Request, body: _Reverse):
        from frontend.research_reverse import analyze_reverse

        art = await report(request, body.report)
        return _response(await _run(analyze_reverse, art, price=body.price, growth=body.growth))
