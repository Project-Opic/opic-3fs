#!/bin/bash
# 构建 3fs-bench 压测镜像（USRBIO + fio + Python 绑定 + 容器内自挂载 fuse 客户端）。
#
# 在 157（有 3fs-builder-oe:local 与源码树/构建目录的机器）上运行。
# 产物：registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:<TAG>
#
# 前置条件（说明见方案 §T0.3）：
#   - /opt/3fs-build/3fs-upstream（源码树 + build 目录，CMAKE_HOME_DIRECTORY=/src）
#   - /opt/3fs-build/ctx/fio-fio-3.34（fio 源码编译产物）
#   - /opt/opic/3fs-repo（本仓库，提供 fio 插件与 hf3fs_fuse 包）
#   - 集群内 opic/3fs-fuse:<ver> 镜像（取 hf3fs_fuse_main）
set -euo pipefail

TAG="${TAG:-v0.6}"
R="${REGISTRY:-registry.opic-dev.ccoe.vip:18700/opic}"
B="${BUILD_ROOT:-/opt/3fs-build/bench-image}"
SRC=/opt/3fs-build/3fs-upstream
FIO_SRC=/opt/3fs-build/ctx/fio-fio-3.34
REPO=/opt/opic/3fs-repo
BUILDER=3fs-builder-oe:local

log() { printf '\n=== %s ===\n' "$*"; }

log "1/7 构建 API 共享库与 fio 插件"
docker run --rm -v "$SRC":/src -v /opt/3fs-build/ctx:/ctx -v "$REPO":/repo \
  -w /src "$BUILDER" bash -lc '
    cmake --build build --target hf3fs_api_shared -j4
    cd /repo/benchmarks/fio_usrbio
    make HF3FS_LIB_DIR=/src/build/src/lib/api \
         HF3FS_INCLUDE_DIR=/src/src/lib/api \
         FIO_SRC_DIR=/ctx/fio-fio-3.34'

log "2/7 构建 Python 绑定（需要 python3-devel，版本必须与基座 3.11.6-45 一致）"
docker run --rm -v "$SRC":/src -w /src "$BUILDER" bash -lc '
    dnf install -y python3-devel >/dev/null 2>&1
    cmake --build build --target hf3fs_py_usrbio -j4'

log "3/7 准备构建上下文"
rm -rf "$B"; mkdir -p "$B"/{lib64,fuse,py}
cp -L "$FIO_SRC/fio" "$B/fio"
cp "$SRC/build/src/lib/api/libhf3fs_api_shared.so" "$B/"
cp "$REPO/benchmarks/fio_usrbio/hf3fs_usrbio.so" "$B/"
cp "$SRC/build/src/lib/py"/hf3fs_py_usrbio.cpython-*.so "$B/py/"
cp -r "$REPO/hf3fs_fuse" "$B/py/"
cp "$REPO/tests/fuse/usrbio.py" "$B/py/usrbio_test.py"

log "4/7 收集运行时依赖（25 个库）"
docker run --rm --entrypoint bash -v "$B":/out "$BUILDER" -lc '
  set -e
  cd /out/lib64
  for n in libnuma.so.1 \
           libboost_context.so.1.83.0 libboost_filesystem.so.1.83.0 \
           libboost_program_options.so.1.83.0 libboost_regex.so.1.83.0 \
           libboost_system.so.1.83.0 libboost_thread.so.1.83.0 \
           libboost_chrono.so.1.83.0 libboost_atomic.so.1.83.0 \
           libdouble-conversion.so.3 libgflags.so.2.2 libglog.so.1 \
           libsnappy.so.1 libaio.so.1 libunwind.so.8 libatomic.so.1 \
           libibverbs.so.1 libicudata.so.74 libicui18n.so.74 libicuuc.so.74 \
           libnl-3.so.200 libnl-route-3.so.200 libtcmalloc.so.4 librdmacm.so.1; do
    cp -L "/usr/lib64/$n" .
  done
  cp -L /usr/local/lib64/libfuse3.so.3 /out/fuse/
  ls -1 | wc -l'

log "5/7 取 fuse 客户端与配置"
FUSE_IMG=$(kubectl -n 3fs get ds fuse-3fs -o jsonpath='{.spec.template.spec.containers[0].image}')
CID=$(docker create "$FUSE_IMG")
docker cp "$CID:/usr/local/bin/hf3fs_fuse_main" "$B/fuse/"
docker rm -f "$CID" >/dev/null
kubectl -n 3fs get cm fuse-main-3fs -o jsonpath='{.data.fuse_main\.toml}' > "$B/fuse/fuse_main.toml"

log "6/7 放置 Dockerfile 与 entrypoint"
cp "$(dirname "$0")/3fs-bench.Dockerfile" "$B/Dockerfile"
cp "$(dirname "$0")/3fs-bench-entrypoint.sh" "$B/entrypoint.sh"

log "7/7 构建镜像"
docker build -t "$R/3fs-bench:$TAG" "$B"

log "自检"
docker run --rm --entrypoint bash "$R/3fs-bench:$TAG" -lc '
  echo -n "API 缺库: "; ldd /usr/local/lib/libhf3fs_api_shared.so | grep -c "not found" || true
  echo -n "fio:      "; fio --version
  python3 -c "import hf3fs_py_usrbio; print(\"py 绑定: OK\")"
  python3 -c "from hf3fs_fuse import io; print(\"hf3fs_fuse.io: OK\")"
  python3 -c "import numpy; print(\"numpy:\", numpy.__version__)"'

log "完成：$R/3fs-bench:$TAG"
echo "分发到其它节点（内网 CA 不受信，用 save|load）："
echo "  docker save $R/3fs-bench:$TAG | gzip -1 | ssh root@<target> 'gunzip | docker load'"
