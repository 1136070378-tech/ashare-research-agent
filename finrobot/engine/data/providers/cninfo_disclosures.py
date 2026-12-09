"""Public CNINFO announcement retrieval without API credentials."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from html import unescape
from typing import Any

import httpx

from finrobot.engine.data.interface import DataProvider, DataResult, ProviderError
from finrobot.engine.data.providers.eastmoney_provider import parse_a_share
from finrobot.engine.data.types import DataType

_HOST = "https://www.cninfo.com.cn"
_CHINA_TIME = timezone(timedelta(hours=8))
_COLUMNS = {"SS": "sse", "SZ": "szse", "BJ": "bse"}
_PDF_PATH = re.compile(r"finalpage/\d{4}-\d{2}-\d{2}/[A-Za-z0-9_-]+\.pdf", re.IGNORECASE)
_LOOKBACK_DAYS = 180
_PAGE_LIMIT = 3
_PAGE_SIZE = 30


async def _post(client: httpx.AsyncClient, path: str, fields: dict[str, Any]) -> Any:
    try:
        response = await client.post(_HOST + path, data=fields)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ProviderError("巨潮公开公告查询暂时不可用。") from exc


def _issuer_id(rows: Any, code: str) -> str:
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or row.get("code") != code or row.get("category") != "A股":
                continue
            issuer = row.get("orgId")
            if isinstance(issuer, str) and re.fullmatch(r"[A-Za-z0-9]+", issuer):
                return issuer
    raise ProviderError("巨潮公开查询未匹配到该 A 股代码。")


def _notice(row: Any, code: str, issuer: str) -> dict[str, str] | None:
    if not isinstance(row, dict) or row.get("secCode") != code or str(row.get("orgId")) != issuer:
        return None
    path = row.get("adjunctUrl")
    title = row.get("announcementTitle")
    stamp = row.get("announcementTime")
    if not isinstance(path, str) or not _PDF_PATH.fullmatch(path) or not isinstance(title, str):
        return None
    title = unescape(re.sub(r"<[^>]+>", "", title)).strip()
    try:
        published = datetime.fromtimestamp(int(stamp) / 1000, tz=_CHINA_TIME).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if not title:
        return None
    return {
        "title": title,
        "notice_date": published.isoformat(),
        "link": "https://static.cninfo.com.cn/" + path,
    }


class CninfoDisclosuresProvider(DataProvider):
    @property
    def name(self) -> str:
        return "cninfo"

    def capabilities(self) -> list[DataType]:
        return [DataType.A_SHARE_GOVERNANCE_DISCLOSURES]

    async def fetch(self, ticker: str, data_type: str | DataType, **kwargs: Any) -> DataResult:
        security = parse_a_share(ticker)
        if security is None or data_type != DataType.A_SHARE_GOVERNANCE_DISCLOSURES:
            raise ProviderError("巨潮治理公告接口仅提供 A 股公开披露。")

        code = security["code"]
        fetched_at = datetime.now(timezone.utc)
        end = fetched_at.astimezone(_CHINA_TIME).date()
        start = end - timedelta(days=_LOOKBACK_DAYS)
        notices = []
        async with httpx.AsyncClient(timeout=8, headers={"Referer": _HOST + "/"}) as client:
            candidates = await _post(client, "/new/information/topSearch/query", {
                "keyWord": code, "maxSecNum": 10, "maxListNum": 1,
            })
            issuer = _issuer_id(candidates, code)
            for page in range(1, _PAGE_LIMIT + 1):
                payload = await _post(client, "/new/hisAnnouncement/query", {
                    "pageNum": page, "pageSize": _PAGE_SIZE, "tabName": "fulltext",
                    "column": _COLUMNS[security["suffix"]], "stock": f"{code},{issuer}",
                    "seDate": f"{start}~{end}", "sortName": "time", "sortType": "desc",
                })
                rows = payload.get("announcements") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    if isinstance(payload, dict) and payload.get("totalRecordNum") == 0:
                        break
                    raise ProviderError("巨潮公告查询返回的数据格式无法识别。")
                notices.extend(
                    notice for row in rows if (notice := _notice(row, code, issuer)) is not None
                )
                if not payload.get("hasMore") or not rows:
                    break
        return DataResult(
            data={"records": notices},
            provider=self.name,
            ticker=security["ticker"],
            data_type=data_type,
            timestamp=fetched_at,
        )
