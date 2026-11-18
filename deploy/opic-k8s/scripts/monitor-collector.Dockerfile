# monitor_collector_main 运行镜像（openEuler 24.03-LTS-SP1 基座，对齐 oe-pack）
# 上下文 = oe-pack/（复用 fdb-deb 与公共 base 依赖），named context: bin(编译产物)
# 构建:
#   docker build -f monitor-collector.Dockerfile \
#     --build-context bin=/opt/3fs-build/3fs-upstream/build/bin \
#     --build-context builder=docker-image://3fs-builder-oe:local \
#     -t registry.opic-dev.ccoe.vip:18700/opic/3fs-monitor-collector:oe-<sha7> .
# syntax=docker/dockerfile:1.14

FROM openeuler:24.03-lts-sp1 AS strip
RUN dnf install -y binutils file && dnf clean all

# fdb 客户端库（monitor_collector 本身不直接需要，但保持与其它组件一致的 loader 环境）
FROM openeuler:24.03-lts-sp1 AS fdb-install
RUN dnf install -y binutils tar && dnf clean all
COPY --link fdb-deb/foundationdb-clients_7.1.61-1_amd64.deb /tmp/fdb.deb
RUN cd /tmp && ar x fdb.deb && tar -xf "$(ls data.tar.*)" -C / && rm -rf /tmp/*

# 与 oe-pack base 完全一致
FROM openeuler:24.03-lts-sp1 AS base
RUN dnf install -y \
      boost glog gflags double-conversion libevent snappy lz4 zstd xz-libs libaio \
      openssl-libs numactl-libs rdma-core libibverbs jemalloc gperftools-libs \
      util-linux libgcc libstdc++ libatomic libunwind && \
    dnf clean all && rm -rf /var/cache/dnf && \
    mkdir -p /etc/foundationdb /var/log/3fs
COPY --link --from=fdb-install /usr/lib/libfdb_c.so /usr/lib64/libfdb_c.so

FROM strip AS mc-strip
RUN --mount=type=bind,from=bin,dst=/build/bin --mount=type=bind,src=strip.sh,dst=/strip.sh /strip.sh monitor_collector_main

FROM base
COPY --link --from=mc-strip /out/monitor_collector_main /usr/local/bin/monitor_collector_main
RUN ! ldd /usr/local/bin/monitor_collector_main | grep -q "not found"
ENTRYPOINT ["/usr/local/bin/monitor_collector_main", "--cfg", "/etc/monitor_collector_main.toml"]
