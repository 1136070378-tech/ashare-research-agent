"""Reverse the saved A-share DCF without refreshing inputs or changing the report."""
from __future__ import annotations

import math
from statistics import median

from finrobot.engine.compute.operators.dcf import calculate_dcf, solve_for_implied_growth
from finrobot.engine.data.providers.eastmoney_provider import parse_a_share
from finrobot.engine.models.financial import DCFInputs
from finrobot.engine.models.valuation_thresholds import MIN_GORDON_SPREAD
from finrobot.engine.primitives.industry import (
    ashare_industry, classify_a_share_industry, is_a_share_financial_kind,
    is_balance_sheet_financial,
)

_GROWTH = (-0.5, 1.0)
_CAPM = ("risk_free_rate", "beta", "equity_risk_premium", "cost_of_debt", "debt_ratio")


def _obj(x):
    return x if isinstance(x, dict) else {}


def _finite(x):
    try:
        return type(x) in (int, float) and math.isfinite(x)
    except OverflowError:
        return False


def _unavailable(reason):
    return dict(available=False, reason=reason, frontier=[], checks=[], notes=[])


def _financial(raw, market, backtest):
    name = str(raw.get("company_name") or "").strip().removesuffix("股份有限公司").removesuffix("（集团）")
    industry = ashare_industry(str(market.get("industry") or raw.get("industry") or ""), name)
    # The EastMoney adapter maps 证券Ⅱ to this English industry. The generic
    # US predicate intentionally leaves that category eligible for cash-flow DCF.
    boards = (industry, raw.get("raw_board_name"), market.get("raw_board_name"), backtest.get("board_name"))
    return (is_balance_sheet_financial(industry) or name.endswith("证券")
            or is_a_share_financial_kind(backtest.get("industry_kind"))
            or (industry or "").casefold() == "financial - capital markets"
            or any(is_a_share_financial_kind(classify_a_share_industry(x)) for x in boards))


def _history(h):
    """Compare adjacent annual observations, never bridge a missing fiscal year."""
    def item(field, i):
        values = h.get(field)
        return values[i] if isinstance(values, list) and i < len(values) else None

    years = h.get("years")
    revenues, margins = {}, {}
    for i, year in enumerate(years if isinstance(years, list) else []):
        if not str(year).isascii() or not str(year).isdigit() or len(str(year)) != 4:
            continue
        year = int(year)
        missing = item("missing_amounts", i)
        missing = missing if isinstance(missing, list) else []
        rev, margin = item("revenue", i), item("ebitda_margin", i)
        if _finite(rev) and rev > 0 and "revenue" not in missing:
            revenues[year] = rev
            if "ebitda_margin" not in h:
                amount = item("ebitda", i)
                # An old snapshot may have zero-filled missing EBITDA.
                if _finite(amount) and amount != 0:
                    margin = amount / rev
        if _finite(margin) and "ebitda" not in missing and "ebitda_margin" not in missing:
            margins[year] = margin
    rates = [v / revenues[y-1] - 1 for y, v in revenues.items() if y-1 in revenues]
    rates = [r for r in rates if _finite(r)]
    history = {}
    for name, values in (("growth", rates), ("margin", list(margins.values()))):
        history[name+"_min"] = min(values, default=None)
        history[name+"_max"] = max(values, default=None)
        history[name+"_n"] = len(values)
        history[name+"_median"] = median(values) if values else None
    return history


def _position(x, hist, name):
    if hist[name+"_n"] < 2:
        return "历史样本不足"
    low, high = hist[name+"_min"], hist[name+"_max"]
    if x > high + 1e-8:
        return f"高于历史上限 {(x-high)*100:.2f} 个百分点"
    if x < low - 1e-8:
        return f"低于历史下限 {(low-x)*100:.2f} 个百分点"
    return "位于历史区间"


