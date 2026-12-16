"""Bounded local reading of Chinese issuer notices. No quote/LLM calls or writes.

Only classify explicit statements. The date is the issuer's signed date, not a
trading timestamp. Source snippets collapse whitespace and normalize fullwidth
digits to make the same evidence searchable across PDF line breaks.
"""
from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext

from finrobot.engine.data.ashare import a_share_code

_MB = 1024 * 1024
_NUMBER = r"(?:\d{1,3}(?:,\d{3}){1,5}|\d{1,18})(?:\.\d{1,10})?"
_SCALE = {"": Decimal(1), "万": Decimal("10000"), "亿": Decimal("100000000")}
_DATE = re.compile(r"(20\d\d)[年./-](\d{1,2})[月./-](\d{1,2})日?")
_CODE = re.compile(r"(?:证券|股票|A股|公司)代码[:：]?(\d{6})(?!\d)")
_CASH = rf"(?:人民币)?({_NUMBER})([万亿]?)元"
_PER = r"每(10|十|1)?股(?:拟|向全体股东)?(?:派发|派送|派|分配|分红|(?=现金))(?:现金红利|现金分红|现金股利|现金股息|现金|现|红利)?(?:金额)?[:为]?(?:人民币)?"
_DPS = re.compile(_PER + rf"({_NUMBER})元")
_CHANGE = re.compile(
    _PER + rf"由(?:人民币)?({_NUMBER})元(?:\([^)]{{1,15}}\))?[,，]?"
    rf"(?:调整|变更)(?:为|至)(?:人民币)?({_NUMBER})元"
)
_DIV = r"利润分配|现金分红|权益分派|派息|分红派息|分红方案"
_PERIOD = re.compile(r"(20\d\d)年?(年度|度|(?:度)?中期|半年度?|上半年|第一季度|第[二三四]季度|一季度|前三季度)?(?:的)?(?:A股)?(?=" + _DIV + r"|业绩)")
_DIV_TEXT = re.compile(r"分红|分配方案|派息|现金红利|每(?:10|十|1)?股派|股息|派现|DPS", re.I)
_BUY_TEXT = re.compile(r"回购|注销|总股本|股本变动")
_EARN_TEXT = re.compile(r"业绩预告|归母净利|归属于上市公司股东的净利|净利润预测")
_MONEY = Decimal("0.01")


def _pages(name: str, data: bytes, budget: int) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 PDF 解析依赖，请安装 pypdf 后重试。") from exc
    if not data.lstrip().startswith(b"%PDF-"):
        raise ValueError(f"{name} 不是有效 PDF。")
    try:
        reader = PdfReader(io.BytesIO(data.lstrip()))
        if reader.is_encrypted:
            raise _Limit("请先解密 PDF。")
        page_count = len(reader.pages)
        if page_count > 40 or page_count > budget:
            raise _Limit("每份最多 40 页，所有公告合计最多 100 页。")
        result = []
        chars = 0
        for page in reader.pages:
            raw = page.extract_text() or ""
            chars += len(raw)
            if len(raw) > 30000 or chars > 160000:
                raise _Limit("页面文本过长，请仅上传相关的公告正文。")
            result.append(re.sub(r"\s+", "", unicodedata.normalize("NFKC", raw)))
    except _Limit as exc:
        raise ValueError(f"{name} {exc}") from exc
    except Exception as exc:
        raise ValueError(f"{name} 无法解析，请使用未损坏、未加密的文本 PDF。") from exc
    if not any(re.search(r"[\u4e00-\u9fff]{2}", p) for p in result):
        raise ValueError(f"{name} 未识别到中文正文，扫描件请先做 OCR 再上传。")
    return result


class _Limit(Exception):
    pass


def _signed_date(pages: list[str]) -> str:
    # Do not promote a record date or meeting date to the disclosure date.
    full = "".join(pages)
    footer = full[-240:]
    signed = list(re.finditer(r"(?:董事会|监事会|特此公告[。.]?)" + _DATE.pattern, full[-500:]))
    candidates = list(_DATE.finditer(footer))
    if signed:
        stamp = signed[-1]
    elif (candidates and re.fullmatch(r"[\d./第页共\-]*", footer[candidates[-1].end():])
          and not re.search(r"(?:登记日|派发日|召开时间|截至|除息日|发放日)[:为]?$", footer[:candidates[-1].start()])):
        stamp = candidates[-1]
    else:
        label = re.search(r"(?:公告日期|披露日期|公告时间)[:：]?", pages[0])
        stamp = _DATE.match(pages[0], label.end()) if label else None
    if stamp:
        try:
            return date(*map(int, stamp.groups())).isoformat()
        except ValueError:
            pass
    return ""


