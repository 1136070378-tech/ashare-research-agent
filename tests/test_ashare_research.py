"""Offline regressions. No live quotes, model calls or persistent stores."""
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from finrobot.engine.compute.coordinators.extractor import extract_financial_data
from finrobot.engine.compute.coordinators.historical_extractor import _build_from_yearly
from finrobot.engine.compute.operators.dcf import calculate_dcf, calculate_sensitivity
from finrobot.engine.compute.operators.dcf_seed import seed_dcf_inputs
from finrobot.engine.compute.operators.ddm_seed import seed_ddm_inputs
from finrobot.engine.compute.operators.market_assumptions import resolve_rates
from finrobot.engine.compute.operators.multiples import calculate_multiples, calculate_peer_statistics
from finrobot.engine.compute.operators.valuation_aggregator import _dcf_band
from finrobot.engine.compute.operators.xbrl_aligned_comps import build_xbrl_aligned_company
from finrobot.engine.data.interface import DataResult, ProviderError
from finrobot.engine.data.normalize.financials import normalize_financials
from finrobot.engine.data.normalize.price import normalize_price
from finrobot.engine.data.providers.eastmoney_provider import EastMoneyProvider
from finrobot.engine.data.types import DataType
from finrobot.engine.data.validator import cross_validate, key_field_divergences
from finrobot.engine.models.financial import PeerComps
from finrobot.engine.pipelines._helpers import build_sensitivity_ranges
from finrobot.engine.pipelines.equity_research import _execute_financial_modeling
from finrobot.engine.pipelines.validators import validate_peer_comps
from finrobot.engine.primitives.industry import is_bank, is_balance_sheet_financial
from frontend.local_web import install_local_web


def result(data, ticker="300750.SZ", kind=DataType.FINANCIALS):
    return DataResult(data=data, ticker=ticker, data_type=kind, provider="eastmoney",
                      timestamp=datetime.now(timezone.utc))


def financials(name="测试制造", ticker="300750.SZ", industry="电池"):
    norm = normalize_financials(result({
        "company_name": name, "industry": industry, "date": "2025-12-31",
        "period_basis": "annual", "financial_currency": "CNY", "quote_currency": "CNY",
        "revenue": 4237, "net_income": 722, "operating_income": 895, "ebitda": 1120,
        "depreciation_amortization": 225, "market_cap": 9300, "shares_outstanding": 100,
        "total_debt": 1168, "total_cash": 3335, "income_tax_expense": 127,
        "book_value_per_share": 70, "quote_date": "2026-04-02", "pb_ratio": 1.7, "pe_ratio": 10.62, "return_on_equity": .12,
    }, ticker))
    price = normalize_price(result({"current_price": 93, "quote_currency": "CNY"}, ticker, DataType.PRICE))
    return norm, extract_financial_data(norm, price)


