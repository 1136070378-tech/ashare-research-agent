"""Search routes -- ticker autocomplete over A-shares and the local SEC index.

``GET /api/search/symbols?q=ap`` returns market-cap-ranked ``{symbol, name}``
suggestions from the in-memory SEC index. An unavailable index returns an
empty list so direct ticker entry still works.

A-share codes and explicit A-share name or code searches use EastMoney's
public suggest endpoint. Other searches use the local SEC index.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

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

# Exact A-share codes also use EastMoney without an explicit market filter.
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


async def _search_a_share(query: str, limit: int) -> list[SymbolSuggestion]:
    """Resolve an A-share name or code to ``{symbol, name}`` via EastMoney suggest.

    Returns ``[]`` on any failure — a live lookup must never break the search
    box, which has to keep working (just without suggestions) when offline.
    """
    try:
        async with httpx.AsyncClient(timeout=_EM_TIMEOUT) as client:
            resp = await client.get(
                _EM_SUGGEST_URL,
                params={
                    "input": query,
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
        logger.warning("东财 suggest 查询失败: %s", exc)
        return []

    out: list[SymbolSuggestion] = []
    seen: set[str] = set()
    for row in rows:
        # Classify separates AStock from OTCFUND / Index / Bond — keep stocks only,
        # otherwise "000505" would also suggest a money-market fund.
        if (row.get("Classify") or "").upper() != "ASTOCK":
            continue
        symbol = str(row.get("Code") or "").strip()
        name = str(row.get("Name") or "").strip()
        if re.fullmatch(r"[0-9]{6}", symbol) and name and symbol not in seen:
            seen.add(symbol)
            out.append(SymbolSuggestion(symbol=symbol, name=name))
        if len(out) >= limit:
            break
    return out


@router.get("/symbols", response_model=SymbolSearchResponse)
async def search_symbols(
    request: Request,
    q: str = Query("", description="Partial ticker symbol or company name."),
    limit: int = Query(8, ge=1, le=25),
    market: Literal["all", "ashare"] = "all",
) -> SymbolSearchResponse:
    """Ticker autocomplete: ``ap`` -> AAPL / AMAT / APH … ranked by market cap.

    A-share codes or an explicit A-share search go to EastMoney. Other
    queries fall through to the local SEC index.
    """
    code = _a_share_code(q)
    if market == "ashare" or code:
        query = code or q.strip()
        results = await _search_a_share(query, limit) if 0 < len(query) <= 32 else []
        return SymbolSearchResponse(query=q, results=results)

    deps = getattr(request.app.state, "deps", None)
    settings = getattr(deps, "settings", None)
    user_agent = getattr(settings, "sec_user_agent", _DEFAULT_SEC_USER_AGENT)
    index = await ensure_symbol_index(user_agent)
    hits = index.search(q, limit=limit)
    return SymbolSearchResponse(
        query=q,
        results=[SymbolSuggestion(symbol=h.symbol, name=h.name) for h in hits],
    )