def _margin_row(inputs, wacc, target, label, growth, history):
    row = dict(label=label, growth=growth, margin=None, margin_gap=None, price=None)
    fixed = inputs.model_copy(update={"revenue_growth_rates": [growth] * len(inputs.revenue_growth_rates)})

    def quote(margin):
        try:
            scenario = fixed.model_copy(update={"ebitda_margin": margin})
            return calculate_dcf(scenario, wacc_override=wacc).implied_price
        except ValueError:
            # At fixed growth the cash flows increase with margin. Below the
            # valid domain, terminal FCF or equity can be non-positive.
            return None

    low, high = 0.0, 1.0
    upper = quote(high)
    if upper is None or not math.isfinite(upper):
        return dict(row, status="此增速下无有效的正股权价值")
    if upper < target and not math.isclose(upper, target):
        return dict(row, status="利润率达 100% 仍不足")
    lower = quote(low)
    if lower is not None and lower > target and not math.isclose(lower, target):
        return dict(row, status="利润率为零时估值已高于设定价")
    if lower is not None and math.isclose(lower, upper, rel_tol=1e-12):
        return dict(row, status="价格不随利润率变化，无法唯一反推利润率")
    for _ in range(48):
        mid = (low + high) / 2
        value = quote(mid)
        if value is None or value < target:
            low = mid
        else:
            high = mid
    price = quote(high)
    if price is None or not math.isclose(price, target, rel_tol=1e-8, abs_tol=1e-8):
        return dict(row, status="有效现金流范围内无解")
    return dict(row, margin=high, margin_gap=high-inputs.ebitda_margin, price=price,
                status=_position(high, history, "margin"))