def report_date_of(artifact: dict) -> str:
    raw = (artifact.get("meta") or {}).get("created_at")
    try:
        time = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if time.tzinfo:
            time = time.astimezone(timezone(timedelta(hours=8)))
        return time.date().isoformat()
    except ValueError:
        return ""


def _code(value) -> str:
    code = a_share_code(value)
    if not code:
        raise ValueError("请提供可核对的六位 A 股证券代码。")
    return code


def _period(text: str) -> str:
    text = re.sub(r"\s+", "", text)
    match = _PERIOD.search(text)
    if not match:
        match = re.search(r"(20\d\d)年?(半年度?|中期|年度|度)?(?=每(?:10|十|1)?股)", text)
    if not match:
        return ""
    span = match[2] or "年度"
    if span in {"度", "年度"}:
        span = "年度"
    elif span in {"半年", "半年度", "上半年", "度中期"}:
        span = "中期"
    return match[1] + span


def _amount(text: str, scale="") -> Decimal:
    return Decimal(text.replace(",", "")) * _SCALE[scale]


def _fmt(n: Decimal) -> str:
    return f"{n:,f}"


@dataclass
class _Notice:
    file: str
    date: str
    title: str
    kind: str
    status: str
    period: str
    pages: int
    relation: str
    facts: list[dict] = field(default_factory=list)
    values: dict[str, Decimal] = field(default_factory=dict)

    def record(self, key, label, value, page, quote, unit=""):
        if any(f["key"] == key for f in self.facts):
            return
        if isinstance(value, Decimal):
            self.values[key] = value
            if unit == " 股" and value == value.to_integral_value():
                value = value.to_integral_value()
            value = _fmt(value) + unit
        self.facts.append(dict(key=key, label=label, value=value, page=page, quote=quote[:185]))

    def source(self, key=None):
        matches = [f for f in self.facts if not key or f["key"] == key]
        return {"file": self.file, "page": matches[0]["page"] if matches else 1}

    def public(self):
        return {k: v for k, v in vars(self).items() if k != "values"}


def _first(pages, pattern):
    regex = re.compile(pattern)
    for page, text in enumerate(pages, 1):
        match = regex.search(text)
        if match:
            return page, match
    return None


def _buyback(doc, pages):
    if doc.status == "回购价格上限调整":
        for key, phase in (("old_limit", "调整前"), ("limit", "调整后")):
            label = phase + "回购价格上限"
            if item := _first(pages, phase + r"回购(?:股份)?价格上限[:为]?" + _CASH):
                page, match = item
                doc.record(key, label, _amount(match[1], match[2]), page, match[0], " 元/股")
        return

    # Pick a single dated observation. Mixing this month's spend with cumulative
    # shares silently corrupts the average price, even within one progress PDF.
    volume = (rf"(?:首次|实际|累计已?|已)(?:通过[^。]{{1,38}}方式)?回购(?:公司)?(?:A股)?"
              rf"(?:股份数量|股份|股数|数量)?[:为达]?({_NUMBER})([万亿]?)股")
    cost = r"(?:实际回购金额|使用资金总额|支付的总金额|成交总金额)[:为]?" + _CASH
    paired = []
    for page, text in enumerate(pages, 1):
        for clause in re.split(r"[。;]", text):
            shares = re.search(volume, clause)
            if not shares:
                continue
            money = re.search(cost, clause[shares.end():shares.end()+160])
            if money:
                rank = (bool(re.search(r"截至(?:本)?公告", clause)), "累计" in shares[0])
                paired.append((rank, page, clause, shares, money))
    if paired:
        _, page, clause, shares, money = max(paired, key=lambda row: row[0])
        label = "累计回购" if "累计" in shares[0] else "实际回购"
        quote = clause[max(0, shares.start()-64):shares.end()]
        doc.record("buy_shares", label, _amount(shares[1], shares[2]), page, quote, " 股")
        doc.record("buy_cost", label+"金额", _amount(money[1], money[2]), page, money[0], " 元")
    elif found := _first(pages, volume):
        page, m = found
        doc.record("buy_shares", "实际回购", _amount(m[1], m[2]), page, m[0], " 股")
        # A summary table usually reports both cumulative amounts side by side.
        if "累计" in m[0] and "首次" not in doc.title:
            cost = r"累计已?回购金额[:为]?" + _CASH
        if item := _first(pages, cost):
            page, money = item
            doc.record("buy_cost", "回购金额", _amount(money[1], money[2]), page, money[0], " 元")
    for key, label, pattern, unit in [
        ("cancel", "拟注销股份", rf"(?:预计|拟)[^。]{{0,85}}?注销(?:本次所回购的股份|回购股份|股份)?({_NUMBER})([万亿]?)股", " 股"),
        ("pre_shares", "注销前总股本", rf"(?:注销前(?:公司)?总股本[:为]?|股份总数)({_NUMBER})([万亿]?)(?:股|(?=100\.00))", " 股"),
    ]:
        found = _first(pages, pattern)
        if found:
            page, m = found
            doc.record(key, label, _amount(m[1], m[2]), page, m[0], unit)
    if "buy_shares" in doc.values and "实施结果" in doc.title:
        doc.status = "回购已实施"
    elif "buy_shares" in doc.values:
        doc.status = "首次回购已实施" if "首次" in doc.title else "回购进展已披露"
    if "cancel" in doc.values:
        doc.status += "，注销待确认"


