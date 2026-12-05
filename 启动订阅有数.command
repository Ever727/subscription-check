#!/bin/zsh
cd -- "${0:A:h}"
if ! command -v python3 >/dev/null 2>&1; then
  print "请先安装 Python 3.9 或更高版本：https://www.python.org/downloads/"
else
  python3 -B launch.py
fi
read -k 1 "?按任意键关闭窗口。"
