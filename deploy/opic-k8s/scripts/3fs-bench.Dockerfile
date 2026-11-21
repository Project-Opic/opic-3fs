# 3FS 压测镜像 —— openEuler 24.03-LTS-SP1 基座（glibc 2.38）
#
# 为什么必须与 3FS 服务镜像同基座：
#   libhf3fs_api_shared.so 依赖最高到 GLIBC_2.38 的符号，而宿主 alinux3 只有 2.32。
#   所以 USRBIO / hf3fs_py_usrbio 只能在 openEuler 24.03 里跑。
#
# 为什么容器里要自带 hf3fs_fuse_main：
#   USRBIO 的 iov 注册要求客户端与 fuse daemon 共享同一 /dev/shm 命名空间。
#   集群里的 fuse-3fs DS 没有 hostIPC（/dev/shm 是 Pod 私有 tmpfs），
#   因此 hostPath 挂载进来的 /mnt/3fs 无法用于 USRBIO（symlink 注册返回 EIO）。
#   在容器内自起 daemon 是唯一不需要改集群配置的可行形态。详见方案 §0.4。
#
# 构建上下文（宿主 /opt/3fs-build/bench-image/）需包含：
#   lib64/                       从 3fs-builder-oe 复制的 25 个运行时库
#   libhf3fs_api_shared.so       cmake --build build --target hf3fs_api_shared
#   fio                          fio-3.34 源码编译
#   hf3fs_usrbio.so              benchmarks/fio_usrbio 编译
#   fuse/hf3fs_fuse_main         从 opic/3fs-fuse:oe-* 镜像 docker cp 出来
#   fuse/libfuse3.so.3           从 3fs-builder-oe 复制
#   fuse/fuse_main.toml          从 cm fuse-main-3fs 导出
#   py/hf3fs_py_usrbio.cpython-311-*.so   需要 python3-devel（见 §T0.3.2）
#   py/hf3fs_fuse/               上游 hf3fs_fuse 包
#   py/usrbio_test.py            上游 tests/fuse/usrbio.py
#   entrypoint.sh                自动挂载 3FS
FROM openeuler:24.03-lts-sp1

# 3FS USRBIO / fio 运行时依赖
COPY lib64/ /usr/lib64/
COPY libhf3fs_api_shared.so /usr/local/lib/
COPY fio /usr/local/bin/fio
COPY hf3fs_usrbio.so /opt/fio-engines/

# 3FS fuse 客户端（容器内自挂载）
COPY fuse/hf3fs_fuse_main /usr/local/bin/
COPY fuse/libfuse3.so.3 /usr/local/lib64/
COPY fuse/fuse_main.toml /etc/fuse/fuse_main.toml

# Python 绑定（cpython-311，与基座 python3.11.6 严格匹配）
COPY py/hf3fs_py_usrbio.cpython-311-x86_64-linux-gnu.so /usr/local/lib/python3.11/site-packages/
COPY py/hf3fs_fuse /usr/local/lib/python3.11/site-packages/hf3fs_fuse
COPY py/usrbio_test.py /opt/tests/usrbio_test.py

COPY entrypoint.sh /usr/local/bin/bench-entrypoint

RUN printf '/usr/local/lib\n/usr/local/lib64\n' > /etc/ld.so.conf.d/3fs-bench.conf \
 && ldconfig \
 && dnf install -y python3-numpy >/dev/null 2>&1 \
 && chmod 0755 /usr/local/bin/fio /usr/local/bin/bench-entrypoint \
 && ln -sf /usr/local/lib/libhf3fs_api_shared.so /usr/lib64/libhf3fs_api_shared.so \
 && mkdir -p /mnt/3fs /var/log

ENV LD_LIBRARY_PATH=/usr/local/lib:/usr/local/lib64
ENV FIO_ENGINE=/opt/fio-engines/hf3fs_usrbio.so
WORKDIR /mnt/3fs
ENTRYPOINT ["/usr/local/bin/bench-entrypoint"]
CMD ["/bin/bash"]