def _dividend(doc, pages):
    changes = _first(pages, _CHANGE)
    if changes:
        page, m = changes
        multiple = 10 if m[1] in ("10", "十") else 1
        doc.record("old_dps", "调整前每股分红", _amount(m[2]) / multiple, page, m[0], " 元/股")
        doc.record("dps", "调整后每股分红", _amount(m[3]) / multiple, page, m[0], " 元/股")
    else:
        candidates, adjusted = {}, {}
        for i, text in enumerate(pages, 1):
            for m in _DPS.finditer(text):
                multiple = 10 if m[1] in ("10", "十") else 1
                rate = _amount(m[2]) / multiple
                before = text[max(0, m.start()-95):m.start()]
                context = re.split(r"[。;]", before)[-1]
                if context.endswith("全年"):
                    doc.record("annual_dps", "全年合计每股分红", rate, i, "全年"+m[0], " 元/股")
                    continue
                if re.search(r"扣税后|税后|实际到手", context) or text[m.end():].startswith("(税后"):
                    continue
                period = _period(context + m[0])
                if period and doc.period and period != doc.period:
                    continue
                if intro := re.search(r"调整后(?:的)?(?:方案)?为?:?$", context):
                    adjusted.setdefault(rate, (i, intro[0]+m[0]))
                candidates.setdefault(rate, (i, m[0]))
        if adjusted:
            candidates = adjusted
        if len(candidates) == 1:
            rate, (page, quote) = next(iter(candidates.items()))
            doc.record("dps", "每股分红", rate, page, quote, " 元/股")
        elif candidates:
            doc.record("ambiguous", "分红口径", "多项金额待核实", *next(iter(candidates.values())))
            return
        if "annual_dps" in doc.values and doc.period.endswith("年度"):
            previous = _first(pages, r"已派发的?" + doc.period[:4] +
                              r"年(?:半年度|中期)现金(?:股息|红利)每股" + _CASH)
            if previous:
                page, m = previous
                doc.record("interim_dps", "已派中期每股分红", _amount(m[1], m[2]), page, m[0], " 元/股")
    # An adjustment may reproduce the original plan after the summary. Rank
    # bases and totals by their own arithmetic, never by largest amount.
    bases, totals = [], []
    for i, text in enumerate(pages, 1):
        for m in re.finditer(rf"(?:总股本扣除回购专用(?:证券)?账户内的?股份数(?:为)?|(?:分配|分红|派息|分派)基数[:为]?|实际可参与权益分派的总股本为|以(?:公司)?(?:现有)?(?:总股本)?(?:为)?)({_NUMBER})([万亿]?)股(?:为基数)?", text):
            if m[0].startswith("以") and not m[0].endswith("为基数"):
                continue
            bases.append((_amount(m[1], m[2]), i, m[0]))
        for m in re.finditer(rf"总股本为({_NUMBER})([万亿]?)股,以此计算合计拟派发现金红利", text):
            bases.append((_amount(m[1], m[2]), i, m[0]))
        for m in re.finditer(r"(?:合计|共计|现金分红总额|利润分配总额)(?:拟)?(?:派发|派送|派)?(?:现金红利|现金股利|现金)?[:为]?" + _CASH, text):
            totals.append((_amount(m[1], m[2]), i, m[0]))
    for prefix, lab in (("", ""), ("old_", "调整前")):
        dps = doc.values.get(prefix + "dps")
        if dps is None:
            continue
        # Cap the cross product for a long appendix of historical data.
        pair = next(((b, t) for b in bases[:24] for t in totals[:24]
                     if (dps * b[0]).quantize(_MONEY, rounding=ROUND_HALF_UP) == t[0]), None)
        if pair:
            base, total = pair
        elif prefix or "old_dps" in doc.values:
            continue
        else:
            base = bases[0] if len({b[0] for b in bases}) == 1 else None
            total = totals[0] if len({t[0] for t in totals}) == 1 else None
        for k, label, row, unit in (("base", "参与分配股数", base, " 股"), ("total", "分红总额", total, " 元")):
            if row:
                doc.record(prefix+k, lab+label, *row, unit)
    if "old_base" in doc.values:
        # “总股本扣除回购专用账户内的股份数” is the base, not the holding.
        # Bind the pool to its neighbouring old base, including a zero pool.
        for i, text in enumerate(pages, 1):
            for m in re.finditer(rf"(?<!扣除)回购专用(?:证券)?账户内的?股份数为({_NUMBER})股"
                                 rf"[,，]总股本扣除回购专用(?:证券)?账户内的?股份数为({_NUMBER})股", text):
                if _amount(m[2]) == doc.values["old_base"]:
                    doc.record("old_pool", "原回购账户股数", _amount(m[1]), i, m[0], " 股")
    if found := _first(pages, r"维持分配总额不变[^。]{0,93}四舍五入[^。]{0,13}"):
        page, m = found
        doc.record("rounding", "分配原则", "维持总额，尾差源于舍入", page, m[0])