def history(ticker):
    rows = [result({"date": f"{2021+i}-12-31", "revenue": r, "operating_income": r*.2,
                    "ebitda": r*.25, "capital_expenditure": r*.08, "depreciation_amortization": r*.05,
                    "net_income": r*.15, "operating_cash_flow": r*.27}, ticker)
            for i, r in enumerate([1304, 3286, 4009, 3620, 4237])]
    return _build_from_yearly(ticker, rows, 5, None, currency="CNY", data_source="eastmoney")


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    def test_labels(self):
        for label in ("国有大型银行", "股份制银行", "城商行", "银行", "Banks - Regional"):
            self.assertTrue(is_bank(label))
        self.assertTrue(is_balance_sheet_financial("保险"))
        for label in ("保险经纪", "银行软件", "证券", "电池", None):
            self.assertFalse(is_balance_sheet_financial(label))

    async def test_bank_branch_without_dividends(self):
        norm, fd = financials("平安银行", "000001.SZ", None)
        self.assertTrue(is_bank(fd.market.industry))
        self.assertEqual(fd.market.quote_date, "2026-04-02")
        self.assertEqual((fd.market.quote_pe_ttm, fd.market.quote_pb_mrq), (10.62, 1.7))
        self.assertIsNone(fd.valuation.enterprise_value)
        company = await build_xbrl_aligned_company(ticker=fd.ticker, financial_data=fd, xbrl_data=None)
        self.assertTrue(company.financial_sector)
        self.assertIsNone(calculate_multiples(company).ev_ebitda)
        peers = [company.model_copy(update={"ticker": f"00000{i}.SZ"}) for i in range(2,5)]
        comps = calculate_peer_statistics(PeerComps(target=company, peers=peers, peer_justification="同行"))
        self.assertTrue(validate_peer_comps(comps).passed)
        h = history(fd.ticker)
        with self.assertRaises(ValueError):
            seed_dcf_inputs(fd, h)
        deps = SimpleNamespace(settings=SimpleNamespace(), data_layer=SimpleNamespace(
            fetch_canonical=AsyncMock(return_value=norm), fetch=AsyncMock(return_value=result({}))))
        ctx = {"data_collection": fd, "historical_metrics": h, "peer_analysis": comps}
        out = await _execute_financial_modeling(None, deps, "", ctx, fd.ticker)
        self.assertIsNone(out.structured)
        synthesis = ctx["valuation_synthesis"]
        self.assertTrue(synthesis.financial_sector)
        self.assertNotIn("dcf", [m.name for m in synthesis.methods])
        ddm = seed_ddm_inputs(fd, norm.model_copy(update={"dividend_per_share": 1.0}))
        self.assertIn("人民币", ddm.assumption_provenance["risk_free_rate"])

    async def test_custom_scenario_in_pipeline(self):
        from finrobot.research_options import ValuationScenario

        _, fd = financials()
        ctx = {"data_collection": fd, "historical_metrics": history(fd.ticker)}
        deps = SimpleNamespace(settings=SimpleNamespace(), data_layer=SimpleNamespace())
        out = await _execute_financial_modeling(
            None, deps, "", ctx, fd.ticker, valuation_scenario=ValuationScenario(risk_free_rate=.026)
        )
        self.assertEqual(out.structured.inputs.risk_free_rate, .026)
        self.assertTrue(out.structured.sensitivity_table["implied_prices"])
        synthesis = ctx["valuation_synthesis"]
        method, = synthesis.methods
        self.assertEqual(method.name, "dcf")
        self.assertLess(method.low, method.high)
        self.assertEqual((synthesis.target_low, synthesis.target_high), (method.low, method.high))

    async def test_annual_history_and_missing_amounts(self):
        from frontend.comparison import live

        provider = EastMoneyProvider()
        async def statement(info, key, **kwargs):
            return [{"REPORT_DATE": "2025-12-31", **{
                "GINCOME": {"TOTAL_OPERATE_INCOME": 100, "PARENT_NETPROFIT": 13},
                "GBALANCE": {"TOTAL_PARENT_EQUITY": 85},
                "GCASHFLOW": {"NETCASH_OPERATE": 0},
            }[key]}]
        provider._statement = statement
        provider._main_indicators = AsyncMock(return_value=[
            {"REPORT_DATE": "2025-12-31", "ROEJQ": 12, "XSMLL": 37}])
        provider._valuation = AsyncMock(return_value={"trade_date": "2026-01-07", "pb_ratio": 2})
        data = (await provider.fetch("300750", DataType.FINANCIALS, years=5)).data
        years, quote, date, _ = live(data)
        self.assertEqual((date, quote["pb_ratio"]), ("2026-01-07", 2))
        self.assertEqual(years["2025"]["net_income"], 13)
        self.assertEqual(years["2025"]["gross_margin"], .37)
        rows = [result(row) for row in data["yearly_data"]]
        h = _build_from_yearly("300750.SZ", rows, 5, None, currency="CNY", data_source="eastmoney")
        self.assertEqual(h.return_on_equity, [.12])
        self.assertNotIn("operating_cash_flow", h.missing_amounts[0])
        self.assertIn("capital_expenditure", h.missing_amounts[0])

    def test_dcf(self):
        _, fd = financials()
        h = history(fd.ticker)
        d = seed_dcf_inputs(fd, h)
        self.assertAlmostEqual(d.revenue_growth_rates[0], 4237/3620-1)
        self.assertIn("中位数", d.assumption_provenance["revenue_growth_rates"])
        self.assertAlmostEqual(seed_dcf_inputs(fd,h,forward_growth=[.11]).revenue_growth_rates[0], .11)
        base = calculate_dcf(d)
        self.assertEqual(_dcf_band(base)[:2], (base.implied_price, base.implied_price))
        rates, growth = build_sensitivity_ranges(base.wacc, d.terminal_growth_rate)
        grid = calculate_sensitivity(d, rates, growth)
        low, high, source = _dcf_band(base.model_copy(update={"sensitivity_table":grid}))
        self.assertLess(low, base.implied_price)
        self.assertGreater(high, base.implied_price)
        self.assertIn(low, sum(grid["implied_prices"], []))
        self.assertIn(high, sum(grid["implied_prices"], []))
        self.assertNotIn("placeholder", source)

    def test_rate_precedence(self):
        defaults = (.043,.0423,.03)
        self.assertEqual(resolve_rates(False,(None,)*3,defaults)[:3], defaults)
        self.assertEqual(resolve_rates(True,(None,)*3,defaults)[:3], (.02,.055,.02))
        self.assertEqual(resolve_rates(True,(.028,None,None),defaults)[0], .028)
        from finrobot.research_options import ResearchRequirements

        requirements = ResearchRequirements(valuation={"risk_free_rate":.028})
        self.assertFalse(requirements.needs_analysis)
        self.assertEqual(requirements.valuation.model_dump(exclude_none=True), {"risk_free_rate":.028})
        with self.assertRaises(ValueError):
            ResearchRequirements(valuation={"terminal_growth_rate":.2})

    async def test_matching_annual_statements(self):
        provider = EastMoneyProvider()
        async def statement(info, key):
            return [{"GINCOME":{"REPORT_DATE":"2025-12-31","TOTAL_OPERATE_INCOME":100},
                     "GBALANCE":{"REPORT_DATE":"2024-12-31","MONETARYFUNDS":30},
                     "GCASHFLOW":{"REPORT_DATE":"2025-12-31","NETCASH_OPERATE":25}}[key]]
        provider._statement = statement
        provider._main_indicators = AsyncMock(return_value=[])
        provider._valuation = AsyncMock(return_value={"company_name":"工商银行","pe_ratio":4})
        row = await provider.fetch("601398", DataType.FINANCIALS)
        self.assertTrue(is_bank(row.data["industry"]))
        self.assertIsNone(row.data["total_cash"])
        self.assertEqual(row.data["operating_cash_flow"],25)
        self.assertIsNone(normalize_financials(row).pe_ttm_lag_quarters)
        self.assertTrue(any("没有与利润表匹配" in w for w in row.warnings))
        second = result({"revenue":300, "period_basis":"ttm"})
        self.assertFalse(key_field_divergences(row,second))
        self.assertTrue(any("未交叉比较" in w for w in cross_validate(row,second)))
        second.data.update(period_basis="annual",date="2025-12-31")
        self.assertIn("revenue",key_field_divergences(row,second))


class LocalComparisonTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.state.artifact_store = AsyncMock()
        self.store = app.state.artifact_store
        install_local_web(app)
        self.client = TestClient(app)

    def request(self, *symbols):
        return self.client.post("/api/local/compare",json={"stocks":[
            {"ticker":s} if isinstance(s,str) else s for s in symbols]})

    def test_pages_and_limits(self):
        for path in ("/workspace","/workspace/report","/workspace/report?view=full",
                     "/workspace-assets/report-insights.js","/workspace-assets/compare.js"):
            self.assertEqual(self.client.get(path).status_code,200)
        entry = self.client.get("/workspace/report?id=example").text
        self.assertEqual(entry, self.client.get("/workspace/report?id=example&view=full").text)
        self.assertIn('data-workspace-report', entry)
        self.assertNotIn("reader.js", entry)
        self.assertEqual(self.request("600519").status_code,422)
        self.assertEqual(self.request("600519","SH600519").status_code,400)
        self.assertEqual(self.request("000001","foo").status_code,400)
        self.assertEqual(self.request(*["000001"]*6).status_code,422)

    def test_online_comparison(self):
        async def fetch(ticker,*args,**kwargs):
            if ticker.startswith("000001"):
                raise ProviderError("mock failure")
            return result({"valuation_snapshot":{"industry":"制造业"},"yearly_data":[
                {"date":"2024-12-31","revenue":100,"net_income":-1,"financial_currency":"CNY"},
                {"date":"2025-12-31","revenue":120,"net_income":3,"financial_currency":"CNY"}]})
        with patch.object(EastMoneyProvider,"fetch",AsyncMock(side_effect=fetch)):
            r=self.request("300750","600519","000001").json()
        self.assertEqual(r["years"],["2025","2024"])
        self.assertIn("error",r["rows"][2])
        self.assertAlmostEqual(r["rows"][0]["years"]["2025"]["revenue_growth"],.2)
        self.assertIsNone(r["rows"][0]["years"]["2025"]["net_income_growth"])

    def test_offline_snapshots(self):
        def saved(key):
            return SimpleNamespace(type="equity_research",ticker=key,
                inputs=SimpleNamespace(raw_data={"company_name":"测试银行"}),
                meta=SimpleNamespace(created_at="2026-01-01"),
                outputs=SimpleNamespace(structured={"historical_metrics":{
                    "data_source":"eastmoney","currency":"CNY","years":[2024 if key.startswith("0") else 2023,2025],
                    "revenue":[11,15],"operating_cash_flow":[1,3]}}))
        self.store.get.side_effect=saved
        with patch("frontend.comparison.EastMoneyProvider",side_effect=AssertionError):
            r=self.request({"ticker":"000001","artifact":"000001.SZ"},{"ticker":"601398","artifact":"601398.SS"}).json()
        self.assertEqual(r["years"],["2025"])
        self.assertIsNone(r["rows"][0]["years"]["2025"]["operating_cash_flow"])
        self.assertIsNone(r["rows"][1]["years"]["2025"]["revenue_growth"])
