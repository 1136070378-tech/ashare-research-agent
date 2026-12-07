"""Search routes -- ticker autocomplete over A-shares and the local SEC index.

``GET /api/search/symbols?q=ap`` returns market-cap-ranked ``{symbol, name}``
suggestions from the in-memory index (``engine/data/symbol_index``). The lookup
never touches a live provider per keystroke and never raises: an unwarmed or
unavailable index returns an empty list so the homepage search box still works
without suggestions (core contract ②: degrade, never refuse).

A-share branch: the SEC index only carries US listings, so a query that looks
like an A-share code (6 digits / ``000505.SZ`` / ``SH600519``) is resolved
against EastMoney's public suggest endpoint instead. Without this, every
A-share ticker — the market this deployment actually targets — would come back
empty and the UI would wrongly report "A-shares not supported".
"""

from __future__ import annotations

import logging
import re

import httpx
from fastapi import APIRouter, Query
from pydantic import BaseModel
from starlette.requests import Request

from finrobot.engine.data.symbol_index import ensure_symbol_index

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/search", tags=["search"])

# Mirror of config.FinRobotSettings.sec_user_agent default — only used if the
# app has no settings on state (e.g. a bare test app); production reads the real
# configured identity.
_DEFAULT_SEC_USER_AGENT = "FinRobot admin@example.com"

# EastMoney's public suggest endpoint. The token is a fixed public value that
# ships in their own web frontend (not a credential of ours).
_EM_SUGGEST_URL = "https://searchapi.eastmoney.com/api/suggest/get"
_EM_SUGGEST_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"
_EM_TIMEOUT = 6.0

# A-share code shapes we route to EastMoney: bare 6 digits, or the same with an
# exchange suffix / prefix. Prefix search (e.g. "0005") is intentionally NOT
# routed — a live call per keystroke would be slow and rate-limit prone.
_A_SHARE_RE = re.compile(r"^(?:(?:SH|SZ|BJ)\s*)?(\d{6})(?:\.(?:SH|SZ|BJ|SS))?$", re.IGNORECASE)


class SymbolSuggestion(BaseModel):
    """One autocomplete row: ticker + company name (the only fields the SEC
    universe carries — no price/exchange, by design, to avoid fabricating data)."""

    symbol: str
    name: str


class SymbolSearchResponse(BaseModel):
    query: str
    results: list[SymbolSuggestion]


def _a_share_code(q: str) -> str | None:
    """Return the bare 6-digit code if ``q`` looks like an A-share ticker."""
    m = _A_SHARE_RE.match(q.strip())
    return m.group(1) if m else None


async def _search_a_share(code: str, limit: int) -> list[SymbolSuggestion]:
    """Resolve an A-share code to ``{symbol, name}`` via EastMoney suggest.

    Returns ``[]`` on any failure — a live lookup must never break the search
    box, which has to keep working (just without suggestions) when offline.
    """
    try:
        async with httpx.AsyncClient(timeout=_EM_TIMEOUT) as client:
            resp = await client.get(
                _EM_SUGGEST_URL,
                params={
                    "input": code,
                    "type": 14,
                    "token": _EM_SUGGEST_TOKEN,
                    "count": limit,
                },
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.eastmoney.com/"},
            )
        if resp.status_code != 200:
            logger.warning("东财 suggest 返回 HTTP %s", resp.status_code)
            return []
        table = (resp.json() or {}).get("QuotationCodeTable") or {}
        rows = table.get("Data") or []
    except Exception as exc:  # noqa: BLE001 — degrade, never raise
        logger.warning("东财 suggest 查询失败 %s: %s", code, exc)
        return []

    out: list[SymbolSuggestion] = []
    for row in rows:
        # Classify separates AStock from OTCFUND / Index / Bond — keep stocks only,
        # otherwise "000505" would also suggest a money-market fund.
        if (row.get("Classify") or "").upper() != "ASTOCK":
            continue
        symbol = str(row.get("Code") or "").strip()
        name = str(row.get("Name") or "").strip()
        if symbol and name:
            out.append(SymbolSuggestion(symbol=symbol, name=name))
        if len(out) >= limit:
            break
    return out


@router.get("/symbols", response_model=SymbolSearchResponse)
async def search_symbols(
    request: Request,
    q: str = Query("", description="Partial ticker symbol or company name."),
    limit: int = Query(8, ge=1, le=25),
) -> SymbolSearchResponse:
    """Ticker autocomplete: ``ap`` -> AAPL / AMAT / APH … ranked by market cap.

    A-share codes are resolved live against EastMoney; everything else falls
    through to the local SEC index. Empty / junk / unknown queries return an
    empty list (HTTP 200), never an error.
    """
    code = _a_share_code(q)
    if code:
        return SymbolSearchResponse(query=q, results=await _search_a_share(code, limit))

    deps = getattr(request.app.state, "deps", None)
    settings = getattr(deps, "settings", None)
    user_agent = getattr(settings, "sec_user_agent", _DEFAULT_SEC_USER_AGENT)
    index = await ensure_symbol_index(user_agent)
    hits = index.search(q, limit=limit)
    return SymbolSearchResponse(
        query=q,
        results=[SymbolSuggestion(symbol=h.symbol, name=h.name) for h in hits],
    )
