"""Offline tests for the editable report attachment."""
import unittest
from io import BytesIO
from zipfile import ZipFile

from docx import Document

from frontend.report_docx import build_report_docx


def _contents(data):
    with ZipFile(BytesIO(data)) as archive:
        return archive.read("word/document.xml").decode()


class WordExportTests(unittest.TestCase):
    def test_markdown_prices_and_unsafe_links(self):
        snapshot = {
            "ticker": "600519.SH",
            "outputs": {
                "report_markdown": "## 研究问题\n现价 100 元，本报告目标价 180 元。\n"
                                   "| 年份 | 营收 |\n|---|---|\n| 2025 | 100 亿 |\n"
                                   "披露细节 R7\n[公告](https://example.org/report)",
                "structured": {
                    "currency": {"quote_currency": "CNY", "reporting_currency": "CNY"},
                    "thesis": {"price_target": 180},
                    "valuation_synthesis": {"current_price": 100},
                    "market_announcements": {"records": [{"title": "不可信", "link": "file:///tmp/demo"}]},
                },
            },
        }
        binary = build_report_docx(snapshot)
        doc = Document(BytesIO(binary))
        self.assertTrue(any(row.cells[0].text == "2025" for t in doc.tables for row in t.rows))
        xml = _contents(binary)
        for token in ["披露细节 R7", "一致", "研究问题", "w:tblHeader", "180.00"]:
            self.assertIn(token, xml)
        with ZipFile(BytesIO(binary)) as archive:
            rels = archive.read("word/_rels/document.xml.rels").decode()
            self.assertIn("https://example.org/report", rels)
            self.assertNotIn("file://", rels)
            self.assertIn(b"PAGE", archive.read("word/footer1.xml"))

    def test_withheld_and_legacy(self):
        self.assertIn("未提供研究摘要", _contents(build_report_docx({})))
        data = {"outputs": {"structured": {"valuation_withheld": True,
                                          "thesis": {"price_target": 127.36}}}}
        xml = _contents(build_report_docx(data))
        self.assertIn("暂缓披露", xml)
        self.assertNotIn("127.36", xml)

    def test_restricted_cover_does_not_repeat_a_superseded_target(self):
        for override in ({"numeric_audit": {"withhold_valuation": True}},
                         {"valuation_synthesis": {"valuation_withheld": True}},
                         {"valuation_synthesis": {"financial_sector": True}, "financial_modeling": {"wacc": 0.08}},
                         {"currency": {"quote_currency": "USD", "reporting_currency": "CNY"}}):
            with self.subTest(reason=override):
                s = {"currency": {"quote_currency": "CNY", "reporting_currency": "CNY"},
                     "thesis": {"narrative": "旧目标价 127.36 元", "price_target": 127.36,
                                "recommendation": "buy"}, **override}
                xml = _contents(build_report_docx({"outputs": {"structured": s}}))
                self.assertIn("暂缓披露", xml)
                self.assertNotIn("127.36", xml)
                self.assertNotIn("买入", xml)

    def test_evidence_and_sampling(self):
        review = {
            "evidence_registry": {"trace": {"value": "证据文字" * 30 + "E7", "source": "原文第 7 页"}},
            "perspectives": [{"key_points": [{"text": "经营风险", "evidence_ids": ["trace"]}]}],
        }
        backtest = {"available": True, "buckets": [{"bucket": "Q1", "horizons": [
            {"horizon_days": 250, "median_return_non_overlapping": 0.037}
        ]}]}
        dcf = {"sensitivity_table": {"wacc_values": [0.09], "tg_values": [0.02], "implied_prices": [[136.27]]}}
        data = {"outputs": {"structured": {"value_investing_review": review, "valuation_backtest": backtest,
                                           "financial_modeling": dcf}}}
        xml = _contents(build_report_docx(data))
        for token in ["E7", "原文第 7 页", "3.7%", "136.27"]:
            self.assertIn(token, xml)


if __name__ == "__main__":
    unittest.main()