def _forecast(doc, pages):
    # Only label an explicitly stated attributable-profit forecast, not EPS.
    pattern = (r"(?:预计)?(?:归属于上市公司股东的净利润|归母净利润)[:为]?"
               rf"(亏损|盈利|预计亏损|预计盈利)?[:为]?(-?{_NUMBER})([万亿]?)元?(?:至|到|[-~—–])(-?{_NUMBER})([万亿]?)元")
    found = _first(pages, pattern)
    if found:
        page, m = found
        values = [_amount(m[2], m[3] or m[5]), _amount(m[4], m[5])]
        if "亏损" in (m[1] or ""):
            values = [-abs(v) for v in values]
        doc.record("forecast", "预计归母净利润", f"{_fmt(min(values))} 至 {_fmt(max(values))} 元", page, m[0])


_RESULT = r"(未获通过|未通过|不通过|否决|通过)"
_VOTE = re.compile(
    r"((?:议案名称:)?《[^《》]{1,105}》|议案名称:[^。:]{1,105}?)(?:审议|表决)结果:?" + _RESULT
    + r"|((?:未获?|不予)?审议通过|审议未通过)(?:了)?(《[^《》]{1,105}》)"
    + r"|议案[一二三四五六七八九十\d]{1,3}:([^。:]{2,90}?)股数\(股\)[^。]{1,425}?表决结果:?" + _RESULT
)


def _meeting(doc, pages):
    """Only read amounts from the relevant vote, never from an adjacent proposal."""
    selected = None
    for i, text in enumerate(pages):
        for m in _VOTE.finditer(text):
            title = m[1] or m[4] or m[5]
            result = m[2] or m[6] or ("通过" if m[3] == "审议通过" else "未通过")
            if m[3] and re.search(r"(?:尚需|拟|将|董事会|监事会|此前)$", text[max(0, m.start()-6):m.start()]):
                continue
            label = title.removeprefix("议案名称:").strip("《》")
            quote = m[0] if len(m[0]) < 180 else m[0][:70] + "…" + m[0][-25:]
            if not re.search(_DIV, title):
                if len(doc.facts) < 3 or "回购" in title:
                    doc.record(f"motion{len(doc.facts)}", label, result, i+1, quote)
                continue
            if re.search(r"授权.*(?:制定|实施)|(?:利润分配|分红)(?:安排|计划)", title.split("及")[0]):
                doc.record("mandate", label, result, i+1, quote)
                if not selected:
                    doc.status = "分红授权或安排" + result
                continue
            if selected:
                doc.status = "多项分配议案待复核"
                doc.record("other_vote", label, result, i+1, quote)
                continue
            doc.period = _period(title)
            doc.status = "分配议案" + result
            doc.record("vote", "分配议案", result, i+1, quote)
            selected = i, m.end()
    if selected or any(f["key"] == "mandate" for f in doc.facts):
        doc.facts = [f for f in doc.facts if not f["key"].startswith("motion")]
    if not doc.facts and (found := _first(pages, r"审议通过(?:了)?如下(?:提案|议案)")):
        page, m = found
        doc.record("motions", "会议表决", "公告列明提案获通过，具体内容需核读", page, m[0])
    if doc.status != "分配议案通过":
        return
    index, start = selected
    section = [""] * index
    for text in pages[index:]:
        text = text[start:]
        boundary = re.search(r"议案名称:|议案[一二三四五六七八九十\d]+:|" + _VOTE.pattern, text)
        section.append(text[:boundary.start()] if boundary else text)
        if boundary:
            break
        start = 0
    _dividend(doc, section)


