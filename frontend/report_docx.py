"""Editable Chinese Word report generated entirely from a saved artifact."""
from __future__ import annotations

import math
import re
from io import BytesIO
from urllib.parse import urlsplit

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Cm, Pt, RGBColor

from finrobot.engine.primitives.industry import is_balance_sheet_financial
from frontend.report_audit import audit_report


def _text(value):
    if value is None or value == "":
        return "—"
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value))


def _num(value, fmt=",.2f"):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        return "—"
    return format(value, fmt)


def _pct(value):
    return _num(value, ".1%")


def _tag(name, **attrs):
    el = OxmlElement("w:" + name)
    for key, value in attrs.items():
        el.set(qn("w:" + key), value)
    return el


def _layout(doc, ticker):
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.1)
    section.top_margin = section.bottom_margin = Cm(2.2)
    section.header_distance = section.footer_distance = Cm(1.1)
    for name, size in [("Normal", 11), ("Title", 19), ("Heading 1", 15), ("Heading 2", 12),
                       ("Heading 3", 11), ("Header", 9), ("Footer", 9)]:
        style = doc.styles[name]
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("192D40")
        fonts = style.element.rPr.rFonts
        for key in list(fonts.attrib):
            if key.lower().endswith("theme"):
                del fonts.attrib[key]
        fonts.set(qn("w:eastAsia"), "微软雅黑" if name != "Normal" else "宋体")
        style.paragraph_format.line_spacing = 1.15
        style.paragraph_format.space_after = Pt(5)
        style.paragraph_format.space_before = Pt(10 if name.startswith("Heading") else 0)
    for border in doc.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    section.header.paragraphs[0].text = f"A 股公司研究　　{ticker}"
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("第 ")
    footer._p.append(_tag("fldSimple", instr="PAGE"))
    footer.add_run(" 页　共 ")
    footer._p.append(_tag("fldSimple", instr="NUMPAGES"))
    footer.add_run(" 页")


def _table(doc, headers, rows, widths=None, numeric=()):
    """Widths are relative. Keep short records intact, but allow long prose to flow."""
    widths = widths or [1] * len(headers)
    table = doc.add_table(rows=0, cols=len(headers))
    table.autofit = False
    for col, width in zip(table.columns, widths):
        col.width = Cm(16.8 * width / sum(widths))
    for n, data in enumerate([headers, *rows]):
        row = table.add_row()
        if n == 0:
            row._tr.get_or_add_trPr().append(_tag("tblHeader"))
        if max(len(_text(x)) / w * sum(widths) for x, w in zip(data, widths)) < 1200:
            row._tr.get_or_add_trPr().append(_tag("cantSplit"))
        for idx, (cell, value) in enumerate(zip(row.cells, data)):
            fill = "22425A" if n == 0 else ("EAF1F5" if n % 2 else "F5F8FA")
            cell._tc.get_or_add_tcPr().append(_tag("shd", fill=fill))
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = n == 0 or (len(rows) <= 6 and n < len(rows))
            if idx in numeric:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = p.add_run(_text(value))
            run.font.size = Pt(9.5)
            if not n:
                run.bold = True
                run.font.color.rgb = RGBColor.from_string("FFFFFF")


def _link(p, title, url):
    run = p.add_run(_text(title))
    try:
        parsed = urlsplit(str(url or ""))
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username is not None:
            return
    except ValueError:
        return
    link = _tag("hyperlink")
    link.set(qn("r:id"), p.part.relate_to(str(url), RT.HYPERLINK, is_external=True))
    run.font.color.rgb = RGBColor.from_string("12647A")
    run.underline = True
    link.append(run._r)
    p._p.append(link)


