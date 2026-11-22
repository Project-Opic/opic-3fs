#!/usr/bin/env bash
# 验证分层是否生效（只读，安全）。
set -uo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
run() { kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC $*"; }

echo '=== 1. chainTable ==='
run list-chain-tables

echo '=== 2. 冷层链与 target 状态 ==='
run list-chains --table-id 3

echo '=== 3. 冷层 target 是否 SERVING ==='
run list-targets | grep -E '(101000000300|101000100400|101000200300|101000000400|101000100300)' || true

echo '=== 4. 目录 layout ==='
run stat /mnt/3fs/kvcold
run stat /mnt/3fs/kvhot

echo '=== 5. 写入后的实际落链（关键验收）==='
echo "写入测试文件后，用 dump-chains 或 query-chunk 确认它落在冷层链上："
echo "  run dump-chains /tmp/chains.csv"
echo "  grep <测试文件 inode> 或比对 chain id 是否在 3 的链集合内"
