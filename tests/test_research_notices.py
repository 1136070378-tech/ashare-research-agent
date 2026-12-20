"""Local fixture-only tests. No ticker lookup, OCR or external documents."""
from __future__ import annotations

import io
import json
import unittest
from copy import deepcopy
from importlib.util import find_spec

from frontend.research_notices import analyze_notices


def pdf(*pages):
    """Minimal text PDF with a Unicode identity map, independent of installed fonts."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/Encoding"): NameObject("/Identity-H"),
    })
    for text in pages:
        page = writer.add_blank_page(width=600, height=800)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 700 Td <{text.encode('utf-16be').hex()}> Tj ET".encode())
        page[NameObject("/Contents")] = stream
    target = io.BytesIO()
    writer.write(target)
    return target.getvalue()


def notice(title, body, sign="2031年6月1日", code="000123"):
    first = f"股票代码：{code} 股票简称：样本企业 公告编号：2031-01 示例股份有限公司{title}本公司保证。"
    return title + ".pdf", pdf(first, body + "特此公告。董事会" + sign)


def report(text, time="2031-05-15"):
    return {"ticker": "000123.SZ", "meta": {"created_at": time}, "outputs": {"report_markdown": text}}


@unittest.skipUnless(find_spec("pypdf"), "Install the notices extra for PDF parsing")
class NoticeTests(unittest.TestCase):
    def test_chain_evidence_and_deduplication(self):
        repurchase = notice("股份回购实施结果公告",
                            "实际回购股数500股。实际回购金额2万元。预计明日注销本次所回购的股份500股。"
                            "注销前总股本为10,000股。", "2031年5月27日")
        amendment = notice("关于调整2030年度利润分配方案的公告",
                           "每股拟派发现金红利金额：由0.95元（含税）调整为0.99元（含税）。"
                           "回购专用账户内的股份数为100股，总股本扣除回购专用账户内的股份数为9,900股。"
                           "合计拟派发现金红利9,405元。已将全部回购股份注销。"
                           "回购专用账户内的股份数为0股，总股本扣除回购专用账户内的股份数为9,500股。"
                           "合计派发现金红利9,405元。")
        approval = notice("2030年度股东大会决议公告",
                          "《关于2030年度利润分配方案的议案》审议结果：通过。每10股派发现金红利9.9元。",
                          "2031年6月8日")
        bundle = [approval, ("重复.pdf", approval[1]), amendment, repurchase]
        original = report("2030 年年度利润分配方案为每股派发现金红利 0.95 元（含税）。")
        before = deepcopy(original)
        result = analyze_notices(bundle, ticker="SZ000123", artifact=original)
        self.assertEqual(original, before)
        self.assertEqual(result["company"], "样本企业")
        self.assertEqual(result["duplicates"], ["重复.pdf"])
        self.assertEqual([d["date"] for d in result["notices"]], ["2031-05-27", "2031-06-01", "2031-06-08"])
        self.assertEqual(result["notices"][0]["status"], "回购已实施，注销待确认")
        self.assertEqual(result["notices"][2]["status"], "分配议案通过")
        self.assertTrue(all(c["status"] == "通过" for c in result["checks"]))
        delta = next(c for c in result["checks"] if c["label"] == "参与分配股数减少")
        self.assertEqual(delta["result"], "400 股")
        self.assertTrue(all(s["page"] == 2 for s in delta["sources"]))
        self.assertEqual(len(result["updates"]), 2)
        self.assertEqual(result["updates"][1]["action"], "调整")
        self.assertIn("0.95", result["updates"][1]["original"])
        self.assertIn("0.99", result["updates"][1]["suggestion"])
        self.assertIn("分母实际减少 400 股", result["updates"][1]["suggestion"])
        self.assertIn("已披露完成注销", result["updates"][0]["suggestion"])
        self.assertIn("注销待确认", result["notices"][0]["status"])
        json.dumps(result, allow_nan=False)

    def test_per_ten_and_disagreement(self):
        item = notice("2030年年度权益分派实施公告",
                      "以1,000股为基数，每10股派现金红利2.50元，合计派发现金红利200元。")
        result = analyze_notices([item])
        self.assertEqual(result["checks"][0]["status"], "不一致")
        self.assertIn("250.00", result["checks"][0]["result"])
        self.assertTrue(result["warnings"])
        ok = notice("2030年度分红派息公告", "每十股派人民币2.50元。")
        result = analyze_notices([ok], artifact=report("2030年度分红派息每股派发现金红利0.25元。"))
        self.assertEqual(result["updates"][0]["action"], "保留")

    def test_no_false_resolution(self):
        rejected = notice("临时股东大会决议公告", "《董事会工作报告》审议结果：通过。"
                          "《关于2030年度利润分配的议案》审议结果：未通过。每股派发现金红利1元。")
        result = analyze_notices([rejected])
        self.assertIn("未通过", result["notices"][0]["status"])
        self.assertNotIn("dps", [f["key"] for f in result["notices"][0]["facts"]])

    def test_negative_vote_authorization_and_next_item_are_not_a_cash_dividend(self):
        cases = [
            ("未审议通过《关于2030年度利润分配方案的议案》。", "分配议案未通过"),
            ("议案五:关于授权董事会制定2031年中期分红方案的议案"
             "股数(股)同意100%反对0%弃权0%表决结果:通过。", "分红授权或安排通过"),
            ("审议通过《关于2030年度利润分配方案的议案》。"
             "议案名称:关于2031年中期分红方案的议案审议结果:未通过。", "多项分配议案待复核"),
            ("议案名称:2030年度利润分配方案审议结果:通过。"
             "议案名称:关联方交易审议结果:通过。", "分配议案通过"),
            ("审议通过《关于2030年度利润分配方案的议案》。其中2030年中期", "分配议案通过"),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                item = notice("年度股东会决议公告", body + "每股派发现金红利1元。")
                result = analyze_notices([item], artifact=report("2030年度利润分配每股派0.8元。"))
                doc = result["notices"][0]
                self.assertEqual(doc["status"], expected)
                self.assertNotIn("dps", [f["key"] for f in doc["facts"]])
                self.assertEqual(result["updates"][0]["action"], "复核")

    def test_plain_vote_and_another_periods_mandate(self):
        doc = notice("年度股东会决议公告",
                     "议案名称:2030年度利润分配方案(含末期股息)审议结果:通过。"
                     "议案名称:关于2031年度中期利润分配计划的议案审议结果:未通过。")
        out = analyze_notices([doc])["notices"][0]
        self.assertEqual(out["period"], "2030年度")
        self.assertEqual(out["status"], "分配议案通过")
        self.assertEqual({f["key"]: f["value"] for f in out["facts"]},
                         {"vote": "通过", "mandate": "未通过"})

    def test_end_of_year_payment_separate_from_full_year_and_tax(self):
        raw = pdf("A股简称:样本公司A股代码:000123公告编号:样本股份有限公司2030年年度A股分红派息实施公告"
                  "A股每股现金红利人民币1.15元(含税)。",
                  "连同已派发的2030年半年度现金红利每股人民币1.05元,全年每股现金分红2.20元。"
                  "扣税后每股派1.035元。董事会2031年6月1日上网公告文件附件一")
        out = analyze_notices([("x.pdf", raw)], artifact=report("2030年度利润分配全年每股现金分红2.20元。"))
        self.assertEqual(out["company"], "样本公司")
        doc = out["notices"][0]
        self.assertEqual((doc["period"], doc["date"]), ("2030年度", "2031-06-01"))
        self.assertEqual(out["checks"][0]["status"], "通过")
        self.assertEqual(out["updates"][0]["action"], "复核")
        self.assertIn("全年合计", out["updates"][0]["suggestion"])
        self.assertEqual([f["value"] for f in doc["facts"] if f["key"] == "dps"], ["1.15 元/股"])

    def test_adjusted_amount_and_buyback_cap_are_different_events(self):
        plan = notice("2030年度分红派息实施公告",
                      "每10股派现金8元。本次实际可参与权益分派的总股本为900股，"
                      "调整后的方案为：每股派发现金红利0.81元。共计派发现金729元。"
                      "扣税后，部分投资者每10股派7.29元。")
        cap = notice("关于2030年度分红派息实施后调整回购股份价格上限的公告",
                     "调整前回购股份价格上限:20元/股。调整后回购股份价格上限:19.19元/股。"
                     "每股派发现金红利0.81元。", "2031年6月3日")
        out = analyze_notices([cap, plan], artifact=report("2030年度利润分配每10股派现金8元。"))
        self.assertEqual(out["checks"][0]["status"], "通过")
        self.assertEqual(out["notices"][1]["kind"], "股份回购")
        self.assertEqual(out["updates"][0]["action"], "调整")
        self.assertIn("0.81", out["updates"][0]["suggestion"])
        self.assertIn("19.19", out["updates"][1]["suggestion"])

    def test_repurchase_share_count_and_cost_use_same_cutoff(self):
        cases = [
            ("首次回购公司A股股份", "首次回购公司A股股份1,000股，成交总金额为人民币9,800元。"),
            ("回购公司A股股份的进展", "累计已回购股数0.10万股。11月回购A股股份100股，已支付的总金额为950元。"
             "累计通过集中竞价交易方式回购A股股份0.10万股，已支付的总金额为人民币9,800元。"),
            ("回购公司A股股份的进展", "截至5月31日，累计回购公司A股股份800股，成交总金额为7,700元。"
             "截至本公告披露日，累计回购公司A股股份1,000股，成交总金额为9,800元。"),
        ]
        for title, body in cases:
            with self.subTest(body=body):
                item = notice(title+"公告", body+"已回购，后续将全部回购股份注销。")
                facts = analyze_notices([item])["notices"][0]["facts"]
                self.assertEqual({f["key"]: f["value"] for f in facts},
                                 {"buy_shares": "1,000 股", "buy_cost": "9,800 元"})

    def test_earnings_table_uses_current_forecast_only(self):
        item = notice("2031年半年度业绩预告", "项目本报告期上年同期归属于上市公司股东的净利润"
                      "盈利:300万元–400万元盈利:250万元")
        doc = analyze_notices([item])["notices"][0]
        self.assertEqual(doc["title"], "2031年半年度业绩预告")
        self.assertEqual(doc["facts"][0]["value"], "3,000,000 至 4,000,000 元")

    def test_conflicting_amounts_and_nonfinal_cancellation(self):
        conflicting = notice("利润分配方案公告", "此前每股派0.8元，本期每股派1.5元。")
        planned = notice("回购方案公告", "拟将全部回购股份注销。")
        result = analyze_notices([conflicting, planned])
        facts = [f["key"] for n in result["notices"] for f in n["facts"]]
        self.assertNotIn("cancelled", facts)
        self.assertNotIn("dps", facts)
        self.assertTrue(result["warnings"])
        self.assertEqual([u["action"] for u in result["updates"]], ["复核", "复核"])

    def test_later_unresolved_distribution_supersedes_prior_figure(self):
        first = notice("2030年度利润分配预案公告", "每股派发现金红利0.8元。")
        later = notice("2030年度利润分配调整公告", "此前每股派0.8元，另有每股派1元的方案。",
                       sign="2031年6月3日")
        out = analyze_notices([later, first], artifact=report("2030年度利润分配每股派0.8元。"))
        self.assertEqual(len(out["updates"]), 1)
        self.assertEqual(out["updates"][0]["action"], "复核")
        self.assertEqual(out["updates"][0]["sources"][0]["file"], later[0])

    def test_future_cancellation_and_record_date_are_not_past_events(self):
        item = notice("股份回购公告", "公司已决定并于2031年6月25日将全部回购股份注销。")
        undated = ("x.pdf", pdf("股票代码:000123样本股份有限公司权益分派公告股权登记日为2031年6月3日"))
        out = analyze_notices([item, undated])
        self.assertNotIn("cancelled", [f["key"] for f in out["notices"][0]["facts"]])
        self.assertEqual(out["notices"][1]["date"], "")

    def test_forecasts_and_other_years_never_auto_adjust(self):
        item = notice("2030年度利润分配公告", "每股派发现金红利1元。")
        for text in ("2029年度利润分配每股派 0.8 元。", "预计2030年度利润分配每股派0.8元。"):
            with self.subTest(text=text):
                out = analyze_notices([item], artifact=report(text))
                self.assertEqual(out["updates"][0]["action"], "复核")

    def test_cannot_update_on_ambiguous_or_earlier_dates(self):
        item = notice("2030年度利润分配方案公告", "每股派发现金红利1元。")
        for time in ("2031-05-31T18:15:00Z", "2031-06-02", "not-a-date"):
            with self.subTest(time=time):
                result = analyze_notices([item], artifact=report("每股派发现金红利2元。", time))
                self.assertEqual(result["updates"], [])
                self.assertNotEqual(result["notices"][0]["relation"], "报告后新增")
        no_date = notice("股份回购进展公告", "董事会于2030年1月1日通过回购方案。", sign="")
        self.assertEqual(analyze_notices([no_date])["notices"][0]["date"], "")

    def test_loss_range(self):
        item = notice("2030年度业绩预告", "归母净利润：亏损300万元至500万元。")
        result = analyze_notices([item])
        fact = result["notices"][0]["facts"][0]
        self.assertEqual(fact["value"], "-5,000,000 至 -3,000,000 元")
        self.assertEqual(fact["page"], 2)
        self.assertIn("亏损", fact["quote"])

    def test_identity_and_upload_guards(self):
        good = notice("利润分配公告", "每股派发现金红利0.5元。")
        other = notice("回购进展公告", "本次回购尚未实施。", code="000321")
        for files in ([], [good] * 9, [good, other], [("x.pdf", b"bad")],
                      [("scan.pdf", pdf(""))], [("x.pdf", pdf("公告缺少代码"))],
                      [("x.pdf", b"x" * (8 * 1024 * 1024 + 1))],
                      [("long.pdf", pdf(*(["正文"]*41)))]):
            with self.subTest(n=len(files)), self.assertRaises(ValueError):
                analyze_notices(files)
        with self.assertRaises(ValueError):
            analyze_notices([other], artifact=report("旧研报"))
        with self.assertRaises(ValueError):
            analyze_notices([good], ticker="000321", artifact=report("旧研报"))