def _markdown(doc, body):
    def cells(line):
        return [s.strip().replace("**", "") for s in line.strip("|").split("|")]

    lines = [line.strip() for line in body.splitlines()]
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        if "|" in line and i < len(lines) and all(
            re.fullmatch(r":?-{3,}:?", c) for c in cells(lines[i])
        ):
            headers = cells(line)
            i += 1
            rows = []
            while i < len(lines) and "|" in lines[i] and len(cells(lines[i])) == len(headers):
                rows.append(cells(lines[i]))
                i += 1
            if len(headers) <= 9:
                _table(doc, headers, rows)
            else:
                for start in range(1, len(headers), 7):
                    _table(doc, [headers[0], *headers[start:start+7]],
                           [[r[0], *r[start:start+7]] for r in rows])
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            doc.add_heading(heading[2].replace("**", ""), min(3, len(heading[1])))
            continue
        bullet = re.match(r"^[-*+]\s+", line)
        p = doc.add_paragraph(style="List Bullet" if bullet else "Normal")
        content = line[bullet.end():] if bullet else line
        for part in re.split(r"(\*\*[^*]+\*\*|\[[^\]]+\]\(https?://[^)]+\))", content):
            if part.startswith("**") and part.endswith("**"):
                p.add_run(part[2:-2]).bold = True
            elif (link := re.fullmatch(r"\[([^\]]+)\]\((https?://[^)]+)\)", part)):
                _link(p, link[1], link[2])
            else:
                p.add_run(part)


def _company_data(doc, s, meta):
    """Keep company and governance information even if the narrative is terse."""
    thesis = s.get("thesis") or {}
    for key, title in [("company_overview", "公司概览"), ("competitor_analysis", "竞争格局")]:
        if thesis.get(key):
            doc.add_heading(title, 2)
            doc.add_paragraph(_text(thesis[key]))
    question = (meta.get("research_requirements") or {}).get("question")
    focus = meta.get("focused_analysis") or {}
    if question or focus.get("findings"):
        doc.add_heading("专题研究", 2)
        if question:
            doc.add_paragraph(_text(question))
        for item in focus.get("findings") or []:
            doc.add_paragraph(_text(item.get("text")))
            for key in item.get("evidence") or []:
                ref = (focus.get("evidence") or {}).get(key)
                if ref:
                    doc.add_paragraph(f"{_text(ref.get('label'))}　{_text(ref.get('value'))}"
                                      f"{ref.get('unit') or ''}　{_text(ref.get('source'))}")
    for item in (focus.get("gaps") or []):
        doc.add_paragraph("专题数据缺口　" + _text(item))
    peers = (s.get("a_share_peer_candidates") or {}).get("peers") or []
    if peers and not (s.get("peer_analysis") or {}).get("peers"):
        doc.add_heading("候选同行报价", 2)
        doc.add_paragraph("行情日　" + _text(s["a_share_peer_candidates"].get("trade_date"))
                          + "　　候选公司尚未通过完整财务可比性校验。")
        _table(doc, ["公司", "代码", "滚动市盈率（倍）"],
               [[p.get("name"), p.get("ticker"), _num(p.get("pe_ratio"))] for p in peers], numeric=(2,))
    eps = s.get("a_share_eps_consensus") or {}
    if eps.get("estimates"):
        doc.add_heading("机构每股收益一致预期", 2)
        _table(doc, ["财年", "每股收益（人民币元）", "机构数"],
               [[p.get("year"), _num(p.get("eps")), p.get("institution_count")]
                for p in eps["estimates"]], numeric=(1, 2))
    gov = s.get("ownership_governance") or {}
    own = gov.get("ownership") or {}
    if own or gov.get("events"):
        doc.add_heading("股权与治理", 2)
        if own:
            doc.add_paragraph("报告期末　" + _text(own.get("holder_date")) + "　　实际控制人　"
                              + ("、".join(own.get("controllers") or []) or "未披露"))
        if own.get("holders"):
            _table(doc, ["排名", "股东", "持股数（股）", "占总股本"], [
                [r.get("rank"), r.get("name"), _num(r.get("shares"), ",.0f"),
                 _num(r.get("percent")) + "%" if r.get("percent") is not None else "—"]
                for r in own["holders"]
            ], [1.5, 7, 4.5, 3], (2, 3))
        for event in gov.get("events") or []:
            _link(doc.add_paragraph(_text(event.get("notice_date")) + "　"),
                  event.get("title"), event.get("link"))


