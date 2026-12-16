"""Run the report page against real FastAPI export endpoints and a synthetic store.

Usage: python tests/run_export_browser.py <output-directory> [viewport-width]
Requires Python test dependencies, Node Playwright and an installed Chromium.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_report_exports import make_app

if __name__ == "__main__":
    config = uvicorn.Config(make_app(), host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() >= deadline or not thread.is_alive():
                raise RuntimeError("test API did not start")
            time.sleep(.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        subprocess.run(["node", "tests/export-browser.cjs", *sys.argv[1:]], check=True,
                       env={**os.environ, "EXPORT_TEST_PORT": str(port)})
        from check_export_pdf import check
        for name in ("direct.pdf", "offline.pdf"):
            check(Path(sys.argv[1]) / name)
    finally:
        server.should_exit = True
        thread.join(5)
