#!/bin/bash
# FinRobot Web 本地试跑 —— 读取本机已有的 DeepSeek 密钥，无需手抄。
# 用法：双击，或在终端执行 bash run-local.sh
set -euo pipefail

APP="$(cd "$(dirname "$0")" && pwd)"
cd "$APP"

echo "════════════════════════════════════════"
echo "  FinRobot Web 本地试跑"
echo "════════════════════════════════════════"
echo

# ── 1. Python 版本 ────────────────────────────────────────────────────────
PY=""
for c in python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1; then
    v=$("$c" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "0.0")
    major=${v%%.*}; minor=${v##*.}
    if [ "$major" = "3" ] && [ "$minor" -ge 11 ]; then PY="$c"; break; fi
  fi
done
if [ -z "$PY" ]; then
  echo "✗ 未找到 Python 3.11+（引擎要求 >=3.11）"
  echo "  请先安装：brew install python@3.12"
  exit 1
fi
echo "✓ Python: $PY ($("$PY" -V 2>&1))"

# ── 2. 虚拟环境 ──────────────────────────────────────────────────────────
if [ ! -d ".venv" ]; then
  echo "→ 创建虚拟环境…"
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# ── 3. 依赖 ──────────────────────────────────────────────────────────────
if ! python -c "import fastapi, uvicorn, pydantic_ai" >/dev/null 2>&1; then
  echo "→ 安装依赖（首次约 3–8 分钟）…"
  python -m pip install --upgrade pip -q
  python -m pip install -r requirements.txt
else
  echo "✓ 依赖已就绪"
fi

# ── 4. 密钥 ──────────────────────────────────────────────────────────────
# 优先用环境变量；否则从本机 ~/.finrobot/.secrets 读已有的 DeepSeek key。
if [ -z "${FINROBOT_DEEPSEEK_KEY:-}" ]; then
  SECRETS="$HOME/.finrobot/.secrets"
  if [ -f "$SECRETS" ]; then
    FINROBOT_DEEPSEEK_KEY=$(python -c 'import json,sys;print(json.load(open(sys.argv[1])).get("provider_key:deepseek",""))' "$SECRETS" 2>/dev/null || echo "")
  fi
fi
if [ -z "${FINROBOT_DEEPSEEK_KEY:-}" ]; then
  echo
  echo "✗ 未找到 DeepSeek 密钥"
  echo "  方式一：export FINROBOT_DEEPSEEK_KEY='sk-...'"
  echo "  方式二：先在本机版 FinRobot 里配置好密钥（~/.finrobot/.secrets）"
  exit 1
fi
export FINROBOT_DEEPSEEK_KEY
echo "✓ DeepSeek 密钥已加载（${FINROBOT_DEEPSEEK_KEY:0:6}…${FINROBOT_DEEPSEEK_KEY: -4}）"

# ── 5. 访问口令 ──────────────────────────────────────────────────────────
# 不提供任何固定默认值：写死的口令等于没有口令。
# 未显式传入时随机生成一个，仅本次进程有效，用完即弃。
if [ -z "${FINROBOT_ACCESS_CODE:-}" ]; then
  FINROBOT_ACCESS_CODE=$(python -c 'import secrets;print(secrets.token_urlsafe(16))')
  export FINROBOT_ACCESS_CODE
  echo "✓ 访问口令（本次随机生成）: $FINROBOT_ACCESS_CODE"
  echo "  口令每次启动都会变，仅本机本次有效。"
else
  echo "✓ 访问口令: 已从环境变量读取"
fi

# ── 6. 端口 ──────────────────────────────────────────────────────────────
export PORT="${PORT:-8000}"
export FINROBOT_PUBLIC_HOST=""   # 本地不需要 Host 白名单

echo
echo "→ 启动服务 http://127.0.0.1:$PORT"
echo "  健康检查: curl http://127.0.0.1:$PORT/health"
echo "  接口需带口令: curl -H 'X-Access-Code: $FINROBOT_ACCESS_CODE' http://127.0.0.1:$PORT/api/..."
echo "  按 Ctrl+C 停止"
echo
exec python main.py
