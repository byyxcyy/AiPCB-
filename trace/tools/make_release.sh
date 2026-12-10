#!/usr/bin/env bash
# 构建扩展包并放进 releases/（仓库里的发布物与源码分开：dist/ 仍被忽略）。
# 产物是确定性的：同一份源码 → 同一个 sha256（构建器固定时间戳/权限/顺序）。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(PYTHONPATH="$ROOT/service" python3 -c 'import tracelab; print(tracelab.__version__)')"
NAME="trace-panel-${VERSION}.eext"

"$ROOT/bin/trace" eext >/dev/null
mkdir -p "$ROOT/releases"
cp "$ROOT/dist/$NAME" "$ROOT/releases/$NAME"
(cd "$ROOT/releases" && sha256sum "$NAME" > SHA256SUMS)
echo "releases/$NAME"
cat "$ROOT/releases/SHA256SUMS"
