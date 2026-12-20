"""In-process research endpoints with synthetic snapshots, PDFs and a mocked model."""
import asyncio
import base64
from datetime import datetime
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from frontend.research_routes import _reflect as _real_reflect, install_research
from test_research_notices import notice
from test_research_reverse import make_reverse_artifact
from test_research_review import _annual, demo_reports

API = "/api/local/research"


def _artifact(data):
    created = datetime.fromisoformat(data["meta"]["created_at"])
    return SimpleNamespace(
        id=data["id"], ticker=data["ticker"], type=data["type"], created_at=created,
        meta=SimpleNamespace(created_at=created), model_dump=lambda **_: data,
    )


def _upload(name, content):
    return {"name": name, "content": base64.b64encode(content).decode("ascii")}


class ResearchRouteTests(TestCase):
    def setUp(self):
        old, later = demo_reports()
        self.old = _artifact(old)
        new = _artifact(later)
        self.pair = {"report": self.old.id, "later": new.id}
        self.saved = {item.id: item for item in (self.old, new)}
        self.store = SimpleNamespace(
            get=AsyncMock(side_effect=self.saved.get),
            exists=AsyncMock(return_value=False),
            list_by_ticker=AsyncMock(return_value=[new, SimpleNamespace(ticker="AAPL")]),
        )
        self.legacy = Mock(return_value=(self.old, ""))
        app = FastAPI()
        app.state.artifact_store = self.store
        app.state.agents_ready = True
        app.state.run_semaphore = asyncio.Semaphore(1)
        self.settings = SimpleNamespace(is_model_configured=True, model_name="offline")
        app.state.deps = SimpleNamespace(settings=self.settings)
        install_research(app.router, self.legacy)
        self.reflect = self.enterContext(
            patch("frontend.research_routes._reflect", new_callable=AsyncMock)
        )
        self.client = self.enterContext(TestClient(app))

    def test_reports_filter_page_and_include_legacy_only_once(self):
        url = API + "/reports"
        response = self.client.get(url)
        self.assertEqual(response.headers["cache-control"], "no-store")
        result = response.json()
        ids = [r["id"] for r in result["items"]]
        self.assertEqual(ids, [self.pair["later"], "workspace-legacy"])
        self.assertEqual(result["items"][1]["code"], self.old.ticker[:6])
        self.assertFalse(result["more"])
        self.store.list_by_ticker.assert_awaited_once_with(
            type="equity_research", include_archived=True, limit=101, offset=0,
        )
        self.store.exists.return_value = True
        self.assertEqual(len(self.client.get(url).json()["items"]), 1)
        self.legacy.reset_mock()
        self.store.list_by_ticker.return_value = [self.old] * 101
        page = self.client.get(url, params={"offset": 100}).json()
        self.assertTrue(page["more"])
        self.assertEqual(len(page["items"]), 100)
        self.legacy.assert_not_called()
        self.assertEqual(self.client.get(url, params={"offset": -1}).status_code, 422)

    def test_picker_distinguishes_exchanges_and_uses_china_days(self):
        def entry(key, ticker, timestamp):
            return SimpleNamespace(id=key, ticker=ticker, created_at=datetime.fromisoformat(timestamp))

        self.store.list_by_ticker.return_value = [
            entry("a", "SH600519", "2025-06-03T16:05:00Z"),
            entry("b", "600519.SS", "2025-06-04T18:00:00"),
            entry("c", "600519.SZ", "2025-06-04T16:00:00Z"),
            entry("d", "920001.BJ", "2025-06-05T00:00:00+08:00"),
            entry("e", "６００５１９", "2025-06-05T00:00:00+08:00"),
        ]
        self.legacy.return_value = (None, "")
        items = self.client.get(API + "/reports").json()["items"]
        self.assertEqual([r["security"] for r in items], ["600519.SS", "600519.SS", "600519.SZ", "920001.BJ"])
        self.assertEqual([r["day"] for r in items], ["2025-06-04"] * 2 + ["2025-06-05"] * 2)
        self.assertTrue(all(r["time"].endswith("+08:00") for r in items))

    def test_review_from_saved_and_legacy_snapshots(self):
        for key in (self.old.id, "workspace-legacy"):
            response = self.client.post(API + "/review", json={**self.pair, "report": key})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json()["summary"]["matched"], 5)
            self.assertEqual(response.json()["rows"][0]["status"], "已核对")
            self.assertEqual(response.json()["rows"][0]["error"], 500_000_000)
        self.legacy.assert_called_once()
        self.reflect.assert_not_awaited()

    def test_unavailable_and_unsupported_reports(self):
        old, _ = demo_reports()
        self.saved["us"] = _artifact({**old, "ticker": "AAPL"})
        self.saved["other"] = _artifact({**old, "type": "other"})
        for key, code in (("gone", 404), ("us", 422), ("other", 422)):
            response = self.client.post(API + "/review", json={"report": key})
            self.assertEqual(response.status_code, code)

    def test_review_manual_actual_with_provenance(self):
        old, _ = demo_reports()
        old["inputs"]["raw_data"].pop("revenue_basis")
        self.saved["unverified"] = _artifact(old)
        payload = {"report": "unverified", "actuals": [_annual()]}
        unverified = self.client.post(API + "/review", json=payload).json()
        self.assertEqual(unverified["rows"][0]["status"], "暂作对照")
        self.assertEqual(unverified["summary"]["matched"], 0)
        payload["verified_revenue_basis"] = "营业总收入"
        result = self.client.post(API + "/review", json=payload).json()
        self.assertEqual(result["summary"]["matched"], 1)
        row = result["rows"][0]
        self.assertEqual(row["actual_source"], _annual()["source"])
        self.assertEqual(row["actual_date"], _annual()["disclosed_at"])
        self.assertEqual(row["actual"], _annual()["value"])
        self.reflect.assert_not_awaited()

    def test_invalid_numbers_and_disclosures_rejected_before_loading(self):
        for params in ({"growth": -0.51}, {"growth": 1.01}, {"price": 0}, {"price": 10_000_001},
                       {"price": "NaN"}, {"growth": "Infinity"}, {"price": True}, {"growth": True}):
            with self.subTest(params=params):
                data = {"report": self.old.id, **params}
                self.assertEqual(self.client.post(API + "/reverse", json=data).status_code, 422)
        for actual in (_annual(value="NaN"), _annual(value=True), _annual(source=""),
                       _annual(disclosed_at="2024-02-31"),
                       _annual(year=1899), _annual(currency="USD"), _annual(extra="unexpected")):
            with self.subTest(actual=actual):
                data = {"report": self.old.id, "actuals": [actual]}
                self.assertEqual(self.client.post(API + "/review", json=data).status_code, 422)
        self.store.get.assert_not_awaited()

    def test_reverse_price_and_growth(self):
        art = _artifact(make_reverse_artifact())
        self.saved[art.id] = art
        payload = {"report": art.id, "price": 190, "growth": .042}
        response = self.client.post(API + "/reverse", json=payload)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertTrue(result["available"])
        self.assertEqual(result["price_source"], "假设价格")
        self.assertIn("4.20%", result["summary"])
        self.reflect.assert_not_awaited()

    def test_invalid_upload_envelopes(self):
        file = _upload("x.pdf", b"%PDF-1.4")
        for files in ([], [file, file], [dict(file, name="../x.pdf")],
                      [dict(file, content="!")], [_upload("x.pdf", b"not PDF")]):
            with self.subTest(files=files):
                response = self.client.post(API + "/notices", json={"files": files})
                self.assertEqual(response.status_code, 422)
        self.store.get.assert_not_awaited()

    def test_upload_size_limits_and_missing_pdf_dependency(self):
        payload = {"files": [_upload("x.pdf", b"%PDF-1.4")]}
        url = API + "/notices"
        with patch("frontend.research_notices.analyze_notices", side_effect=ImportError) as parse:
            for limit in ("_BODY_LIMIT", "_PDF_LIMIT"):
                with patch("frontend.research_routes." + limit, 7):
                    self.assertEqual(self.client.post(url, json=payload).status_code, 413)
            parse.assert_not_called()
            response = self.client.post(url, json=payload)
            self.assertEqual(response.status_code, 503)
            self.assertIn("pypdf", response.json()["detail"])

    @skipUnless(find_spec("pypdf"), "Install the notices extra for PDF parsing")
    def test_pdf_with_or_without_report_and_reject_other_tickers(self):
        url = API + "/notices"
        code = self.old.ticker[:6]
        good = _upload(*notice("利润分配公告", "每股派发现金红利0.5元。", code=code))
        other = _upload(*notice("回购进展公告", "回购尚未实施。", code="000321"))
        for params in ({}, {"report": self.old.id}):
            response = self.client.post(url, json={"files": [good], **params})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["notices"][0]["facts"][0]["page"], 2)
        for payload in ({"files": [good, other]}, {"report": self.old.id, "files": [other]},
                        {"report": self.old.id, "ticker": "000321", "files": [good]},
                        {"files": [_upload("broken.pdf", b"%PDF-1.4")]}):
            self.assertEqual(self.client.post(url, json=payload).status_code, 422)
        self.reflect.assert_not_awaited()

    def test_reflect_requires_confirmation_matches_and_configuration(self):
        url = API + "/reflect"
        self.assertEqual(self.client.post(url, json=self.pair).status_code, 400)
        self.store.get.assert_not_awaited()
        url += "?confirm=true"
        unmatched = self.client.post(url, json={"report": self.old.id})
        self.assertEqual(unmatched.status_code, 422)
        self.settings.is_model_configured = False
        self.assertEqual(self.client.post(url, json=self.pair).status_code, 503)
        self.settings.is_model_configured = True
        self.client.app.state.run_semaphore = asyncio.Semaphore(0)
        self.assertEqual(self.client.post(url, json=self.pair).status_code, 409)
        self.reflect.assert_not_awaited()

    def test_confirmed_reflection_uses_local_results_and_masks_errors(self):
        url = API + "/reflect?confirm=true"
        self.reflect.return_value = "离线复盘"
        response = self.client.post(url, json=self.pair)
        self.assertEqual(response.json(), {"reflection": "离线复盘", "model": "offline"})
        self.reflect.assert_awaited_once()
        settings, review = self.reflect.await_args.args
        self.assertIs(settings, self.settings)
        self.assertEqual(review["rows"][0]["status"], "已核对")
        self.reflect.side_effect = RuntimeError("sensitive")
        failure = self.client.post(url, json=self.pair)
        self.assertEqual(failure.status_code, 502)
        self.assertNotIn("sensitive", failure.text)
        self.assertFalse(self.client.app.state.run_semaphore.locked())

    def test_discovery_filters_earlier_dates_duplicates_and_external_links(self):
        prefix = "https://data.eastmoney.com/notices/detail/600519/"
        provider = AsyncMock()
        provider.fetch_filings.return_value = [
            {"title": "新", "notice_date": "2024-06-05", "link": prefix + "a.html"},
            {"title": "重复", "notice_date": "2024-06-05", "link": prefix + "a.html"},
            {"title": "旧", "notice_date": "2024-06-03", "link": prefix + "b.html"},
            {"title": "同日", "notice_date": "2024-06-04", "link": prefix + "c.html"},
            {"title": "日期缺失", "link": prefix + "d.html"},
            {"title": "未知来源", "link": "https://example.org/abc"},
        ]
        with patch("frontend.research_routes.EastMoneyProvider", return_value=provider):
            url = API + "/filings"
            query = {"ticker": "600519", "baseline": self.old.id}
            response = self.client.get(url, params=query)
            items = response.json()["items"]
            self.assertEqual([item["title"] for item in items], ["新", "同日", "日期缺失"])
            self.assertTrue(items[1]["same_day"])
            self.assertEqual(self.client.get(url, params={**query, "ticker": "000001"}).status_code, 422)
            provider.aclose.assert_awaited_once()
            provider.fetch_filings.side_effect = TimeoutError()
            self.assertEqual(self.client.get(url, params=query).status_code, 502)
            self.assertEqual(provider.aclose.await_count, 2)

    def test_app_validation_catches_nonfinite_values(self):
        from frontend.local_web import install_local_web
        app = FastAPI()
        install_local_web(app)
        with TestClient(app) as client:
            for number in ("1e309", "NaN"):
                data = '{"report":"x","price":' + number + '}'
                response = client.post(API + "/reverse", content=data, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status_code, 422)

    def test_reflection_with_offline_provider(self):
        from pydantic_ai.models.test import TestModel
        from frontend.research_review import analyze_review

        old, new = demo_reports()
        settings = Mock()
        settings.create_model.return_value = TestModel(custom_output_text="离线模型复盘")
        result = asyncio.run(_real_reflect(settings, analyze_review(old, later=new)))
        self.assertEqual(result, "离线模型复盘")
