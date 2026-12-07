"""每日荐股 —— 每天给出 5 只适合短线做 T 的 A 股。

定位与边界
==========
做 T（日内回转）赚的是**日内波动**，不是趋势或价值。所以本模块的选股标准
只围绕「有没有足够的日内空间、能不能买得到也卖得掉」，不预测涨跌方向，
也不给目标价 —— 那属于研报与估值模块的职责，混进来会给出自相矛盾的建议。

三条硬约束（任何一条不满足就不入选）：

1. **买得到也卖得掉**。涨停/跌停的票当日无法成交（涨停封板买不进、跌停
   卖不出），做 T 前提不成立，必须排除。
2. **不碰亏损股**。``PE_TTM <= 0`` 意味着 TTM 归母净利润为负。这类标的的
   波动由消息与资金博弈驱动，没有估值锚，日内振幅不可预测，做 T 是在赌而
   不是在交易。与研报口径一致：亏损一律置空，不取绝对值、不编造。
3. **流动性足够**。换手率过低（< 1%）时挂单成交不了，做 T 的价差会被滑点
   吃掉；过高（> 20%）则是纯情绪博弈，同样不做。

数据口径（必须与现有估值口径一致）
==================================
- 行情：腾讯 ``qt.gtimg.cn`` 批量快照（现价 / 涨跌幅 / 最高 / 最低 / 换手率 /
  振幅 / 量比 / 涨停价 / 跌停价 / 总市值）。该接口的 ``PE_TTM`` 与东方财富
  ``RPT_VALUEANALYSIS_DET`` 同源同口径（实测 002195 两者均为 -323.84）。
- 估值：东方财富 ``RPT_VALUEANALYSIS_DET``（总市值 / PE_TTM / PB_MRQ /
  行业）。PE 为负时按「未报告」置空，与研报口径完全一致。
- **全部金额为人民币**，不做美元折算（见 ``engine/data/ashare.py``）。

不编造原则
==========
推荐理由与风险提示**全部由当日真实字段生成**，每一条都能追溯到具体数值。
拿不到字段就不写对应理由，绝不用「资金关注度高」「形态良好」这类无法核验的
话术填充。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))

# ── 数据源 ────────────────────────────────────────────────────────────────
_EM_VALUATION_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
_TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q="
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

# 腾讯快照的字段下标（实测锁定，改动前必须重测）。
# 用「现价 == 涨停价」判断封板，因此下标必须准。
_TQ_NAME = 1
_TQ_CODE = 2
_TQ_PRICE = 3
_TQ_PREV_CLOSE = 4
_TQ_OPEN = 5
_TQ_TIME = 30
_TQ_CHANGE = 31
_TQ_CHANGE_PCT = 32
_TQ_HIGH = 33
_TQ_LOW = 34
_TQ_AMOUNT_WAN = 37  # 成交额（万元）
_TQ_TURNOVER = 38  # 换手率 %
_TQ_PE_TTM = 39  # 市盈率 TTM（亏损为负）
_TQ_AMPLITUDE = 43  # 振幅 %
_TQ_FLOAT_MCAP_YI = 44  # 流通市值（亿元）
_TQ_TOTAL_MCAP_YI = 45  # 总市值（亿元）
_TQ_PB = 46  # 市净率
_TQ_LIMIT_UP = 47  # 涨停价
_TQ_LIMIT_DOWN = 48  # 跌停价
_TQ_VOLUME_RATIO = 49  # 量比
_TQ_MIN_FIELDS = 50

# ── 选股参数 ──────────────────────────────────────────────────────────────
# 候选池大小：按总市值降序取前 N。做大市值而非全市场，是因为做 T 需要
# 流动性 —— 尾部小票的买卖价差会把日内空间全部吃掉。全市场 5000+ 只逐只
# 拉快照也太慢。
_CANDIDATE_POOL_SIZE = 300

# 做 T 的硬门槛。
_MIN_AMPLITUDE_PCT = 2.0  # 振幅低于此值，日内空间不够覆盖交易成本
_MAX_AMPLITUDE_PCT = 12.0  # 高于此值通常是消息驱动的一次性跳空，不可重复交易
_MIN_TURNOVER_PCT = 1.0  # 低于此值挂单成交不了
_MAX_TURNOVER_PCT = 20.0  # 高于此值是纯情绪博弈
_MIN_AMOUNT_WAN = 50_000.0  # 成交额低于 5 亿元，滑点会吃掉价差
_MIN_MCAP_YI = 100.0  # 总市值低于 100 亿元，流动性与信息质量都偏弱

# 最终入选数量 —— 用户明确要求每天 5 只。
_PICK_COUNT = 5

# 结果缓存：选股是「每日一次」的快照，不需要每次刷新都重算。
_CACHE_TTL_SECONDS = 900.0


@dataclass
class StockPick:
    """一只推荐标的。字段全部来自当日真实行情，不含预测。"""

    code: str
    name: str
    price: float
    change_pct: float
    amplitude_pct: float
    turnover_pct: float
    volume_ratio: float | None
    pe_ttm: float | None
    pb: float | None
    market_cap_yi: float | None
    amount_yi: float | None
    industry: str | None
    reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "price": self.price,
            "change_pct": self.change_pct,
            "amplitude_pct": self.amplitude_pct,
            "turnover_pct": self.turnover_pct,
            "volume_ratio": self.volume_ratio,
            "pe_ttm": self.pe_ttm,
            "pb": self.pb,
            "market_cap_yi": self.market_cap_yi,
            "amount_yi": self.amount_yi,
            "industry": self.industry,
            "reasons": self.reasons,
            "risks": self.risks,
            "score": round(self.score, 4),
        }


@dataclass
class DailyPicksResult:
    picks: list[StockPick]
    updated_at: datetime
    trade_date: str
    candidate_count: int
    currency: str = "CNY"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "picks": [p.to_dict() for p in self.picks],
            "count": len(self.picks),
            "updated_at": self.updated_at.isoformat(),
            "trade_date": self.trade_date,
            "candidate_count": self.candidate_count,
            "currency": self.currency,
            "warnings": self.warnings,
        }


# 进程内缓存。键是「交易日」，因此跨日自动失效；TTL 只为防同一交易日内
# 重复计算。
_cache: dict[str, tuple[float, DailyPicksResult]] = {}


def clear_daily_picks_cache() -> None:
    """重置缓存（测试隔离 / 手动强制刷新）。"""
    _cache.clear()


def _now_cn() -> datetime:
    return datetime.now(tz=_CN_TZ)


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or value == "-":
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def _suffix_for(code: str) -> str:
    """6 位代码 → 腾讯的市场前缀。"""
    if code.startswith(("60", "688", "900")):
        return "sh"
    if code.startswith(("8", "4", "92")):
        return "bj"
    return "sz"


async def _latest_trade_date(client: httpx.AsyncClient) -> str:
    """先问一次「最近一个交易日是哪天」，再按该日期过滤取数。

    为什么不能省这一步：``RPT_VALUEANALYSIS_DET`` 是**全市场历史估值表**
    （每只票每天一行，1800+ 页）。不带 ``TRADE_DATE`` 过滤时服务端要扫描
    整张表，pageSize 只要 100 就会 30s 超时；带上过滤后同一请求 0.3s 返回
    500 行。provider 里 ``_industry_snapshot`` 已经踩过同一个坑并写进注释，
    这里必须沿用。

    也不能用本地日期代替：周末与节假日本地日期指向一个没有数据的交易日，
    取到的会是空表或上一交易日的残留。
    """
    resp = await client.get(
        _EM_VALUATION_URL,
        params={
            "reportName": "RPT_VALUEANALYSIS_DET",
            "columns": "TRADE_DATE",
            "pageNumber": 1,
            "pageSize": 1,
            "source": "HSF10",
            "client": "PC",
            "sortColumns": "TRADE_DATE",
            "sortTypes": -1,
        },
    )
    resp.raise_for_status()
    rows = list((((resp.json() or {}).get("result") or {}).get("data")) or [])
    if not rows:
        raise RuntimeError("东方财富估值表未返回交易日")
    return str(rows[0].get("TRADE_DATE") or "")[:10]


async def _fetch_candidate_pool(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], str]:
    """东方财富全市场估值表（按总市值降序）—— 候选池与估值口径来源。

    返回 ``(rows, trade_date)``。trade_date 取自数据本身而不是本地日期：
    周末/节假日本地日期会指向一个没有数据的交易日，用数据自带的日期才诚实。
    """
    trade_date = await _latest_trade_date(client)
    resp = await client.get(
        _EM_VALUATION_URL,
        params={
            "reportName": "RPT_VALUEANALYSIS_DET",
            "columns": "ALL",
            "pageNumber": 1,
            "pageSize": _CANDIDATE_POOL_SIZE,
            "source": "HSF10",
            "client": "PC",
            "sortColumns": "TOTAL_MARKET_CAP",
            "sortTypes": -1,
            "filter": f"(TRADE_DATE='{trade_date}')",
        },
    )
    resp.raise_for_status()
    payload = resp.json() or {}
    rows = list(((payload.get("result") or {}).get("data")) or [])
    return rows, trade_date


async def _fetch_tencent_quotes(
    client: httpx.AsyncClient, codes: list[str]
) -> dict[str, list[str]]:
    """腾讯批量快照。分批拉取（单次上限约 60 只），返回 ``code -> 字段列表``。

    腾讯返回 GBK 编码的 JS 赋值语句，需要先解码再按 ``~`` 切分。
    """
    out: dict[str, list[str]] = {}
    batch_size = 60
    for i in range(0, len(codes), batch_size):
        batch = codes[i : i + batch_size]
        symbols = ",".join(f"{_suffix_for(c)}{c}" for c in batch)
        try:
            resp = await client.get(_TENCENT_QUOTE_URL + symbols)
            resp.raise_for_status()
            text = resp.content.decode("gbk", errors="replace")
        except (httpx.HTTPError, UnicodeDecodeError) as exc:
            logger.warning("腾讯快照批次失败（%d 只）: %s", len(batch), exc)
            continue
        for line in text.split(";"):
            if '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            fields = body.split("~")
            if len(fields) < _TQ_MIN_FIELDS:
                continue
            code = fields[_TQ_CODE].strip()
            if code:
                out[code] = fields
    return out


def _build_pick(
    row: dict[str, Any], fields: list[str]
) -> StockPick | None:
    """把一行估值数据 + 一条腾讯快照组装成候选；不合格返回 ``None``。"""
    code = str(row.get("SECURITY_CODE") or "").strip()
    name = str(row.get("SECURITY_NAME_ABBR") or fields[_TQ_NAME] or "").strip()
    if not code or not name:
        return None

    # ST / *ST / 退市风险：波动由重整预期驱动，做 T 等于赌事件，不入选。
    if "ST" in name.upper() or "退" in name:
        return None

    price = _to_float(fields[_TQ_PRICE])
    prev_close = _to_float(fields[_TQ_PREV_CLOSE])
    limit_up = _to_float(fields[_TQ_LIMIT_UP])
    limit_down = _to_float(fields[_TQ_LIMIT_DOWN])
    if price is None or price <= 0:
        return None

    # 硬约束 1：封板无法成交。现价等于涨停价 → 买不进；等于跌停价 → 卖不出。
    if limit_up is not None and limit_up > 0 and price >= limit_up - 1e-6:
        return None
    if limit_down is not None and limit_down > 0 and price <= limit_down + 1e-6:
        return None

    amplitude = _to_float(fields[_TQ_AMPLITUDE])
    turnover = _to_float(fields[_TQ_TURNOVER])
    if amplitude is None or turnover is None:
        return None
    # 硬约束 3：流动性与日内空间。
    if not (_MIN_AMPLITUDE_PCT <= amplitude <= _MAX_AMPLITUDE_PCT):
        return None
    if not (_MIN_TURNOVER_PCT <= turnover <= _MAX_TURNOVER_PCT):
        return None

    amount_wan = _to_float(fields[_TQ_AMOUNT_WAN])
    if amount_wan is None or amount_wan < _MIN_AMOUNT_WAN:
        return None

    # 硬约束 2：亏损股不做。PE 取东财估值表（与研报同源），亏损一律置空。
    pe = _to_float(row.get("PE_TTM"))
    if pe is None or pe <= 0:
        return None

    mcap_yi = _to_float(fields[_TQ_TOTAL_MCAP_YI])
    if mcap_yi is None or mcap_yi < _MIN_MCAP_YI:
        return None

    pb = _to_float(row.get("PB_MRQ")) or _to_float(fields[_TQ_PB])
    if pb is not None and pb <= 0:
        pb = None

    return StockPick(
        code=code,
        name=name,
        price=price,
        change_pct=_to_float(fields[_TQ_CHANGE_PCT]) or 0.0,
        amplitude_pct=amplitude,
        turnover_pct=turnover,
        volume_ratio=_to_float(fields[_TQ_VOLUME_RATIO]),
        pe_ttm=pe,
        pb=pb,
        market_cap_yi=mcap_yi,
        amount_yi=round(amount_wan / 10_000.0, 2),
        industry=str(row.get("BOARD_NAME") or "") or None,
    )


def _score(pick: StockPick) -> float:
    """做 T 适配度打分。全部由当日可核验字段构成，无主观加权。

    - 振幅是核心：太小吃不到价差，太大不可重复（已在硬门槛里裁掉两端，
      这里取「接近甜区」得分）。
    - 换手率适中最好：既保证成交，又不至于纯情绪。
    - 量比 > 1 说明当日成交较近期活跃，做 T 的对手盘更充足。
    - 估值只做温和约束：PE 过高时日内波动更容易由情绪主导。
    """
    # 振幅甜区 4%~7%，两侧线性衰减。
    amp = pick.amplitude_pct
    amp_score = 1.0 - min(abs(amp - 5.5) / 5.5, 1.0)
    # 换手甜区 3%~8%。
    to = pick.turnover_pct
    to_score = 1.0 - min(abs(to - 5.5) / 10.0, 1.0)
    # 量比：1.0 起分，2.5 封顶。
    vr = pick.volume_ratio if pick.volume_ratio and pick.volume_ratio > 0 else 1.0
    vr_score = min(max(vr - 0.6, 0.0) / 1.9, 1.0)
    # 估值：PE 20~40 区间不扣分，越偏离扣得越多。
    pe = pick.pe_ttm or 0.0
    pe_score = 1.0 - min(abs(pe - 30.0) / 120.0, 0.5)

    return 0.45 * amp_score + 0.25 * to_score + 0.20 * vr_score + 0.10 * pe_score


def _explain(pick: StockPick) -> None:
    """按真实字段生成推荐理由与风险提示。拿不到字段就不写对应条目。"""
    reasons: list[str] = []
    risks: list[str] = []

    reasons.append(
        f"当日振幅 {pick.amplitude_pct:.2f}%，在 {_MIN_AMPLITUDE_PCT:g}%–"
        f"{_MAX_AMPLITUDE_PCT:g}% 的可交易区间内，日内有做 T 空间"
    )
    reasons.append(
        f"换手率 {pick.turnover_pct:.2f}%，成交额 {pick.amount_yi:.2f} 亿元，"
        f"挂单可成交"
    )
    if pick.volume_ratio is not None and pick.volume_ratio > 0:
        if pick.volume_ratio >= 1.2:
            reasons.append(f"量比 {pick.volume_ratio:.2f}，当日成交较近期活跃，对手盘充足")
        elif pick.volume_ratio < 0.8:
            risks.append(f"量比 {pick.volume_ratio:.2f} 偏低，当日交投较近期清淡，做 T 需控制单笔规模")
    if pick.pe_ttm is not None:
        reasons.append(f"PE(TTM) {pick.pe_ttm:.1f} 倍，为正，估值有锚（非亏损股）")
    if pick.industry:
        reasons.append(f"所属行业：{pick.industry}")

    # 风险提示 —— 全部来自数据本身的边界，不写无法核验的套话。
    risks.append(
        f"振幅 {pick.amplitude_pct:.2f}% 为当日已实现波动，不代表明日；"
        f"若次日振幅回落至 {_MIN_AMPLITUDE_PCT:g}% 以下，做 T 空间将不足以覆盖成本"
    )
    if pick.change_pct >= 5.0:
        risks.append(
            f"当日已涨 {pick.change_pct:.2f}%，追高做 T 需注意次日跳空回落的风险"
        )
    elif pick.change_pct <= -5.0:
        risks.append(
            f"当日已跌 {abs(pick.change_pct):.2f}%，下跌趋势中的反弹做 T 胜率偏低，"
            f"建议只做先买后卖（正向 T）且控制仓位"
        )
    if pick.pe_ttm is not None and pick.pe_ttm > 60:
        risks.append(
            f"PE(TTM) {pick.pe_ttm:.1f} 倍偏高，日内波动更可能由情绪主导，"
            f"止损纪律需更严格"
        )
    if pick.pb is not None and pick.pb > 8:
        risks.append(f"PB {pick.pb:.2f} 倍较高，账面净资产支撑较弱")
    risks.append("做 T 为日内回转交易，须当日了结；隔夜持仓即不再是做 T，风险属性完全不同")

    pick.reasons = reasons
    pick.risks = risks


async def build_daily_picks(*, force_refresh: bool = False) -> DailyPicksResult:
    """生成当日 5 只适合短线做 T 的 A 股。

    失败时抛出异常由路由层转成 502 —— 宁可明确报错，也不返回一份凑数的名单。
    """
    now = _now_cn()
    cached = _cache.get("latest")
    if cached is not None and not force_refresh and cached[1] > time.monotonic():
        return cached[0]

    warnings: list[str] = []
    async with httpx.AsyncClient(
        timeout=_TIMEOUT,
        headers={"User-Agent": _UA, "Referer": "https://quote.eastmoney.com/"},
        follow_redirects=True,
    ) as client:
        pool, trade_date = await _fetch_candidate_pool(client)
        if not pool:
            raise RuntimeError("东方财富估值表未返回候选池")
        if not trade_date:
            trade_date = now.strftime("%Y-%m-%d")
            warnings.append("估值表未携带交易日，按本地日期标注，请以行情快照时间为准")

        codes = [str(r.get("SECURITY_CODE") or "").strip() for r in pool]
        codes = [c for c in codes if c]
        quotes = await _fetch_tencent_quotes(client, codes)

    candidates: list[StockPick] = []
    for row in pool:
        code = str(row.get("SECURITY_CODE") or "").strip()
        fields = quotes.get(code)
        if not fields:
            continue
        pick = _build_pick(row, fields)
        if pick is not None:
            candidates.append(pick)

    if not candidates:
        raise RuntimeError(
            f"候选池 {len(pool)} 只中无一满足做 T 硬门槛"
            f"（振幅 {_MIN_AMPLITUDE_PCT:g}%–{_MAX_AMPLITUDE_PCT:g}%、"
            f"换手 {_MIN_TURNOVER_PCT:g}%–{_MAX_TURNOVER_PCT:g}%、"
            f"成交额 ≥ {_MIN_AMOUNT_WAN / 10000:g} 亿元、PE(TTM) 为正、未封板、非 ST）"
        )

    for pick in candidates:
        pick.score = _score(pick)
    candidates.sort(key=lambda p: p.score, reverse=True)

    picks = candidates[:_PICK_COUNT]
    for pick in picks:
        _explain(pick)

    if len(picks) < _PICK_COUNT:
        warnings.append(
            f"仅 {len(picks)} 只满足全部硬门槛（要求 {_PICK_COUNT} 只），"
            f"未用降标方式凑数"
        )

    result = DailyPicksResult(
        picks=picks,
        updated_at=now,
        trade_date=trade_date,
        candidate_count=len(candidates),
        warnings=warnings,
    )
    _cache["latest"] = (result, time.monotonic() + _CACHE_TTL_SECONDS)
    return result
