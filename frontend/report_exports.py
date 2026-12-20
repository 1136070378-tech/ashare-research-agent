"""Workspace-only downloads, served through the existing local session middleware."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response

from finrobot.warning_text import redact_persisted_values
from frontend.report_audit import audit_report


async def load_snapshot(request: Request, artifact_id: str, legacy_loader) -> dict:
    if artifact_id == "workspace-legacy":
        artifact, _ = await asyncio.to_thread(legacy_loader)
    else:
        artifact = await request.app.state.artifact_store.get(artifact_id)
    if artifact is None:
        raise HTTPException(404, "未找到可读取的报告，请刷新研究历史。")
    if artifact.type != "equity_research":
        raise HTTPException(422, "仅支持个股研究报告。")
    return redact_persisted_values(artifact.model_dump(mode="json"))


def install_report_exports(router: APIRouter, legacy_loader) -> None:
    @router.get("/api/local/reports/{artifact_id}/audit")
    async def prices(request: Request, artifact_id: str, response: Response) -> list[dict]:
        data = await load_snapshot(request, artifact_id, legacy_loader)
        response.headers["Cache-Control"] = "no-store"
        return await asyncio.to_thread(audit_report, data)

    @router.get("/api/local/reports/{artifact_id}/word")
    async def word(request: Request, artifact_id: str) -> Response:
        data = await load_snapshot(request, artifact_id, legacy_loader)
        try:
            from frontend.report_docx import build_report_docx
        except ImportError as exc:
            raise HTTPException(503, "当前环境缺少 Word 依赖，请安装 python-docx>=1.1 后重试。") from exc
        binary = await asyncio.to_thread(build_report_docx, data)
        ticker = re.sub(r"[^a-zA-Z0-9_.-]", "_", data.get("ticker") or "report")[:32]
        filename = quote(f"{ticker}_研究报告.docx")
        return Response(
            binary,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f"attachment; filename=report.docx; filename*=UTF-8''{filename}",
                "Cache-Control": "no-store",
            },
        )
