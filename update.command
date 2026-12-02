#!/bin/bash
# 双击运行「每周增量更新」。跑完把结果留在窗口里，方便看。
cd "$(dirname "$0")" || exit 1

if [ ! -x .venv/bin/python ]; then
  echo "还没有 .venv，先执行："
  echo "  python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  read -r -p "按回车关闭窗口"
  exit 1
fi

./bin/tmfkb update
status=$?
echo
if [ $status -eq 0 ]; then
  echo "更新完成。下一步提交并推送："
  echo "  git add -A && git commit -m \"每周更新 \$(date +%F)\" && git push"
else
  echo "更新过程中有失败项（退出码 $status），看上面的明细。"
fi
read -r -p "按回车关闭窗口"