def _parse(file, pages, report_date, has_report):
    header = pages[0][:480]
    title_match = re.search(r"(?:股份有限公司|有限责任公司)([^。]{2,72}?(?:公告|业绩预告(?=本公司)))", header)
    fallback = re.split(r"本公司|重要内容|特此公告|公司及董事会", header)[0]
    title = title_match[1] if title_match else (re.sub(r"^.*?简称[:：]?", "", fallback)[:85] or file)
    when = _signed_date(pages)
    relation = "未关联研报"
    if has_report:
        relation = ("日期待核实" if not report_date or not when else
                    "报告后新增" if when > report_date else "与报告同日" if when == report_date else "报告前已披露")
    meeting = re.search(r"股东(?:大)?会.*决议", title)
    if meeting:
        kind, status = "股东会决议", "会议决议"
    elif re.search(r"业绩预告|业绩预增|业绩预亏|业绩快报", title):
        kind, status = "业绩预告", "初步披露，待定期报告确认"
    elif re.search(r"调整(?:公司)?回购.{0,12}价格上限|回购.{0,12}价格上限.{0,4}调整", title):
        kind, status = "股份回购", "回购价格上限调整"
    elif re.search(_DIV, title):
        kind = "利润分配"
        status = ("分配方案调整" if "调整" in title else
                  "实施安排已披露" if "实施" in title else "分配方案")
    elif "回购" in title or "注销" in title:
        kind, status = "股份回购", "回购事项"
    else:
        kind, status = "其他公告", "待人工核读"
    doc = _Notice(file, when, title, kind, status, _period(title), len(pages), relation)
    if kind == "股份回购":
        doc.period = ""
        _buyback(doc, pages)
    elif kind == "业绩预告":
        _forecast(doc, pages)
    elif kind == "股东会决议":
        _meeting(doc, pages)
    elif kind == "利润分配":
        _dividend(doc, pages)
    confirmed = _first(pages, r"(?:已完成(?:本次)?回购股份(?:的)?注销|将全部回购股份注销|回购股份(?:已|全部)完成注销)")
    if confirmed:
        page, m = confirmed
        context = re.split(r"[。;]", pages[page-1][max(0, m.start()-90):m.start()])[-1]
        explicit = not m[0].startswith("将") or re.search(r"已经?$", context)
        if not explicit and (stamp := re.search(r"(?:已经?|并)于" + _DATE.pattern + r"[^,]{0,36}$", context)):
            try:
                explicit = date(*map(int, stamp.groups())).isoformat() <= doc.date
            except ValueError:
                explicit = False
        if explicit and not re.search(r"拟|预计|计划|将于|尚未|未能|准备|后续|择机", context):
            doc.record("cancelled", "注销进度", "已披露完成注销", page, (context + m[0])[-95:])
    if not doc.facts:
        doc.record("title", "公告主题", title, 1, header[:125])
    return doc


