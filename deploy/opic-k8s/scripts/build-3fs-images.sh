#!/usr/bin/env bash
# build-3fs-images.sh — 容器化编译 deepseek-ai/3fs（Aliyun fork 基线）并推送组件镜像到 Harbor
#
# 流程（与 fork CI 一致）：
#   1) 构建编译容器镜像（3fs-builder.Dockerfile：ubuntu22.04 + clang-14 + rust 1.86 + fdb-clients 7.1.61）
#   2) patches/apply.sh（folly 补丁）
#   3) 容器内跑 super/build.sh（superbuild：zstd/liburing/rocksdb/leveldb/arrow/fmt/folly/libfuse/jemalloc →
#      mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main）
#   4) docker buildx bake prod 打 6 个组件镜像（deploy/container/Dockerfile，bin 来自第 3 步）
#   5) docker push 到 registry.opic-dev.ccoe.vip:18700/opic/
#
# 用法（在 157 上执行）：bash build-3fs-images.sh [stage]
#   stage = all|compile|bake|push   （默认 all）
set -euo pipefail

SRC=${SRC:-/opt/3fs-build/3fs-src}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
BUILDER_IMG=${BUILDER_IMG:-3fs-builder:local}
PREFIX=${PREFIX:-registry.opic-dev.ccoe.vip:18700/opic/3fs}
LOGDIR=${LOGDIR:-/opt/3fs-build/logs}
mkdir -p "$LOGDIR"

log(){ echo "[$(date '+%F %T')] $*" | tee -a "$LOGDIR/build.log"; }

cd "$SRC"
SHORT=$(git rev-parse --short HEAD)
TAG=${TAG:-src-$SHORT}
BIN_DIR="$SRC/super/build/3fs-prefix/src/3fs-build/bin"
COMPONENTS=(meta storage mgmtd admin-cli fuse init)

log "=== 3FS 源码构建：commit=$SHORT tag=$TAG prefix=$PREFIX ==="

stage_builder() {
  log "[1/5] 构建编译环境镜像 $BUILDER_IMG"
  mkdir -p "$SCRIPT_DIR/ctx"
  cp "$SCRIPT_DIR/3fs-builder.Dockerfile" "$SCRIPT_DIR/ctx/"
  docker build -f "$SCRIPT_DIR/ctx/3fs-builder.Dockerfile" -t "$BUILDER_IMG" "$SCRIPT_DIR/ctx" \
    > >(tee "$LOGDIR/builder.log") 2>&1
}

stage_compile() {
  log "[2/5] 应用 folly 补丁"
  "$SRC/patches/apply.sh" 2>&1 | tee -a "$LOGDIR/compile.log"
  log "[3/5] 容器内源码编译（superbuild，4 核机器预计 8~16h，日志 $LOGDIR/compile.log）"
  docker run --rm -v "$SRC:/src" -w /src/super "$BUILDER_IMG" \
    bash -c "./build.sh" >> "$LOGDIR/compile.log" 2>&1
  ls -la "$BIN_DIR" | tee -a "$LOGDIR/compile.log"
  log "[3/5] 编译完成：$(ls "$BIN_DIR" | tr '\n' ' ')"
}

stage_bake() {
  log "[4/5] buildx bake 打包 6 组件镜像 tag=$TAG"
  ( cd "$SRC" && TAG="$TAG" PREFIX="$PREFIX" docker buildx bake \
      -f deploy/container/docker-bake.hcl prod ) > >(tee "$LOGDIR/bake.log") 2>&1
}

stage_push() {
  log "[5/5] 推送到 Harbor"
  HARBOR_USER=${HARBOR_USER:-admin}
  echo "${HARBOR_PASS:-Harbor12345}" | docker login registry.opic-dev.ccoe.vip:18700 \
    -u "$HARBOR_USER" --password-stdin
  for c in "${COMPONENTS[@]}"; do
    log "push ${PREFIX}-${c}:${TAG}"
    docker push "${PREFIX}-${c}:${TAG}" >> "$LOGDIR/push.log" 2>&1
  done
  log "全部镜像推送完成："
  for c in "${COMPONENTS[@]}"; do echo "  ${PREFIX}-${c}:${TAG}"; done
}

case "${1:-all}" in
  all)     stage_builder; stage_compile; stage_bake; stage_push ;;
  compile) stage_compile; stage_bake; stage_push ;;
  bake)    stage_bake; stage_push ;;
  push)    stage_push ;;
  builder) stage_builder ;;
  *) echo "usage: $0 [all|compile|bake|push|builder]"; exit 1 ;;
esac
log "=== DONE ($1) ==="
