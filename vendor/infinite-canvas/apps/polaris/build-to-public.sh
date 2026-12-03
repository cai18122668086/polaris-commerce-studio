#!/usr/bin/env bash
# 构建无限画布，放进主站 public/canvas-studio/。
# 必须在主站 `npm run build` 之前跑：vinext 构建时才登记 public 里的文件，之后再拷进去的不会被提供。
# 用法：bash vendor/infinite-canvas/apps/polaris/build-to-public.sh [--skip-install]
# 需要 node 22+ 与 corepack；依赖装在 vendor/infinite-canvas/node_modules（只装画布用到的包，约 440M）。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
VENDOR=$(cd "$HERE/../.." && pwd)
ROOT=$(cd "$VENDOR/../.." && pwd)
PNPM="corepack pnpm@12.6.0"

if [ "${1:-}" != "--skip-install" ]; then
  (cd "$VENDOR" && $PNPM install --filter "@infinite-canvas/polaris..." --ignore-scripts --frozen-lockfile)
fi
(cd "$HERE" && VITE_BASE=/canvas-studio/ $PNPM exec vite build)

rm -rf "$ROOT/public/canvas-studio"
cp -a "$HERE/dist" "$ROOT/public/canvas-studio"
test -f "$ROOT/public/canvas-studio/index.html"
echo "canvas-studio -> $ROOT/public/canvas-studio ($(du -sh "$ROOT/public/canvas-studio" | cut -f1))"