def _valuation(doc, synthesis, dcf, currency):
    methods = synthesis.get("methods") or []
    if methods:
        doc.add_heading(f"估值方法与区间（{currency}／股）", 2)
        _table(doc, ["方法", "下限", "中值", "上限", "来源与假设"], [
            [dict(dcf="DCF", comps_pe="可比市盈率").get(m.get("name"), m.get("name")),
             *[_num(m.get(k)) for k in ("low", "mid", "high")],
             "\n".join(_text(m[k]) for k in ("source", "assumptions") if m.get(k))]
            for m in methods
        ], [3, 2, 2, 2, 6], (1, 2, 3))
    if dcf.get("projected_revenue"):
        doc.add_heading("现金流折现预测", 2)
        doc.add_paragraph(f"加权平均资本成本　{_pct(dcf.get('wacc'))}　　永续增长率　"
                          f"{_pct((dcf.get('inputs') or {}).get('terminal_growth_rate'))}"
                          f"　　每股估值　{_num(dcf.get('implied_price'))} {currency}")
        flows = [dcf.get(key) or [] for key in ("projected_revenue", "projected_ebitda", "projected_fcf")]
        unit = _text(dcf.get("currency") or currency)
        _table(doc, ["预测期", f"营收（亿 {unit}）", f"EBITDA（亿 {unit}）", f"自由现金流（亿 {unit}）"],
               [[f"第 {i + 1} 年", *[_num(col[i] / 1e8) if i < len(col) and isinstance(col[i], (float, int))
                                   else "—" for col in flows]]
                for i in range(len(flows[0]))], numeric=(1, 2, 3))
    matrix = dcf.get("sensitivity_table") or {}
    rates, growth = matrix.get("wacc_values") or [], matrix.get("tg_values") or []
    prices = matrix.get("implied_prices") or []
    if rates and growth and prices:
        doc.add_heading("DCF 敏感性分析", 2)
        doc.add_paragraph(f"行表示加权平均资本成本，列表示永续增长率。表内数值为每股估值（{currency}）。").paragraph_format.keep_with_next = True
        for start in range(0, len(growth), 7):
            header = ["WACC", *map(_pct, growth[start:start+7])]
            rows = []
            for i, wacc in enumerate(rates):
                row = prices[i] if i < len(prices) and prices[i] else []
                rows.append([_pct(wacc), *[_num(row[j] if j < len(row) else None)
                                           for j in range(start, start + len(header) - 1)]])
            _table(doc, header, rows, numeric=range(1, len(header)))


def _review(doc, review):
    if not review:
        return
    doc.add_heading("价值投资多视角审查", 1)
    if review.get("one_line_verdict"):
        doc.add_paragraph(_text(review["one_line_verdict"]))
    evidence = review.get("evidence_registry") or {}
    refs = {}

    def cite(point):
        ids = point.get("evidence_ids") or []
        return "".join(f"[{refs.setdefault(k, len(refs)+1)}]" for k in ids)

    rows = []
    for item in review.get("perspectives") or []:
        points = [_text(p.get("text")) + cite(p) for p in item.get("key_points") or []]
        rows.append([item.get("master_name"), item.get("dimension"),
                     "\n".join([_text(item.get("core_judgment")), *points])])
    if rows:
        _table(doc, ["模拟视角", "分析维度", "主要判断与依据"], rows, [3, 3, 10])
    for tension in review.get("key_tensions") or []:
        doc.add_paragraph(_text(tension.get("topic")) + "　" + _text(tension.get("implication")) + cite(tension))
    if refs:
        doc.add_heading("引用证据", 2)
        rows = []
        for key, num in refs.items():
            item = evidence.get(key) or {}
            rows.append([f"[{num}] " + _text(item.get("label") or key), item.get("value"),
                         _text(item.get("period")) + "\n" + _text(item.get("source"))])
        _table(doc, ["指标", "证据原文", "期间与来源"], rows, [3.5, 8, 4.5])
    for text in review.get("warnings") or []:
        doc.add_paragraph(_text(text))


def _sample_rate(record, independent=False):
    count = record.get("non_overlapping_observations" if independent else "monthly_sampled_observations")
    key = "non_overlapping" if independent else "monthly"
    rate = record.get("win_rate_" + key)
    if count == 0:
        return "—"
    if count in (1, 2) and isinstance(rate, (float, int)) and 0 <= rate <= 1:
        positives = record.get("positive_count_" + key)
        if positives is None:
            positives = round(rate * count)
        return f"{positives}/{count} 正"
    return _pct(rate)


