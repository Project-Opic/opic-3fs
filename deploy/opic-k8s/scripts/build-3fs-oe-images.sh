#!/usr/bin/env bash
# =============================================================================
# build-3fs-oe-images.sh — 上游 deepseek-ai/3FS @ openEuler 24.03-LTS-SP1 编译打包流水线
# 在编译机(10.26.8.157)上运行。与 build-3fs-images.sh（Aliyun fork superbuild 版）平行。
#
#   源码(已 clone) → 3fs-builder-oe 容器内原生 cmake 编译 → bake 6 个 openEuler 镜像
#   → push Harbor registry.opic-dev.ccoe.vip:18700/opic/3fs-*:<TAG>
#
# 用法: bash build-3fs-oe-images.sh [compile|package|push|all]   (默认 all)
# 环境变量: TAG(默认 oe-<short-sha>)  SRC(/opt/3fs-build/3fs-upstream)
#           OE_BASE(openeuler:24.03-lts-sp1)  PACK_DIR(/opt/3fs-build/oe/pack)
# =============================================================================
set -Eeuo pipefail

SRC="${SRC:-/opt/3fs-build/3fs-upstream}"
PACK_DIR="${PACK_DIR:-/opt/3fs-build/oe/pack}"
OE_CTX="${OE_CTX:-/opt/3fs-build/oe}"
FDB_DEB="${FDB_DEB:-/opt/3fs-build/ctx/fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb}"
FUSE_TGZ="${FUSE_TGZ:-/opt/3fs-build/ctx/fuse-dl/fuse-3.16.2.tar.gz}"
OE_BASE="${OE_BASE:-openeuler:24.03-lts-sp1}"
BUILDER_IMG="3fs-builder-oe:local"
BUILD_LOG=/opt/3fs-build/build-oe.log
JOBS="${JOBS:-4}"

log() { echo "[$(date +%H:%M:%S)] $*"; }
die() { log "ERROR: $*"; exit 1; }

[[ -d $SRC/.git && -d $SRC/third_party/folly ]] || die "源码未就绪: $SRC (子模块未初始化完)"
[[ -s $FDB_DEB ]] || die "缺 FDB deb: $FDB_DEB"
[[ -s $FUSE_TGZ ]] || die "缺 libfuse 源码包: $FUSE_TGZ"
docker image inspect "$OE_BASE" >/dev/null 2>&1 || die "缺基础镜像 $OE_BASE"

SHORT=$(git -C "$SRC" rev-parse --short=7 HEAD)
TAG="${TAG:-oe-$SHORT}"
log "SRC=$SRC HEAD=$(git -C "$SRC" rev-parse --short HEAD) TAG=$TAG"

# ---------- 1. 编译 ----------
compile() {
  if docker image inspect "$BUILDER_IMG" >/dev/null 2>&1; then
    log "编译镜像已存在，跳过构建"
  else
    log "构建编译镜像 $BUILDER_IMG（openEuler，约 10 分钟）"
    mkdir -p "$OE_CTX/fdb-deb" "$OE_CTX/fuse-dl"
    cp -f "$FDB_DEB" "$OE_CTX/fdb-deb/"
    cp -f "$FUSE_TGZ" "$OE_CTX/fuse-dl/"
    cp -f "$PACK_DIR/../3fs-builder-oe.Dockerfile" "$OE_CTX/" 2>/dev/null || true
    docker build -f "$OE_CTX/3fs-builder-oe.Dockerfile" -t "$BUILDER_IMG" "$OE_CTX"
  fi

  log "容器内编译 6 个二进制（日志 $BUILD_LOG，前台等待，约 1-2 小时）"
  # 上游原生构建方式（等价 CI）：patches/apply.sh + cmake + SHUFFLE_METHOD=g++11
  # cargo 由 cmake AddCrate 集成（release-cmake profile），无需单独 cargo build
  docker run --rm -v "$SRC":/src "$BUILDER_IMG" bash -c '
    cd /src
    # 本地补丁:上游 -fcoroutines-ts 是 clang<=15 写法,openEuler clang17 已移除该 flag;
    # clang17 下 C++20 协程默认启用,直接去掉(保留会触发 -Werror unused-command-line-argument)
    sed -i "s/-fcoroutines-ts//g; s/-fcoroutines//g" CMakeLists.txt
    # 本地补丁:clang17 对 rocksdb 等第三方代码有新增告警,-Werror 会中断编译,降级为告警不致命
    sed -i "s/-Wall -Wextra -Werror -Wpedantic/-Wall -Wextra/" CMakeLists.txt
    sed -i "s/ -Werror\")/\\\")/" third_party/rocksdb/CMakeLists.txt
    ./patches/apply.sh || echo "patches apply failed (maybe already applied), continuing"
    cmake -S . -B build \
      -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang \
      -DCMAKE_BUILD_TYPE=RelWithDebInfo -DSHUFFLE_METHOD=g++11
    cmake --build build --parallel '"$JOBS"' \
      --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main
  ' 2>&1 | tee "$BUILD_LOG"

  local missing=()
  for b in mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main; do
    [[ -s "$SRC/build/bin/$b" ]] || missing+=("$b")
  done
  (( ${#missing[@]} == 0 )) || die "编译缺产物: ${missing[*]}（查 $BUILD_LOG）"
  ls -l "$SRC/build/bin"
  log "编译完成 ✓"
}

# ---------- 2. 打包（openEuler 运行镜像，逐个 docker buildx build）----------
package() {
  mkdir -p "$PACK_DIR/fdb-deb"
  cp -f "$FDB_DEB" "$PACK_DIR/fdb-deb/"
  log "逐个构建 6 个镜像（TAG=$TAG，默认 docker 驱动/BuildKit）"
  for comp in meta storage mgmtd admin-cli fuse init; do
    log "  -> $comp"
    docker buildx build \
      --build-context "bin=$SRC/build/bin" \
      --build-context "data_placement=$SRC/deploy/data_placement" \
      --build-context "builder=docker-image://$BUILDER_IMG" \
      --target "$comp" \
      -t "registry.opic-dev.ccoe.vip:18700/opic/3fs-$comp:$TAG" \
      --load "$PACK_DIR"
  done
  log "打包完成 ✓"
}

push() {
  local reg=registry.opic-dev.ccoe.vip:18700
  docker login -u admin --password-stdin "$reg" <<< "${HARBOR_PASS:-Harbor12345}"
  for c in mgmtd meta storage fuse admin-cli init; do
    log "push 3fs-$c:$TAG"
    docker push "$reg/opic/3fs-$c:$TAG"
  done
  log "push 完成 ✓"
}

case "${1:-all}" in
  compile) compile ;;
  package) package ;;
  push) push ;;
  all) compile; package; push ;;
  *) die "未知阶段: $1" ;;
esac
log "全部完成: TAG=$TAG"
