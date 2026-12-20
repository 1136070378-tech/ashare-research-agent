"""Two independent, fictional as-of snapshots. No live data or model required."""
from copy import deepcopy
import json
from unittest import TestCase

from frontend.research_review import analyze_review


def demo_reports():
    """Synthetic inputs for demonstrating review, not a historical market record."""
    def snapshot(key, created, end, revenue, eps, price, projected, consensus):
        return {
            "id": key, "type": "equity_research", "ticker": "600519.SS",
            "meta": {"created_at": created + "T08:00:00Z", "language": "zh"},
            "inputs": {
                "data_source": "eastmoney", "data_fetched_at": created + "T07:30:00Z",
                "raw_data": {
                    "company_name": "模拟公司（复盘演示，数据虚构）",
                    "ticker": "600519.SS", "quote_currency": "CNY", "reporting_currency": "CNY",
                    "provenance": {"provider": "eastmoney", "period_basis": "annual"},
                    "fiscal_period_end": f"{end}-12-31", "income": {"revenue": revenue},
                    "revenue_basis": "营业总收入",
                    "market": {"current_price": price, "quote_date": created, "adjustment_basis": "raw"},
                },
            },
            "outputs": {"structured": {
                "historical_metrics": {
                    "ticker": "600519.SS", "data_source": "eastmoney", "currency": "CNY",
                    "years": [end], "revenue": [revenue], "eps": [eps], "eps_data_available": True,
                },
                "financial_modeling": {"currency": "CNY", "projected_revenue": projected,
                                       "inputs": {"revenue_base": revenue}},
                "a_share_eps_consensus": {"as_of": created, "eps_basis": "基本每股收益", "estimates": [
                    {"year": end + 1, "eps": consensus, "institution_count": 8},
                ]},
                "thesis": {"price_target": 130},
                "valuation_synthesis": {"current_price": price, "methods": [
                    {"name": "dcf", "mid": 140}, {"name": "comps_pe", "mid": 110},
                ]},
            }},
        }

    return (snapshot("review_demo_old", "2024-06-04", 2023, 10_000_000_000, 5, 100,
                     [12_000_000_000, 13_000_000_000], 6),
            snapshot("review_demo_new", "2025-06-04", 2024, 11_500_000_000, 5.25, 120,
                     [12_800_000_000], 5.6))


def _annual(**kwargs):
    return {"metric": "revenue", "year": 2024, "basis": "营业总收入", "value": 11_500_000_000,
            "source": "模拟年报第 8 页", "disclosed_at": "2025-04-10", **kwargs}


