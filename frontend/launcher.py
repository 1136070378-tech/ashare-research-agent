"""Check the existing environment and run one local instance of the existing app."""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent.parent
APP_ID = "ashare-research-agent.local.v1"
HOST = "127.0.0.1"
STARTUP_TIMEOUT = 35


class LaunchError(RuntimeError):
    pass


def check_environment() -> None:
    if not ((3, 11) <= sys.version_info[:2] < (4, 0)):
        raise LaunchError(f"当前 Python 为 {sys.version.split()[0]}，项目需要 Python 3.11 或以上的 3.x 版本。")

    from importlib import metadata

    try:
        from packaging.requirements import Requirement
    except ImportError as exc:
        raise LaunchError("当前环境缺少依赖 packaging。请按照项目依赖声明补齐。") from exc

    problems = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        requirement = Requirement(line)
        try:
            installed = metadata.version(requirement.name)
        except metadata.PackageNotFoundError:
            problems.append(f"缺少 {requirement}")
        else:
            if installed not in requirement.specifier:
                problems.append(f"{requirement.name} 已安装 {installed}，需要 {requirement.specifier}")
    if problems:
        raise LaunchError("依赖检查未通过。\n  " + "\n  ".join(problems))

def check_imports() -> None:
    from importlib import import_module

    for module in (
        "fastapi", "uvicorn", "pydantic_ai", "pydantic_settings", "aiosqlite", "httpx",
        "yfinance", "click", "yaml", "matplotlib", "jinja2", "rank_bm25", "edgar", "ddgs",
        "finrobot.engine.data.providers.edgar_provider",
    ):
        try:
            import_module(module)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise LaunchError(f"无法加载依赖 {module}：{exc}") from exc


@contextmanager
def instance_lock(path: Path):
    # A kernel-held lock survives simultaneous launches and drops after a crash.
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "r+b") as handle:
        if os.name == "nt":
            import msvcrt

            if not handle.read(1):
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                yield False
                return
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True


def reserve_port(start: int):
    for port in range(start, min(start + 21, 65536)):
        connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            connection.bind((HOST, port))
            return connection, port
        except OSError as exc:
            connection.close()
            if exc.errno == errno.EPERM:
                raise LaunchError(f"系统拒绝绑定本机端口 {port}（{exc}）。") from exc
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
    raise LaunchError(f"端口 {start}–{min(start + 20, 65535)} 无法绑定，请关闭自己的占用程序或改用其他端口。")


def _verified_url(info: dict) -> str | None:
    port = info.get("port")
    instance = info.get("instance")
    if info.get("project") != str(ROOT) or type(port) is not int or not 1 <= port <= 65535:
        return None
    ticket = info.get("ticket")
    if not isinstance(instance, str) or not isinstance(ticket, str) or not re.fullmatch(r"[\w-]{43}", ticket, re.ASCII):
        return None
    url = f"http://{HOST}:{port}"
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(url + "/health", timeout=0.6) as reply:
            if reply.geturl() != url + "/health":
                return None
            health = json.loads(reply.read(4096))
    except (URLError, OSError, ValueError):
        return None
    if (isinstance(health, dict) and health.get("app") == APP_ID
            and health.get("instance") == instance and health.get("web_ready") is True):
        return url
    return None


def open_default_browser(url: str) -> bool:
    try:
        if sys.platform == "darwin":
            return subprocess.run(["/usr/bin/open", url], check=False, timeout=12).returncode == 0
        if os.name == "nt":
            os.startfile(url)
            return True
        return webbrowser.open(url)
    except (OSError, subprocess.TimeoutExpired):
        return False


def open_when_ready(state_file: Path, done: threading.Event, expected: dict | None = None) -> bool:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while not done.is_set() and time.monotonic() < deadline:
        try:
            info = expected or json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        if isinstance(info, dict) and (url := _verified_url(info)):
            if not open_default_browser(f"{url}/workspace#{info['ticket']}"):
                print("无法打开默认浏览器。请设置默认浏览器后再次双击启动。", flush=True)
                return False
            print(f"已打开工作台 {url}/workspace", flush=True)
            return True
        done.wait(0.2)
    return False


def run() -> int:
    print(f"A 股 AI 研报平台 · Python {sys.version.split()[0]} · {sys.executable}", flush=True)
    check_environment()
    from finrobot.paths import FINROBOT_HOME

    FINROBOT_HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = FINROBOT_HOME / "local-workspace.lock"
    state_path = FINROBOT_HOME / "local-workspace.json"
    with instance_lock(lock_path) as acquired:
        done = threading.Event()
        if not acquired:
            if open_when_ready(state_path, done):
                return 0
            raise LaunchError("已有启动器占用当前 FinRobot 数据目录，但未能验证为此项目的可用实例。请查看原启动窗口。")

        check_imports()
        from frontend.local_web import LocalRuntime
        import uvicorn

        try:
            port_start = int(os.environ.get("PORT", "8000"))
            if not 1 <= port_start <= 65535:
                raise ValueError()
        except ValueError as exc:
            raise LaunchError("PORT 必须是 1 到 65535 之间的整数。") from exc
        listener, port = reserve_port(port_start)
        with listener:
            ticket = secrets.token_urlsafe(32)
            instance = secrets.token_hex(16)
            os.environ["FINROBOT_LOCAL_WEB"] = "1"
            os.environ["FINROBOT_ACCESS_CODE"] = ticket
            os.environ["FINROBOT_CAPABILITY_TOKEN"] = ticket
            from main import app

            server = uvicorn.Server(uvicorn.Config(
                app, host=HOST, port=port, access_log=False, timeout_graceful_shutdown=8,
            ))
            app.state.local_runtime = LocalRuntime(APP_ID, instance, ticket, port, server)
            info = {"project": str(ROOT), "port": port, "instance": instance, "ticket": ticket}
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=state_path.parent, prefix="local-workspace-", delete=False,
            ) as stream:
                pending = Path(stream.name)
                json.dump(info, stream)
            try:
                pending.replace(state_path)
            finally:
                pending.unlink(missing_ok=True)

            def open_browser() -> None:
                if not open_when_ready(state_path, done, info) and not done.is_set():
                    print("未能自动打开工作台，请查看启动窗口的提示。", flush=True)
                    if not server.started:
                        server.should_exit = True

            browser_thread = threading.Thread(target=open_browser, daemon=True)
            print("关闭网页后任务继续运行。停止服务请用页面按钮或 Ctrl+C，关闭启动窗口也会结束服务。", flush=True)
            browser_thread.start()
            try:
                server.run(sockets=[listener])
            except KeyboardInterrupt:
                return 0 if server.started else 1
            finally:
                done.set()
                browser_thread.join(timeout=1)
                state_path.unlink(missing_ok=True)
            if not server.started:
                raise LaunchError("网页服务未能启动，请查看上方错误。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (LaunchError, OSError, ImportError) as exc:
        print(f"启动失败：{exc}\n请检查所选 Python 环境或本机权限。", file=sys.stderr)
        sys.exit(1)
