"""东方财富（EastMoney）A 股数据 provider。

为什么需要它
============
FinRobot 原生 provider 链是美股口径（yfinance / FMP / Finnhub / SEC EDGAR）。
A 股在这条链上全部失效：yfinance 对 A 股频繁 429，FMP/Finnhub 需要付费 key，
EDGAR 只覆盖美国公司。之前本机版用「Vite 中间件预热 canonical 缓存」绕过，
但那只在本机有效 —— 部署到远端沙箱后没有 Vite dev server，链路就断了。

这个 provider 把取数逻辑搬进引擎内部，成为 provider 链的一等公民，因此
可以随引擎一起部署到任何有外网的 Python 环境。

数据源（全部为东方财富公开接口，无需 API key）
==============================================
- push2his      日线 K 线（前复权）
- datacenter    F10 主要财务指标 / 三大报表
- datacenter-web 估值分析快照（PE/PB/市值）
- search-api-web 个股新闻
- np-anotice-stock 交易所/巨潮监管公告

口径约定
========
- **provider 返回人民币原值**（与 yfinance 返回原币种一致）。USD 折算由引擎
  既有的 ``normalize_financials_to_usd()`` 负责，它会按 reporting_currency
  请求汇率 —— 这里如实填 ``CNY``，不伪装成 USD。
- 亏损公司的 ``pe_ratio`` 置 ``None``：PE 在净利润为负时无经济含义，置空
  等价「未报告」。绝不取绝对值或编造 —— 引擎 validators 要求 pe_ratio 若
  设置必须为正，伪造会直接让 critical step 中止。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from finrobot.engine.data.interface import DataProvider, DataResult, ProviderError
from finrobot.engine.data.types import DataType
from finrobot.engine.models.a_share_governance import read_eastmoney_ownership
from finrobot.engine.primitives.industry import AShareIndustryKind, classify_a_share_industry


def _canonical_financial_industry(board_name: str | None) -> tuple[str | None, str | None]:
    """Map unambiguous A-share financial boards to FinRobot's generic canonical GICS labels.

    Uses generic ``"Banks"`` / ``"Insurance"`` labels (never assuming ``Banks - Regional``
    or life/P&C subtypes) so balance-sheet financial valuation routing activates cleanly
    while preserving ``raw_board_name`` as the authoritative domestic board classification.
    """
    kind = classify_a_share_industry(board_name)
    if kind is AShareIndustryKind.BANK:
        return "Banks", "Financial Services"
    if kind is AShareIndustryKind.INSURER:
        return "Insurance", "Financial Services"
    if kind is AShareIndustryKind.SECURITIES:
        return "Financial - Capital Markets", "Financial Services"
    return None, None

logger = logging.getLogger(__name__)

# ── HTTP 客户端参数 ────────────────────────────────────────────────────────
# 东财是公开接口、限速不严，但仍做超时与 UA 伪装（缺 UA 会被直接拒）。
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
_REFERER = "https://data.eastmoney.com/"

_SUPPORTED = [
    DataType.PRICE,
    DataType.QUOTE,
    DataType.PRICE_RANGE,
    DataType.FINANCIALS,
    DataType.NEWS,
    DataType.MARKET_ANNOUNCEMENTS,
    DataType.A_SHARE_HOLDER_SNAPSHOT,
    DataType.PROFILE,
    DataType.PEER_CANDIDATES,
    DataType.FORWARD_ESTIMATES,
    DataType.DIVIDENDS,
    DataType.VALUATION_HISTORY,
]

# A 股代码 → (东财 market, 交易所后缀)。market: 1=沪 0=深/北。
_MARKET_BY_PREFIX = (
    ("688", 1, "SS"),  # 科创板
    ("60", 1, "SS"),  # 沪市主板
    ("900", 1, "SS"),  # 沪市 B 股
    ("8", 0, "BJ"),  # 北交所
    ("4", 0, "BJ"),  # 北交所
    ("92", 0, "BJ"),  # 北交所
    ("00", 0, "SZ"),  # 深市主板
    ("30", 0, "SZ"),  # 创业板
    ("20", 0, "SZ"),  # 深市 B 股
)

_SUFFIX_RE = re.compile(
    r"^(?:(SH|SZ|BJ|SS)\.)?(\d{6})(?:\.(SH|SZ|BJ|SS))?$"  # 600519 / 600519.SH / SH.600519
    r"|^(SH|SZ|BJ|SS)(\d{6})$",  # SH600519（东方财富/同花顺常用前缀写法）
    re.IGNORECASE,
)


def parse_a_share(raw: str) -> dict[str, Any] | None:
    """把用户输入的各种写法归一成 A 股标识。

    接受 ``600519`` / ``600519.SH`` / ``600519.SS`` / ``SH600519`` / ``000505.SZ``
    等形式。**非 A 股代码返回 None**（由调用方决定是否抛错），这样同一个
    provider 链里 A 股与美股可以共存 —— 美股代码交给 yfinance。

    返回 ``ticker``（带交易所后缀，引擎内部统一用这个）、``code``（6 位）、
    ``market``（东财 market 编号）、``suffix``（SS/SZ/BJ）。
    """
    s = (raw or "").strip().upper()
    if not s:
        return None
    m = _SUFFIX_RE.match(s)
    if not m:
        return None
    # 两种写法：后缀式（600519.SH）与前缀式（SH600519）各占一组捕获。
    if m.group(2):
        code = m.group(2)
        explicit = (m.group(1) or m.group(3) or "").upper()
    else:
        code = m.group(5)
        explicit = (m.group(4) or "").upper()
    explicit = {"SH": "SS"}.get(explicit, explicit)

    market, suffix = 0, "SZ"
    for prefix, mk, sf in _MARKET_BY_PREFIX:
        if code.startswith(prefix):
            market, suffix = mk, sf
            break
    if explicit:
        suffix = explicit
        market = 1 if suffix == "SS" else 0

    return {
        "ticker": f"{code}.{suffix}",
        "code": code,
        "market": market,
        "suffix": suffix,
        "exchange": {"SS": "SSE", "SZ": "SZSE", "BJ": "BSE"}[suffix],
    }


def _eastmoney_secucode(info: dict[str, Any]) -> str:
    """F10 SECUCODE uses .SH; keep .SS for engine/yfinance identifiers."""
    suffix = "SH" if info["suffix"] == "SS" else info["suffix"]
    return f"{info['code']}.{suffix}"


def ticker_variants(info: dict[str, Any]) -> list[str]:
    """一个标的的全部合理 ticker 写法。

    引擎不同层对 ticker 的写法并不统一（有的传 ``688147.SS``，有的传
    ``688147``），provider 链按 ticker 逐个匹配。缓存 key 也会跟着分裂 ——
    之前就踩过「预热写的 ``000505``、研报读 ``000505.SZ``，读到过期数据」的坑。
    这里返回全部变体，调用方一次写全，避免命中旧数据。

    沪市同时给 ``.SS``（引擎内部约定）与 ``.SH``（yfinance/东财惯例），
    因为下游可能按任一写法查缓存。
    """
    code, suffix = info["code"], info["suffix"]
    aliases = {"SS": ["SS", "SH"], "SZ": ["SZ"], "BJ": ["BJ"]}[suffix]
    return list(dict.fromkeys([info["ticker"], code, *[f"{code}.{a}" for a in aliases]]))


class EastMoneyProvider(DataProvider):
    """东方财富 A 股 provider。"""

    def __init__(self, *, timeout: float = 20.0) -> None:
        self._timeout = httpx.Timeout(timeout, connect=min(10.0, timeout))
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()

    # ── DataProvider 契约 ────────────────────────────────────────────────
    @property
    def name(self) -> str:
        return "eastmoney"

    def capabilities(self) -> list[str | DataType]:
        return list(_SUPPORTED)

    @property
    def financials_fields(self) -> set[str]:
        return {
            "revenue",
            "ebitda",
            "net_income",
            "market_cap",
            "shares_outstanding",
            "gross_margin",
            "operating_margin",
            "pe_ratio",
            "total_debt",
            "total_cash",
        }

    async def fetch(self, ticker: str, data_type: str | DataType, **kwargs: Any) -> DataResult:
        info = parse_a_share(ticker)
        if info is None:
            # 非 A 股：让链上其它 provider 处理（DataLayer 会继续往下找）。
            raise ProviderError(f"'{ticker}' 不是 A 股代码，EastMoney 不处理")

        dt = DataType(data_type) if not isinstance(data_type, DataType) else data_type
        if dt not in _SUPPORTED:
            raise ProviderError(f"data_type '{dt}' 不由 EastMoney 支持")

        if dt == DataType.PRICE:
            return await self._fetch_price(info)
        if dt == DataType.QUOTE:
            return await self._fetch_quote(info)
        if dt == DataType.PRICE_RANGE:
            return await self._fetch_price_range(
                info,
                start=kwargs["start"],
                end=kwargs["end"],
                interval=kwargs.get("interval", "1d"),
                adjust=kwargs.get("adjust", "qfq"),
            )
        if dt == DataType.FINANCIALS:
            # ``years`` 是 DataLayer.fetch_historical 传下来的：它期望 provider
            # 把多年度数据打包进 ``data["yearly_data"]``，由 ``_split_yearly`` 拆成
            # 逐年 DataResult。历史估值分位（band）完全依赖这条路径 —— 缺了它，
            # load_yearly_financials 拿不到任何年度样本，报告里就会出现
            # 「shares_outstanding unavailable — historical bands cannot be computed」。
            years = kwargs.get("years")
            if years is not None:
                return await self._fetch_financials_yearly(info, years=int(years))
            return await self._fetch_financials(info)
        if dt == DataType.NEWS:
            return await self._fetch_news(info, limit=int(kwargs.get("limit", 10)))
        if dt == DataType.MARKET_ANNOUNCEMENTS:
            records = await self.fetch_filings(info, limit=int(kwargs.get("limit", 10)))
            return DataResult(
                data={"announcements": records}, provider=self.name, ticker=info["ticker"],
                data_type=dt, timestamp=datetime.now(tz=timezone.utc),
            )
        if dt == DataType.A_SHARE_HOLDER_SNAPSHOT:
            return await self._fetch_holder_snapshot(info)
        if dt == DataType.PROFILE:
            return await self._fetch_profile(info)
        if dt == DataType.PEER_CANDIDATES:
            return await self._fetch_peer_candidates(info)
        if dt == DataType.FORWARD_ESTIMATES:
            return await self._fetch_forward_estimates(info)
        if dt == DataType.DIVIDENDS:
            return await self._fetch_dividends(info)
        if dt == DataType.VALUATION_HISTORY:
            return await self._fetch_valuation_history(
                info,
                years=int(kwargs.get("years", 8)),
                start_date=kwargs.get("start_date"),
                end_date=kwargs.get("end_date"),
            )
        raise ProviderError(f"未实现的 data_type '{dt}'")  # pragma: no cover

    # ── HTTP 层 ──────────────────────────────────────────────────────────
    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    self._client = httpx.AsyncClient(
                        timeout=self._timeout,
                        headers={"User-Agent": _UA, "Referer": _REFERER},
                        follow_redirects=True,
                    )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def close(self) -> None:
        """DataLayer.close() contract hook."""
        await self.aclose()

    async def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """GET 并解析 JSON；JSONP 响应自动剥壳。

        东财部分接口（新闻搜索）返回 JSONP 而非纯 JSON，这里统一处理，
        调用方不必关心差异。

        东财在并发请求下会偶发 ``RemoteProtocolError``（连接被直接断开，
        不返回任何响应），这不是「无数据」而是可重试的传输层抖动。因此对
        传输错误与 5xx 做最多 3 次退避重试；4xx 属于确定性错误，立即失败。
        """
        client = await self._http()
        last_exc: Exception | None = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(0.6 * attempt)
            try:
                resp = await client.get(url, params=params)
            except httpx.HTTPError as exc:
                last_exc = exc
                continue
            if resp.status_code >= 500:
                last_exc = ProviderError(f"东财返回 HTTP {resp.status_code}: {url}")
                continue
            if resp.status_code != 200:
                raise ProviderError(f"东财返回 HTTP {resp.status_code}: {url}")
            text = resp.text.strip()
            if text.startswith("cb(") or text.startswith("callback("):
                text = text[text.index("(") + 1 : text.rindex(")")]
            try:
                return json.loads(text)
            except json.JSONDecodeError as exc:
                raise ProviderError(f"东财返回非 JSON: {text[:160]}") from exc
        raise ProviderError(
            f"东财请求失败 {url}: {type(last_exc).__name__}: {last_exc}"
        ) from last_exc

    async def _datacenter_page(
        self, report: str, params: dict[str, Any], *, strict: bool = False
    ) -> tuple[list[dict[str, Any]], int | None, int | None]:
        """datacenter 分页取数，不修改调用方字典，并返回 (rows, pages, count)。"""
        req_params = dict(params)
        page_size = req_params.pop("pageSize", 30)
        page_number = req_params.pop("pageNumber", 1)
        payload = await self._get_json(
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            {
                "reportName": report,
                "columns": "ALL",
                "pageNumber": page_number,
                "pageSize": page_size,
                "source": "HSF10",
                "client": "PC",
                **req_params,
            },
        )
        if strict:
            if not isinstance(payload, dict):
                raise ProviderError("东财证券查询返回了无法识别的数据。")
            if payload.get("success") is False:
                message = str(payload.get("message") or "")
                msg_lower = message.lower()
                if any(text in msg_lower for text in ("暂无数据", "无数据", "没有相关数据", "no data")):
                    return [], 0, 0
                raise ProviderError("东财证券查询返回业务错误。")
            result = payload.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                raise ProviderError("东财证券查询缺少有效的数据字段。")
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            return [], None, None
        raw_pages = result.get("pages")
        raw_count = result.get("count")
        pages = (
            int(raw_pages)
            if isinstance(raw_pages, (int, float))
            and not isinstance(raw_pages, bool)
            and math.isfinite(raw_pages)
            and raw_pages >= 0
            else None
        )
        count = (
            int(raw_count)
            if isinstance(raw_count, (int, float))
            and not isinstance(raw_count, bool)
            and math.isfinite(raw_count)
            and raw_count >= 0
            else None
        )
        data_rows = result.get("data")
        return (list(data_rows) if isinstance(data_rows, list) else []), pages, count

    async def _datacenter(
        self, report: str, params: dict[str, Any], *, strict: bool = False
    ) -> list[dict[str, Any]]:
        """datacenter 系列接口的统一取数。

        响应形如 ``{"result": {"data": [...]}}``；``data`` 为空表示无数据
        （不是错误），返回空列表让上层决定如何降级。
        """
        rows, _, _ = await self._datacenter_page(report, params, strict=strict)
        return rows

    async def lookup_security(self, info: dict[str, Any]) -> str | None:
        """Validate a code and exchange against the security's valuation snapshot."""
        rows = await self._datacenter(
            "RPT_VALUEANALYSIS_DET",
            {"filter": f'(SECURITY_CODE="{info["code"]}")', "pageSize": 1,
             "sortColumns": "TRADE_DATE", "sortTypes": -1},
            strict=True,
        )
        if not rows:
            return None
        row = rows[0]
        if not isinstance(row, dict) or not row.get("SECURITY_NAME_ABBR"):
            raise ProviderError("东财证券快照缺少公司名称。")
        if row.get("SECURITY_CODE") and row["SECURITY_CODE"] != info["code"]:
            raise ProviderError("东财证券快照的代码不匹配。")
        actual = parse_a_share(str(row.get("SECUCODE") or info["code"]))
        if not actual or actual["ticker"] != info["ticker"]:
            return None
        return str(row["SECURITY_NAME_ABBR"])

    # ── 取数：行情 ────────────────────────────────────────────────────────
    async def _kline(self, info: dict[str, Any], *, limit: int = 260) -> list[dict[str, Any]]:
        """日线前复权 K 线。``limit`` 默认 260 ≈ 一年交易日。

        东财 ``push2his`` 会对高频/机房 IP 直接断开连接（RemoteProtocolError，
        无响应体），重试也无效，所以这里做双源：东财失败即落到腾讯 ifzq。
        两者都是前复权日线，口径一致；腾讯返回
        ``[日期, 开, 收, 高, 低, 成交量]``，注意它的高/低列顺序与东财相反。
        """
        try:
            payload = await self._get_json(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                {
                    "secid": f"{info['market']}.{info['code']}",
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                    "klt": 101,  # 日线
                    "fqt": 1,  # 前复权
                    "end": "20500101",
                    "lmt": limit,
                },
            )
        except ProviderError as exc:
            logger.warning("东财 K 线不可用，切换腾讯源：%s", exc)
            return await self._kline_tencent(info, limit=limit)

        data = payload.get("data") or {}
        rows: list[dict[str, Any]] = []
        for line in data.get("klines") or []:
            parts = line.split(",")
            if len(parts) < 6:
                continue
            rows.append(
                {
                    "date": parts[0],
                    "open": _f(parts[1]),
                    "close": _f(parts[2]),
                    "high": _f(parts[3]),
                    "low": _f(parts[4]),
                    "volume": _f(parts[5]),
                }
            )
        if not rows:
            logger.warning("东财 K 线为空，切换腾讯源：%s", info["ticker"])
            return await self._kline_tencent(info, limit=limit)
        return rows

    async def _kline_tencent(
        self, info: dict[str, Any], *, limit: int = 260
    ) -> list[dict[str, Any]]:
        """腾讯 ifzq 前复权日线（东财行情接口被断连时的备源）。

        复权口径同为前复权（qfq），与东财一致，可直接互换。

        参数陷阱：``param`` 必须是 ``symbol,day,start,end,limit,qfq``，且
        **start 与 end 要么同时给、要么同时留空**。只给 start 会返回
        ``{"code":1,"msg":"bad params"}``，data 里没有任何 K 线字段 ——
        早期版本按「limit 推算起始日」只填 start，结果 limit=2 的现价查询
        全部静默返回空。现在固定用「起止都留空 + limit」的形式，腾讯会
        返回最近 limit 根日线。
        """
        prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[info["suffix"]]
        symbol = f"{prefix}{info['code']}"
        payload = await self._get_json(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            {"param": f"{symbol},day,,,{max(limit, 2)},qfq"},
        )
        node = ((payload or {}).get("data") or {}).get(symbol) or {}
        # qfqday = 前复权；未复权时腾讯只给 "day"。
        raw = node.get("qfqday") or node.get("day") or []
        rows: list[dict[str, Any]] = []
        for parts in raw:
            if len(parts) < 6:
                continue
            # 腾讯列序：日期, 开, 收, 高, 低, 成交量
            rows.append(
                {
                    "date": str(parts[0]),
                    "open": _f(parts[1]),
                    "close": _f(parts[2]),
                    "high": _f(parts[3]),
                    "low": _f(parts[4]),
                    "volume": _f(parts[5]),
                }
            )
        if not rows:
            msg = (payload or {}).get("msg") or "无数据"
            raise ProviderError(f"腾讯源未返回 {info['ticker']} 的 K 线（{msg}）")
        return rows

    async def _fetch_price(self, info: dict[str, Any]) -> DataResult:
        bars = await self._kline(info, limit=260)
        if not bars:
            raise ProviderError(f"东财未返回 {info['ticker']} 的 K 线")
        last = bars[-1]
        warnings: list[str] = []
        try:
            valuation = await self._valuation(info)
        except ProviderError as exc:
            valuation = {}
            warnings.append(f"估值快照不可用（{exc}），市值与 PE 缺失")

        price = last["close"]
        return DataResult(
            data={
                "ticker": info["ticker"],
                "current_price": price,
                "quote_currency": "CNY",
                "exchange": info["exchange"],
                "market_state": _market_state(),
                "quote_timestamp": None,
                "price_history": bars,
                "high_52w": max(b["high"] for b in bars),
                "low_52w": min(b["low"] for b in bars),
                "market_cap": valuation.get("market_cap"),
                "pe_ratio": valuation.get("pe_ratio"),
                "pb_ratio": valuation.get("pb_ratio"),
                "company_name": valuation.get("company_name"),
                "source_provider": self.name,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.PRICE,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=warnings,
        )

    async def _fetch_quote(self, info: dict[str, Any]) -> DataResult:
        """轻量现价（不做完整 K 线拉取）。"""
        bars = await self._kline(info, limit=2)
        if not bars:
            raise ProviderError(f"东财未返回 {info['ticker']} 的现价")
        return DataResult(
            data={"price": bars[-1]["close"], "quote_currency": "CNY"},
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.QUOTE,
            timestamp=datetime.now(tz=timezone.utc),
        )

    async def _fetch_price_range(
        self,
        info: dict[str, Any],
        *,
        start: str,
        end: str,
        interval: str = "1d",
        adjust: str = "qfq",
    ) -> DataResult:
        if interval not in ("1d", "1w", "1M"):
            raise ProviderError(f"EastMoney 不支持 interval='{interval}'（支持 1d/1w/1M）")
        if adjust not in ("qfq", "raw"):
            raise ProviderError(f"EastMoney 不支持 adjust='{adjust}'（支持 qfq/raw）")
        klt = {"1d": 101, "1w": 102, "1M": 103}[interval]
        fqt = 0 if adjust == "raw" else 1
        # 与 _kline 同样的双源策略：push2his 会对本机/机房 IP 直接断开连接
        # （RemoteProtocolError，无响应体），重试无效。PRICE_RANGE 是历史估值
        # 分位（band）与 sniper 支撑/阻力位的唯一价格来源 —— 它一旦拿不到，
        # 技术面章节会整段降级成 "sniper skipped: no historical price data"。
        # 因此这里必须与 _kline 一样落到腾讯 ifzq 备源，不能只在东财失败时
        # 返回空序列。
        rows: list[dict[str, Any]] = []
        source_provider = self.name
        adjustment_basis = adjust
        warnings: list[str] = []
        try:
            payload = await self._get_json(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                {
                    "secid": f"{info['market']}.{info['code']}",
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56",
                    "klt": klt,
                    "fqt": fqt,
                    "beg": start.replace("-", ""),
                    "end": end.replace("-", ""),
                },
            )
            data = payload.get("data") or {}
            for line in data.get("klines") or []:
                p = line.split(",")
                if len(p) < 6:
                    continue
                dstr = str(p[0])[:10]
                close_v = _f(p[2])
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dstr) or close_v is None or close_v <= 0:
                    continue
                rows.append(
                    {
                        "date": dstr,
                        "open": _f(p[1]),
                        "close": close_v,
                        "high": _f(p[3]),
                        "low": _f(p[4]),
                        "volume": _f(p[5]),
                    }
                )
        except ProviderError as exc:
            logger.warning("东财区间 K 线不可用，切换腾讯源：%s", exc)

        if not rows:
            rows, adjustment_basis, seg_warnings = await self._kline_range_tencent_with_meta(
                info, start=start, end=end, interval=interval, adjust=adjust
            )
            source_provider = "tencent"
            warnings.extend(seg_warnings)

        return DataResult(
            data={
                "ticker": info["ticker"],
                "interval": interval,
                "bars": rows,
                "adjusted": adjustment_basis == "qfq",
                "adjustment_basis": adjustment_basis,
                "source_provider": source_provider,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.PRICE_RANGE,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=warnings,
        )

    async def _kline_range_tencent(
        self, info: dict[str, Any], *, start: str, end: str, interval: str = "1d"
    ) -> list[dict[str, Any]]:
        rows, _, _ = await self._kline_range_tencent_with_meta(
            info, start=start, end=end, interval=interval
        )
        return rows

    async def _kline_range_tencent_with_meta(
        self,
        info: dict[str, Any],
        *,
        start: str,
        end: str,
        interval: str = "1d",
        adjust: str = "qfq",
    ) -> tuple[list[dict[str, Any]], str, list[str]]:
        """腾讯 ifzq 的**区间**前复权日线（东财 push2his 被断连时的备源）。

        与 ``_kline_tencent`` 的区别：这里必须显式给起止日期，否则拿不到调用方
        指定的历史窗口（band 需要 5 年、sniper 需要 1 年，都不是「最近 N 根」）。

        三个实测出来的参数约束（改这里前务必重测）：

        1. ``param`` 形如 ``symbol,day,start,end,limit,qfq``，start/end 用
           ``YYYY-MM-DD``。**start 与 end 要么同时给、要么同时留空**，只给一个
           会返回 ``{"code":1,"msg":"bad params"}``。
        2. ``limit=0`` 不是「不限」，而是**只返回 1 根**（实测：2025-12-01 至
           2026-12-07 的区间只给 1 行）。必须给一个足够大的正整数。
        3. 单次请求**硬上限 640 根**（约 2.6 年）：limit 给 800/1000/1500 都只
           返回 640 根且起点被截到 2024-04-18；limit 给 3000 反而返回 0 根。
           历史估值分位（band）默认要 5 年 ≈ 1220 根，单次请求拿不到，
           所以这里按 ~1.5 年一段分批拉取后按日期去重合并。

        周/月线（1w/1M）腾讯的 fqkline 接口不按 klt 区分，统一走日线；本项目
        band / sniper 只用 1d，因此非 1d 时直接报错而不是悄悄返回日线（悄悄换
        周期等于给出一个口径错误的序列）。
        """
        if interval != "1d":
            raise ProviderError(f"腾讯备源不支持 interval='{interval}' 的区间 K 线")

        from datetime import date as _date, timedelta as _timedelta

        def _parse(value: str) -> _date:
            try:
                return _date.fromisoformat(value[:10])
            except ValueError as exc:
                raise ProviderError(f"区间 K 线的日期格式非法：{value!r}") from exc

        start_d, end_d = _parse(start), _parse(end)
        if end_d < start_d:
            raise ProviderError(f"区间 K 线的起止日期无效：{start}..{end}")

        prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[info["suffix"]]
        symbol = f"{prefix}{info['code']}"

        # 每段 ~540 个自然日（约 370 个交易日），留足余量不触碰 640 根硬上限。
        _SEGMENT_DAYS = 540
        # limit 必须远大于该段的交易日数：腾讯按 limit 截断返回，段内给足才不会
        # 把窗口尾部切掉。
        _SEGMENT_LIMIT = 600

        merged: dict[str, dict[str, Any]] = {}
        segment_bases: set[str] = set()
        seg_warnings: list[str] = []
        cursor = start_d
        while cursor <= end_d:
            seg_end = min(cursor + _timedelta(days=_SEGMENT_DAYS - 1), end_d)
            # Tencent fqkline/get requires 6 comma-separated fields; an empty 6th field
            # returns unadjusted ("day") OHLC bars rather than code=1 bad-params.
            param_str = (
                f"{symbol},day,{cursor.isoformat()},{seg_end.isoformat()},{_SEGMENT_LIMIT},"
                if adjust == "raw"
                else f"{symbol},day,{cursor.isoformat()},{seg_end.isoformat()},{_SEGMENT_LIMIT},qfq"
            )
            payload = await self._get_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                {"param": param_str},
            )
            node = ((payload or {}).get("data") or {}).get(symbol) or {}
            qfq_rows = node.get("qfqday")
            day_rows = node.get("day")
            if adjust == "raw":
                if isinstance(day_rows, list) and day_rows:
                    raw = day_rows
                    segment_bases.add("raw")
                elif isinstance(qfq_rows, list) and qfq_rows:
                    raw = qfq_rows
                    segment_bases.add("qfq")
                else:
                    raw = []
            elif isinstance(qfq_rows, list) and qfq_rows:
                raw = qfq_rows
                segment_bases.add("qfq")
            elif isinstance(day_rows, list) and day_rows:
                raw = day_rows
                segment_bases.add("raw")
            else:
                raw = []
            for parts in raw:
                if len(parts) < 6:
                    continue
                dstr = str(parts[0])[:10]
                close_v = _f(parts[2])
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dstr) or close_v is None or close_v <= 0:
                    continue
                merged[dstr] = {
                    "date": dstr,
                    "open": _f(parts[1]),
                    "close": close_v,
                    "high": _f(parts[3]),
                    "low": _f(parts[4]),
                    "volume": _f(parts[5]),
                }
            cursor = seg_end + _timedelta(days=1)

        rows = [merged[k] for k in sorted(merged)]
        if not rows:
            raise ProviderError(
                f"东财与腾讯均未返回 {info['ticker']} 在 {start}..{end} 的 K 线"
            )
        if segment_bases == {"qfq"}:
            basis = "qfq"
        elif segment_bases == {"raw"}:
            basis = "raw"
            if adjust != "raw":
                seg_warnings.append("腾讯行情备源仅返回未复权日线（day），收益率未含分红拆股复权。")
        elif len(segment_bases) > 1:
            basis = "mixed"
            seg_warnings.append("腾讯分段行情同时包含前复权与未复权片段，口径不一致，禁止按纯前复权口径解读。")
        else:
            basis = "unknown"
        return rows, basis, seg_warnings

    # ── 取数：估值与财务 ──────────────────────────────────────────────────
    async def _valuation(self, info: dict[str, Any]) -> dict[str, Any]:
        """最新估值快照：市值 / PE_TTM / PB。

        ``RPT_VALUEANALYSIS_DET`` 是全市场估值表，按代码过滤即可。
        """
        rows = await self._datacenter(
            "RPT_VALUEANALYSIS_DET",
            {
                "filter": f'(SECURITY_CODE="{info["code"]}")',
                "pageSize": 1,
                "sortColumns": "TRADE_DATE",
                "sortTypes": -1,
            },
        )
        if not rows:
            return {}
        r = rows[0]
        pe = _f(r.get("PE_TTM"))
        return {
            "trade_date": str(r.get("TRADE_DATE") or "")[:10],
            # 东财 PE_TTM 在亏损时为负 —— 契约要求 pe_ratio 若设置必须为正，
            # 因此亏损一律置 None（等价「未报告」），不取绝对值、不编造。
            "pe_ratio": pe if (pe is not None and pe > 0) else None,
            "pe_ttm_raw": pe,
            "pb_ratio": _f(r.get("PB_MRQ")),
            "market_cap": _f(r.get("TOTAL_MARKET_CAP")),
            "industry": r.get("BOARD_NAME"),
            # 公司简称。RPT_F10_CORP_BASICINFO 对多数 A 股已不再返回数据
            # （实测 filter 后 rows 为空），所以名称统一从这张估值表取，
            # 避免 profile / price 的 company_name 长期为 None。
            "company_name": r.get("SECURITY_NAME_ABBR"),
            # 总股本（股）。东财直接给 TOTAL_SHARES，不必用 市值/股价 反推 ——
            # 反推会把当日股价波动混进股本，且除不尽时产生假精度。
            "total_shares": _f(r.get("TOTAL_SHARES")),
        }

    async def _main_indicators(self, info: dict[str, Any], *, page_size: int = 8) -> list[dict[str, Any]]:
        """F10 主要财务指标（按报告期倒序）。"""
        return await self._datacenter(
            "RPT_F10_FINANCE_MAINFINADATA",
            {
                "filter": f'(SECUCODE="{_eastmoney_secucode(info)}")(REPORT_TYPE="年报")',
                "pageSize": page_size,
                "sortColumns": "REPORT_DATE",
                "sortTypes": -1,
            },
        )

    async def _statement(
        self, info: dict[str, Any], report: str, *, page_size: int = 8
    ) -> list[dict[str, Any]]:
        """三大报表之一（年报）。report: GINCOME / GBALANCE / GCASHFLOW。"""
        return await self._datacenter(
            f"RPT_F10_FINANCE_{report}",
            {
                "filter": f'(SECUCODE="{_eastmoney_secucode(info)}")(REPORT_TYPE="年报")',
                "pageSize": page_size,
                "sortColumns": "REPORT_DATE",
                "sortTypes": -1,
            },
        )

    async def _fetch_financials(self, info: dict[str, Any]) -> DataResult:
        """组装引擎 NormalizedFinancials 所需的字段。

        并发拉四份数据：主要指标 + 三大报表。任一失败不致命 —— 缺失字段
        留 None，让引擎走「未报告」路径，而不是用零填充。
        """
        results = await asyncio.gather(
            self._main_indicators(info),
            self._statement(info, "GINCOME"),
            self._statement(info, "GBALANCE"),
            self._statement(info, "GCASHFLOW"),
            self._valuation(info),
            self._fetch_dividends(info),
            return_exceptions=True,
        )
        warnings: list[str] = []
        names = ("主要财务指标", "利润表", "资产负债表", "现金流量表", "估值快照")
        main, inc, bal, cf, val = (None if isinstance(r, BaseException) else r for r in results[:5])
        div_res = None if isinstance(results[5], BaseException) else results[5]
        for nm, r in zip(names, results[:5]):
            if isinstance(r, BaseException):
                warnings.append(f"{nm}不可用：{type(r).__name__}: {r}")

        main_rows = main or []
        inc_rows = inc or []
        bal_rows = bal or []
        cf_rows = cf or []

        from finrobot.engine.primitives.industry import ashare_industry

        inc_a = _latest_annual(inc_rows)
        period = _report_date(inc_a) or _report_date(_latest_annual(main_rows))

        def matching(rows: list, label: str) -> dict | None:
            row = next((r for r in rows if period and _report_date(r) == period), None)
            if rows and row is None:
                warnings.append(f"{label}没有与利润表匹配的 {period} 数据，未混用其他财年。")
            return row

        main_a = matching(main_rows, "主要财务指标")
        bal_a = matching(bal_rows, "资产负债表")
        cf_a = matching(cf_rows, "现金流量表")
        val = val if isinstance(val, dict) else {}
        industry = ashare_industry(val.get("industry"), val.get("company_name"))
        if not industry:
            warnings.append("尚未确认行业，通用估值方法的适用性需复核。")

        revenue = _pick(inc_a, "TOTAL_OPERATE_INCOME", "OPERATE_INCOME")
        net_income = _pick(inc_a, "PARENT_NETPROFIT")
        op_income = _pick(inc_a, "OPERATE_PROFIT")
        op_margin = _pct(_pick(main_a, "YYLRL"))
        if op_margin is None and op_income is not None and revenue is not None and revenue > 0:
            op_margin = op_income / revenue
        ebitda = _derive_ebitda(inc_a, cf_a)
        if ebitda is None and op_income is not None:
            # 报表未给折旧摊销时退化为营业利润，并在 warnings 里说明 ——
            # 引擎 DCF 允许简化口径，但不能让它误以为这是精确 EBITDA。
            ebitda = op_income
            warnings.append("现金流量表未提供折旧摊销，EBITDA 以营业利润近似")

        pe_raw = val.get("pe_ttm_raw") if isinstance(val, dict) else None
        pe = val.get("pe_ratio") if isinstance(val, dict) else None
        if pe is None and pe_raw is not None and pe_raw <= 0:
            warnings.append(
                f"该公司 TTM 归母净利润为负（东财 PE_TTM={pe_raw}），PE 无经济含义，"
                "已按「未报告」置空；未取绝对值、未编造。"
            )

        raw_board_name = val.get("industry") if isinstance(val, dict) else None
        canonical_industry, canonical_sector = _canonical_financial_industry(raw_board_name)

        market_cap_val = val.get("market_cap") if isinstance(val, dict) else None
        shares_val = _shares_outstanding(val)
        trailing_eps_val = _pick(main_a, "EPSJB")

        # Derive latest completed full-year per-share dividend, payout ratio, and yield
        # (feeds Bank DDM / Residual Income directly on A-share banks).
        dps_val: float | None = None
        payout_val: float | None = None
        div_yield_val: float | None = None
        if div_res is not None and isinstance(div_res.data, dict):
            annual_divs = div_res.data.get("annual_dividends")
            if isinstance(annual_divs, list) and annual_divs:
                curr_yr = str(datetime.now(tz=timezone(timedelta(hours=8))).year)
                completed = [
                    row for row in annual_divs
                    if isinstance(row, dict) and str(row.get("year") or "") < curr_yr
                ]
                chosen = completed[0] if completed else annual_divs[0]
                if isinstance(chosen, dict):
                    cand_dps = _f(chosen.get("dps"))
                    if cand_dps is not None and cand_dps > 0:
                        dps_val = cand_dps
                        if trailing_eps_val is not None and trailing_eps_val > 0:
                            payout_val = cand_dps / trailing_eps_val
                        if market_cap_val is not None and shares_val is not None and shares_val > 0:
                            implied_px = market_cap_val / shares_val
                            if implied_px > 0:
                                div_yield_val = cand_dps / implied_px

        data: dict[str, Any] = {
            "ticker": info["ticker"],
            "company_name": val.get("company_name") if isinstance(val, dict) else None,
            "industry": canonical_industry,
            "sector": canonical_sector,
            "raw_board_name": raw_board_name,
            # 引擎 normalize_financials 读的是 ``financial_currency``（与
            # yfinance / FMP provider 一致）。只给 reporting_currency 会让它
            # fallback 成 "USD"，于是 CNY 财报被错标成美股口径，估值层判定
            # "reporting≠quote" 而扣下 EV / EV/EBITDA / P/E。两个字段都给，
            # 兼容引擎契约与本 provider 自己的命名。
            "financial_currency": "CNY",
            "reporting_currency": "CNY",
            "country": "CN",
            "quote_date": val.get("trade_date"),
            "pe_basis": "ttm",
            "net_income_basis": "parent",
            "quote_currency": "CNY",
            "revenue": revenue,
            "net_income": net_income,
            "ebitda": ebitda,
            "operating_income": op_income,
            "gross_margin": _pct(_pick(main_a, "XSMLL")),
            "operating_margin": op_margin,
            "net_margin": _pct(_pick(main_a, "JLRL")),
            "market_cap": market_cap_val,
            "shares_outstanding": shares_val,
            "pe_ratio": pe,
            "pb_ratio": val.get("pb_ratio") if isinstance(val, dict) else None,
            "total_debt": _sum_fields(bal_a, "SHORT_LOAN", "LONG_LOAN", "BOND_PAYABLE", "NONCURRENT_LIAB_1YEAR"),
            "total_cash": _pick(bal_a, "MONETARYFUNDS"),
            "total_assets": _pick(bal_a, "TOTAL_ASSETS"),
            "total_equity": _pick(bal_a, "TOTAL_EQUITY"),
            "total_parent_equity": _pick(bal_a, "TOTAL_PARENT_EQUITY"),
            "preferred_stock": _pick(bal_a, "PREFERRED_SHARES"),
            "noncontrolling_interest": _pick(bal_a, "MINORITY_EQUITY"),
            "depreciation_amortization": _pick(cf_a, "FA_IR_DEPR"),
            "operating_cash_flow": _pick(cf_a, "NETCASH_OPERATE"),
            "capital_expenditure": _pick(cf_a, "CONSTRUCT_LONG_ASSET"),
            "rd_expense": _pick(inc_a, "RESEARCH_EXPENSE"),
            "sga_expense": _sum_fields(inc_a, "SALE_EXPENSE", "MANAGE_EXPENSE"),
            "interest_expense": _pick(inc_a, "FE_INTEREST_EXPENSE", "FINANCE_EXPENSE"),
            "fe_interest_expense": _pick(inc_a, "FE_INTEREST_EXPENSE"),
            "income_tax_expense": _pick(inc_a, "INCOME_TAX"),
            "book_value_per_share": _pick(main_a, "BPS"),
            "trailing_eps": trailing_eps_val,
            "return_on_equity": _pct(_pick(main_a, "ROEJQ")),
            "dividend_per_share": dps_val,
            "dividend_yield": div_yield_val,
            "payout_ratio": payout_val,
            "raw_market_cap": market_cap_val,
            "raw_total_shares": val.get("total_shares") if isinstance(val, dict) else None,
            "raw_valuation_date": val.get("trade_date") if isinstance(val, dict) else None,
            "raw_board_name": raw_board_name,
            "report_date": _report_date(main_a, inc_a),
            "date": _report_date(main_a, inc_a),
            "period_basis": "annual",
            "source_provider": self.name,
        }
        return DataResult(
            data=data,
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.FINANCIALS,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=warnings,
        )

    async def _fetch_financials_yearly(self, info: dict[str, Any], *, years: int) -> DataResult:
        """多年度年报序列，供历史估值分位（band）与多年指标使用。

        契约来自 ``DataLayer.fetch_historical``：它把 ``data["yearly_data"]`` 用
        ``_split_yearly`` 拆成逐年 ``DataResult``，再交给
        ``historical_loaders.load_yearly_financials``。后者只认这几个键：

        - ``fiscal_year`` / ``date``  → 财年日期（**必须**是这两个之一，否则整年
          被 ``continue`` 丢掉 —— 这正是之前 band 报
          「shares_outstanding unavailable」的原因：本 provider 的单期快照用的是
          ``report_date``，不在它认的键名里）
        - ``ebitda`` / ``operating_cash_flow`` / ``capital_expenditure``
        - ``total_debt`` / ``total_cash``（两者都在才算净债务，缺一即「未知」）
        - ``shares_outstanding``（>0 才被采纳）
        - ``financial_currency`` / ``quote_currency``（**只在第一行被读**，用于
          判断是否需要 FX 折算）

        口径说明（必须与单期快照一致，否则 band 与 comps 章会出现两个 EBITDA）：
        - EBITDA = 营业利润 + 折旧摊销，缺折旧摊销时退化为营业利润并记 warning。
        - 全部金额为**人民币原值**，不做美元折算。``financial_currency`` 与
          ``quote_currency`` 都如实填 CNY，因此 ``resolve_historical_fx`` 判定
          「无需换算」直接返回 rate=1.0 —— A 股是同币种本地上市，折算只会引入
          汇率误差。
        - 股本用估值表的 ``TOTAL_SHARES``（当期总股本），不用市值/股价反推。
        """
        page_size = max(years, 3) + 3
        results = await asyncio.gather(
            self._main_indicators(info, page_size=page_size),
            self._statement(info, "GINCOME", page_size=page_size),
            self._statement(info, "GBALANCE", page_size=page_size),
            self._statement(info, "GCASHFLOW", page_size=page_size),
            self._valuation(info),
            return_exceptions=True,
        )
        warnings: list[str] = []
        names = ("主要财务指标", "利润表", "资产负债表", "现金流量表", "估值快照")
        for nm, r in zip(names, results):
            if isinstance(r, BaseException):
                warnings.append(f"{nm}不可用：{type(r).__name__}: {r}")
        main, inc, bal, cf, val = (None if isinstance(r, BaseException) else r for r in results)

        # 按报告期索引，三张表与主要指标必须对齐到同一个财年。
        def _by_date(rows: Any) -> dict[str, dict[str, Any]]:
            if not isinstance(rows, list):
                return {}
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("REPORT_DATE") or "")[:10]
                if key:
                    out[key] = row
            return out

        main_map, inc_map, bal_map, cf_map = _by_date(main), _by_date(inc), _by_date(bal), _by_date(cf)
        shares = _shares_outstanding(val)

        yearly: list[dict[str, Any]] = []
        for fy in sorted(set(main_map) | set(inc_map), reverse=True)[: max(years, 1)]:
            main_a = main_map.get(fy)
            inc_a = inc_map.get(fy)
            bal_a = bal_map.get(fy)
            cf_a = cf_map.get(fy)
            ebitda = _derive_ebitda(inc_a, cf_a)
            if ebitda is None:
                op = _pick(inc_a, "OPERATE_PROFIT")
                if op is not None:
                    ebitda = op
                    if not any("折旧摊销" in w for w in warnings):
                        warnings.append(f"{fy} 现金流量表未提供折旧摊销，EBITDA 以营业利润近似")
            eps = _pick(inc_a, "BASIC_EPS")
            if eps is None:
                eps = _pick(main_a, "EPSJB")
            op_rev = _pick(inc_a, "OPERATE_INCOME", "TOTAL_OPERATE_INCOME")
            op_cost = _pick(inc_a, "OPERATE_COST")
            gross_profit = (op_rev - op_cost) if (op_rev is not None and op_cost is not None) else None
            notice_raw = (inc_a or {}).get("NOTICE_DATE") or (main_a or {}).get("NOTICE_DATE")
            notice_date = str(notice_raw)[:10] if notice_raw else None
            yearly.append(
                {
                    # load_yearly_financials 只认 fiscal_year / date 两个键名。
                    "fiscal_year": fy,
                    "period_basis": "annual",
                    "return_on_equity": _pct(_pick(main_a, "ROEJQ")),
                    "gross_margin": _pct(_pick(main_a, "XSMLL")),
                    "total_equity": _pick(bal_a, "TOTAL_PARENT_EQUITY"),
                    "date": fy,
                    "notice_date": notice_date,
                    "ticker": info["ticker"],
                    "revenue": _pick(inc_a, "TOTAL_OPERATE_INCOME", "OPERATE_INCOME"),
                    "gross_profit": gross_profit,
                    "net_income": _pick(inc_a, "PARENT_NETPROFIT"),
                    "eps": eps,
                    "ebitda": ebitda,
                    "operating_income": _pick(inc_a, "OPERATE_PROFIT"),
                    "interest_expense_gross": _pick(inc_a, "FE_INTEREST_EXPENSE"),
                    "finance_expense": _pick(inc_a, "FINANCE_EXPENSE"),
                    "gross_margin": _pct(_pick(main_a, "XSMLL")),
                    "net_margin": _pct(_pick(main_a, "JLRL")),
                    "return_on_equity": _pct(_pick(main_a, "ROEJQ")),
                    "total_equity": _pick(bal_a, "TOTAL_EQUITY"),
                    "total_parent_equity": _pick(bal_a, "TOTAL_PARENT_EQUITY"),
                    "share_capital": _pick(bal_a, "SHARE_CAPITAL"),
                    "total_debt": _sum_fields(
                        bal_a,
                        "SHORT_LOAN",
                        "LONG_LOAN",
                        "BOND_PAYABLE",
                        "NONCURRENT_LIAB_1YEAR",
                    ),
                    "total_cash": _pick(bal_a, "MONETARYFUNDS"),
                    "operating_cash_flow": _pick(cf_a, "NETCASH_OPERATE"),
                    "capital_expenditure": _pick(cf_a, "CONSTRUCT_LONG_ASSET"),
                    "depreciation_amortization": _pick(cf_a, "FA_IR_DEPR"),
                    # 当期总股本；band 需要它把 EV 折成每股口径。
                    # 显式标记为当期快照，防止下游历史股本稀释规则误用。
                    "shares_outstanding": shares,
                    "shares_outstanding_is_current_snapshot": True,
                    "financial_currency": "CNY",
                    "reporting_currency": "CNY",
                    "quote_currency": "CNY",
                    "source_provider": self.name,
                }
            )

        if not yearly:
            warnings.append(f"东财未返回 {info['ticker']} 的多年度年报序列")

        return DataResult(
            data={
                "ticker": info["ticker"],
                "yearly_data": yearly,
                "board_name": val.get("industry") if isinstance(val, dict) else None,
                "company_name": val.get("company_name") if isinstance(val, dict) else None,
                "valuation_snapshot": val or {},
                "financial_currency": "CNY",
                "quote_currency": "CNY",
                "source_provider": self.name,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.FINANCIALS,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=warnings,
        )

    async def _fetch_valuation_history(
        self,
        info: dict[str, Any],
        *,
        years: int = 8,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> DataResult:
        """历史日频估值序列（东财 RPT_VALUEANALYSIS_DET）。

        保留负 PE_TTM 与缺失值区分（None ≠ 0），按 (SECURITY_CODE, TRADE_DATE)
        去重并在出现矛盾重复行时直接报错，不静默择一。"""
        from datetime import date as _date

        today = datetime.now(tz=timezone(timedelta(hours=8))).date()
        try:
            end_d = _date.fromisoformat(end_date[:10]) if end_date else today
            if start_date:
                start_d = _date.fromisoformat(start_date[:10])
            else:
                span_years = max(1, min(int(years), 15))
                try:
                    start_d = end_d.replace(year=end_d.year - span_years)
                except ValueError:
                    start_d = end_d.replace(year=end_d.year - span_years, month=2, day=28)
        except (TypeError, ValueError) as exc:
            raise ProviderError(f"历史估值查询日期非法：{start_date}..{end_date}") from exc
        if end_d < start_d:
            raise ProviderError(f"历史估值查询起止日期无效：{start_d}..{end_d}")

        page_size = 500
        span_days = max(1, (end_d - start_d).days + 1)
        # Scale page budget to requested span (up to 8 pages ≈ 4,000 sessions ≈ 16y)
        max_pages = min(8, max(5, math.ceil((span_days / 365.0) * 260.0 / page_size) + 1))
        filter_expr = (
            f'(SECURITY_CODE="{info["code"]}")'
            f"(TRADE_DATE>='{start_d.isoformat()}')"
            f"(TRADE_DATE<='{end_d.isoformat()}')"
        )

        by_date: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []
        board_name: str | None = None
        company_name: str | None = None
        pages_fetched = 0
        truncated = False
        prev_oldest: str | None = None
        total_pages: int | None = None

        for page_num in range(1, max_pages + 1):
            rows, reported_pages, _ = await self._datacenter_page(
                "RPT_VALUEANALYSIS_DET",
                {
                    "filter": filter_expr,
                    "pageNumber": page_num,
                    "pageSize": page_size,
                    "sortColumns": "TRADE_DATE",
                    "sortTypes": -1,
                },
                strict=True,
            )
            pages_fetched += 1
            if reported_pages is not None:
                total_pages = reported_pages
            if not rows:
                break

            page_oldest: str | None = None
            added_any = False
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get("SECURITY_CODE") and str(row["SECURITY_CODE"]) != info["code"]:
                    continue
                secucode = row.get("SECUCODE")
                if secucode:
                    parsed = parse_a_share(str(secucode))
                    if not parsed or parsed["ticker"] != info["ticker"]:
                        continue
                tdate = str(row.get("TRADE_DATE") or "")[:10]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tdate):
                    continue
                if tdate < start_d.isoformat() or tdate > end_d.isoformat():
                    continue
                if board_name is None and row.get("BOARD_NAME"):
                    board_name = str(row["BOARD_NAME"]).strip() or None
                if company_name is None and row.get("SECURITY_NAME_ABBR"):
                    company_name = str(row["SECURITY_NAME_ABBR"]).strip() or None

                rec = {
                    "trade_date": tdate,
                    "pe_ttm": _f(row.get("PE_TTM")),
                    "pb_mrq": _f(row.get("PB_MRQ")),
                    "total_market_cap": _f(row.get("TOTAL_MARKET_CAP")),
                    "total_shares": _f(row.get("TOTAL_SHARES")),
                }
                existing = by_date.get(tdate)
                if existing is not None:
                    if any(existing[k] != rec[k] for k in ("pe_ttm", "pb_mrq", "total_market_cap", "total_shares")):
                        raise ProviderError(
                            f"东财历史估值表在 {tdate} 返回相互矛盾的重复记录（{info['ticker']}）"
                        )
                else:
                    by_date[tdate] = rec
                    added_any = True
                if page_oldest is None or tdate < page_oldest:
                    page_oldest = tdate

            if not added_any:
                if total_pages is not None and page_num < total_pages:
                    truncated = True
                    warnings.append("东财历史估值分页返回重复页，更早历史未能继续加载。")
                break
            if prev_oldest is not None and page_oldest is not None and page_oldest >= prev_oldest:
                if total_pages is not None and page_num < total_pages:
                    truncated = True
                warnings.append("东财历史估值分页日期未继续向前推进，提前停止分页。")
                break
            prev_oldest = page_oldest
            if len(rows) < page_size:
                break
            if total_pages is not None and page_num >= total_pages:
                break
            if page_num == max_pages:
                truncated = True
                warnings.append(
                    f"东财历史估值记录达到最大分页上限（{max_pages} 页 / 约 {max_pages * page_size} 条），更早历史已截断。"
                )

        ordered = [by_date[d] for d in sorted(by_date)]
        if not ordered:
            raise ProviderError(
                f"东财未返回 {info['ticker']} 在 {start_d.isoformat()}..{end_d.isoformat()} 的历史估值序列"
            )

        return DataResult(
            data={
                "ticker": info["ticker"],
                "rows": ordered,
                "board_name": board_name,
                "company_name": company_name,
                "oldest_date": ordered[0]["trade_date"] if ordered else None,
                "newest_date": ordered[-1]["trade_date"] if ordered else None,
                "pages_fetched": pages_fetched,
                "truncated": truncated,
                "data_basis": "vendor_historical",
                "currency": "CNY",
                "source_provider": self.name,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.VALUATION_HISTORY,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=warnings,
        )

    async def _fetch_forward_estimates(self, info: dict[str, Any]) -> DataResult:
        """前瞻盈利预测。

        此 provider 未接入用于现有估值流程的预测源。如实返回空结构 +
        warning，让引擎走「前瞻预测缺失」降级，绝不用 TTM 数据冒充 forward。
        """
        return DataResult(
            data={
                "ticker": info["ticker"],
                "estimates": [],
                "currency": "CNY",
                "source_provider": self.name,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.FORWARD_ESTIMATES,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=["当前 A 股估值数据源未提供前瞻财务预测。"],
        )

    async def _fetch_dividends(self, info: dict[str, Any]) -> DataResult:
        """分红送转历史（东财分红送配 RPT_SHAREBONUS_DET，回退 RPT_F10_DIVIDEND）。

        严格区分「已实施」与「董事会/股东大会预案」：
        - ``annual_dividends`` / ``annual_dps`` 与 ``corporate_actions`` 仅纳入**已实施**记录，
          并按 ``(report_date, ex_dividend_date, cash_per_10, bonus_per_10, transfer_per_10)``
          去重，避免重复行叠加或把未实施预案混入历史已实现股息；
        - 东财 ``PRETAX_BONUS_RMB`` 口径为每 10 股派息（税前，元），折算为每股分红（/ 10）；
        - ``corporate_actions`` 同步提供 ``ex_dividend_date``、每股现金分红与送转拆股倍数
          ``1 + (BONUS_IT_RATIO + IT_RATIO) / 10``，供历史回测构建乘法全收益序列。
        """
        rows: list[dict[str, Any]] = []
        try:
            rows = await self._datacenter(
                "RPT_SHAREBONUS_DET",
                {
                    "filter": f'(SECURITY_CODE="{info["code"]}")',
                    "pageSize": 50,
                    "sortColumns": "REPORT_DATE",
                    "sortTypes": -1,
                    "source": "WEB",
                    "client": "WEB",
                },
            )
        except ProviderError as exc:
            logger.debug("RPT_SHAREBONUS_DET 分红数据不可用: %s", exc)
        if not rows:
            try:
                rows = await self._datacenter(
                    "RPT_F10_DIVIDEND",
                    {
                        "filter": f'(SECUCODE="{_eastmoney_secucode(info)}")',
                        "pageSize": 50,
                        "sortColumns": "REPORT_DATE",
                        "sortTypes": -1,
                    },
                )
            except ProviderError as exc:
                rows = []
                logger.debug("RPT_F10_DIVIDEND 分红数据不可用: %s", exc)

        today_str = datetime.now(tz=timezone(timedelta(hours=8))).date().isoformat()
        by_year: dict[str, float] = {}
        events_by_year: dict[str, int] = {}
        corporate_actions: list[dict[str, Any]] = []
        pending_proposals: list[dict[str, Any]] = []
        seen_implemented: set[tuple[str, str, float, float, float]] = set()
        seen_pending: set[tuple[str, float, str]] = set()

        _REJECT_FLAGS = ("不分配", "未通过", "取消", "终止")
        _PROPOSAL_FLAGS = ("预案", "董事会", "股东大会", "草案", "提议")

        for r in rows:
            if not isinstance(r, dict):
                continue
            progress = str(r.get("ASSIGN_PROGRESS") or "").strip()
            if any(flag in progress for flag in _REJECT_FLAGS):
                continue

            report_raw = str(r.get("REPORT_DATE") or "").strip()[:10]
            yr = report_raw[:4]
            if not re.fullmatch(r"\d{4}", yr):
                continue

            ex_raw = str(r.get("EX_DIVIDEND_DATE") or "").strip()[:10]
            has_valid_ex = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", ex_raw))

            per_10 = _f(r.get("PRETAX_BONUS_RMB")) or 0.0
            bonus_10 = _f(r.get("BONUS_IT_RATIO")) or 0.0
            transfer_10 = _f(r.get("IT_RATIO")) or 0.0
            if per_10 <= 0 and bonus_10 <= 0 and transfer_10 <= 0:
                continue

            is_implemented = (
                "实施" in progress
                or (
                    has_valid_ex
                    and ex_raw <= today_str
                    and not any(flag in progress for flag in _PROPOSAL_FLAGS)
                )
            )
            if not is_implemented:
                if per_10 > 0:
                    pkey = (report_raw, round(per_10, 6), progress)
                    if pkey not in seen_pending:
                        seen_pending.add(pkey)
                        pending_proposals.append(
                            {
                                "report_date": report_raw,
                                "dps_proposed": round(per_10 / 10.0, 6),
                                "progress": progress or "未实施",
                                "plan_profile": str(r.get("IMPL_PLAN_PROFILE") or ""),
                            }
                        )
                continue

            dedup_key = (
                report_raw,
                ex_raw if has_valid_ex else "",
                round(per_10, 6),
                round(bonus_10, 6),
                round(transfer_10, 6),
            )
            if dedup_key in seen_implemented:
                continue
            seen_implemented.add(dedup_key)

            per_share = per_10 / 10.0
            split_ratio = 1.0 + max(0.0, bonus_10 + transfer_10) / 10.0
            if per_share > 0:
                by_year[yr] = by_year.get(yr, 0.0) + per_share
                events_by_year[yr] = events_by_year.get(yr, 0) + 1
            if has_valid_ex and (per_share > 0 or split_ratio != 1.0):
                corporate_actions.append(
                    {
                        "ex_dividend_date": ex_raw,
                        "report_date": report_raw,
                        "cash_dividend_per_share": round(per_share, 6),
                        "split_ratio": round(split_ratio, 6),
                        "plan_profile": str(r.get("IMPL_PLAN_PROFILE") or ""),
                    }
                )

        annual: list[dict[str, Any]] = [
            {
                "year": yr,
                "dps": round(by_year[yr], 6),
                "events": events_by_year[yr],
            }
            for yr in sorted(by_year.keys(), reverse=True)
        ]
        annual_dps: dict[str, float] = {
            yr: round(by_year[yr], 6)
            for yr in sorted(by_year.keys(), reverse=True)
        }
        corporate_actions.sort(key=lambda item: item["ex_dividend_date"])
        return DataResult(
            data={
                "ticker": info["ticker"],
                "annual_dividends": annual,
                "annual_dps": annual_dps,
                "corporate_actions": corporate_actions,
                "pending_proposals": pending_proposals,
                "per_share_unit": "CNY/share",
                "currency": "CNY",
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.DIVIDENDS,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=[] if annual else ["东财未返回该股已实施分红记录"],
        )

    # ── 取数：新闻 / 公告 / 画像 / 同业 ───────────────────────────────────
    async def _fetch_news(self, info: dict[str, Any], *, limit: int = 10) -> DataResult:
        """个股新闻（东方财富搜索接口，JSONP）。"""
        param = {
            "uid": "",
            "keyword": info["code"],
            "type": ["cmsArticleWebOld"],
            "client": "web",
            "clientType": "web",
            "clientVersion": "curr",
            "param": {
                "cmsArticleWebOld": {
                    "searchScope": "default",
                    "sort": "default",
                    "pageIndex": 1,
                    "pageSize": max(limit, 10),
                    "preTag": "",
                    "postTag": "",
                }
            },
        }
        payload = await self._get_json(
            "https://search-api-web.eastmoney.com/search/jsonp",
            {"cb": "cb", "param": json.dumps(param, ensure_ascii=False)},
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        raw = result.get("cmsArticleWebOld") if isinstance(result, dict) else None
        if not isinstance(raw, list):
            raise ProviderError("EastMoney news search returned no valid article list.")
        # 引擎侧 parse_raw_news 读取 data["news_items"]，字段名为
        # title / source / published / url；这里必须按该契约产出，否则新闻会被
        # parse_raw_news 静默丢弃（下游催化剂、新闻模块都拿不到数据）。
        # published 统一转成 ISO-8601 带时区字符串，_parse_datetime 才能解析。
        articles: list[dict[str, Any]] = []
        news_items: list[dict[str, Any]] = []
        for a in raw[:limit]:
            if not isinstance(a, dict):
                continue
            title = _strip_tags(str(a.get("title") or ""))
            if not title:
                continue
            publisher = a.get("mediaName") or ""
            link = a.get("url") or ""
            published = _published_at(a.get("date"))
            date = published[:10]
            articles.append(
                {
                    "title": title,
                    "summary": _strip_tags(a.get("content") or "")[:300],
                    "publisher": publisher,
                    "link": link,
                    "date": date,
                }
            )
            news_items.append(
                {
                    "title": title,
                    "source": publisher,
                    "published": published,
                    "url": link,
                    "summary": _strip_tags(a.get("content") or "")[:300],
                }
            )
        return DataResult(
            data={
                "ticker": info["ticker"],
                "articles": articles,
                "news_items": news_items,
                "currency": "CNY",
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.NEWS,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=[] if articles else ["东财未返回该股新闻"],
        )

    async def fetch_filings(self, info: dict[str, Any], *, limit: int = 10) -> list[dict[str, Any]]:
        """Read exchange disclosures without routing them through the SEC schema."""
        payload = await self._get_json(
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            {
                "page_size": max(limit, 10),
                "page_index": 1,
                "ann_type": "A",
                "client_source": "web",
                "stock_list": info["code"],
                "f_node": 0,
                "s_node": 0,
            },
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        rows = data.get("list") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ProviderError("EastMoney announcements returned no valid disclosure list.")
        records: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("title") or not row.get("art_code"):
                continue
            columns = row.get("columns") or []
            category = next((col.get("column_name") for col in columns
                             if isinstance(col, dict) and col.get("column_name")), "")
            article_id = str(row["art_code"])
            if not re.fullmatch(r"[A-Za-z0-9_-]+", article_id):
                continue
            records.append({
                "title": _strip_tags(str(row["title"])),
                "type": category,
                "notice_date": _published_at(row.get("notice_date"))[:10],
                "link": f"https://data.eastmoney.com/notices/detail/{info['code']}/{article_id}.html",
            })
            if len(records) >= limit:
                break
        return records

    async def _fetch_holder_snapshot(self, info: dict[str, Any]) -> DataResult:
        market = "SH" if info["suffix"] == "SS" else info["suffix"]
        symbol = market + info["code"]
        base = "https://emweb.securities.eastmoney.com/PC_HSF10/ShareholderResearch"
        payload = await self._get_json(base + "/PageAjax", {"code": symbol})
        if not isinstance(payload, dict) or not any(isinstance(payload.get(key), list) for key in ("sdgd", "sjkzr")):
            raise ProviderError("东方财富股东研究返回的数据格式无法识别。")
        snapshot = read_eastmoney_ownership(
            payload,
            _eastmoney_secucode(info),
            f"{base}/Index?code={symbol}&type=web",
            datetime.now(timezone.utc),
        )
        if not snapshot.controllers and not snapshot.holders:
            raise ProviderError("东方财富未返回该标的的有效股东快照。")
        return DataResult(
            data=snapshot.model_dump(mode="json"),
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.A_SHARE_HOLDER_SNAPSHOT,
            timestamp=snapshot.retrieved_at,
        )

    async def _fetch_profile(self, info: dict[str, Any]) -> DataResult:
        rows = await self._datacenter(
            "RPT_F10_CORP_BASICINFO",
            {"filter": f'(SECUCODE="{_eastmoney_secucode(info)}")', "pageSize": 1},
        )
        r = rows[0] if rows else {}
        val = await self._valuation(info)
        return DataResult(
            data={
                "ticker": info["ticker"],
                "company_name": r.get("SECURITY_NAME_ABBR") or val.get("company_name"),
                "industry": val.get("industry") or r.get("EM2016"),
                "exchange": info["exchange"],
                "currency": "CNY",
                "description": r.get("BUSINESS_SCOPE") or "",
                "employees": _f(r.get("EMP_NUM")),
                "source_provider": self.name,
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.PROFILE,
            timestamp=datetime.now(tz=timezone.utc),
        )

    async def _industry_snapshot(self, board: str, trade_date: str) -> list[dict[str, Any]]:
        """某个行业在**指定交易日**的估值快照。

        两个坑（都是实测踩出来的，务必保留这两条过滤）：

        1. **不能拉全市场**。``pageSize=500`` 就会 30s 超时 —— 这个接口数据量
           极大，必须服务端过滤。
        2. **必须同时按 ``TRADE_DATE`` 过滤**。该表每只股票保留历史估值序列，
           只按行业过滤时 200 行会被金龙鱼一只票的历史行占满（实测：唯一股票
           数 = 1）。加上交易日过滤后同一行业返回 26 只唯一股票。

        ``trade_date`` 传空时不过滤日期，但那样会退化到问题 2。
        """
        flt = f'(BOARD_NAME="{board}")'
        if trade_date:
            flt += f"(TRADE_DATE='{trade_date}')"
        return await self._datacenter(
            "RPT_VALUEANALYSIS_DET",
            {
                "filter": flt,
                "pageSize": 500,
                "sortColumns": "TOTAL_MARKET_CAP",
                "sortTypes": -1,
            },
            strict=True,
        )

    async def _fetch_peer_candidates(self, info: dict[str, Any]) -> DataResult:
        """Supply same-industry quotes in the shared peer screen's raw schema."""
        target = await self._valuation(info)
        board, trade_date = target.get("industry"), target.get("trade_date")
        target_mcap = target.get("market_cap")
        quotes: dict[str, dict[str, float | None]] = {}
        names: dict[str, str] = {}
        if board and trade_date and target_mcap and target_mcap > 0:
            for row in await self._industry_snapshot(board, str(trade_date)):
                code = str(row.get("SECURITY_CODE") or "")
                if (row.get("BOARD_NAME") != board or code == info["code"]
                        or not re.fullmatch(r"[0-9]{6}", code)):
                    continue
                ticker = f"{code}.{_suffix_for(code)}"
                market_cap = _f(row.get("TOTAL_MARKET_CAP"))
                if market_cap is None or market_cap <= 0:
                    continue
                quotes[ticker] = {"market_cap": market_cap, "pe": _f(row.get("PE_TTM"))}
                names[ticker] = str(row.get("SECURITY_NAME_ABBR") or "")
        return DataResult(
            data={
                "profile": {
                    "ticker": info["ticker"], "industry": board, "market_cap": target_mcap,
                    "company_name": target.get("company_name"),
                    "trade_date": trade_date,
                },
                "quotes": quotes,
                "names": names,
                "industry_screen": list(quotes),
                "stock_peers": [],
                "sector_screen": [],
            },
            provider=self.name,
            ticker=info["ticker"],
            data_type=DataType.PEER_CANDIDATES,
            timestamp=datetime.now(tz=timezone.utc),
            warnings=[] if quotes else ["EastMoney returned no same-industry quotes with usable market caps."],
        )


# ── 纯函数工具 ────────────────────────────────────────────────────────────
def _f(v: Any) -> float | None:
    """安全转 float；空串 / None / 非数 → None。"""
    if v is None or v == "" or v == "-":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def _pick(row: dict[str, Any] | None, *keys: str) -> float | None:
    """按顺序取第一个有值的字段。"""
    if not row:
        return None
    for k in keys:
        x = _f(row.get(k))
        if x is not None:
            return x
    return None


def _sum_fields(row: dict[str, Any] | None, *keys: str) -> float | None:
    """求和；全部缺失返回 None（而非 0，避免把「未报告」当成「无债务」）。"""
    if not row:
        return None
    vals = [_f(row.get(k)) for k in keys]
    present = [v for v in vals if v is not None]
    return sum(present) if present else None


def _pct(v: float | None) -> float | None:
    """东财百分比（17.5 表示 17.5%）→ 小数（0.175）。"""
    return None if v is None else v / 100.0


def _latest_annual(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """取最新一期（优先年报）。"""
    if not rows:
        return None
    for r in rows:
        if str(r.get("REPORT_DATE") or "").startswith(tuple(f"{y}-12-31" for y in range(2015, 2100))):
            return r
    return rows[0]


def _report_date(*rows: dict[str, Any] | None) -> str | None:
    for r in rows:
        if r and r.get("REPORT_DATE"):
            return str(r["REPORT_DATE"])[:10]
    return None


def _derive_ebitda(inc: dict[str, Any] | None, cf: dict[str, Any] | None) -> float | None:
    """EBITDA = 营业利润 + 折旧摊销（东财现金流量表 FA_IR_DEPR）。"""
    op = _pick(inc, "OPERATE_PROFIT")
    da = _pick(cf, "FA_IR_DEPR")
    if op is None or da is None:
        return None
    return op + da


def _shares_outstanding(val: Any) -> float | None:
    """总股本（股），取自估值表的 ``TOTAL_SHARES``。

    早期版本这里恒返回 None，理由是「不该用市值/股价反推」。反推确实不该做，
    但东财本身就直接给出总股本字段，没有必要放弃这个真实数据 —— 缺了它，
    引擎的 market_cap_on_live_price 无法把缓存市值重标到实时价，/price 的
    market_cap 会一直为空。
    """
    if not isinstance(val, dict):
        return None
    return _f(val.get("total_shares"))


def _suffix_for(code: str) -> str:
    for prefix, _mk, sf in _MARKET_BY_PREFIX:
        if code.startswith(prefix):
            return sf
    return "SZ"


def _published_at(value: object) -> str:
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return ""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.isoformat()


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _market_state() -> str:
    """按北京时间粗判交易时段（A 股 9:30–11:30 / 13:00–15:00）。"""
    from datetime import timedelta

    now = datetime.now(tz=timezone(timedelta(hours=8)))
    if now.weekday() >= 5:
        return "CLOSED"
    minutes = now.hour * 60 + now.minute
    if 570 <= minutes <= 690 or 780 <= minutes <= 900:
        return "REGULAR"
    if 540 <= minutes < 570:
        return "PRE"
    if 900 < minutes <= 960:
        return "POST"
    return "CLOSED"