def _checks(notices):
    rows = []

    def row(label, formula, computed, expected, unit, *sources):
        ok = computed == expected
        result = f"{_fmt(computed)} {unit}" + ("" if ok else f"（公告为 {_fmt(expected)} {unit}）")
        rows.append(dict(label=label, formula=formula, result=result,
                         status="通过" if ok else "不一致", sources=list(sources)))

    prior = {}
    for n, doc in enumerate(notices):
        v = doc.values
        for p, description in (("old_", "调整前"), ("", "")):
            if all(p+k in v for k in ("base", "dps", "total")):
                shares, rate = v[p+"base"], v[p+"dps"]
                row(description + "分红总额", f"{_fmt(shares)} 股 × {_fmt(rate)} 元/股，按分取整",
                    (shares*rate).quantize(_MONEY, rounding=ROUND_HALF_UP), v[p+"total"], "元",
                    doc.source(p+"base"), doc.source(p+"dps"), doc.source(p+"total"))
        if {"annual_dps", "interim_dps", "dps"} <= v.keys():
            row("全年每股分红", f"已派中期 {_fmt(v['interim_dps'])} + 本次 {_fmt(v['dps'])}",
                v["interim_dps"] + v["dps"], v["annual_dps"], "元/股",
                doc.source("interim_dps"), doc.source("dps"), doc.source("annual_dps"))
        if "old_dps" in v:
            delta = v["dps"] - v["old_dps"]
            rows.append(dict(label="每股分红变动", formula=f"{_fmt(v['dps'])} − {_fmt(v['old_dps'])}",
                             result=f"{_fmt(delta)} 元/股", status="通过", sources=[doc.source("dps")]))
        if {"old_total", "total", "base", "dps"} <= v.keys() and v["base"]:
            rounded = (v["old_total"]/v["base"]).quantize(v["dps"], rounding=ROUND_HALF_UP)
            row("按原分配总额复算每股分红", f"{_fmt(v['old_total'])} 元 ÷ {_fmt(v['base'])} 股",
                rounded, v["dps"], "元/股", doc.source("old_total"), doc.source("base"), doc.source("dps"))
            diff = v["total"] - v["old_total"]
            rounded_note = any(f["key"] == "rounding" for f in doc.facts) and rounded == v["dps"]
            rows.append(dict(label="分红总额差异", formula=f"{_fmt(v['total'])} − {_fmt(v['old_total'])}",
                             result=f"{_fmt(diff)} 元" + ("（公告说明为舍入尾差）" if rounded_note else ""),
                             status="通过" if rounded_note or not diff else "待复核",
                             sources=[doc.source("total"), doc.source("old_total")]))
        if {"base", "old_base", "old_pool"} <= v.keys() and doc.date:
            for old in reversed(notices[:n]):
                b = old.values
                if not old.date or old.date >= doc.date or not {"pre_shares", "cancel"} <= b.keys():
                    continue
                if b["pre_shares"] - v["old_pool"] != v["old_base"]:
                    continue
                row("注销后股数与分配基数", f"{_fmt(b['pre_shares'])} − {_fmt(b['cancel'])}",
                    b["pre_shares"]-b["cancel"], v["base"], "股",
                    old.source("pre_shares"), old.source("cancel"), doc.source("base"))
                row("参与分配股数减少", f"拟注销 {_fmt(b['cancel'])} − 原已扣除 {_fmt(v['old_pool'])}",
                    b["cancel"]-v["old_pool"], v["old_base"]-v["base"], "股",
                    old.source("cancel"), doc.source("old_pool"), doc.source("base"))
                break
        if doc.period and "dps" in v and doc.date:
            if doc.status == "分配议案通过" and doc.period in prior and prior[doc.period].date < doc.date:
                old = prior[doc.period]
                row("股东会与此前方案的每股分红", f"{doc.period}决议对照 {_fmt(old.values['dps'])} 元/股",
                    v["dps"], old.values["dps"], "元/股", doc.source("dps"), old.source("dps"))
            if doc.kind == "利润分配":
                prior[doc.period] = doc
    return rows


def _sentences(artifact):
    out = artifact.get("outputs") or {}
    thesis = (out.get("structured") or {}).get("thesis") or {}
    texts = [out.get("report_markdown"), thesis.get("narrative"), out.get("summary_text")]
    return [part.strip() for text in texts if isinstance(text, str)
            for part in re.split(r"[。\n；]", text[:100000]) if part.strip()][:1000]


def _dividend_explanation(doc, notices, links):
    """Preserve the link from the approved rate back to the change in denominator."""
    rate = doc.values["dps"]
    previous = next((d for d in reversed(notices) if doc.period and d.period == doc.period
                     and d.date and (d is doc or d.date < doc.date) and d.values.get("dps") == rate
                     and "old_dps" in d.values), None)
    if not previous:
        return ""
    v = previous.values
    if previous is not doc:
        links.append(previous.source("dps"))
    explanation = ""
    if {"old_base", "base"} <= v.keys() and v["base"]:
        links.extend([previous.source("old_base"), previous.source("base")])
        explanation += f"参与分配股数由 {_fmt(v['old_base'])} 股变为 {_fmt(v['base'])} 股。"
        buy = next((d for d in notices if d.date and d.date < previous.date
                    and {"pre_shares", "cancel"} <= d.values.keys()
                    and "old_pool" in v and d.values["pre_shares"]-v["old_pool"] == v["old_base"]
                    and d.values["pre_shares"]-d.values["cancel"] == v["base"]), None)
        if buy:
            links.append(buy.source("cancel"))
            explanation += (f"拟注销的 {_fmt(buy.values['cancel'])} 股中，原方案已扣除回购账户"
                            f" {_fmt(v['old_pool'])} 股，分母实际减少 {_fmt(v['old_base']-v['base'])} 股。")
        if ({"total", "old_total"} <= v.keys() and any(f["key"] == "rounding" for f in previous.facts)
                and (v["old_total"]/v["base"]).quantize(rate, rounding=ROUND_HALF_UP) == rate):
            explanation += (f"分配总额按不变原则计算，每股金额舍入产生 {_fmt(abs(v['total']-v['old_total']))} 元尾差。"
                            "每股金额变化来自分母变化，不能据此推断公司追加了现金分红预算。")
    return explanation