class ReviewTests(TestCase):
    def setUp(self):
        self.old, self.new = demo_reports()
        self.s = self.old["outputs"]["structured"]
        self.h = self.new["outputs"]["structured"]["historical_metrics"]
        self.market = self.new["inputs"]["raw_data"]["market"]

    def review(self, **kwargs):
        return analyze_review(self.old, later=self.new, **kwargs)

    def test_two_snapshots_preserve_vintage_and_compare_separate_methods(self):
        self.new["ticker"] = "600519.SH"
        before = deepcopy((self.old, self.new))
        output = self.review()
        self.assertEqual(before, (self.old, self.new))
        self.assertEqual(output["summary"], dict(total=6, matched=5, pending=1,
                                                 missing=0, provisional=0, better=3, comparable=5))
        rev, future, eps, headline, dcf, pe = output["rows"]
        self.assertEqual(rev["basis"], "营业总收入")
        self.assertEqual(rev["error"], 500_000_000)
        self.assertAlmostEqual(rev["error_pct"], 100 / 23)
        self.assertAlmostEqual(rev["baseline_error_pct"], 300 / 23)
        self.assertEqual(rev["actual_date_kind"], "快照可见日")
        self.assertEqual(future["status"], "未到期")
        self.assertIsNone(future["actual"])
        self.assertIsNone(future["baseline"])
        self.assertIn("机构", eps["source"])
        self.assertNotIn("同花顺", eps["source"])  # No vendor was recorded in this snapshot.
        self.assertEqual(eps["forecast"], 6)
        self.assertFalse(eps["better"])
        self.assertEqual([r["error"] for r in (headline, dcf, pe)], [10, 20, -10])
        self.assertEqual(len({r["source"] for r in (headline, dcf, pe)}), 3)
        self.assertIn("预计同比", rev["explanation"])
        self.assertTrue(all(row["evidence"] for row in output["rows"]))
        json.dumps(output, allow_nan=False)

    def test_date_only_and_china_midnight_deadline(self):
        self.old["meta"]["created_at"] = "2024-06-03T17:30:00Z"
        self.assertEqual(self.review()["as_of"], "2024-06-04")
        self.old["meta"]["created_at"] = "2024-02-29"
        self.old["inputs"]["data_fetched_at"] = "2024-02-29"
        price = next(r for r in self.review()["rows"] if r["metric"] == "price")
        self.assertEqual(price["due_date"], "2025-02-28")
        self.assertIsNone(price["actual"])

    def test_rejects_non_later_future_or_different_security(self):
        for key, value in (("ticker", "000858.SZ"), ("created_at", "2024-06-04"),
                           ("created_at", "2099-05-04"), ("created_at", "bad")):
            new = deepcopy(self.new)
            (new if key == "ticker" else new["meta"])[key] = value
            result = analyze_review(self.old, later=new)
            self.assertEqual(result["rows"], [])
            self.assertTrue(result["warnings"])
        self.assertEqual(analyze_review({})["summary"]["total"], 0)

    def test_exchange_is_part_of_identity_even_when_code_matches(self):
        for code, suffix in (("000858", "SZ"), ("688001", "SS"), ("920001", "BJ")):
            with self.subTest(code=code):
                old, new = demo_reports()
                for report in (old, new):
                    report["ticker"] = code
                    report["inputs"]["raw_data"]["ticker"] = suffix + code
                    report["outputs"]["structured"]["historical_metrics"]["ticker"] = f"{code}.{suffix}"
                self.assertEqual(analyze_review(old, later=new)["summary"]["matched"], 5)
                other = f"{code}.{'SZ' if suffix == 'SS' else 'SS'}"
                new["ticker"] = other
                self.assertEqual(analyze_review(old, later=new)["rows"], [])
                self.assertEqual(analyze_review(old, actuals=[_annual(ticker=other)])["summary"]["matched"], 0)
        self.s["a_share_eps_consensus"]["ticker"] = "000858.SZ"
        self.assertEqual(self.review()["rows"], [])

    def test_same_day_forecasts_must_be_available_when_report_was_issued(self):
        for stamp in ("2024-06-04T09:00:00Z", "bad"):
            self.s["a_share_eps_consensus"]["fetched_at"] = stamp
            self.s["financial_modeling"]["inputs"]["inputs_fetched_at"] = stamp
            self.assertEqual({r["metric"] for r in self.review()["rows"]}, {"price"})
        self.old["inputs"]["raw_data"]["timestamp"] = "2024-06-04T16:01:00+08:00"
        self.assertEqual(self.review()["rows"], [])

    def test_intraday_prices_are_not_closes_in_either_snapshot_or_manual_rows(self):
        self.old["meta"]["created_at"] = "2024-06-04T04:00:00Z"
        self.old["inputs"]["data_fetched_at"] = "2024-06-04"
        self.new["meta"]["created_at"] = "2025-06-04T06:30:00Z"
        self.new["inputs"]["data_fetched_at"] = "2025-06-04T06:10:00Z"
        quotes = [_annual(metric="price", year=y, basis="不复权收盘价", value=price,
                          trade_date=f"{y}-06-04", disclosed_at=f"{y}-06-04")
                  for y, price in ((2024, 100), (2025, 120))]
        row = self.review(actuals=quotes)["rows"][3]
        self.assertIsNone(row["baseline"])
        self.assertIsNone(row["actual"])
        self.new["meta"]["created_at"] = "2025-06-04T15:30:00+08:00"
        self.assertIsNone(self.review()["rows"][3]["actual"])
        self.assertEqual(self.review(actuals=quotes)["rows"][3]["actual"], 120)

    def test_later_same_day_filings_cannot_be_scored_or_used_as_a_baseline(self):
        self.h["notice_dates"] = ["2025-06-04T17:00:00+08:00"]
        self.s.pop("historical_metrics")
        self.old["inputs"]["raw_data"].pop("income")
        row = self.review(actuals=[_annual(disclosed_at="2025-06-04T09:00:00Z"),
                                   _annual(year=2023, disclosed_at="2024-06-04T09:00:00Z")])["rows"][0]
        self.assertIsNone(row["actual"])
        self.assertIsNone(row["baseline"])

    def test_conflicting_currency_annotations_do_not_mask_a_foreign_currency(self):
        self.s["currency"] = {"quote_currency": "CNY", "reporting_currency": "CNY"}
        self.old["inputs"]["raw_data"].update(quote_currency="USD", reporting_currency="USD")
        self.assertEqual({r["metric"] for r in self.review()["rows"]}, {"eps"})

    def test_manual_report_requires_exact_scope_source_and_availability(self):
        dropped = [_annual(ticker="000001.SZ"), _annual(disclosed_at="2024-10-15"),
                   _annual(disclosed_at="2099-01-01"), _annual(source=" "), _annual(value=True),
                   _annual(value=float("inf")), _annual(currency="USD"), _annual(period_basis="ttm")]
        result = analyze_review(self.old, actuals=dropped)
        self.assertEqual(result["rows"][0]["status"], "待补实际值")
        mismatch = analyze_review(self.old, actuals=[_annual(basis="营业收入")])["rows"][0]
        self.assertEqual(mismatch["status"], "口径不符")
        self.assertIsNone(mismatch["error"])
        self.old["inputs"]["raw_data"]["revenue_basis"] = "营业收入"
        actual = analyze_review(self.old, actuals=[_annual(basis="营业收入")])["rows"][0]
        self.assertEqual(actual["actual_source"], "模拟年报第 8 页")
        self.assertEqual(actual["actual_date"], "2025-04-10")
        self.assertEqual(actual["actual_date_kind"], "披露日期")

    def test_conflicting_observations_require_verification(self):
        row = self.review(actuals=[_annual(value=13_000_000_000)])["rows"][0]
        self.assertEqual(row["status"], "无法核对")
        self.assertIn("冲突", row["explanation"])
        self.assertIsNone(row["error"])
        self.assertEqual(self.review(actuals=[_annual()])["rows"][0]["actual_date"], "2025-04-10")
        late = self.review(actuals=[_annual(disclosed_at="2025-06-05", value=1)])
        self.assertEqual(late["rows"][0]["status"], "已核对")
        self.assertIn("复盘截止日", "".join(late["warnings"]))

    def test_no_lookahead_baseline_from_later_report_or_late_manual(self):
        self.s.pop("historical_metrics")
        self.old["inputs"]["raw_data"].pop("income")
        self.h["years"].append(2023)
        self.h["revenue"].append(10_000_000_000)
        row = self.review(actuals=[_annual(year=2023, disclosed_at="2024-08-01")])["rows"][0]
        self.assertIsNone(row["baseline"])
        self.assertIsNone(row["better"])
        timely = self.review(actuals=[_annual(year=2023, disclosed_at="2024-04-01")])["rows"][0]
        self.assertEqual(timely["baseline"], 11_500_000_000)

    def test_no_rolling_base_or_future_consensus_used_as_a_prediction(self):
        self.old["inputs"]["raw_data"]["provenance"]["period_basis"] = "ttm"
        self.s["a_share_eps_consensus"]["as_of"] = "2024-06-05"
        result = self.review()
        self.assertEqual({r["metric"] for r in result["rows"]}, {"price"})
        self.assertIn("滚动", "".join(result["warnings"]))
        self.assertIn("机构预期日期", "".join(result["warnings"]))

    def test_missing_dates_cannot_shift_dcf_horizon(self):
        self.s["financial_modeling"]["projected_revenue"] = [None, 14_000_000_000]
        self.assertEqual(self.review()["rows"][0]["year"], 2025)
        self.old["inputs"]["raw_data"].pop("fiscal_period_end")
        self.assertFalse(any(r["metric"] == "revenue" for r in self.review()["rows"]))

    def test_no_late_forecast_or_valuation_withheld(self):
        self.s["a_share_eps_consensus"]["estimates"][0]["year"] = 2023
        self.s["numeric_audit"] = {"artifact_status": "withheld"}
        rows = self.review()["rows"]
        self.assertFalse(any(r["metric"] == "price" for r in rows))
        self.assertEqual(rows[-1]["status"], "无法核对")

    def test_legacy_zero_unavailable_and_real_zero_or_negative_eps(self):
        self.h["eps"] = [0]
        self.h.pop("eps_data_available")
        self.assertEqual(self.review()["rows"][2]["status"], "待补实际值")
        self.h["eps_data_available"] = True
        zero = self.review()["rows"][2]
        self.assertEqual(zero["error"], 6)
        self.assertIsNone(zero["error_pct"])
        self.assertIsNone(zero["baseline_error_pct"])
        self.h["eps"] = [-2]
        self.assertEqual(self.review()["rows"][2]["error_pct"], 400)
        self.h["missing_amounts"] = [["eps"]]
        self.assertIsNone(self.review()["rows"][2]["actual"])

    def test_price_needs_the_exact_unadjusted_observation(self):
        self.market["quote_date"] = "2025-06-03"
        self.assertIsNone(self.review()["rows"][-1]["actual"])
        self.market.update(quote_date="2025-06-04", adjustment_basis="qfq")
        self.assertIsNone(self.review()["rows"][-1]["actual"])
        self.market["adjustment_basis"] = "raw"
        self.new["inputs"]["raw_data"]["timestamp"] = "2025-06-03T07:00:00Z"
        self.assertIsNone(self.review()["rows"][-1]["actual"])
        manual = _annual(metric="price", year=2025, basis="不复权收盘价", value=111,
                         trade_date="2025-06-04", disclosed_at="2025-06-04")
        self.assertEqual(self.review(actuals=[manual])["rows"][-1]["actual"], 111)
        manual.pop("trade_date")
        self.assertIsNone(self.review(actuals=[manual])["rows"][-1]["actual"])

    def test_future_announcement_cannot_reenter_via_raw_income(self):
        self.h["notice_dates"] = ["2025-06-06"]
        output = self.review()
        self.assertIsNone(output["rows"][0]["actual"])
        self.assertIsNone(output["rows"][2]["actual"])
        self.assertIn("披露日期与快照时间不符", "".join(output["warnings"]))
        self.h["notice_dates"] = ["2025-04-03"]
        self.assertEqual(self.review()["rows"][0]["actual_date"], "2025-04-03")

    def test_conflicting_embedded_identity_or_invalid_date(self):
        self.h["ticker"] = "000858.SZ"
        self.assertEqual(self.review()["rows"], [])
        self.h["ticker"] = "600519.SH"
        self.old["inputs"]["data_fetched_at"] = "2024-02-30"
        self.assertEqual(self.review()["rows"], [])

    def test_explicit_basis_and_older_currency(self):
        self.s["financial_modeling"]["inputs"]["revenue_basis"] = "营业收入"
        self.assertEqual(self.review()["rows"][0]["status"], "口径不符")
        self.s["financial_modeling"]["currency"] = "USD"
        self.assertFalse(any(row["metric"] == "revenue" for row in self.review()["rows"]))

    def test_unlabelled_quotes_are_never_taken_as_unadjusted_prices(self):
        self.market.pop("adjustment_basis")
        self.old["inputs"]["raw_data"]["market"].pop("adjustment_basis")
        result = self.review()
        prices = [r for r in result["rows"] if r["metric"] == "price"]
        self.assertTrue(all(r["status"] == "待补实际值" and r["baseline"] is None for r in prices))
        self.assertIn("未明确为不复权收盘价", "".join(result["warnings"]))
        manual = _annual(metric="price", year=2025, basis="不复权收盘价", value=121,
                         trade_date="2025-06-04", disclosed_at="2025-06-04")
        row = self.review(actuals=[manual])["rows"][3]
        self.assertEqual(row["status"], "已核对")
        self.assertEqual(row["actual"], 121)
        self.assertIsNone(row["better"])
        old_quote = {**manual, "year": 2024, "trade_date": "2024-06-04",
                     "disclosed_at": "2024-06-04", "value": 100}
        self.assertEqual(self.review(actuals=[old_quote, manual])["rows"][3]["baseline"], 100)
        old_quote["trade_date"] = "2024-01-03"
        self.assertIsNone(self.review(actuals=[old_quote, manual])["rows"][3]["baseline"])
        manual["adjustment_basis"] = "qfq"
        self.assertIsNone(self.review(actuals=[manual])["rows"][3]["actual"])

    def test_legacy_revenue_is_provisional_until_both_sides_are_verified(self):
        self.new["inputs"]["raw_data"].pop("revenue_basis")
        result = self.review()
        row = result["rows"][0]
        self.assertEqual(row["status"], "暂作对照")
        self.assertFalse(row["basis_confirmed"])
        self.assertIn("实绩", row["basis_note"])
        self.assertIn("未确认", row["basis_note"])
        self.assertEqual(row["error"], 500_000_000)
        self.assertIsNone(row["better"])
        self.assertEqual(result["summary"]["provisional"], 1)
        self.assertEqual(result["summary"]["matched"], 4)
        self.assertEqual(result["summary"]["comparable"], 4)
        self.assertEqual(result["summary"]["better"], 2)
        self.assertEqual(result["summary"]["missing"], 0)
        # A user-provided same-value annual filing can establish the actual basis.
        self.assertTrue(self.review(actuals=[_annual()])["rows"][0]["basis_confirmed"])
        self.old["inputs"]["raw_data"].pop("revenue_basis")
        unknown = self.review(actuals=[_annual()])["rows"]
        self.assertEqual(unknown[0]["status"], "暂作对照")
        self.assertIn("预测", unknown[0]["basis_note"])
        self.assertEqual(unknown[1]["status"], "未到期")
        self.assertFalse(unknown[1]["basis_confirmed"])
        verified = self.review(verified_revenue_basis="营业收入")["rows"][0]
        self.assertTrue(verified["basis_confirmed"])
        self.assertEqual(verified["basis"], "营业收入")
        self.assertEqual(verified["status"], "已核对")
        self.assertIn("人工确认", verified["basis_note"])
        self.assertTrue(verified["better"])

    def test_explicit_column_wins_over_manual_confirmation(self):
        self.old["inputs"]["raw_data"].pop("revenue_basis")
        self.new["inputs"]["raw_data"].pop("revenue_basis")
        self.new["inputs"]["raw_data"]["revenue_field"] = "TOTAL_OPERATE_INCOME"
        mismatch = self.review(verified_revenue_basis="营业收入")["rows"][0]
        self.assertEqual(mismatch["status"], "口径不符")
        self.assertIn("人工确认", mismatch["basis_note"])
        self.assertIsNone(mismatch["error"])
        self.old["inputs"]["raw_data"]["revenue_field"] = "TOTAL_OPERATE_INCOME"
        confirmed = self.review(verified_revenue_basis="营业收入")["rows"][0]
        self.assertEqual(confirmed["status"], "已核对")
        self.assertEqual(confirmed["basis"], "营业总收入")
        self.assertNotIn("人工确认", confirmed["basis_note"])
        with self.assertRaises(ValueError):
            self.review(verified_revenue_basis="营业利润")

    def test_unspecified_consensus_eps_is_a_reference_only(self):
        self.s["a_share_eps_consensus"].pop("eps_basis")
        row = self.review()["rows"][2]
        self.assertEqual(row["status"], "暂作对照")
        self.assertIn("基本每股收益", row["basis_note"])
        self.assertIsNone(row["better"])
