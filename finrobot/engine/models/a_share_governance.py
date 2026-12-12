"""Structured A-share ownership snapshots and governance disclosures."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl, ValidationError


class AShareHolder(BaseModel):
    rank: int = Field(ge=1, le=10)
    name: str = Field(min_length=1, max_length=250)
    shares: int | None = Field(default=None, ge=0)
    percent: float | None = Field(default=None, ge=0, le=100)


class AShareOwnershipSnapshot(BaseModel):
    source_url: HttpUrl
    retrieved_at: datetime
    holder_date: date | None = None
    controllers: list[str] = Field(default_factory=list)
    holders: list[AShareHolder] = Field(default_factory=list)


class GovernanceNotice(BaseModel):
    title: str = Field(min_length=1, max_length=320)
    notice_date: date
    link: HttpUrl


GovernanceCategory = Literal["control", "holdings", "pledge", "management", "buybacks"]


class GovernanceEvent(GovernanceNotice):
    category: GovernanceCategory


class AShareGovernance(BaseModel):
    market: Literal["a_share"] = "a_share"
    ownership: AShareOwnershipSnapshot | None = None
    ownership_stale: bool = False
    disclosure_source: Literal["cninfo", "report_snapshot"] | None = None
    disclosures_stale: bool = False
    inspected_count: int = Field(default=0, ge=0)
    oldest_inspected: date | None = None
    latest_inspected: date | None = None
    events: list[GovernanceEvent] = Field(default_factory=list)
    holder_filing: GovernanceNotice | None = None


def _rows(payload: dict[str, Any], key: str, secucode: str) -> list[dict[str, Any]]:
    rows = payload.get(key)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("SECUCODE") == secucode]


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def read_eastmoney_ownership(
    payload: dict[str, Any], secucode: str, source_url: str, retrieved_at: datetime
) -> AShareOwnershipSnapshot:
    controllers = list(dict.fromkeys(
        name.strip()
        for row in _rows(payload, "sjkzr", secucode)
        if isinstance(name := row.get("HOLDER_NAME"), str)
        and name.strip() not in {"", "-", "--", "—"}
    ))
    rows = _rows(payload, "sdgd", secucode)
    holder_date = max(
        (day for row in rows if (day := _date(row.get("END_DATE"))) is not None),
        default=None,
    )
    holders = {}
    for row in rows:
        if holder_date is None or _date(row.get("END_DATE")) != holder_date:
            continue
        name = row.get("HOLDER_NAME")
        if not isinstance(name, str) or name.strip() in {"", "-", "--", "—"}:
            continue
        try:
            holder = AShareHolder(
                rank=row.get("HOLDER_RANK"),
                name=name.strip(),
                shares=row.get("HOLD_NUM"),
                percent=row.get("HOLD_NUM_RATIO"),
            )
        except ValidationError:
            continue
        holders.setdefault(holder.rank, holder)
    return AShareOwnershipSnapshot(
        source_url=source_url,
        retrieved_at=retrieved_at,
        holder_date=holder_date if holders else None,
        controllers=controllers,
        holders=[holders[rank] for rank in sorted(holders)],
    )


_CONTROL = re.compile(
    r"(?:实际控制人|控股股东|控制权)(?:及(?:实际控制人|控股股东))?"
    r"(?:拟|可能|将)?(?:发生)?(?:变更|变为|转让)"
)
_PLEDGE = re.compile(r"质押")
_HOLDINGS = re.compile(r"增持|减持|权益变动|持股变动")
_BUYBACKS = re.compile(r"股份回购|回购(?:公司)?股份")
_MANAGEMENT = re.compile(
    r"(?:董事|监事|高管|高级管理人员|总经理|董事会秘书|财务负责人|证券事务代表).{0,30}"
    r"(?:辞职|辞任|换届|聘任|选举|补选|离任|变更|任职|更换)"
    r"|(?:选举|聘任|补选|更换).{0,20}"
    r"(?:董事|监事|高管|高级管理人员|总经理|董事会秘书|财务负责人|证券事务代表)"
)
_RULES: tuple[tuple[GovernanceCategory, re.Pattern[str]], ...] = (
    ("pledge", _PLEDGE),
    ("control", _CONTROL),
    ("holdings", _HOLDINGS),
    ("management", _MANAGEMENT),
    ("buybacks", _BUYBACKS),
)
_POLICY = re.compile(
    r"(?:管理制度|管理办法|实施细则|工作制度|工作细则|议事规则|管理规则)"
    r"(?:[（(][^）)]{0,20}[）)])?[》」]?$"
)


def _category(title: str) -> GovernanceCategory | None:
    if _POLICY.search(title):
        return None
    return next((category for category, pattern in _RULES if pattern.search(title)), None)


_REPORT_PERIOD = {
    (3, 31): r"(?:第一季度报告|一季度报告|一季报)",
    (6, 30): r"(?:半年度报告|半年报|中期报告)",
    (9, 30): r"(?:第三季度报告|三季度报告|三季报)",
    (12, 31): r"(?:年度报告|年报)",
}


def _find_holder_filing(notices: list[GovernanceNotice], holder_date: date) -> GovernanceNotice | None:
    period = _REPORT_PERIOD.get((holder_date.month, holder_date.day))
    if period is None:
        return None
    report_title = re.compile(
        rf"{holder_date.year}\s*年{period}(?:全文)?"
        r"(?:[（(][^）)]{0,12}(?:修订|更正)[^）)]{0,8}[）)])?$"
    )
    candidates = (
        notice for notice in notices
        if notice.notice_date >= holder_date
        and report_title.search(notice.title)
        and not re.search(r"摘要|英文|问询|业绩|审议|预约|说明|分红|审计报告|提示|更正公告", notice.title)
    )
    return next(candidates, None)


def build_a_share_governance(
    *,
    ownership: AShareOwnershipSnapshot | None,
    ownership_stale: bool,
    records: list[Any],
    disclosure_source: Literal["cninfo", "report_snapshot"] | None,
    disclosures_stale: bool,
) -> AShareGovernance:
    notices = []
    for row in records:
        try:
            notices.append(GovernanceNotice.model_validate(row))
        except ValidationError:
            continue
    notices.sort(key=lambda row: row.notice_date, reverse=True)
    unique = list({str(notice.link): notice for notice in reversed(notices)}.values())
    unique.sort(key=lambda row: row.notice_date, reverse=True)
    events = [
        GovernanceEvent(**notice.model_dump(), category=category)
        for notice in unique
        if (category := _category(notice.title)) is not None
    ]
    return AShareGovernance(
        ownership=ownership,
        ownership_stale=ownership_stale,
        disclosure_source=disclosure_source,
        disclosures_stale=disclosures_stale,
        inspected_count=len(unique),
        oldest_inspected=unique[-1].notice_date if unique else None,
        latest_inspected=unique[0].notice_date if unique else None,
        events=events[:12],
        holder_filing=(
            _find_holder_filing(unique, ownership.holder_date)
            if ownership is not None and ownership.holder_date is not None else None
        ),
    )
