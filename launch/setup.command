#!/bin/bash
# 首次运行或更新后由 Line Item.app 打开：安装依赖、构建网页，然后启动。
cd "$(dirname "$0")/.." || exit 1
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
for p in python3.14 python3.13 python3.12 python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    exec "$p" -X utf8 launch/launcher.py --setup
  fi
done
echo "需要 Python 3.12 或更新版本。下载：https://www.python.org/downloads/"
exit 1
