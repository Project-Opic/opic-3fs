# 3FS 源码编译容器（等效于 fork 的 dockerfile/dev.dockerfile + CI build.yml 环境）
# 国内适配：apt→aliyun 镜像、rustup/cargo→rsproxy；固定 clang-14 + rust 1.86.0 + fdb clients 7.1.61
FROM ubuntu:22.04

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

# apt 换 aliyun 源（与官方 runtime Dockerfile 一致）
RUN sed -i 's|http://.*\.ubuntu\.com|http://mirrors.aliyun.com|g' /etc/apt/sources.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      git wget curl ca-certificates \
      clang-format-14 clang-14 clang-tidy-14 lld-14 \
      build-essential meson ninja-build gcc-12 g++-12 cmake autoconf libtool pkg-config \
      google-perftools \
      libaio-dev libboost-all-dev libdouble-conversion-dev libdwarf-dev \
      libgflags-dev libgmock-dev libgoogle-glog-dev libgoogle-perftools-dev libgtest-dev \
      liblz4-dev liblzma-dev libssl-dev libunwind-dev libuv1-dev libsnappy-dev \
      libevent-dev libiberty-dev zlib1g-dev libzstd-dev libcap-dev libnuma-dev libabsl-dev && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# FoundationDB 客户端（与运行镜像一致：7.1.61，勿用 dev.dockerfile 默认的 7.3.63）
# 国内网络 GitHub release 慢：预先下载放入构建上下文（build 前执行）：
#   curl -L -o ctx/fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb \
#     https://ghfast.top/https://github.com/apple/foundationdb/releases/download/7.1.61/foundationdb-clients_7.1.61-1_amd64.deb
COPY fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb /tmp/fdb.deb
RUN dpkg -i /tmp/fdb.deb && rm /tmp/fdb.deb

# 系统 libfuse（submodule 静态版由 superbuild 单独编；tarball 同样预下载放 ctx/fuse-dl/）
COPY fuse-dl/fuse-3.16.2.tar.gz /tmp/fuse.tar.gz
RUN mkdir -p /tmp/fuse-src && tar -xzf /tmp/fuse.tar.gz -C /tmp/fuse-src --strip-components=1 && \
    cd /tmp/fuse-src && mkdir build && cd build && \
    meson setup .. && meson configure -D default_library=both && \
    ninja && ninja install && rm -rf /tmp/fuse-src /tmp/fuse.tar.gz

# Rust 1.86.0（CI 锁定版本），走 rsproxy 镜像
ENV RUSTUP_DIST_SERVER=https://rsproxy.cn \
    RUSTUP_UPDATE_ROOT=https://rsproxy.cn/rustup
RUN curl --proto '=https' --tlsv1.2 -sSf https://rsproxy.cn/rustup-init.sh | \
      sh -s -- -y --default-toolchain 1.86.0 --profile minimal && \
    mkdir -p /root/.cargo && \
    cat > /root/.cargo/config.toml <<'EOF'
[source.crates-io]
replace-with = 'rsproxy-sparse'

[source.rsproxy-sparse]
registry = "sparse+https://rsproxy.cn/index/"

[net]
git-fetch-with-cli = true
EOF
ENV PATH="/root/.cargo/bin:${PATH}"

WORKDIR /src
