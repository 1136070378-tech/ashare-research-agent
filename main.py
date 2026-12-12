"""FinRobot Web 部署入口 —— 单端口 HTTP 服务。

与桌面版的区别
==============
桌面版是「Tauri 外壳 + sidecar + Vite dev server」三件套，其中 A 股数据靠
Vite 中间件拦截浏览器请求实现。部署到远端沙箱后没有 Vite dev server，那套
机制失效，因此：

1. A 股取数改为引擎原生 provider（``eastmoney_provider.py``），随引擎启动；
2. 前端构建产物（``static/``）由本进程直接托管，API 与页面同源 —— 不需要
   CORS，也不需要把后端地址硬编码进前端；
3. ``TrustedHostMiddleware`` 原先只允许 loopback（防 DNS rebinding）。公网
   域名必然不在白名单里，这里改为读环境变量放行部署域名；
4. 新增访问口令中间件 —— 部署后任何拿到链接的人都能消耗 DeepSeek 额度，
   没有口令等于把密钥公开。

环境变量
========
``PORT``                 监听端口（平台注入）
``FINROBOT_ACCESS_CODE`` 访问口令。**未设置时拒绝一切 AI 请求**（fail-closed），
                         只有 /health 与静态资源可访问。
``FINROBOT_DEEPSEEK_KEY``DeepSeek API key；写入 FileSecretStore 后由引擎
                         既有 hydrate 流程读取，不落 settings.json。
``FINROBOT_PUBLIC_HOST`` 部署域名（可选）。设置后 TrustedHost 只放行
                         loopback + 该域名；不设置则放行全部 Host。
"""

from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("finrobot.web")

APP_ROOT = Path(__file__).resolve().parent
STATIC_DIR = APP_ROOT / "static"
LOCAL_WEB = os.environ.get("FINROBOT_LOCAL_WEB") == "1"

# ── 密钥注入 ──────────────────────────────────────────────────────────────
# 引擎约定：LLM provider key 存在 secret store 的 ``provider_key:<id>`` 下，
# 启动时由 ``hydrate_settings_from_secrets`` 读回。沙箱里没有钥匙串，会自动
# 落到 FileSecretStore（~/.finrobot/.secrets，0600 权限）。这里在导入 server
# 之前把环境变量里的 key 写进去，key 因此不会出现在 settings.json 里。
def _seed_secrets() -> None:
    key = os.environ.get("FINROBOT_DEEPSEEK_KEY", "").strip()
    if not key:
        logger.warning("FINROBOT_DEEPSEEK_KEY 未设置 —— AI 研报将不可用")
        return

    home = Path(os.environ.get("FINROBOT_HOME", Path.home() / ".finrobot"))
    secrets_path = home / ".secrets"
    secrets_path.parent.mkdir(parents=True, exist_ok=True)

    import json

    data: dict[str, str] = {}
    if secrets_path.exists():
        try:
            data = json.loads(secrets_path.read_text() or "{}")
        except (json.JSONDecodeError, OSError):
            data = {}
    if data.get("provider_key:deepseek") == key:
        return
    data["provider_key:deepseek"] = key
    secrets_path.write_text(json.dumps(data, indent=2, sort_keys=True))
    os.chmod(secrets_path, 0o600)
    logger.info("DeepSeek key 已写入 %s", secrets_path)


if not LOCAL_WEB:
    _seed_secrets()

# 引擎在 import 时会构建 app 并装好全部中间件与路由。
from finrobot import server as _server  # noqa: E402

app = _server.app


