"""Exercise the real local endpoints without network requests or API credentials."""

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from frontend.report_exports import install_report_exports


def make_app():
    fixture = Path(__file__).parent / "fixtures" / "export.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    artifact = SimpleNamespace(type=data["type"], model_dump=lambda **_: data)
    app = FastAPI()
    app.state.artifact_store = SimpleNamespace(get=AsyncMock(return_value=artifact))
    install_report_exports(app.router, lambda: (artifact, ""))
    return app


class ReportEndpointTests(TestCase):
    def test_download(self):
        app = make_app()
        with TestClient(app) as client:
            for key in ("art_2026_mock_600519", "workspace-legacy"):
                url = "/api/local/reports/" + key
                checks = client.get(url + "/audit").json()
                self.assertEqual([c["status"] for c in checks], ["一致", "一致"])
                doc = client.get(url + "/word")
                self.assertEqual(doc.status_code, 200)
                self.assertIn("attachment", doc.headers["content-disposition"])
                self.assertEqual(doc.headers["cache-control"], "no-store")
                with ZipFile(BytesIO(doc.content)) as archive:
                    xml = archive.read("word/document.xml").decode()
                    for token in ("正文价格核查", "行情日 2026-12-14", "1/1 正", "独有风险 R7", "证据末尾 E7", "模拟估值源 V9"):
                        self.assertIn(token, xml)
            app.state.artifact_store.get.return_value = None
            self.assertEqual(client.get("/api/local/reports/gone/word").status_code, 404)
            self.assertEqual(client.get("/api/local/reports/gone/audit").status_code, 404)