def _updates(notices, artifact, checks):
    updates, todos = [], []
    sentences = _sentences(artifact)
    bad = any(c["status"] == "不一致" for c in checks)
    groups = {}
    for doc in notices:
        if not doc.date or (artifact and doc.relation != "报告后新增"):
            continue
        if doc.kind == "利润分配" or doc.status.startswith("分配议案"):
            groups["分红", doc.period or doc.file] = doc
        elif doc.kind != "其他公告":
            groups[doc.kind, doc.file] = doc
    for (kind, _), doc in groups.items():
        pattern = {"分红": _DIV_TEXT, "股份回购": _BUY_TEXT, "业绩预告": _EARN_TEXT}.get(kind)
        matches = [s for s in sentences if pattern and pattern.search(re.sub(r"\s+", "", s))]
        matches = [s for s in matches if not doc.period or not re.search(r"20\d\d", s) or doc.period[:4] in s]
        original = matches[0][:200] if matches else ""
        links, action = [doc.source()], "复核"
        label = doc.period + kind
        if kind == "分红":
            rate = doc.values.get("dps")
            if rate is not None:
                links = [doc.source("dps")]
            elif doc.kind == "股东会决议":
                links = [doc.source("vote")]
            if rate is None:
                advice = f"{doc.status}。核对具体分配条款，暂不沿用旧方案数字。"
            else:
                advice = f"{doc.status}，公告口径为每股 {_fmt(rate)} 元。"
                if "annual_dps" in doc.values:
                    advice += f"全年合计每股 {_fmt(doc.values['annual_dps'])} 元，已包含本次分红。"
                    links.append(doc.source("annual_dps"))
                for line in matches:
                    plain = unicodedata.normalize("NFKC", re.sub(r"[\s*]+", "", line))
                    m = _DPS.search(plain)
                    if not m or not doc.period or _period(plain) != doc.period:
                        continue
                    if "annual_dps" in doc.values and not re.search(r"末期|本次|年末", plain):
                        continue
                    if "全年" in plain or len(_DPS.findall(plain)) != 1:
                        continue
                    original = line[:200]
                    if not bad and not re.search(r"预测|假设|预计|历史|调整前|若|情景|中期.*年度", plain):
                        old = _amount(m[2]) / (10 if m[1] in ("10", "十") else 1)
                        action = "保留" if old == rate else "调整"
                        advice += "原文金额一致。" if old == rate else f"旧值 {_fmt(old)} 元/股，建议修订同一期间的分红测算。"
                    break
                advice += _dividend_explanation(doc, notices, links)
                if not artifact:
                    advice += "按参与分配股数复核总额。"
                if doc.status == "分配议案通过" and any(doc.period and d.period == doc.period and
                        d.date and d.date < doc.date and d.values.get("dps") == rate
                        and d.kind == "利润分配" for d in notices):
                    advice += "与已披露方案为同一事项，不重复累计。"
            todos.append("核对股权登记日、实施公告及实际派发日。股东会通过只确认决议状态。")
        elif kind == "股份回购":
            if "cancel" in doc.values:
                links = [doc.source("cancel")]
            later = next((d for d in notices if d.date > doc.date and
                          any(f["key"] == "cancelled" for f in d.facts) and
                          "cancel" in doc.values and "pre_shares" in doc.values and
                          doc.values["pre_shares"]-doc.values["cancel"] == d.values.get("base")), None)
            advice = "区分回购完成、拟注销与已注销。复核股本、分红基数和每股指标。"
            if doc.status == "回购价格上限调整":
                advice = "更新回购价格上限，区分除息调整与实际成交。"
                if {"old_limit", "limit"} <= doc.values.keys():
                    advice += f"回购上限由 {_fmt(doc.values['old_limit'])} 调整至 {_fmt(doc.values['limit'])} 元/股。"
                    links.append(doc.source("limit"))
                todos.append("核实回购价格上限生效日期及后续回购进度。")
            elif "cancel" not in doc.values and {"buy_cost", "buy_shares"} <= doc.values.keys():
                links.append(doc.source("buy_cost"))
                if "进展" in doc.status:
                    advice += "进展公告的累计数据与此前回购不可重复相加。"
            if later:
                links.append(later.source("cancelled"))
                advice += f"{later.date} 公告已披露完成注销，参与分配股数与推算股本吻合。"
            if doc.status != "回购价格上限调整":
                todos.append("每股收益采用相应期间加权平均股数，不能直接套用期末股本。")
        elif kind == "业绩预告":
            advice = "对照同一报告期的盈利假设和预测区间。预告与正式财报分开记录。"
            todos.append("正式定期报告发布后核对归母利润和非经常性损益。")
        elif doc.status.startswith("分红授权"):
            advice = f"{doc.status}。核对董事会后续决议及具体分配金额。"
            links = [doc.source("mandate")]
        else:
            advice = "核读议案原文和表决结果，区分通过、授权和执行。"
        refs = {(s["file"], s["page"]): s for s in links}
        updates.append(dict(action=action, label=label, original=original, suggestion=advice,
                            sources=list(refs.values())))
    if not updates:
        todos.append("核对报告日和公告落款日。没有可确定的增量事项时保留原研报。")
    return updates, list(dict.fromkeys(todos))


