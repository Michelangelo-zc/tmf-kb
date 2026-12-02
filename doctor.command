#!/bin/bash
# 双击运行「环境自检」。macOS 会用「终端」打开本文件并执行。
cd "$(dirname "$0")" || exit 1

echo "项目目录：$(pwd)"
if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
else
  PY="$(command -v python3)"
fi
echo "解释器：${PY:-未找到 python3}"
echo

if [ -z "$PY" ] || ! "$PY" -c "import yaml, requests, bs4, lxml" 2>/dev/null; then
  echo "依赖还没装好。先在新终端里执行："
  echo "  python3.11 -m venv .venv"
  echo "  .venv/bin/pip install -r requirements.txt"
  echo
  read -r -p "按回车关闭窗口"
  exit 1
fi

./bin/tmfkb doctor
echo
read -r -p "按回车关闭窗口"
