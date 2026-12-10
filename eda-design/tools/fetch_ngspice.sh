#!/usr/bin/env bash
# 把 ngspice 装到本仓库的 .tools/ 下：下载 deb + 解包，不需要 root。
#
# 为什么不用 apt install：
#   本机 sudo 被 no_new_privileges 锁住；而我们只需要一个可执行的 ngspice
#   和它的 share/ 脚本，解包 deb 即可，不污染系统。
#
# 用法：
#   tools/fetch_ngspice.sh          # 已存在则直接复用
#   EDA_DESIGN_NGSPICE=/path/to/ngspice ./bin/eda-design xcheck ...
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/.tools/ngspice"
BIN="$DEST/usr/bin/ngspice"

if [ -x "$BIN" ]; then
  echo "ngspice 已存在: $BIN"
  "$BIN" --version | grep -m1 "ngspice-"
  exit 0
fi

if ! command -v apt-get >/dev/null 2>&1 || ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "需要 apt-get 与 dpkg-deb；或设置 EDA_DESIGN_NGSPICE 指向已有 ngspice" >&2
  exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cd "$TMP"

echo "下载 ngspice 包（仅下载，不需要 root）..."
apt-get download ngspice
DEB="$(ls ngspice_*.deb | head -1)"
echo "解包 $DEB → $DEST"
mkdir -p "$DEST"
dpkg-deb -x "$DEB" "$DEST"

"$BIN" --version | grep -m1 "ngspice-"
echo "完成：$BIN"
