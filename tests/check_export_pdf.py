"""Verify the two PDFs exported by tests/run_export_browser.py."""
import re
import sys
from pathlib import Path

import pypdfium2


def check(path):
    pages = []
    with pypdfium2.PdfDocument(path) as pdf:
        for page in pdf:
            text = page.get_textpage()
            pages.append(re.sub(r"\s+", "", text.get_text_bounded()))
            text.close()
    document = "".join(pages)
    for token in ("模拟酒业", "财务补充F6", "独有风险R7", "样本备注D5", "压力情景V9",
                  "证据末尾E7", "模拟调研纪要第17页",
                  "历史估值与策略回测", "样本持股机构10", "估值区间", "1,400"):
        assert token in document, (path, token)
    assert "研究补充索引" not in document
    assert all(t in pages[0] for t in ("行情日期", "2026-12-14", "9.00%", "2.00%"))
    assert "正文价格核查" in document and "未取得核查结果" not in document
    assert "10-K" not in document and "SPX" not in document
    assert any("FCF现值" in p and "股权价值" in p and "1,700" in p for p in pages)
    assert len(pages[-1]) > 50, "Last page only contains a heading or footer"
    print(path, len(pages), "pages OK")


if __name__ == "__main__":
    for name in ("direct.pdf", "offline.pdf"):
        check(Path(sys.argv[1]) / name)