def _backtest(doc, data):
    if not data:
        return
    doc.add_heading("历史估值分位与策略回测", 1)
    if data.get("available"):
        metric = _text(data.get("metric_used"))
        metric = {"pe_ttm": "滚动市盈率", "pb_mrq": "最近季度市净率"}.get(metric.lower(), metric)
        doc.add_paragraph(f"{metric}　{_text(data.get('evaluation_start'))}"
                          f" 至 {_text(data.get('evaluation_end'))}，共 {_text(data.get('evaluated_days'))} 个交易日。")
        if data.get("current_zone_summary"):
            doc.add_paragraph(_text(data["current_zone_summary"]))
        _table(doc, ["组合", "累计收益", "年化收益", "最大回撤", "夏普比率"], [
            [label, *[_pct(stats.get(k)) for k in ("total_return", "annualized_return", "max_drawdown")],
             _num(stats.get("sharpe_ratio"))]
            for label, stats in [("分位择时", data.get("strategy") or {}), ("买入持有", data.get("buy_hold") or {})]
        ], numeric=(1, 2, 3, 4))
        rows = []
        for bucket in data.get("buckets") or []:
            for h in bucket.get("horizons") or []:
                rows.append([bucket.get("bucket"), h.get("horizon_days"), h.get("monthly_sampled_observations"),
                             _sample_rate(h), _pct(h.get("median_return_monthly")),
                             h.get("non_overlapping_observations"), _sample_rate(h, independent=True),
                             _pct(h.get("median_return_non_overlapping"))])
        if rows:
            doc.add_heading("各估值分位的持有收益", 2)
            doc.add_paragraph("月度采样每 20 个交易日取样一次，窗口可能重叠。不重叠列按完整持有期取样。少于 3 个样本时列正收益次数。此处检验历史分位择时，不检验目标价预测。")
            _table(doc, ["分位", "天数", "月度\n样本", "月度\n胜率", "月度收益\n中位数",
                         "不重叠\n样本", "不重叠\n胜率", "不重叠\n收益中位数"], rows,
                   [1.5, 1.5, 1.7, 2, 2.5, 1.7, 2, 2.5], range(1, 8))
        doc.add_paragraph(f"行情来源　{_text(data.get('price_source'))}　　估值来源　{_text(data.get('valuation_source'))}")
    else:
        doc.add_paragraph(_text(data.get("unavailable_reason") or "本次回测缺少可用数据。"))
    for line in [data.get("data_basis_note"), *(data.get("warnings") or [])]:
        if line:
            doc.add_paragraph(_text(line))


def _appendix(doc, artifact, s):
    heading = doc.add_heading("正文价格核查", 1)
    sources = sum(len((s.get(name) or {}).get("records") or [])
                  for name in ("market_announcements", "a_share_news"))
    if sources >= 6:
        heading.paragraph_format.page_break_before = True
    doc.add_paragraph("逐句比对报告生成时保存的现价和目标价。核查仅反映正文与快照的一致性，原始数据还需查阅来源。")
    claims = audit_report(artifact)
    if claims:
        _table(doc, ["行号", "指标", "正文片段", "快照参考值", "结果"], [
            [_text(c[k]) for k in ("line", "label", "text", "expected", "status")] for c in claims
        ], [1.5, 2, 6, 4, 2.5])
        for path in dict.fromkeys(c["path"] for c in claims if c.get("path")):
            doc.add_paragraph(_text(path))
    else:
        doc.add_paragraph("未找到可核查的现价或目标价陈述。")
    doc.add_heading("数据与原文入口", 1)
    own = (s.get("ownership_governance") or {}).get("ownership") or {}
    eps = s.get("a_share_eps_consensus") or {}
    for title, obj, key in [("股东资料", own, "holder_date"), ("机构每股收益预期", eps, "as_of")]:
        if obj.get("source_url"):
            _link(doc.add_paragraph(), f"{title}　{_text(obj.get(key))}", obj["source_url"])
    for key, label in [("market_announcements", "公告"), ("a_share_news", "新闻")]:
        for row in (s.get(key) or {}).get("records") or []:
            date = _text(row.get("published") or row.get("notice_date"))[:10]
            p = doc.add_paragraph(f"{label}　{date}　")
            _link(p, row.get("title"), row.get("url") or row.get("link"))
    doc.add_paragraph("快照编号　" + _text(artifact.get("id")))