def analyze_reverse(artifact: dict, *, price: float | None = None, growth: float | None = None) -> dict:
    """Find constant growth/margin pairs at a fixed price. All rates are decimals."""
    if growth is not None and (not _finite(growth) or not _GROWTH[0] <= growth <= _GROWTH[1]):
        return _unavailable("请将自定义年营收增速设在 -50% 至 100% 之间。")
    if price is not None and (not _finite(price) or price <= 0):
        return _unavailable("假设价格必须为正数。")
    artifact = _obj(artifact)
    raw = _obj(_obj(artifact.get("inputs")).get("raw_data"))
    data = _obj(_obj(artifact.get("outputs")).get("structured"))
    market, vs = _obj(raw.get("market")), _obj(data.get("valuation_synthesis"))
    model, audit = _obj(data.get("financial_modeling")), _obj(data.get("numeric_audit"))
    code = parse_a_share(str(artifact.get("ticker") or ""))
    backtest = _obj(data.get("valuation_backtest"))
    if not code or parse_a_share(str(backtest.get("ticker") or "")) != code:
        backtest = {}
    if vs.get("financial_sector") or _financial(raw, market, backtest):
        return _unavailable("金融机构不适用本工具的企业自由现金流模型。可查阅原报告的行业估值。")
    if audit.get("withhold_valuation") or audit.get("artifact_status") in ("blocked", "withheld", "unpublishable"):
        return _unavailable("快照未通过估值数据核查，暂不使用其现金流假设。")
    # The equity builder also persists an exact copy of the DCF inputs.
    # Use one complete source, never combine two partial sets of assumptions.
    fallback = model.get("inputs") is None
    source = _obj(artifact.get("assumptions")).get("parameters") if fallback else model["inputs"]
    params = _obj(source)
    if not params:
        return _unavailable("该报告没有保存完整的 DCF 输入，无法还原现金流。")
    hist = _obj(data.get("historical_metrics"))
    if not code or any(
        obj.get("ticker") and parse_a_share(str(obj["ticker"])) != code
        for obj in (raw, market, vs, model, params, hist, _obj(data.get("thesis")))
    ):
        return _unavailable("报告与模型的数据所属公司不一致，请核对证券代码。")
    currency = _obj(data.get("currency"))
    quotes = [currency.get("quote_currency"), raw.get("quote_currency"), market.get("quote_currency"),
              market.get("currency"), vs.get("currency"), vs.get("quote_currency")]
    units = [*quotes, currency.get("reporting_currency"), raw.get("reporting_currency"),
             params.get("currency"), model.get("currency"), raw.get("financial_currency"), hist.get("currency")]
    if not any(quotes) or not (model.get("currency") or params.get("currency")):
        return _unavailable("缺少报价或 DCF 币种，无法确认人民币每股口径。")
    if any(str(unit).upper() != "CNY" for unit in units if unit):
        return _unavailable("报价、财报与 DCF 币种须统一为人民币，不能混用其他币种。")
    if (price is None and _finite(vs.get("current_price")) and _finite(market.get("current_price"))
            and not math.isclose(vs["current_price"], market["current_price"], abs_tol=.005)):
        return _unavailable("报告两处股价不一致，请核对行情或输入假设价格。")
    target = price if price is not None else vs.get("current_price")
    if target is None:
        target = market.get("current_price")
    if not _finite(target) or target <= 0:
        return _unavailable("没有有效的报告时股价，请输入正数作为假设价格。")
    wacc = model.get("wacc")
    if not _finite(wacc) or wacc <= 0:
        return _unavailable("未保存有效的加权平均资本成本，无法固定原报告折现率。")
    if not _finite(params.get("revenue_base")) or params["revenue_base"] <= 0:
        return _unavailable("缺少有效的正营收基数。")
    if any(not _finite(params.get(key)) for key in ("tax_rate", "da_pct_revenue")):
        return _unavailable("缺少税率或折旧摊销占营收比例，无法还原原报告现金流。")
    # Pydantic coerces booleans into 0/1 and permits +inf on a lower-bounded share count.
    fields = ("shares_outstanding", "net_debt", "ebitda_margin", "capex_pct_revenue", "nwc_pct_revenue",
              "terminal_growth_rate")
    rates = params.get("revenue_growth_rates")
    if (any(not _finite(params.get(k)) for k in fields)
            or (params.get("terminal_nwc_pct_revenue") is not None and not _finite(params["terminal_nwc_pct_revenue"]))
            or not isinstance(rates, list) or not all(_finite(g) for g in rates)):
        return _unavailable("DCF 参数须为有效数字，请核对股本、增长路径和现金流假设。")
    try:
        # Older snapshots only kept the resolved WACC. Unused CAPM fields
        # satisfy the input schema but never enter pricing (always overridden).
        inputs = DCFInputs.model_validate({**dict.fromkeys(_CAPM, 0), "currency": "CNY", **params})
    except ValueError:
        return _unavailable("DCF 参数缺失或超出模型范围，请检查增长路径、股本、净债务与现金流假设。")
    rates = inputs.revenue_growth_rates
    n = len(rates)
    if model.get("projection_years", n) != n or any(g <= -1 for g in rates):
        return _unavailable("预测年数与增速路径不符，或增长路径包含非正营收。")
    if wacc - inputs.terminal_growth_rate < MIN_GORDON_SPREAD:
        return _unavailable(f"折现率与永续增长率之差须至少为 {MIN_GORDON_SPREAD*100:g} 个百分点。")
    try:
        base = calculate_dcf(inputs, wacc_override=wacc)
        base_growth = math.expm1(math.fsum(math.log1p(g) for g in rates) / n)
    except (ValueError, OverflowError):
        return _unavailable("无法复算基准 DCF，请检查稳态自由现金流和股权价值是否为正。")
    if not math.isfinite(base.implied_price) or not math.isfinite(base_growth):
        return _unavailable("原报告的现金流计算超出数值范围。")
    history = _history(hist)
    notes = [
        f"将原报告 {n} 年营收路径换算为复合年增速。情景逐年等速，期末营收相同也可能有不同的现值。",
        "压力和较高增速情景分别在基准上减、加 3 个百分点，供观察假设变化的影响。",
        "固定原报告的折现率、永续增长率、税率和再投资比例。利润率指 EBITDA 占营收比例，求解范围为 0% 至 100%。",
        "历史区间分别取相邻财年营收同比和各年 EBITDA 利润率的最小至最大值，不能证明两项可同时维持。",
    ]
    if fallback:
        notes.append("模型未单独保存输入，已读取同一研报保存的原始 DCF 假设。")
    if data.get("valuation_withheld") or vs.get("valuation_withheld"):
        notes.append("原报告暂缓公布单点目标价。以下只反推指定价格的经营条件。")
    saved_price = model.get("implied_price")
    if _finite(saved_price) and not math.isclose(base.implied_price, saved_price, abs_tol=0.005):
        notes.append(f"按保存参数复算 DCF 为 {base.implied_price:.2f} 元，原快照为 {saved_price:.2f} 元。本页采用复算口径。")

    implied = None
    if base.projected_fcf[0] < 0 and target*inputs.shares_outstanding < -inputs.net_debt:
        # With negative explicit cash flows and a positive terminal value,
        # prices below net cash may admit two growth roots.
        message = "显式期现金流为负且设定市值低于净现金，增速可能有多解。"
    else:
        solved = solve_for_implied_growth(inputs, target, horizon_years=n, bracket=_GROWTH,
                                          wacc_override=wacc, tolerance=1e-12)
        if solved.get("converged") and math.isclose(solved["computed_price"], target, rel_tol=1e-8):
            implied = solved["implied_growth"]
            message = f"对应的年营收增速为 {implied:.2%}，{_position(implied, history, 'growth')}。"
        else:
            message = "在 -50% 至 100% 年增速范围内未求得有效解。"
    scenarios = [("基准", base_growth), ("较高增速", base_growth + .03), ("零增长", 0.0)]
    if base_growth - .03 > -1:
        scenarios.append(("压力", base_growth - .03))
    if history["growth_median"] is not None:
        scenarios.append(("历史中位", history["growth_median"]))
    if implied is not None:
        scenarios.append(("基准利润率", implied))
    if growth is not None:
        scenarios.append(("自定义", growth))
    labels = {}
    for name, rate in scenarios:
        labels.setdefault(round(rate, 10), []).append(name)
    rows = [_margin_row(inputs, wacc, target, " / ".join(labels[g]), g, history) for g in sorted(labels)]
    selected = growth if growth is not None else history["growth_median"]
    if selected is None:
        selected = base_growth
    focus = min(rows, key=lambda row: abs(row["growth"]-selected))
    summary = f"维持基准 EBITDA 利润率 {inputs.ebitda_margin:.2%}，{message}"
    summary += f"若年营收增速为 {selected:.2%}，"
    if focus["margin"] is None:
        summary += focus["status"] + "。"
    else:
        summary += f"需利润率 {focus['margin']:.2%}，较基准 {focus['margin_gap']*100:+.2f} 个百分点。"
    checks = []
    if focus["margin"] is not None:
        checks += [
            f"下一完整预测年度核对同口径营收。按 {selected:.2%} 增长，对应 {inputs.revenue_base*(1+selected)/1e8:,.2f} 亿元。",
            f"用同期 EBITDA 除以营收，与 {focus['margin']:.2%} 的利润率要求比较。单年达标不能验证整段预测。",
        ]
    checks.append(f"核对资本开支占营收比例是否仍接近 {inputs.capex_pct_revenue:.2%}。若再投资强度变化，应更新模型。")
    return dict(available=True, reason="", price=target, price_source="报告时股价" if price is None else "假设价格",
                horizon=n, wacc=wacc, terminal_growth=inputs.terminal_growth_rate, base_growth=base_growth,
                base_margin=inputs.ebitda_margin, implied_growth=implied, history=history, frontier=rows,
                summary=summary, checks=checks, notes=notes)
