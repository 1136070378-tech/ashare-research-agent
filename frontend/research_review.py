"""Point-in-time review of an unchanged A-share research artifact.

Only the first snapshot supplies forecasts. The optional second snapshot supplies
observations, never revised forecasts. Manual rows require metric, year, value,
basis, source and disclosed_at, plus trade_date for prices. Amounts are in CNY,
EPS and unadjusted prices in CNY/share. error = forecast - actual, *_error_pct
are absolute percentage errors in percentage points (10 means 10%). Inferred
bases may be compared for inspection, but never contribute to the score.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from finrobot.engine.data.providers.eastmoney_provider import parse_a_share


_CN = timezone(timedelta(hours=8))
_BASIS = {"revenue": ("营业总收入", "营业收入"), "eps": ("基本每股收益",), "price": ("不复权收盘价",)}
_REVENUE_FIELDS = {"TOTAL_OPERATE_INCOME": "营业总收入", "OPERATE_INCOME": "营业收入"}
_METHODS = {"dcf": "现金流折现", "comps_pe": "可比市盈率", "comps_pb": "可比市净率",
            "comps_ev_ebitda": "可比企业价值倍数", "ddm": "股利折现", "residual_income": "剩余收益"}
_EVIDENCE = {
    "revenue": ["合并利润表的同名收入行及上年同期数", "分产品销量、单价及渠道结构", "利息收入和合并范围变化"],
    "eps": ["年报基本每股收益计算表", "归母净利润、非经常损益和加权平均股本", "机构预测统计口径及覆盖家数"],
    "price": ["到期日不复权收盘价", "两期之间除权、分红及股本变动", "到期盈利、估值倍数和原方法参数"],
}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _number(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:
        return None


def _security(value):
    info = parse_a_share(value) if isinstance(value, str) and value.isascii() else None
    return info["ticker"] if info else None


def _moment(value, *, end=False):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        dt = dt.astimezone(_CN) if dt.tzinfo else dt.replace(tzinfo=_CN)
        # Older snapshots only record the local calendar day.
        if end and len(value) == 10:
            return dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt
    except (ValueError, OverflowError):
        return None


def _day(value):
    dt = _moment(value)
    return dt.date() if dt else None


def _visible(value, cutoff):
    return value in (None, "") or bool((dt := _moment(value)) and dt <= cutoff)


def _close_visible(trade, cutoff):
    return trade < cutoff.date() or (trade == cutoff.date() and cutoff.hour >= 15)


def _year(value):
    text = str(value)
    return int(text) if text.isascii() and text.isdigit() and len(text) == 4 and text[0] != "0" else None


def _iso(value):
    return value.isoformat() if value else None


def _revenue_basis(*sources):
    for source in sources:
        field = source.get("revenue_basis") or source.get("revenue_field")
        if isinstance(field, str) and field:
            return _REVENUE_FIELDS.get(field, field)
    return None


@dataclass(frozen=True)
class _Observation:
    metric: str
    year: int
    value: float
    basis: str
    source: str
    visible: date
    date_kind: str
    trade_date: date | None = None
    basis_origin: str = "recorded"
    disclosed_at: datetime | None = None


class _Snapshot:
    def __init__(self, artifact, verified_revenue_basis, now):
        self.ticker = artifact.get("ticker")
        self.code = _security(self.ticker)
        created = _obj(artifact.get("meta")).get("created_at")
        self.created_at = _moment(created, end=True)
        self.created = self.created_at.date() if self.created_at else None
        if self.created_at and self.created == now.date() and len(created) == 10:
            self.created_at = now
        inputs = _obj(artifact.get("inputs"))
        self.raw = raw = _obj(inputs.get("raw_data"))
        self.structured = s = _obj(_obj(artifact.get("outputs")).get("structured"))
        self.history = h = _obj(s.get("historical_metrics"))
        self.fetched = inputs.get("data_fetched_at")
        provenance = _obj(raw.get("provenance"))
        self.provider = (provenance.get("provider") or raw.get("data_source") or inputs.get("data_source")
                         or h.get("data_source"))
        self.period = provenance.get("period_basis") or raw.get("period_basis")
        self.end = _day(raw.get("fiscal_period_end") or provenance.get("as_of") or raw.get("report_date"))
        currency = _obj(s.get("currency"))
        def unit(field):
            units = [src[field] for src in (currency, raw) if src.get(field)]
            return units[0] if units and all(u == units[0] for u in units) else None

        self.quote = unit("quote_currency")
        self.reporting = unit("reporting_currency")
        # EastMoney tries TOTAL_OPERATE_INCOME, then OPERATE_INCOME. A legacy
        # snapshot containing only "revenue" does not identify which column won.
        self.recorded = _revenue_basis(raw, _obj(raw.get("income")), provenance, h)
        self.verified = verified_revenue_basis

    def revenue(self, field, provider):
        if field:
            return field, "recorded"
        if provider != "eastmoney":
            return None, "inferred"
        return (self.verified, "manual") if self.verified else ("营业总收入", "inferred")

    def valid(self, now):
        sections = ("historical_metrics", "a_share_eps_consensus", "financial_modeling", "thesis", "valuation_synthesis")
        tickers = [self.raw.get("ticker")] + [_obj(self.structured.get(k)).get("ticker") for k in sections]
        return bool(self.code and self.created_at and self.created_at <= now
                    and _visible(self.fetched, self.created_at) and _visible(self.raw.get("timestamp"), self.created_at)
                    and all(not ticker or _security(ticker) == self.code for ticker in tickers))

    def observations(self, warnings):
        h, raw = self.history, self.raw
        # The builder's data_fetched_at may be a market session timestamp. Only
        # the report date establishes visibility for an undated annual figure.
        visible = self.created
        origin = h.get("data_source") or self.provider
        invalid_years = set()
        if origin == "eastmoney" and h.get("currency") == "CNY":
            for i, period in enumerate(_list(h.get("years"))):
                year = _year(period)
                if not year or year >= visible.year:
                    continue
                missing = _list(h.get("missing_amounts"))
                dates = _list(h.get("notice_dates"))
                notice = _day(dates[i]) if i < len(dates) else None
                if i < len(dates) and dates[i] and (
                        not notice or notice.year <= year or not _visible(dates[i], self.created_at)):
                    warnings.append(f"{year} 年报的披露日期与快照时间不符，已排除。")
                    invalid_years.add(year)
                    continue
                for metric in ("revenue", "eps"):
                    values = _list(h.get(metric))
                    v = _number(values[i]) if i < len(values) else None
                    if v is None or (i < len(missing) and metric in _list(missing[i])):
                        continue
                    if metric == "eps":
                        if h.get("eps_data_available") is False or (v == 0 and not h.get("eps_data_available")):
                            continue
                        basis = h.get("eps_basis") or "基本每股收益"
                        kind = "recorded"  # EastMoney uses BASIC_EPS or EPSJB.
                    else:
                        if v < 0 or (v == 0 and i >= len(missing)):
                            continue
                        field = _revenue_basis(h) or (self.recorded if self.end and year == self.end.year else None)
                        basis, kind = self.revenue(field, origin)
                    yield _Observation(metric, year, v, basis, f"东方财富 · {year} 年报",
                                       notice or visible, "披露日期" if notice else "快照可见日", basis_origin=kind)
        elif h.get("years"):
            warnings.append("历史序列缺少东方财富人民币年报标识，未用作实际值。")
        if (self.period == "annual" and self.end and self.end.month == 12 and self.end.day == 31
                and self.end < visible and self.end.year not in invalid_years
                and self.reporting == "CNY" and self.provider == "eastmoney"):
            income = _obj(raw.get("income"))
            v = _number(income.get("revenue"))
            if v is not None and v > 0:
                basis, kind = self.revenue(self.recorded, self.provider)
                yield _Observation("revenue", self.end.year, v, basis, f"东方财富 · {self.end.year} 年报",
                                   visible, "快照可见日", basis_origin=kind)
        market = _obj(raw.get("market"))
        trade = _day(market.get("quote_date"))
        timestamp = _moment(raw.get("timestamp") or self.fetched, end=True)
        price = _number(market.get("current_price"))
        if trade and raw.get("timestamp") and timestamp.date() != trade:
            warnings.append("行情时刻与估值报价交易日不同，未用该价格复盘。")
        elif trade and trade <= visible and not _close_visible(trade, min(timestamp or self.created_at, self.created_at)):
            warnings.append(f"{trade} 的行情采集于收盘前，未用作不复权收盘价。")
        elif (trade and trade.weekday() < 5 and trade <= visible and price and price > 0
              and self.quote == "CNY" and self.provider == "eastmoney"):
            if market.get("adjustment_basis") not in ("raw", "不复权", "不复权收盘价"):
                warnings.append(f"{trade} 的行情未明确为不复权收盘价，已排除。可手工补录当日不复权收盘价。")
            else:
                yield _Observation("price", trade.year, price, "不复权收盘价", "东方财富 · 报告行情",
                                   trade, "交易日期", trade)


def _manual(rows, code, cutoff, warnings):
    for i, row in enumerate(rows, 1):
        row = _obj(row)
        metric, basis, source = row.get("metric"), row.get("basis"), row.get("source")
        year, value = _year(row.get("year")), _number(row.get("value"))
        disclosed = _moment(row.get("disclosed_at"), end=True)
        notice, trade = _day(row.get("disclosed_at")), _day(row.get("trade_date"))
        issue = f"第 {i} 项实际值"
        if "ticker" in row and _security(row["ticker"]) != code:
            warnings.append(issue + "不属于当前公司，已排除。")
        elif (metric not in ("revenue", "eps", "price") or not year or value is None
              or not isinstance(source, str) or not source.strip() or not isinstance(basis, str) or not basis.strip()
              or row.get("currency", "CNY") != "CNY"
              or (metric != "price" and row.get("period_basis", "annual") != "annual")
              or (metric == "price" and value <= 0) or (metric == "revenue" and value < 0)):
            warnings.append(issue + "缺少来源、金额或口径，或不符合人民币单位要求，已排除。")
        elif metric == "price" and row.get("adjustment_basis", "raw") != "raw":
            warnings.append(issue + "存在复权标记，已排除。")
        elif (not notice or not _visible(row.get("disclosed_at"), cutoff) or (metric != "price" and notice.year <= year)
              or (metric == "price" and (not trade or trade.year != year or trade > notice or trade.weekday() >= 5
                                         or not _close_visible(trade, min(disclosed, cutoff))))):
            warnings.append(issue + "缺少有效日期、尚未披露或超出复盘截止日，已排除。")
        else:
            yield _Observation(metric, year, value, basis.strip(), source.strip(), notice,
                               "披露日期", trade if metric == "price" else None,
                               disclosed_at=_moment(row["disclosed_at"]))


def _forecasts(snapshot, warnings):
    s, issued = snapshot.structured, snapshot.created
    model = _obj(s.get("financial_modeling"))
    projected = _list(model.get("projected_revenue"))
    inputs = _obj(model.get("inputs"))
    if projected:
        end = snapshot.end
        base = _number(inputs.get("revenue_base"))
        actual = _number(_obj(snapshot.raw.get("income")).get("revenue"))
        field = _revenue_basis(inputs, model) or snapshot.recorded
        basis, kind = snapshot.revenue(field, snapshot.provider)
        if (snapshot.period != "annual" or not end or (end.month, end.day) != (12, 31) or end >= issued):
            warnings.append("现金流折现模型缺少明确的年报基期，不能把滚动或季度数据映射到自然年。")
        elif (model.get("currency") != "CNY" or inputs.get("currency", "CNY") != "CNY" or snapshot.reporting != "CNY"
              or basis not in _BASIS["revenue"]):
            warnings.append("营收预测的人民币币种或收入定义不明，未比较。")
        elif base is not None and actual is not None and not math.isclose(base, actual, rel_tol=1e-6):
            warnings.append("折现模型收入基数与快照年报不一致，未比较。")
        elif not _visible(inputs.get("inputs_fetched_at"), snapshot.created_at):
            warnings.append("模型数据时间无效或晚于原报告，已排除营收预测。")
        else:
            for offset, value in enumerate(projected, 1):
                year = end.year + offset
                if _number(value) is not None and value >= 0 and year <= 9999:
                    yield "revenue", basis, "现金流折现模型", issued, date(year, 12, 31), value, kind
    consensus = _obj(s.get("a_share_eps_consensus"))
    estimates = _list(consensus.get("estimates"))
    if estimates:
        as_of = _day(consensus.get("as_of"))
        fetched = _moment(consensus.get("fetched_at"), end=True) or snapshot.created_at
        if (not _visible(consensus.get("fetched_at"), snapshot.created_at)
                or not _visible(consensus.get("as_of"), min(fetched, snapshot.created_at))
                or consensus.get("currency", "CNY") != "CNY"):
            warnings.append("机构预期日期或币种不符，已排除。")
        else:
            if not as_of:
                warnings.append("机构统计日未记录，预测日期以快照采集日代替。")
            if not consensus.get("eps_basis"):
                warnings.append("机构每股收益未明示摊薄口径，按年报基本每股收益作参照，需核对股本口径。")
            for entry in estimates:
                item = _obj(entry)
                year, eps = _year(item.get("year")), _number(item.get("eps"))
                if year and eps is not None:
                    source = "原研报 · 机构一致预期"
                    if item.get("institution_count"):
                        source += f"（{item['institution_count']} 家）"
                    basis = consensus.get("eps_basis")
                    yield ("eps", basis or "基本每股收益", source, as_of or fetched.date(), date(year, 12, 31),
                           eps, "recorded" if basis else "inferred")
    valuation, audit = _obj(s.get("valuation_synthesis")), _obj(s.get("numeric_audit"))
    target = _number(_obj(s.get("thesis")).get("price_target"))
    methods = _list(valuation.get("methods"))
    if not target and not methods:
        return
    if (s.get("valuation_withheld") or valuation.get("valuation_withheld") or audit.get("withhold_valuation")
            or audit.get("artifact_status") in ("blocked", "withheld", "unpublishable") or snapshot.quote != "CNY"):
        warnings.append("原报告暂缓估值或非人民币报价，不对目标价及分项估值计分。")
        return
    try:
        due = issued.replace(year=issued.year + 1)
    except ValueError:  # 2 月 29 日
        due = issued.replace(year=issued.year + 1, day=28)
    if target and target > 0:
        yield "price", "不复权收盘价", "原报告 12 个月目标价", issued, due, target, "recorded"
    if methods:
        warnings.append("分项估值是原报告时点的估算，仅以满 12 个月的收盘价作事后参照。价格差异不等于投资收益。")
    for method in methods:
        method = _obj(method)
        name, value = str(method.get("name") or "未命名方法"), _number(method.get("mid"))
        if value and value > 0:
            yield ("price", "不复权收盘价", _METHODS.get(name, name) + "中值（参照）",
                   issued, due, value, "recorded")


def _agree(points):
    """Different values for the same period need a source check, not a priority guess."""
    if not points:
        return None
    if any(not math.isclose(p.value, points[0].value, rel_tol=1e-12) for p in points):
        return None
    return min(points, key=lambda p: (p.basis_origin == "inferred", p.date_kind == "快照可见日", p.visible))


def _review(prediction, issued, cutoff, known, observed):
    metric, basis, source, vintage, due, forecast, origin = prediction
    price = metric == "price"
    year = due.year
    prior = [p for p in known if p.metric == metric and p.visible <= issued and p.basis == basis
             and (price or p.year == year - 1)]
    if price and prior:
        latest = max(p.trade_date for p in prior)
        prior = [p for p in prior if p.trade_date == latest]
    base = _agree(prior)
    candidates = [p for p in observed if p.metric == metric and p.year == year
                  and issued < p.visible <= cutoff and (not price or p.trade_date == due)]
    matching = [p for p in candidates if p.basis == basis and basis in _BASIS[metric]]
    actual = _agree(matching)
    origins = {"预测": origin}
    if actual:
        origins["实绩"] = actual.basis_origin
    if base:
        origins["基准"] = base.basis_origin
    notes = []
    inferred = "、".join(key for key, kind in origins.items() if kind == "inferred")
    manual = "、".join(key for key, kind in origins.items() if kind == "manual")
    if manual:
        notes.append(f"{manual}的缺失口径经人工确认为{basis}。")
    if not matching and metric == "revenue":
        for item in candidates:
            if item.basis_origin == "manual":
                notes.append(f"实绩的缺失口径经人工确认为{item.basis}。")
                break
            if item.basis_origin == "inferred":
                notes.append("实绩缺原始收入列名，东财优先取营业总收入，本次未确认。")
                break
    if inferred and metric == "revenue":
        notes.append(f"{inferred}未保存原始收入列名，口径未确认。东方财富优先取营业总收入，缺失时可能取营业收入。")
    if inferred and metric == "eps":
        notes.append("机构未说明基本或稀释每股收益，暂以基本每股收益对照。")
    if base and base.basis_origin == "inferred":
        base = None  # Do not score against an ambiguous prior-year amount.
    confirmed = origin != "inferred" and (not actual or actual.basis_origin != "inferred")
    row = {
        "metric": metric, "label": "到期股价" if price else basis, "year": year,
        "due_date": _iso(due), "unit": "元" if metric == "revenue" else "元/股",
        "basis": basis, "source": source, "forecast": forecast, "forecast_date": _iso(vintage),
        "basis_confirmed": confirmed, "basis_note": "".join(notes),
        "actual": None, "actual_date": None, "actual_date_kind": None, "actual_source": None,
        "baseline": base.value if base else None, "baseline_source": base.source if base else None,
        "baseline_date": _iso(base.trade_date or base.visible) if base else None,
        "error": None, "error_pct": None, "baseline_error_pct": None, "better": None,
        "status": "无法核对", "explanation": "", "evidence": list(_EVIDENCE[metric]),
    }
    if issued >= due:
        row["explanation"] = "原报告发布时该年度已结束，不计入事前预测。"
    elif cutoff < due:
        row.update(status="未到期", explanation=f"截至 {_iso(cutoff)} 尚未到达 {_iso(due)}。")
    elif not candidates:
        note = ("需到期日当天的不复权收盘价，遇休市不拿其他日期替代。" if price else
                "财年已结束，仍需同口径年报及披露日期。不可用新预测替代实绩。")
        row.update(status="待补实际值", explanation=note)
    elif not matching:
        row.update(status="口径不符", basis_confirmed=False,
                   explanation=f"实际值与{basis}的口径不匹配，请核对原始列名。")
    elif actual is None:
        row["explanation"] = "同口径来源给出的实际值冲突，请核实更正公告及重述版本。"
    else:
        error = _number(forecast - actual.value)
        if error is None:
            row["explanation"] = "数值超出计算范围，请核对单位。"
            return row
        row.update(status="已核对" if confirmed else "暂作对照", actual=actual.value,
                   actual_date=_iso(actual.trade_date or actual.visible),
                   actual_source=actual.source, actual_date_kind="交易日期" if price else actual.date_kind,
                   error=error)
        if actual.value:
            row["error_pct"] = _number(abs(error / actual.value) * 100)
        note = ["预测与实际一致。" if not error else "预测高于实际。" if error > 0 else "预测低于实际。"]
        if not actual.value:
            note.append("实绩为零，仅比较绝对误差。")
        if not confirmed:
            note.append("指标口径尚待确认，误差仅供参考，不计入已核对记录或基准比较。")
        elif base:
            gap = abs(base.value - actual.value)
            if actual.value:
                row["baseline_error_pct"] = _number(gap / abs(actual.value) * 100)
            label = "原股价不变" if price else "上年持平"
            delta = abs(error) - gap
            row["better"] = delta < 0
            note.append(f"相对{label}，绝对误差" + ("更小。" if delta < 0 else "更大。" if delta > 0 else "相同。"))
            if not price and base.value > 0:
                note.append(f"预计同比 {forecast/base.value-1:+.2%}，实际同比 {actual.value/base.value-1:+.2%}。")
        else:
            note.append("原报告时点缺少可用基准，不作优劣判断。")
        if error:
            note.append({
                "revenue": "可分解销量与单价的影响，再查渠道结构和非主营收入变化。",
                "eps": "先区分盈利偏差与股本变化，再查非经常损益。",
                "price": "先查除权除息，再分解盈利变化与市场估值倍数变化。",
            }[metric])
        row["explanation"] = "".join(note)
    return row


def analyze_review(artifact: dict, *, later: dict | None = None, actuals: list[dict] | None = None,
                   verified_revenue_basis: str | None = None) -> dict:
    """Compare forecasts as issued with facts visible by the second report or today."""
    if verified_revenue_basis is not None and verified_revenue_basis not in _BASIS["revenue"]:
        raise ValueError("请选择营业总收入或营业收入，或保留原快照口径。")
    now = datetime.now(_CN)
    first = _Snapshot(_obj(artifact), verified_revenue_basis, now)
    second = _Snapshot(_obj(later), verified_revenue_basis, now) if later is not None else None
    today = now.date()
    issued = first.created
    rows, warnings = [], []
    if not first.valid(now):
        warnings.append("原报告缺少有效 A 股代码、报告日期或采集时间存在前视，无法复盘。")
    elif second and (not second.valid(now) or second.code != first.code or issued >= second.created):
        warnings.append("后续快照须为同一公司、晚于原报告且无未来数据，已拒绝配对。")
    else:
        cutoff = second.created if second else today
        manual = list(_manual(_list(actuals), first.code, second.created_at if second else now, warnings))
        quote_date = _day(_obj(first.raw.get("market")).get("quote_date")) or issued
        known = list(first.observations(warnings)) + [
            p for p in manual if p.disclosed_at <= first.created_at
            and (p.metric != "price" or (p.trade_date == quote_date and _close_visible(p.trade_date, first.created_at)))
        ]
        observed = (list(second.observations(warnings)) if second else []) + manual
        rows = [_review(prediction, issued, cutoff, known, observed) for prediction in _forecasts(first, warnings)]
        if not rows:
            warnings.append("原报告未保存可对齐的年度营收、机构每股收益或价格预测。")
        if any(r["actual_date_kind"] == "快照可见日" for r in rows):
            warnings.append("年报未记录原始披露时间，以后续报告生成日证明当时可见，不推定为公告日期。")
    total = len(rows)
    matched = sum(r["status"] == "已核对" for r in rows)
    pending = sum(r["status"] == "未到期" for r in rows)
    provisional = sum(r["status"] == "暂作对照" for r in rows)
    summary = {"total": total, "matched": matched, "pending": pending,
               "provisional": provisional, "missing": total - matched - pending - provisional,
               "comparable": sum(r["better"] is not None for r in rows),
               "better": sum(r["better"] is True for r in rows)}
    return {"ticker": first.ticker, "as_of": _iso(issued), "later_as_of": _iso(second.created) if second else None,
            "cutoff": _iso(second.created if second else today), "summary": summary, "rows": rows,
            "warnings": list(dict.fromkeys(warnings))}
