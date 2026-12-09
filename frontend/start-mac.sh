#!/bin/bash
# Finder-launched shells may lack Homebrew or python.org's usual PATH entries.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
project="$(cd "$(dirname "$0")/.." && pwd)" || exit 1
cd "$project" || exit 1

launch() {
    local candidate python_cmd
    for candidate in .venv venv; do
        if [ -e "$candidate" ] || [ -L "$candidate" ]; then
            if [ ! -x "$candidate/bin/python" ]; then
                echo "启动失败：$candidate/bin/python 缺失或不可执行。请修复该项目环境。"
                return 1
            fi
            "$candidate/bin/python" -B -m frontend.launcher
            return $?
        fi
    done
    if [ -n "${VIRTUAL_ENV:-}" ]; then
        if [ ! -x "$VIRTUAL_ENV/bin/python" ]; then
            echo "启动失败：当前虚拟环境的 Python 缺失或不可执行。"
            return 1
        fi
        "$VIRTUAL_ENV/bin/python" -B -m frontend.launcher
        return $?
    fi
    python_cmd="$(command -v python3)"
    if [ "$python_cmd" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ] &&
        ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
        python_cmd=""
        for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
            if [ -x "$candidate" ]; then
                python_cmd="$candidate"
                break
            fi
        done
    fi
    if [ -z "$python_cmd" ]; then
        echo "启动失败：未找到现有 Python 3。请先配置项目运行环境。"
        return 1
    fi
    "$python_cmd" -B -m frontend.launcher
}

launch
status=$?
if [ "$status" -ne 0 ] && [ "${1:-}" = --pause ]; then
    read -r -p "按回车关闭此窗口。"
fi
exit "$status"
