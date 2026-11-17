# 3FS 运行镜像（openEuler 24.03-LTS-SP1 基座，六组件多阶段）
# 结构对齐 Aliyun fork deploy/container/Dockerfile，基座换成 openEuler：
#   apt → dnf，libibverbs1 → rdma-core，fuse/boost/fdb 库由 builder 或本地文件提供
# 构建上下文 = oe-pack/；named contexts: bin(编译产物) data_placement builder(3fs-builder-oe)
# syntax=docker/dockerfile:1.14

FROM openeuler:24.03-lts-sp1 AS strip
RUN dnf install -y binutils file && dnf clean all

FROM openeuler:24.03-lts-sp1 AS fdb-install
RUN dnf install -y binutils tar && dnf clean all
COPY --link fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb /tmp/fdb.deb
RUN cd /tmp && ar x fdb.deb && tar -xf "$(ls data.tar.*)" -C / && rm -rf /tmp/*

# 公共运行时基座（boost/glog/gflags/folly 依赖 + eRDMA 用户态 + FUSE 支撑）
FROM openeuler:24.03-lts-sp1 AS base
RUN dnf install -y \
      boost glog gflags double-conversion libevent snappy lz4 zstd xz-libs libaio \
      openssl-libs numactl-libs rdma-core libibverbs jemalloc gperftools-libs \
      util-linux libgcc libstdc++ libatomic libunwind && \
    dnf clean all && rm -rf /var/cache/dnf && \
    mkdir -p /etc/foundationdb
COPY --link --from=fdb-install /usr/lib/libfdb_c.so /usr/lib64/libfdb_c.so
# libfuse 3.16.2（与编译期一致），放默认 loader 路径
COPY --link --from=builder /usr/local/lib64/libfuse3.so.3 /usr/lib64/libfuse3.so.3

# ---- 按组件 strip（strip.sh: objcopy 分离 debuginfo）----
FROM strip AS storage-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh storage_main
FROM strip AS meta-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh meta_main
FROM strip AS mgmtd-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh mgmtd_main
FROM strip AS admin-cli-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh admin_cli
FROM strip AS fuse-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh hf3fs_fuse_main

# ---- 运行镜像 ----
FROM base AS storage
COPY --link /config /etc
COPY --link --from=storage-strip /out/storage_main /usr/local/bin/storage_main
RUN ! ldd /usr/local/bin/storage_main | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/storage_main", "--launcher_cfg", "/etc/launcher.toml", "--app-cfg", "/etc/app.toml"]

FROM base AS meta
COPY --link /config /etc
COPY --link --from=meta-strip /out/meta_main /usr/local/bin/meta_main
RUN ! ldd /usr/local/bin/meta_main | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/meta_main", "--launcher_cfg", "/etc/launcher.toml", "--app-cfg", "/etc/app.toml"]

FROM base AS mgmtd
COPY --link /mgmtd /etc
COPY --link --from=mgmtd-strip /out/mgmtd_main /usr/local/bin/mgmtd_main
RUN ! ldd /usr/local/bin/mgmtd_main | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/mgmtd_main", "--launcher_cfg", "/etc/launcher.toml", "--app-cfg", "/etc/app.toml"]

FROM base AS admin-cli
COPY --link --from=admin-cli-strip /out/admin_cli /usr/local/bin/admin_cli
RUN ! ldd /usr/local/bin/admin_cli | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/admin_cli"]

FROM base AS fuse
COPY --link /fuse /etc
COPY --link --from=fuse-strip /out/hf3fs_fuse_main /usr/local/bin/hf3fs_fuse_main
RUN ! ldd /usr/local/bin/hf3fs_fuse_main | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/hf3fs_fuse_main", "--launcher_cfg", "/etc/launcher.toml", "--app-cfg", "/etc/app.toml"]

# ---- init（admin_cli + data_placement python）----
FROM base AS init-install
RUN dnf install -y python3 python3-pip && dnf clean all
RUN --mount=type=bind,from=data_placement,src=/requirements.txt,dst=/data_placement/requirements.txt \
    --mount=type=bind,src=pip.conf,dst=/root/.pip/pip.conf \
    mkdir -p /install && pip3 install --root /install -r /data_placement/requirements.txt

FROM base AS init
COPY --link --from=admin-cli-strip /out/admin_cli /usr/local/bin/admin_cli
COPY --link --from=init-install /install /
COPY --link --from=data_placement / /root/data_placement
COPY --link init.sh /usr/local/bin/init.sh
RUN ! ldd /usr/local/bin/admin_cli | grep -q "not found" && python3 -c "import pandas"
ENTRYPOINT ["/usr/local/bin/init.sh"]
