"""Run after export-browser.cjs: python tests/check_export_pdf.py <output-dir>."""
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
    for token in ("模拟酒业", "F6", "R7", "D5", "V9", "E7", "模拟调研纪要第17页",
                  "历史估值与策略回测", "样本持股机构10", "估值区间", "1,400"):
        assert token in document, (path, token)
    assert "研究补充索引" not in document
    assert any("FCF现值" in p and "股权价值" in p and "1,700" in p for p in pages)
    print(path, len(pages), "pages OK")


if __name__ == "__main__":
    for name in ("direct.pdf", "offline.pdf"):
        check(Path(sys.argv[1]) / name)
