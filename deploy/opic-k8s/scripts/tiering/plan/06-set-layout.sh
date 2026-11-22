#!/usr/bin/env bash
# 把冷层目录切到 chainTable 3。
# 【必须人工确认后执行】
#
# 关键约束（源码 Layout.h）：
#   - set-layout 只能作用于**目录**
#   - 必须同时给 --chunk-size（否则 ENSURE_USAGE 失败）
#   - --stripe-size 必须与链数匹配，或改用 --chain-list
#   - **只影响新写入**：旧文件仍在原 chainTable，要等淘汰才释放空间
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

run() { kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC $*"; }

echo '=== 切冷层目录 layout ==='
# 目录必须已存在且为空目录（新建）
run mkdir /mnt/3fs/kvcold
run set-layout /mnt/3fs/kvcold --chain-table-id 3 --chunk-size 512KB --stripe-size 24

echo '=== 切热层目录 layout（保持 RF=2 的 table 1）==='
run mkdir /mnt/3fs/kvhot
run set-layout /mnt/3fs/kvhot --chain-table-id 1 --chunk-size 512KB --stripe-size 1

echo '=== 确认 ==='
run stat /mnt/3fs/kvcold
run stat /mnt/3fs/kvhot
