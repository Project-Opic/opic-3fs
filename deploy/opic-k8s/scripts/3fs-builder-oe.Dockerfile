# 3FS 源码编译容器 —— openEuler 24.03-LTS-SP1 基座
# 等效上游 deepseek-ai/3FS CI（dockerfile/dev.dockerfile + build.yml），国内网络适配
FROM openeuler:24.03-lts-sp1

RUN dnf install -y \
      git make cmake gcc gcc-c++ clang clang-tools-extra llvm lld ninja-build meson python3 pkgconf \
      libatomic autoconf libtool patch which file binutils-devel \
      boost-devel libevent-devel glog-devel gflags-devel double-conversion-devel \
      libdwarf-devel libunwind-devel snappy-devel lz4-devel zstd-devel xz-devel \
      libaio-devel openssl-devel gperftools-devel gtest-devel gmock-devel \
      libuv-devel numactl-devel libcap-devel rdma-core-devel zlib-devel && \
    ln -sf /usr/lib64/libatomic.so.1 /usr/lib64/libatomic.so && \
    ln -sf /usr/bin/clang-format /usr/bin/clang-format-14 && \
    dnf clean all && rm -rf /var/cache/dnf

# FoundationDB 客户端 7.1.61（与集群 FDB 版本一致）：直接解包官方 deb（ar+tar），免 rpm
COPY fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb /tmp/fdb.deb
RUN cd /tmp && ar x fdb.deb && tar -xf "$(ls data.tar.*)" -C / && \
    rm -f /tmp/fdb.deb /tmp/*.tar.* /tmp/control.tar* && ldconfig

# 系统 libfuse 3.16.2（上游无 libfuse 子模块，按 CI 用源码装 3.16.2）
COPY fuse-dl/fuse-3.16.2.tar.gz /tmp/fuse.tar.gz
RUN mkdir -p /tmp/fuse-src && tar -xzf /tmp/fuse.tar.gz -C /tmp/fuse-src --strip-components=1 && \
    cd /tmp/fuse-src && mkdir b && cd b && \
    meson setup .. --prefix=/usr/local --libdir=lib64 --buildtype release --default-library both -D examples=false -D tests=false && \
    ninja && ninja install && rm -rf /tmp/fuse-src /tmp/fuse.tar.gz && \
    echo "/usr/local/lib64" > /etc/ld.so.conf.d/usrlocal.conf && echo "/usr/local/lib" >> /etc/ld.so.conf.d/usrlocal.conf && ldconfig

# Rust 1.86（上游 MSRV 1.85；CI 用 1.86），rsproxy 镜像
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
ENV PATH="/root/.cargo/bin:${PATH}" \
    PKG_CONFIG_PATH=/usr/local/lib64/pkgconfig:/usr/local/lib/pkgconfig

WORKDIR /src
