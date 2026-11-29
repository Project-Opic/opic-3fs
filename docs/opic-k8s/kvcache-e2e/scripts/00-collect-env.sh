#!/usr/bin/env bash
# 采集测试环境的软硬件事实，作为报告第 3 章的可溯源证据。
# 用法：./00-collect-env.sh 10.26.8.159 10.26.8.160 10.26.8.161 > env.txt
set -uo pipefail

HOSTS=("${@:-10.26.8.159 10.26.8.160 10.26.8.161}")

for h in ${HOSTS[@]}; do
  echo "==================== ${h} ===================="
  ssh -o StrictHostKeyChecking=no "${h}" 'bash -s' <<'REMOTE'
set -uo pipefail
echo "--- hostname / kernel / os ---"
hostname
uname -srm
grep PRETTY_NAME /etc/os-release
echo "--- cpu ---"
lscpu | grep -E "^Architecture|^Model name|^Socket|^Core\(s\) per socket|^Thread|^NUMA node\(s\)|^CPU\(s\)" 
echo -n "flags(AMX/AVX512): "
grep -o -m1 -E "amx_tile|amx_bf16|amx_int8" /proc/cpuinfo | sort -u | tr '\n' ' '
grep -o -m1 -E "avx512f|avx512_bf16|avx512_vnni" /proc/cpuinfo | sort -u | tr '\n' ' '
echo
echo "--- memory ---"
free -m
echo "--- disk ---"
df -hT / /data /mnt/data0 /mnt/data1 /mnt/3fs 2>/dev/null | grep -vE "^Filesystem" | sort -u
echo "--- 3fs mount ---"
mount | grep -i 3fs || echo "(no 3fs mount)"
df -hT /mnt/3fs 2>/dev/null
ls /mnt/3fs 2>/dev/null
echo "--- rdma ---"
ibv_devinfo 2>/dev/null | grep -E "hca_id|fw_ver|state|active_mtu" || echo "(ibv_devinfo unavailable)"
echo "--- gpu ---"
(nvidia-smi -L 2>/dev/null || echo "no gpu")
echo "--- container runtime ---"
containerd --version 2>/dev/null; crictl --version 2>/dev/null | head -1
echo "--- 3fs processes (mem footprint) ---"
ps -eo rss,comm --sort=-rss | grep -E "storage_main|meta_main|mgmtd_main|hf3fs_fuse|foundationdb" | head -10
REMOTE
  echo
done
