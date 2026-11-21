#!/bin/bash
# 在容器内启动 3FS fuse 客户端，使 USRBIO 与 daemon 共享 /dev/shm。
#
# 环境变量（注意：不能叫 3FS_*，bash 参数展开不允许变量名以数字开头）：
#   FS3_MOUNT           挂载点，默认 /mnt/3fs
#   FS3_MGMTD_ADDRS     mgmtd 地址，逗号分隔，默认 10.68.1.95,10.68.2.181
#   FS3_CLUSTER_ID      cluster_id，默认 containerized
set -u

MP="${FS3_MOUNT:-/mnt/3fs}"
ADDRS="${FS3_MGMTD_ADDRS:-10.68.1.95,10.68.2.181}"
CLUSTER="${FS3_CLUSTER_ID:-containerized}"

mkdir -p "$MP"

# 把逗号分隔的 IP 转成 TOML 数组字面量
addr_json=$(printf '%s' "$ADDRS" | awk -F, '{for(i=1;i<=NF;i++){printf "%s\"RDMA://%s:8000\"", (i>1?",":""), $i}}')

if [ ! -f /etc/token/token ]; then
  echo "FATAL: /etc/token/token missing（挂载 secret root-token-3fs）" >&2
  exit 78
fi

# launcher.toml 若未提供则自动生成（推理镜像里通常不带这个文件）
LAUNCHER_CFG="${FS3_LAUNCHER_CFG:-/etc/launcher.toml}"
if [ ! -f "$LAUNCHER_CFG" ]; then
  echo "[entrypoint] $LAUNCHER_CFG 不存在，按环境变量生成"
  mkdir -p "$(dirname "$LAUNCHER_CFG")"
  cat > "$LAUNCHER_CFG" <<EOF
mountpoint = '$MP'
token_file = '/etc/token/token'

[mgmtd_client]
mgmtd_server_addresses = [$addr_json]
EOF
fi

echo "[entrypoint] mounting 3fs at $MP via [$addr_json]"

# fuse_main.toml 里写死了 mgmtd 主机名（如 mgmtd-3fs:8000），在推理 Pod 里往往解析不了。
# 这里把它改写成解析得到的 IP，避免依赖集群内 DNS/hostAliases。
FUSE_CFG=/etc/fuse/fuse_main.toml
if [ -f "$FUSE_CFG" ]; then
  sed -i -E "s|^([[:space:]]*mgmtd_server_addresses[[:space:]]*=).*|\1 [$addr_json]|" "$FUSE_CFG" \
    && echo "[entrypoint] fuse_main.toml mgmtd -> [$addr_json]"
fi

# --launcher_cfg 是必需参数，缺省会 IOError(69) filePath:
# max_sge 必须显式设为 1：eRDMA 的 device()->attr().max_sge = 1，默认 16 会 InvalidConfig(4)
/usr/local/bin/hf3fs_fuse_main \
  --launcher_cfg="$LAUNCHER_CFG" \
  --cfg=/etc/fuse/fuse_main.toml \
  --launcher_config.cluster_id="$CLUSTER" \
  --launcher_config.mgmtd_client.mgmtd_server_addresses="[$addr_json]" \
  --launcher_config.client.io_worker.ibsocket.max_sge=1 \
  >/var/log/hf3fs-fuse.log 2>&1 &
FUSE_PID=$!

# 用 /proc 判断而不是 mountpoint 命令（最小镜像里没有 mountpoint/util-linux）
MOUNTED=0
for _ in $(seq 1 90); do
  # daemon 已死就没必要再等（否则会误判成"挂上了"）
  if ! kill -0 "$FUSE_PID" 2>/dev/null; then
    echo "FATAL: fuse 客户端进程已退出，挂载失败" >&2
    tail -30 /var/log/hf3fs-fuse.log >&2
    exit 1
  fi
  if awk -v mp="$MP" '$5==mp{found=1} END{exit !found}' /proc/self/mountinfo; then
    MOUNTED=1
    break
  fi
  sleep 1
done

if [ "$MOUNTED" != 1 ]; then
  echo "FATAL: mount failed after 90s" >&2
  tail -30 /var/log/hf3fs-fuse.log >&2
  exit 1
fi

# 挂载出现后 daemon 仍可能因会话建立失败而 abort（内核会随之摘掉挂载），再确认一次
sleep 2
if ! kill -0 "$FUSE_PID" 2>/dev/null; then
  echo "FATAL: fuse 客户端在挂载后退出（会话建立失败？）" >&2
  tail -30 /var/log/hf3fs-fuse.log >&2
  exit 1
fi
if ! awk -v mp="$MP" '$5==mp{found=1} END{exit !found}' /proc/self/mountinfo; then
  echo "FATAL: 挂载点已消失（daemon 退出会摘掉挂载）" >&2
  tail -30 /var/log/hf3fs-fuse.log >&2
  exit 1
fi

echo "[entrypoint] mounted: $(df -h "$MP" | tail -1)"
exec "$@"
