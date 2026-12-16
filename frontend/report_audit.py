"""Read-only checks of explicitly labelled RMB share prices in Chinese report text.

This compares the text against the same artifact, never a live quote or another
method's midpoint. It is not a verification of the underlying financial data.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


_CLAIM = re.compile(
    r"(?P<label>当前股价|当前市价|现价|本报告目标价|目标价(?:格)?)"
    r"\s*(?:为|是|约为|约|为约|定为|[:：=])?\s*"
    r"(?P<prefix>人民币|[¥￥]|CNY|RMB)?\s*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?!\d|[.,]\d)\s*(?P<unit>元(?:\s*[/／]\s*股)?|人民币|CNY|RMB)?"
    r"(?!\s*(?:%|％|倍|[万亿千美元港日]|个?百分点))",
    re.I,
)
_SKIP = re.compile(
    r"券商|机构|投行|分析师|一致预期|第三方|市场平均|同行|外部|历史|此前|"
    r"去年|上年|上月|上周|昨日|原目标价|前次|上次|上调|下调|"
    r"假设|情景|场景|若|如果|乐观|悲观|压力测试|敏感性|区间|"
    r"DCF|分部估值|相对估值|可比估值|股利折现|(?:P/E|PE|PB)法",
    re.I,
)
_RANGE = re.compile(r"\s*(?:至|到|[-~～—–－])\s*(?:[¥￥]|人民币)?\s*\d")
_CLAUSE = re.compile(r"[；;。？！!？|]|[,，](?!\d{3}(?:\D|$))")


def _dict(value):
    return value if isinstance(value, dict) else {}


def _price(value):
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        return None
    return price if price.is_finite() and price > 0 else None


def audit_report(artifact: dict) -> list[dict]:
    """Return one finding per labelled price, including intentionally skipped claims."""
    outputs = _dict(_dict(artifact).get("outputs"))
    body = outputs.get("report_markdown")
    if not isinstance(body, str):
        return []
    data = _dict(outputs.get("structured"))
    valuation = _dict(data.get("valuation_synthesis"))
    thesis = _dict(data.get("thesis"))
    currency = _dict(data.get("currency")).get("quote_currency")
    if not currency:
        currency = _dict(_dict(artifact.get("inputs")).get("raw_data")).get("quote_currency")
    audit = _dict(data.get("numeric_audit"))
    withheld_path = next((field for field, match in (
        ("valuation_withheld", data.get("valuation_withheld") is True),
        ("valuation_synthesis.valuation_withheld", valuation.get("valuation_withheld") is True),
        ("numeric_audit.withhold_valuation", audit.get("withhold_valuation") is True),
        ("numeric_audit.artifact_status", audit.get("artifact_status") in ("withheld", "blocked")),
    ) if match), None)
    found = []
    fenced = False
    for line, raw in enumerate(body.splitlines(), 1):
        if raw.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        # Strip common Markdown emphasis without joining separate table cells.
        cleaned = re.sub(r"\*\*|__|`", "", raw)
        for clause in _CLAUSE.split(cleaned):
            for claim in _CLAIM.finditer(clause):
                target = "目标" in claim["label"]
                field = "thesis.price_target" if target else "valuation_synthesis.current_price"
                value = _price(thesis.get("price_target") if target else valuation.get("current_price"))
                if not target and value is None and valuation.get("current_price") is None:
                    value = _price(_dict(_dict(_dict(artifact.get("inputs")).get("raw_data")).get("market")).get("current_price"))
                    field = "market.current_price"
                expected = f"{value:f} 元" if value is not None else "缺少参考值"
                extra = clause[claim.end():]
                if _SKIP.search(clause) or _RANGE.match(extra):
                    status, expected = "跳过", "非本报告单点价格或语境不明"
                elif not (claim["prefix"] or claim["unit"]):
                    status, expected = "需复核", "未注明金额单位"
                elif not currency:
                    status, expected = "无法核实", "快照未记录报价币种"
                elif str(currency).upper() not in ("CNY", "RMB", "人民币"):
                    status, expected = "无法核实", "报价币种不符"
                elif target and withheld_path:
                    status, expected = "披露冲突", "已暂缓披露目标价"
                    field = withheld_path
                elif value is None:
                    status = "无法核实"
                else:
                    amount = Decimal(claim["amount"].replace(",", ""))
                    try:
                        rounded = value.quantize(amount, rounding=ROUND_HALF_UP)
                        status = "一致" if rounded == amount else "不一致"
                    except InvalidOperation:
                        status, expected = "需复核", "金额精度异常"
                found.append({
                    "status": status, "label": "目标价" if target else "现价",
                    "text": claim.group().strip(), "expected": expected,
                    "path": ("inputs.raw_data." if field == "market.current_price" else "outputs.structured.") + field, "line": str(line),
                })
    return found