def build_report_docx(artifact: dict) -> bytes:
    """Build an editable report without fetching any live data or changing the snapshot."""
    inputs, outputs = artifact.get("inputs") or {}, artifact.get("outputs") or {}
    raw, s = inputs.get("raw_data") or {}, outputs.get("structured") or {}
    thesis, vs = s.get("thesis") or {}, s.get("valuation_synthesis") or {}
    currency = _text((s.get("currency") or {}).get("quote_currency") or raw.get("quote_currency") or "币种待核实")
    ticker = _text(artifact.get("ticker"))
    company = _text(raw.get("company_name") or thesis.get("company_name") or ticker)
    doc = Document()
    _layout(doc, ticker)
    doc.core_properties.title = f"{company}研究报告"[:255]
    doc.core_properties.author = "A 股 AI 研报"
    doc.add_heading(doc.core_properties.title, 0)
    date = _text((artifact.get("meta") or {}).get("created_at"))[:10]
    source = _text(inputs.get("data_source"))
    source = {"eastmoney": "东方财富"}.get(source.lower(), source)
    quote_date = _text((raw.get("market") or {}).get("quote_date"))[:10]
    doc.add_paragraph(f"{ticker}　报告日 {date}　行情日 {quote_date}　"
                      f"采集日 {_text(inputs.get('data_fetched_at'))[:10]}　来源 {source}")
    audit = s.get("numeric_audit") or {}
    withheld = (s.get("valuation_withheld") or vs.get("valuation_withheld") or audit.get("withhold_valuation")
                or audit.get("artifact_status") in ("withheld", "blocked"))
    # Keep the cover consistent with the historical-only view in report-insights.js.
    financial = (vs.get("financial_sector")
                 or is_balance_sheet_financial((raw.get("market") or {}).get("industry"))
                 or company.endswith(("银行", "保险", "人寿", "人保", "财险"))
                 or company in ("中国平安", "中国太保"))
    wrong_model = financial and (s.get("financial_modeling")
                                 or any(m.get("name") == "dcf" for m in vs.get("methods") or []))
    reporting = (s.get("currency") or {}).get("reporting_currency") or raw.get("reporting_currency")
    mismatch = currency != "CNY" or reporting != "CNY"
    restricted = withheld or wrong_model or mismatch
    price = vs.get("current_price")
    if price is None:
        price = (raw.get("market") or {}).get("current_price")
    target = "暂缓披露" if restricted else _num(thesis.get("price_target"))
    rating = _text(thesis.get("recommendation"))
    rating = {"buy": "买入", "hold": "持有", "sell": "卖出"}.get(rating.lower(), rating)
    _table(doc, ["研究评级", f"现价（{currency}）", f"12 个月目标价（{currency}）", "估值区间"], [
        ["—" if restricted else rating, _num(price), target,
         "—" if restricted else " 至 ".join(_num(vs.get(k)) for k in ("target_low", "target_high"))]
    ], [2, 3, 4, 4], (1, 2, 3))
    if withheld:
        doc.add_paragraph(_text(s.get("withheld_reason") or vs.get("withheld_reason") or "当前资料不足以披露单一目标价。"))
    if wrong_model:
        doc.add_paragraph("历史报告对金融机构套用了普通企业现金流折现法，原模型不适用。")
    if mismatch:
        doc.add_paragraph("报价与报表未同时确认采用人民币，历史金额不可直接比较。")
    doc.add_heading("研究摘要", 1)
    if restricted:
        doc.add_paragraph("暂不展示历史研究结论，以下原文及分项测算仅供核查。"
                          if thesis.get("narrative") or outputs.get("summary_text") else "未提供研究摘要。")
    else:
        doc.add_paragraph(_text(thesis.get("narrative") or outputs.get("summary_text") or "未提供研究摘要。"))
    for key, title in [("risks", "主要风险"), ("catalysts", "潜在催化因素")]:
        if thesis.get(key):
            doc.add_heading(title, 2)
            for item in thesis[key]:
                doc.add_paragraph(_text(item), style="List Bullet")
    for line in outputs.get("warnings") or []:
        doc.add_paragraph(_text(line))
    if restricted and (vs.get("methods") or s.get("financial_modeling")):
        doc.add_heading("历史测算记录（仅供核查）", 1)
    _valuation(doc, vs, s.get("financial_modeling") or {}, currency)
    if outputs.get("report_markdown"):
        original = _text(outputs["report_markdown"])
        if re.match(r"^# [^\n]*研究报告\s*\n", original):
            original = original.split("\n", 1)[1]
        if not original.lstrip().startswith("# "):
            doc.add_heading("研报原文", 1)
        _markdown(doc, original)
    _company_data(doc, s, artifact.get("meta") or {})
    _review(doc, s.get("value_investing_review"))
    _backtest(doc, s.get("valuation_backtest"))
    _appendix(doc, artifact, s)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()