def analyze_notices(files: list[tuple[str, bytes]], *, ticker: str | None = None,
                    artifact: dict | None = None) -> dict:
    """Read one company's text PDFs and propose changes without mutating a report."""
    if not 1 <= len(files) <= 8:
        raise ValueError("请上传 1 至 8 份同一公司的公告 PDF。")
    if any(len(data) > 8*_MB for _, data in files) or sum(len(data) for _, data in files) > 24*_MB:
        raise ValueError("单份 PDF 不超过 8 MiB，合计不超过 24 MiB。")
    code = _code(ticker) if ticker else ""
    if artifact is not None:
        report_code = _code(artifact.get("ticker"))
        if code and code != report_code:
            raise ValueError("指定证券代码与所选研报不一致。")
        code = report_code
    report_date = report_date_of(artifact or {})
    notices, warnings, duplicates = [], [], []
    company = ""
    budget = 100
    seen = set()
    filenames = set()
    with localcontext() as context:
        context.prec = 72
        for name, data in files:
            name = re.split(r"[/\\]", name)[-1][:160] or "公告.pdf"
            fingerprint = hashlib.sha256(data).digest()
            if fingerprint in seen:
                duplicates.append(name)
                continue
            pages = _pages(name, data, budget)
            budget -= len(pages)
            signature = hashlib.sha256("".join(pages).encode()).digest()
            if signature in seen:
                duplicates.append(name)
                continue
            seen.update((fingerprint, signature))
            if name in filenames:
                raise ValueError(f"{name} 同名文件内容不同，请更名后重试。")
            filenames.add(name)
            codes = set(_CODE.findall(pages[0][:850]))
            if len(codes) != 1:
                raise ValueError(f"{name} 首页无法确认唯一六位证券代码，请核对原件。")
            this_code = codes.pop()
            if code and code != this_code:
                raise ValueError(f"{name} 的证券代码 {this_code} 与 {code} 不一致，请分公司处理。")
            code = this_code
            match = re.search(r"(?:证券|股票|A股|公司)简称:?(.{1,15}?)(?=公告|证券|股票|编号|(?:A股)?代码|[，,;])", pages[0][:260])
            if match and not company:
                company = match[1]
            doc = _parse(name, pages, report_date, artifact is not None)
            notices.append(doc)
            if not doc.date:
                warnings.append(f"{name} 未识别落款日，请核实披露时间。")
            if any(f["key"] == "ambiguous" for f in doc.facts):
                warnings.append(f"{name} 识别到多项分红金额，需核实期间和适用对象。")
            if doc.facts[0]["key"] == "title":
                warnings.append(f"{name} 未识别到可核实的关键条款，仅列公告主题。")
        notices.sort(key=lambda n: (n.date or "9999", n.file))
        checks = _checks(notices)
        updates, todos = _updates(notices, artifact or {}, checks)
    if artifact is not None and not report_date:
        warnings.append("缺少可靠的报告时间，暂不生成增量建议。")
    if any(n.relation == "与报告同日" for n in notices):
        warnings.append("同日公告的具体发布时间不明，不自动作为增量证据。")
    if any(c["status"] != "通过" for c in checks):
        warnings.append("部分金额或股数需要复核，请对照原页确认。")
    summary = f"{company or code} 共识别 {len(notices)} 份公告，完成 {len(checks)} 项核对。"
    if artifact:
        summary += f"按落款日识别 {sum(n.relation == '报告后新增' for n in notices)} 份报告后公告。"
    return dict(ticker=code, company=company or code, report_date=report_date, summary=summary,
                notices=[n.public() for n in notices], checks=checks, updates=updates,
                warnings=warnings, todos=todos, duplicates=duplicates)
