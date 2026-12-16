import unittest

from frontend.report_audit import audit_report


def report(text, price=100, target=180, currency="CNY", withheld=False):
    return {"outputs": {"report_markdown": text, "structured": {
        "valuation_synthesis": {"current_price": price},
        "thesis": {"price_target": target},
        "currency": {"quote_currency": currency},
        "valuation_withheld": withheld,
    }}}


class PriceAuditTest(unittest.TestCase):
    def test_matches_distinct_fields_and_records_line_numbers(self):
        rows = audit_report(report("## 摘要\n**现价**：￥100，本报告目标价为 180 元/股。"))
        self.assertEqual([r["status"] for r in rows], ["一致", "一致"])
        self.assertEqual([r["label"] for r in rows], ["现价", "目标价"])
        self.assertEqual([r["line"] for r in rows], ["2", "2"])
        self.assertTrue(rows[1]["path"].endswith(".thesis.price_target"))
        self.assertTrue(all(isinstance(v, str) for r in rows for v in r.values()))

    def test_swapped_labels(self):
        rows = audit_report(report("现价 ¥180，目标价 ¥100。"))
        self.assertEqual([r["status"] for r in rows], ["不一致", "不一致"])
        self.assertEqual([r["expected"] for r in rows], ["100 元", "180 元"])

    def test_rounds_at_stated_precision(self):
        rows = audit_report(report("当前股价为人民币1,234.57，目标价 CNY 1,290", 1234.565, 1290.2))
        self.assertEqual([r["status"] for r in rows], ["一致", "一致"])
        self.assertEqual(audit_report(report("现价 100.01 元"))[0]["status"], "不一致")

    def test_non_headline_prices(self):
        for line in ("券商目标价 190 元", "目标价 130 元至 200 元", "历史现价 88 元",
                     "压力情景目标价 120 元", "DCF 目标价 ¥230", "目标价 ¥110–¥190"):
            with self.subTest(line=line):
                self.assertEqual(audit_report(report(line, withheld=True))[0]["status"], "跳过")

    def test_withheld_at_either_scope(self):
        row = audit_report(report("目标价为 180 元", withheld=True))[0]
        self.assertEqual(row["status"], "披露冲突")
        self.assertEqual(row["path"], "outputs.structured.valuation_withheld")
        artifact = report("目标价 180 元", target=None)
        artifact["outputs"]["structured"]["valuation_synthesis"]["valuation_withheld"] = True
        self.assertEqual(audit_report(artifact)[0]["status"], "披露冲突")

    def test_no_valid_reference(self):
        for price in (None, 0, -1, "NaN", float("inf"), False):
            self.assertEqual(audit_report(report("当前市价 100 元", price))[0]["status"], "无法核实")
        self.assertEqual(audit_report(report("现价 ¥100", currency="USD"))[0]["status"], "无法核实")
        self.assertEqual(audit_report(report("目标价 180"))[0]["status"], "需复核")

    def test_price_fallback_and_blocked_snapshot(self):
        snap = report("现价 52 元，目标价 68 元", price=None)
        snap["inputs"] = {"raw_data": {"market": {"current_price": 52}}}
        snap["outputs"]["structured"]["numeric_audit"] = {"artifact_status": "blocked"}
        rows = audit_report(snap)
        self.assertEqual([r["status"] for r in rows], ["一致", "披露冲突"])
        self.assertEqual(rows[0]["path"], "inputs.raw_data.market.current_price")
        self.assertEqual(rows[1]["path"], "outputs.structured.numeric_audit.artifact_status")
        self.assertEqual(audit_report(report("现价 100 元", currency=None))[0]["status"], "无法核实")

    def test_empty_or_irrelevant_body(self):
        for item in ({}, {"outputs": None}, report(""), report("2025年增长18%，PE 20倍。"),
                     report("现价 100%，目标价 20 倍。"), report("~~~\n目标价 180 元\n~~~")):
            self.assertEqual(audit_report(item), [])


if __name__ == "__main__":
    unittest.main()