# ── 访问口令 ──────────────────────────────────────────────────────────────
# 为什么必需：DeepSeek 额度是计费的，公网链接一旦外泄，任何人都能无限触发
# 研报生成。没有配置口令时**拒绝**而不是放行 —— fail-closed。
#
# 本机 loopback 免口令：前端页面没有输口令的入口（本项目只做了后端门禁），
# 若本机也强制口令，浏览器发出的每个 API 请求都会 401 —— 界面能加载但功能全废。
# loopback 本身已是进程级隔离，只有本机用户能连，不存在外泄面。
# 公网/容器部署时 FINROBOT_PUBLIC_HOST 非空，或显式设 FINROBOT_LOCAL_TRUST=0
# 即可关闭这项豁免，口令重新对所有来源生效。
#
# 放行范围：静态资源与 /health 不需要口令（否则页面本身加载不出来，
# 用户连输口令的界面都看不到）。
class AccessCodeMiddleware(BaseHTTPMiddleware):
    OPEN_PATHS = ("/health", "/__gate", "/favicon.ico")
    OPEN_PREFIXES = ("/assets/", "/static/")
    LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

    @staticmethod
    def _local_trust_enabled() -> bool:
        # 显式关闭优先，其次看是否声明了公网域名
        if os.environ.get("FINROBOT_LOCAL_TRUST", "").strip() in {"0", "false", "no"}:
            return False
        if os.environ.get("FINROBOT_PUBLIC_HOST", "").strip():
            return False
        return True

    async def dispatch(self, request: Request, call_next):
        expected = os.environ.get("FINROBOT_ACCESS_CODE", "").strip()
        path = request.url.path

        if LOCAL_WEB:
            from frontend.local_web import is_public

            local = request.app.state.local_runtime
            origin = request.headers.get("Origin")
            if (origin and origin != local.origin) or request.headers.get("Sec-Fetch-Site") in {"same-site", "cross-site"}:
                return JSONResponse({"detail": "请从本机工作台访问。"}, status_code=403)
            if path == "/chat" and request.method == "POST":
                return JSONResponse({"detail": "本地工作台请通过任务表单启动分析。"}, status_code=403)
            if path == "/health" or is_public(path) or local.has_session(request):
                response = await call_next(request)
                if not path.startswith("/workspace-assets/"):
                    response.headers["Cache-Control"] = "no-store"
                    response.headers["Referrer-Policy"] = "no-referrer"
                    response.headers["X-Frame-Options"] = "DENY"
                return response
            return JSONResponse({"detail": "本机会话无效，请重新打开工作台。"}, status_code=401)

        if path in self.OPEN_PATHS or path.startswith(self.OPEN_PREFIXES):
            return await call_next(request)
        # 页面本身（HTML）要能加载，否则用户无处输入口令
        if path == "/" or path.endswith(".html"):
            return await call_next(request)

        # 本机 loopback 直连：前端无口令输入入口，放行以免功能全部 401。
        # 同时认 X-Forwarded-For / X-Real-IP —— 本地预览面板常经代理转发，
        # 此时 request.client 是代理地址，真实来源要看转发头。
        if self._local_trust_enabled():
            candidates = {request.client.host if request.client else ""}
            forwarded = request.headers.get("x-forwarded-for", "")
            candidates.update(part.strip() for part in forwarded.split(",") if part.strip())
            candidates.add(request.headers.get("x-real-ip", "").strip())
            if candidates & self.LOOPBACK_HOSTS:
                return await call_next(request)

        if not expected:
            return JSONResponse(
                {
                    "detail": "服务未配置访问口令（FINROBOT_ACCESS_CODE），AI 功能已锁定。",
                    "hint": "请在部署环境变量中设置 FINROBOT_ACCESS_CODE。",
                },
                status_code=503,
            )

        provided = request.headers.get("X-Access-Code", "") or request.query_params.get("code", "")
        if not provided or not hmac.compare_digest(provided, expected):
            return JSONResponse({"detail": "访问口令不正确或缺失"}, status_code=401)

        return await call_next(request)


app.add_middleware(AccessCodeMiddleware)


# ── TrustedHost 放开 ──────────────────────────────────────────────────────
# 引擎原配置只允许 127.0.0.1/localhost（防 DNS rebinding，桌面版合理）。
# 公网部署的 Host 必然是平台域名，必须放行。中间件按 add 顺序的逆序执行，
# 所以这里重新 add 一次会让它在最外层生效，覆盖掉原来的白名单。
from starlette.middleware.trustedhost import TrustedHostMiddleware  # noqa: E402

public_host = os.environ.get("FINROBOT_PUBLIC_HOST", "").strip()
allowed = ["127.0.0.1", "localhost", "testserver", "test"]
if LOCAL_WEB:
    allowed = ["127.0.0.1"]
elif public_host:
    allowed.append(public_host)
    logger.info("TrustedHost 白名单: %s", allowed)
else:
    allowed = ["*"]
    logger.warning("FINROBOT_PUBLIC_HOST 未设置 —— 放行全部 Host（建议在平台配置域名）")

app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed)


# ── 静态前端 ──────────────────────────────────────────────────────────────
# SPA 回退：非 /api 路径一律返回 index.html，由前端路由接管。
if LOCAL_WEB:
    from frontend.local_web import install_local_web

    install_local_web(app)

if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

if LOCAL_WEB:
    @app.get("/{full_path:path}", response_model=None, include_in_schema=False)
    async def _workspace_fallback(full_path: str) -> RedirectResponse | JSONResponse:
        if full_path.startswith(("api/", "chat", "health", "openapi.json")):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return RedirectResponse("/workspace")

elif STATIC_DIR.exists():
    @app.get("/", include_in_schema=False)
    async def _index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa(full_path: str):
        if full_path.startswith(("api/", "chat", "health", "openapi.json")):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = (STATIC_DIR / full_path).resolve()
        if candidate.is_file() and STATIC_DIR.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(STATIC_DIR / "index.html")

else:  # pragma: no cover

    @app.get("/", include_in_schema=False)
    async def _no_static() -> PlainTextResponse:
        return PlainTextResponse("static/ 缺失：请先执行前端构建", status_code=500)


# ── 启动 ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
