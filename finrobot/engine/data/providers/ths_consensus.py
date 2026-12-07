"""Public A-share annual EPS consensus for report reference."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any

import httpx

from finrobot.engine.data.interface import DataProvider, DataResult, ProviderError
from finrobot.engine.data.providers.eastmoney_provider import parse_a_share
from finrobot.engine.data.types import DataType

_FORECAST_SECTION = re.compile(r"预\s*测\s*年\s*报\s*(每\s*股\s*收\s*益|净\s*利\s*润)")
_SOURCE_DATE = re.compile(r"截至\s*(\d{4}-\d{2}-\d{2})[，,\s]*6\s*个月以内")
_CHINA = timezone(timedelta(hours=8))


def _forecast_section(text: str) -> str | None:
    sections = _FORECAST_SECTION.findall(text)
    return "".join(sections[-1].split()) if sections else None


class _ForecastTable(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.text = ""
        self.as_of: str | None = None
        self.tables: list[list[list[str]]] = []
        self._hidden = False
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._is_eps = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._hidden = True
        if self._hidden:
            return
        if tag == "table":
            self._is_eps = _forecast_section(self.text) == "每股收益"
            self.text = ""
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._hidden = False
            return
        if self._hidden:
            return
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            cell = "".join(self._cell).strip()
            section = _forecast_section(cell)
            if section:
                self._is_eps = section == "每股收益"
                self.text = ""
            else:
                self._row.append(cell)
            self._cell = None
        elif tag == "tr" and self._table is not None and self._row is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._is_eps:
                self.tables.append(self._table)
            self._table = self._row = self._cell = None
            self.text = ""

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        if self._cell is not None:
            self._cell.append(data)
        else:
            self.text = (self.text + data)[-500:]
            if not self.as_of:
                match = _SOURCE_DATE.search(self.text)
                if match:
                    self.as_of = match.group(1)
            if self._table is not None and (section := _forecast_section(self.text)):
                self._is_eps = section == "每股收益"


def _read_eps_consensus(html: str, year: int) -> tuple[str | None, list[dict[str, int | float]]]:
    page = _ForecastTable()
    page.feed(html)
    for table in page.tables:
        if not table:
            continue
        headings = ["".join(value.split()) for value in table[0]]
        if not {"年度", "预测机构数", "均值"}.issubset(headings):
            continue
        year_index, count_index, eps_index = (headings.index(name) for name in ("年度", "预测机构数", "均值"))
        result = {}
        for cells in table[1:]:
            if len(cells) <= max(year_index, count_index, eps_index):
                continue
            period = cells[year_index].removesuffix("年").strip()
            if not re.fullmatch(r"[0-9]{4}", period) or not year <= int(period) <= year + 5:
                continue
            try:
                count = int(cells[count_index])
                eps = float(cells[eps_index].replace(",", ""))
            except ValueError:
                continue
            if count > 0 and math.isfinite(eps):
                result[int(period)] = {"year": int(period), "institution_count": count, "eps": eps}
        if result:
            return page.as_of, [result[period] for period in sorted(result)]
    return page.as_of, []


class ThsConsensusProvider(DataProvider):
    @property
    def name(self) -> str:
        return "ths_consensus"

    def capabilities(self) -> list[DataType]:
        return [DataType.A_SHARE_EPS_CONSENSUS]

    async def fetch(self, ticker: str, data_type: str | DataType, **kwargs: Any) -> DataResult:
        security = parse_a_share(ticker)
        if security is None or data_type != DataType.A_SHARE_EPS_CONSENSUS:
            raise ProviderError("THS consensus applies to A-share annual EPS only.")
        code = security["code"]
        url = f"https://basic.10jqka.com.cn/{code}/worth.html"
        try:
            async with httpx.AsyncClient(timeout=6, follow_redirects=True) as client:
                response = await client.get(url, headers={"Accept": "text/html"})
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError("THS public earnings forecast page was unavailable.") from exc
        if response.url.host != "basic.10jqka.com.cn" or not re.search(rf"/{code}/worth\.html$", response.url.path):
            raise ProviderError("THS earnings forecast response did not match the requested security.")
        now = datetime.now(_CHINA)
        as_of, rows = _read_eps_consensus(response.text, now.year)
        if not rows and "\ufffd" in response.text:
            # Some copies are legacy-encoded without an HTTP charset.
            as_of, rows = _read_eps_consensus(response.content.decode("gb18030", errors="replace"), now.year)
        if not rows:
            raise ProviderError("THS did not return a readable annual EPS consensus table.")
        return DataResult(
            data={"estimates": rows, "source_url": url, "as_of": as_of, "currency": "CNY"},
            provider=self.name, ticker=security["ticker"], data_type=DataType.A_SHARE_EPS_CONSENSUS,
            timestamp=now,
        )
