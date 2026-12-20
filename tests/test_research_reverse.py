"""Offline synthetic scenarios for the saved-report reverse DCF."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from finrobot.engine.compute.operators.dcf import calculate_dcf
from finrobot.engine.models.financial import DCFInputs, HistoricalMetrics
from frontend.research_reverse import analyze_reverse


def make_reverse_artifact():
    """Extend the existing fictional export fixture. No external quotes."""
    artifact = json.loads((Path(__file__).parent / "fixtures" / "export.json").read_text("utf-8"))
    s = artifact["outputs"]["structured"]
    dcf = s["financial_modeling"]
    params = DCFInputs.model_validate({
        **dcf["inputs"], "risk_free_rate": .02, "equity_risk_premium": .05,
        "beta": 1.4, "cost_of_debt": .045, "debt_ratio": 0,
    })
    dcf.update(calculate_dcf(params, wacc_override=dcf["wacc"]).model_dump(mode="json"))
    revenues = [value * 1e8 for value in (366, 396, 430, 464, 500)]
    margins = [.235, .249, .241, .258, .262]
    s["historical_metrics"] = HistoricalMetrics(
        ticker=artifact["ticker"], currency="CNY", data_source="eastmoney",
        years=list(range(2021, 2026)), revenue=revenues, ebitda_margin=margins,
        revenue_growth_yoy=[None] + [b/a-1 for a, b in zip(revenues, revenues[1:])],
        cagr_revenue=(revenues[-1]/revenues[0])**.25-1,
        ebitda=[r*m for r, m in zip(revenues, margins)],
        cogs=[None]*5, gross_profit=[None]*5, gross_margin=[None]*5,
        sga=[0]*5, sga_ratio=[None]*5, operating_income=[0]*5, operating_margin=[None]*5,
        net_income=[0]*5, eps=[None]*5, pe_ratio=[None]*5,
        missing_amounts=[["net_income", "operating_income", "sga"] for _ in revenues],
    ).model_dump(mode="json")
    return artifact


class ReverseTest(unittest.TestCase):
    def setUp(self):
        self.art = make_reverse_artifact()
        self.s = self.art["outputs"]["structured"]
        self.model = self.s["financial_modeling"]
        self.market = self.art["inputs"]["raw_data"]["market"]

    def test_every_frontier_pair_reprices_to_selected_price_without_mutation(self):
        old = deepcopy(self.art)
        result = analyze_reverse(self.art, price=190, growth=.042)
        self.assertEqual(self.art, old)
        self.assertTrue(result["available"])
        self.assertEqual(result["price_source"], "假设价格")
        self.assertIn("4.20%", result["summary"])
        self.assertIn("521.00", result["checks"][0])
        self.assertEqual(result["history"]["margin_n"], 5)
        self.assertEqual(result["history"]["growth_n"], 4)
        self.assertAlmostEqual(result["base_growth"], (1.10*1.091*1.083)**(1/3)-1)
        self.assertGreater(result["implied_growth"], result["base_growth"])
        rows = result["frontier"]
        self.assertTrue(all(a["margin"] > b["margin"] for a,b in zip(rows, rows[1:])))
        for label in ("基准", "历史中位", "压力", "自定义", "基准利润率"):
            self.assertTrue(any(label in r["label"] for r in rows))
        for row in rows:
            params = DCFInputs.model_validate({**self.model["inputs"],
                "revenue_growth_rates": [row["growth"]]*result["horizon"], "ebitda_margin": row["margin"]})
            value = calculate_dcf(params, wacc_override=self.model["wacc"])
            self.assertAlmostEqual(value.implied_price, 190, places=6)
            self.assertAlmostEqual(row["margin_gap"], row["margin"]-result["base_margin"])
        self.assertTrue(any("高于历史上限" in row["status"] for row in rows))
        json.dumps(result, allow_nan=False)

    def test_original_quote_fixed_wacc_and_growth_round_trip(self):
        self.model["inputs"]["revenue_growth_rates"] = [.08] * 4
        self.model["projection_years"] = 4
        self.model["wacc"] = .13
        expected = calculate_dcf(DCFInputs.model_validate(self.model["inputs"]), wacc_override=.13)
        for dest in (self.market, self.s["valuation_synthesis"]):
            dest["current_price"] = expected.implied_price
        result = analyze_reverse(self.art)
        self.assertEqual(result["price_source"], "报告时股价")
        self.assertAlmostEqual(result["implied_growth"], .08, places=9)
        self.assertEqual(result["horizon"], 4)
        rows = [r for r in result["frontier"] if abs(r["growth"]-.08)<1e-8]
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["margin"], .30)

    def test_history_excludes_gaps_and_missing_entries(self):
        self.s["historical_metrics"] = {
            "years": [2021, 2023, 2024, 2025], "revenue": [100, 121, 133.1, 0],
            "ebitda_margin": [None, .21, .22, 0], "missing_amounts": [[], [], [], ["ebitda"]],
        }
        result = analyze_reverse(self.art)
        self.assertEqual(result["history"]["growth_n"], 1)
        self.assertAlmostEqual(result["history"]["growth_median"], .1)
        self.assertEqual(result["history"]["margin_min"], .21)
        self.assertIn("历史样本不足", result["summary"])

    def test_old_report_without_history_or_capm_uses_resolved_wacc(self):
        del self.s["historical_metrics"]
        del self.model["inputs"]["risk_free_rate"]
        del self.s["valuation_synthesis"]["current_price"]
        result = analyze_reverse(self.art)
        self.assertTrue(result["available"])
        self.assertEqual(result["price"], self.market["current_price"])
        self.assertIsNone(result["history"]["margin_max"])
        self.assertTrue(all(r["status"] == "历史样本不足" for r in result["frontier"]))

    def test_unreachable_target_does_not_fabricate_frontier(self):
        result = analyze_reverse(self.art, price=1e7)
        self.assertIsNone(result["implied_growth"])
        self.assertTrue(all(r["margin"] is None and r["price"] is None for r in result["frontier"]))
        self.assertIn("未求得", result["summary"])

    def test_nonpositive_cashflows_and_invalid_discount_spread(self):
        self.model["wacc"] = .022
        self.assertIn("折现率", analyze_reverse(self.art)["reason"])
        self.model["wacc"] = .09
        self.model["inputs"]["ebitda_margin"] = 0
        self.assertIn("现金流", analyze_reverse(self.art)["reason"])

    def test_invalid_fields_and_foreign_currency(self):
        self.assertFalse(analyze_reverse({})["available"])
        self.s["currency"]["quote_currency"] = "USD"
        self.assertIn("币种", analyze_reverse(self.art)["reason"])
        self.s["currency"]["quote_currency"] = "CNY"
        self.model["inputs"].pop("shares_outstanding")
        self.assertIn("参数", analyze_reverse(self.art)["reason"])

    def test_financials_and_blocked_audit(self):
        for industry in ("银行Ⅱ", "保险", "证券"):
            self.market["industry"] = industry
            self.assertIn("金融机构", analyze_reverse(self.art)["reason"])
        self.market["industry"] = "软件"
        self.s["numeric_audit"] = {"withhold_valuation": True}
        self.assertIn("核查", analyze_reverse(self.art)["reason"])

    def test_cross_ticker_is_not_comparable(self):
        self.s["historical_metrics"]["ticker"] = "000123.SZ"
        self.assertFalse(analyze_reverse(self.art)["available"])

    def test_canonical_broker_and_legacy_financial_boards_are_blocked(self):
        raw = self.art["inputs"]["raw_data"]
        self.market.update(industry="Financial - Capital Markets", sector="Financial Services")
        self.assertFalse(analyze_reverse(self.art)["available"])
        self.market.pop("industry")
        raw["raw_board_name"] = "证券Ⅱ"
        self.assertFalse(analyze_reverse(self.art)["available"])
        raw.pop("raw_board_name")
        for name in ("招商银行股份有限公司", "中国太平洋保险（集团）股份有限公司", "中信证券"):
            raw["company_name"] = name
            self.assertFalse(analyze_reverse(self.art)["available"])
        raw["company_name"] = "模拟软件公司"
        for industry in ("银行IT服务", "证券软件", "保险软件服务", "白酒Ⅱ"):
            self.market["industry"] = industry
            self.assertTrue(analyze_reverse(self.art)["available"])

    def test_financial_classification_from_matching_backtest(self):
        self.market.pop("industry", None)
        self.art["inputs"]["raw_data"]["company_name"] = "示例集团"
        for field in ({"industry_kind": "securities"}, {"board_name": "保险Ⅱ"}, {"industry_kind": "bank"}):
            self.s["valuation_backtest"] = {"ticker": "600519.SS", **field}
            self.assertIn("金融机构", analyze_reverse(self.art)["reason"])
            self.s["valuation_backtest"]["ticker"] = "000123.SZ"
            self.assertTrue(analyze_reverse(self.art)["available"])

    def test_saved_assumptions_can_replace_missing_but_not_partial_inputs(self):
        original = analyze_reverse(self.art)
        self.art["assumptions"] = {"parameters": self.model.pop("inputs")}
        result = analyze_reverse(self.art)
        self.assertTrue(result["available"])
        self.assertEqual(result["frontier"], original["frontier"])
        self.assertIn("原始 DCF 假设", "".join(result["notes"]))
        self.model["inputs"] = {"currency": "CNY"}
        self.assertFalse(analyze_reverse(self.art)["available"])
        self.model.pop("inputs")
        self.art["assumptions"]["parameters"]["currency"] = "USD"
        self.assertFalse(analyze_reverse(self.art)["available"])

    def test_market_and_valuation_cannot_come_from_another_listing(self):
        for block in (self.market, self.s["valuation_synthesis"]):
            for ticker in ("000858.SZ", "600519.SZ"):
                block["ticker"] = ticker
                self.assertFalse(analyze_reverse(self.art)["available"])
            block["ticker"] = "600519.SS"
        self.assertTrue(analyze_reverse(self.art)["available"])
        self.market["current_price"] += 100
        self.assertIn("股价不一致", analyze_reverse(self.art)["reason"])
        self.assertTrue(analyze_reverse(self.art, price=110)["available"])

    def test_inconsistent_currency_or_nonnumeric_inputs(self):
        for obj, key in ((self.market, "quote_currency"), (self.s["valuation_synthesis"], "currency"),
                         (self.s["historical_metrics"], "currency"),
                         (self.art["inputs"]["raw_data"], "financial_currency")):
            previous = obj.get(key)
            obj[key] = "USD"
            self.assertIn("币种", analyze_reverse(self.art)["reason"])
            obj[key] = previous
        for key, value in (("shares_outstanding", float("inf")), ("shares_outstanding", True),
                           ("ebitda_margin", True), ("revenue_growth_rates", [.03, True, .05]),
                           ("revenue_base", 10**312)):
            with self.subTest(key=key, value=value):
                test = deepcopy(self.art)
                test["outputs"]["structured"]["financial_modeling"]["inputs"][key] = value
                self.assertFalse(analyze_reverse(test)["available"])

    def test_constant_price_cannot_identify_a_unique_margin(self):
        inputs = self.model["inputs"]
        inputs.update(tax_rate=1, nwc_pct_revenue=-.05, revenue_growth_rates=[.1]*3)
        params = DCFInputs.model_validate(inputs)
        price = calculate_dcf(params, wacc_override=.09).implied_price
        for margin in (0, .5, 1):
            changed = params.model_copy(update={"ebitda_margin": margin})
            self.assertAlmostEqual(calculate_dcf(changed, wacc_override=.09).implied_price, price)
        result = analyze_reverse(self.art, price=price, growth=.1)
        self.assertIn("无法唯一反推", result["summary"])
        self.assertTrue(all(row["margin"] is None for row in result["frontier"]))

    def test_withheld_point_is_never_used_as_quote(self):
        self.s["valuation_withheld"] = True
        self.s["thesis"]["price_target"] = None
        result = analyze_reverse(self.art)
        self.assertEqual(result["price"], self.market["current_price"])
        self.assertIn("暂缓", "".join(result["notes"]))

    def test_cash_rich_company_cannot_force_a_negative_margin(self):
        self.model["inputs"]["net_debt"] = -1e12
        result = analyze_reverse(self.art, price=1)
        self.assertIsNone(result["implied_growth"])
        self.assertTrue(all(row["margin"] is None for row in result["frontier"]))

    def test_quote_absence_can_use_manual_price(self):
        self.s["valuation_synthesis"].pop("current_price")
        self.market.pop("current_price")
        self.assertFalse(analyze_reverse(self.art)["available"])
        self.assertTrue(analyze_reverse(self.art, price=112)["available"])
        for option in (dict(price=0),dict(price=float("inf")),dict(growth=float("nan")),
                       dict(growth=2),dict(growth=-3),dict(growth=True)):
            self.assertFalse(analyze_reverse(self.art, **option)["available"])


if __name__ == "__main__":
    unittest.main()
