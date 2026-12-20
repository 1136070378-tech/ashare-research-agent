"""Local browser authentication and adapters for existing FinRobot stores."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from uvicorn import Server

from frontend.comparison import CompareRequest, compare
from frontend.report_exports import install_report_exports
from frontend.research_routes import install_research
from finrobot.artifact.models import Artifact
from finrobot.engine.data.interface import ProviderError
from finrobot.engine.data.providers.eastmoney_provider import (
    EastMoneyProvider,
    parse_a_share,
    ticker_variants,
)
from finrobot.paths import FINROBOT_HOME
from finrobot.routes._ready import ensure_engine_ready
from finrobot.routes.runs import cancel_run
from finrobot.routes.settings import _settings_mutation_lock
from finrobot.run_store import TERMINAL_RUN_STATUSES
from finrobot.warning_text import redact_persisted_values, safe_error_text

DIRECTORY = Path(__file__).resolve().parent
DEMO_PATH = DIRECTORY.parent / "demo_output" / "artifact.json"
ARTIFACT_PATH = "/api/artifacts/"
router = APIRouter()


@dataclass
class LocalRuntime:
    app_id: str
    instance: str
    ticket: str = field(repr=False)
    port: int
    server: Server = field(repr=False)
    stopping: bool = False
    session: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    @property
    def cookie(self) -> str:
        return f"ashare_{self.instance}"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def has_session(self, request: Request) -> bool:
        return hmac.compare_digest(request.cookies.get(self.cookie, "").encode(), self.session.encode())


def is_public(path: str) -> bool:
    return path in {"/workspace", "/api/local/session"} or path.startswith("/workspace-assets/")


def data_engine_status(state) -> str:
    if not state.engine_ready:
        return "starting"
    if not state.deps.data_layer.provider_status():
        return "unavailable"
    return "ready"


@router.get("/workspace", include_in_schema=False)
async def workspace() -> FileResponse:
    return FileResponse(DIRECTORY / "index.html")


@router.get("/workspace/report", include_in_schema=False)
async def report() -> FileResponse:
    # Old bookmarks with ?view=full resolve to the same interactive document.
    return FileResponse(DIRECTORY / "report.html")


@router.get("/stocks/{ticker}/runs/{artifact_id}", include_in_schema=False)
async def old_report(ticker: str, artifact_id: str) -> RedirectResponse:
    query = urlencode({"id": artifact_id})
    return RedirectResponse(f"/workspace/report?{query}")


@router.post("/api/local/session", include_in_schema=False)
async def start_browser_session(request: Request) -> JSONResponse:
    runtime: LocalRuntime = request.app.state.local_runtime
    provided = request.headers.get("X-Access-Code", "").encode()
    if request.headers.get("Origin") != runtime.origin or not hmac.compare_digest(provided, runtime.ticket.encode()):
        raise HTTPException(status_code=401, detail="启动会话已失效，请重新双击启动脚本。")
    response = JSONResponse({"authenticated": True})
    response.set_cookie(runtime.cookie, runtime.session, httponly=True, samesite="strict")
    return response


@router.get("/api/local/status")
async def local_status(request: Request) -> dict:
    state = request.app.state
    runtime: LocalRuntime = state.local_runtime
    settings = state.deps.settings
    provider = settings.provider_by_id(settings.model_name.partition(":")[0])
    configured = bool(settings.is_model_configured and provider and provider.kind != "test")
    return {
        "data_engine": data_engine_status(state),
        "model_configured": configured,
        "agents_ready": state.agents_ready,
        "model_ready": bool(configured and state.agents_ready and state.sub_agents and not state.startup_error),

        "active_run": next(iter(state.run_tasks), None),
        "managed": True,
        "stopping": runtime.stopping,
    }


def _security(ticker: str) -> dict:
    info = parse_a_share(ticker)
    if info is None or not info["code"].isascii():
        raise HTTPException(status_code=400, detail="请输入六位股票代码，可带 .SH、.SS、.SZ 或 .BJ 后缀。")
    return info


@router.post("/api/local/compare")
async def compare_stocks(request: Request, body: CompareRequest) -> dict:
    return await compare(body, request.app.state.artifact_store)


@router.get("/api/local/security")
async def lookup_security(request: Request, ticker: str = Query(max_length=32)) -> dict:
    info = _security(ticker)
    ensure_engine_ready(request)
    if data_engine_status(request.app.state) != "ready":
        raise HTTPException(status_code=503, detail="数据引擎不可用，请查看启动窗口。")
    provider = EastMoneyProvider(timeout=8)
    try:
        company = await asyncio.wait_for(provider.lookup_security(info), timeout=14)
    except (ProviderError, OSError, ValueError, TimeoutError) as exc:
        raise HTTPException(status_code=502, detail="东方财富证券查询失败，请检查网络后重试。") from exc
    finally:
        await provider.aclose()
    if company is None:
        raise HTTPException(status_code=404, detail="证券在指定交易所的东方财富估值快照中不存在或暂无记录。")
    return {"ticker": info["ticker"], "company": company, "exchange": info["exchange"]}


def _legacy_artifact() -> tuple[Artifact | None, str]:
    try:
        path = DEMO_PATH.resolve(strict=True)
        if path != DEMO_PATH or path.stat().st_size > 10_000_000:
            return None, "旧导出路径或文件大小无效。"
        return Artifact.model_validate_json(path.read_bytes()), ""
    except FileNotFoundError:
        return None, ""
    except (OSError, RuntimeError, ValidationError, ValueError):
        return None, "demo_output/artifact.json 无法通过报告结构校验。"


install_report_exports(router, _legacy_artifact)
install_research(router, _legacy_artifact)


@router.get("/api/local/legacy")
async def legacy_report(request: Request) -> JSONResponse:
    artifact, error = await asyncio.to_thread(_legacy_artifact)
    if artifact is None:
        raise HTTPException(status_code=404, detail=error or "未找到旧导出报告。")
    return JSONResponse(redact_persisted_values(artifact.model_dump(mode="json")))


@router.get("/api/local/history")
async def history(request: Request, ticker: str = "", page: int = Query(1, ge=1, le=10000)) -> dict:
    state = request.app.state
    variants = set(ticker_variants(_security(ticker))) if ticker.strip() else None
    offset = (page - 1) * 20
    runs, reports = await asyncio.gather(
        state.run_store.list_runs(limit=21, tickers=sorted(variants) if variants else None, offset=offset),
        state.artifact_store.list_by_ticker(tickers=variants, include_archived=True, limit=21, offset=offset),
    )
    report_paths = [f"{ARTIFACT_PATH}{report.id}" for report in reports[:20]]
    linked = await state.run_store.linked_file_paths(report_paths)
    run_rows = []
    for run in runs[:20]:
        attachments = await state.run_store.list_artifacts(run.run_id)
        path = next((a.file_path for a in attachments if a.format == "json" and a.file_path), "")
        result = run.result_json if isinstance(run.result_json, dict) else {}
        structured = result.get("structured_data")
        financials = structured.get("data_collection") if isinstance(structured, dict) else None
        run_rows.append({
            "id": run.run_id, "ticker": run.ticker, "time": run.created_at,
            "company": _company_name(financials),
            "status": run.status, "model": run.model_snapshot, "language": run.language,
            "requirements": run.research_requirements, "pipeline": run.pipeline_type,
            "warnings": result.get("warnings") or [], "failed_validations": result.get("failed_validations") or [],
            "artifact": path.removeprefix(ARTIFACT_PATH) if path.startswith(ARTIFACT_PATH) else "",
            "error": safe_error_text(run.error, limit=500) if run.error else None,
        })
    report_rows = []
    for summary, path in zip(reports[:20], report_paths):
        if path in linked:
            continue
        artifact = await state.artifact_store.get(summary.id)
        if artifact is None:
            continue
        report_rows.append({
            "ticker": artifact.ticker, "time": artifact.meta.created_at, "artifact": artifact.id,
            "company": _company_name(artifact.inputs.raw_data),
            "status": None, "model": artifact.meta.model_snapshot, "language": artifact.meta.language,
            "requirements": artifact.meta.research_requirements,
            "pipeline": "research" if artifact.type == "equity_research" else artifact.type,
            "warnings": [*artifact.outputs.warnings, *artifact.compute_version.formula_warnings],
        })

    old, legacy_error = await asyncio.to_thread(_legacy_artifact)
    legacy = None
    if old and (variants is None or old.ticker in variants) and not await state.artifact_store.exists(old.id):
        legacy = {"artifact": old.id, "ticker": old.ticker, "time": old.meta.created_at, "model": old.meta.model_snapshot,
                  "company": _company_name(old.inputs.raw_data),
                  "warnings": [*old.outputs.warnings, *old.compute_version.formula_warnings]}
    return {"runs": run_rows, "reports": report_rows, "legacy": legacy, "legacy_error": legacy_error,
            "more": len(runs) > 20 or len(reports) > 20}


def _company_name(snapshot: object) -> str | None:
    name = snapshot.get("company_name") if isinstance(snapshot, dict) else None
    if isinstance(name, str):
        return name.strip() or None
    return None


def _delete_legacy_export(artifact_id: str) -> int:
    artifact, _ = _legacy_artifact()
    if artifact is None or artifact.id != artifact_id:
        return 0
    directory = DEMO_PATH.parent
    files = []
    for name in ("last_attempt.json", "result.json"):
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 10_000_000:
            continue
        try:
            metadata = json.loads(path.read_bytes())
        except ValueError:
            continue
        if isinstance(metadata, dict) and metadata.get("artifact_id") == artifact_id:
            if name == "result.json":
                files.extend(directory / report for report in ("report.md", "report.html"))
            files.append(path)
    files.append(DEMO_PATH)
    count = 0
    for path in files:
        if not path.is_symlink() and path.is_file():
            path.unlink(missing_ok=True)
            count += 1
    return count


def _delete_recorded_exports(paths: set[str]) -> int:
    root = FINROBOT_HOME.resolve() / "exports"
    if root.is_symlink():
        return 0
    count = 0
    for raw in paths:
        path = Path(raw)
        if path.is_relative_to(root) and path.resolve() == path and path.is_file():
            path.unlink(missing_ok=True)
            count += 1
    return count


@router.delete("/api/local/history/{kind}/{entry_id}")
async def delete_history_entry(
    kind: Literal["run", "report", "legacy"], entry_id: str, request: Request,
) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", entry_id):
        raise HTTPException(status_code=400, detail="历史记录编号无效。")
    state = request.app.state
    async with _settings_mutation_lock:
        if state.local_runtime.stopping:
            raise HTTPException(status_code=409, detail="服务正在停止，请重新启动后再删除。")
        try:
            deleted_files = await _delete_history_entry(state, kind, entry_id)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="未能删除全部相关文件。请检查文件权限后重试。") from exc
    return {"deleted": True, "files_deleted": deleted_files}


async def _delete_history_entry(state, kind: str, entry_id: str) -> int:
    from finrobot.routes.dashboard import invalidate_dashboard_caches

    runs, artifacts = state.run_store, state.artifact_store
    if kind == "run":
        run = await runs.get_run(entry_id)
        if run is None:
            raise HTTPException(status_code=404, detail="这条任务记录已不存在。")
        if run.status not in TERMINAL_RUN_STATUSES or entry_id in state.run_tasks:
            raise HTTPException(status_code=409, detail="任务仍在运行，请等待结束或取消任务后再删除。")
        attachments = {item.file_path for item in await runs.list_artifacts(entry_id) if item.file_path}
        shared = await runs.linked_file_paths(sorted(attachments), excluding_run=entry_id)
        exclusive = attachments - shared
        deleted_files = await asyncio.to_thread(_delete_recorded_exports, exclusive)
        for path in sorted(exclusive):
            if path.startswith(ARTIFACT_PATH):
                artifact_id = path.removeprefix(ARTIFACT_PATH)
                deleted_files += await asyncio.to_thread(_delete_legacy_export, artifact_id)
                await artifacts.delete(artifact_id)
        if not await runs.delete_terminal_run(entry_id):
            raise HTTPException(status_code=409, detail="任务记录已变更，请刷新历史记录。")
        invalidate_dashboard_caches()
        return deleted_files

    if await runs.linked_file_paths([f"{ARTIFACT_PATH}{entry_id}"]):
        raise HTTPException(status_code=409, detail="报告关联了任务，请从对应的任务记录删除。")
    exists = await artifacts.exists(entry_id)
    if kind == "legacy" and exists:
        raise HTTPException(status_code=409, detail="该报告已收录，请刷新历史后从报告记录删除。")
    if kind == "report" and not exists:
        raise HTTPException(status_code=404, detail="这份报告已不存在。")
    deleted_files = await asyncio.to_thread(_delete_legacy_export, entry_id)
    if kind == "legacy" and not deleted_files:
        raise HTTPException(status_code=404, detail="这份旧导出已不存在或已更新。")
    if kind == "report":
        await artifacts.delete(entry_id)
        invalidate_dashboard_caches()
    return deleted_files


class StopRequest(BaseModel):
    confirm_active: bool = False


@router.post("/api/local/stop")
async def stop_service(body: StopRequest, request: Request) -> dict:
    state = request.app.state
    runtime: LocalRuntime = state.local_runtime
    async with _settings_mutation_lock:
        active = list(state.run_tasks)
        if active and not body.confirm_active:
            raise HTTPException(status_code=409, detail="有任务正在运行，请确认取消任务并停止服务。")
        if not runtime.stopping:
            runtime.stopping = True
            try:
                for run_id in active:
                    await cancel_run(run_id, request)
            finally:
                runtime.server.should_exit = True
    return {"stopping": True}


class _NoCacheStaticFiles(StaticFiles):
    """Serve local workspace assets with ETag revalidation so upgrades never hit stale JS/CSS."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def install_local_web(app: FastAPI) -> None:
    app.include_router(router)
    # Mount only browser assets. Python code and the user's exports stay private.
    app.mount("/workspace-assets", _NoCacheStaticFiles(directory=DIRECTORY / "assets"), name="workspace-assets")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "请求参数无效，请检查填写内容。"}, status_code=422)
