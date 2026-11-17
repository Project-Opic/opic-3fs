#!/bin/bash
# 在节点上安装官方 eRDMA 驱动（与 ACK ack-erdma-controller preferDriver=compat 等效）。
# 用法: ./install-erdma-driver.sh   (root, 在每个 k8s 节点上执行)
# 幂等：已安装（存在 /bin/eadm 且 modinfo erdma 成功）则直接跳过。
set -euo pipefail

if test -f /bin/eadm && modinfo erdma >/dev/null 2>&1; then
    echo "erdma driver already installed, skip"
    exit 0
fi

workdir=$(mktemp -d /tmp/erdma-installer.XXXXXX)
trap 'rm -rf -- "$workdir"' EXIT
cd "$workdir"

wget --timeout=30 --tries=3 -O erdma_installer.tar.gz \
    http://mirrors.cloud.aliyuncs.com/erdma/erdma_installer-latest.tar.gz
tar -xzvf erdma_installer.tar.gz
cd erdma_installer

kernel_version=$(uname -r)
kernel_build=/lib/modules/$kernel_version/build
kernel_package=""
if [ ! -d "$kernel_build" ]; then
    kernel_package="kernel-devel-$kernel_version"
fi
yum install -y $kernel_package gcc-c++ dkms cmake

# 与 ack-erdma-controller compat 模式一致的环境变量
export ERDMA_CM_NO_BOUND_IF=1
export ERDMA_FORCE_MAD_ENABLE=1
./install.sh --batch

# 关键：compat 模式必须开启（与 ack-erdma-controller preferDriver=compat 一致），
# 否则 GID 表只有 MAC 基的 "IB/RoCE v1" 单条目，3FS 找不到 RoCE v2 GID 会启动失败
echo "compat_mode=Y" > /etc/modprobe.d/erdma-compat.conf
cm=$(cat /sys/module/erdma/parameters/compat_mode 2>/dev/null || echo none)
if [ "$cm" != "Y" ]; then
    rmmod erdma || true
    modprobe erdma compat_mode=Y
fi

test -f /bin/eadm && modinfo erdma >/dev/null 2>&1
echo "erdma driver installed (compat_mode=$(cat /sys/module/erdma/parameters/compat_mode)):"
modinfo erdma | grep -E '^(version|filename)'
# 验证 RoCE v2 GID 已暴露
grep -l "RoCE v2" /sys/class/infiniband/*/ports/*/gid_attrs/types/* || {
    echo "WARNING: no RoCE v2 GID found!" >&2
    exit 1
}
echo OK
