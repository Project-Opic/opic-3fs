#!/usr/bin/env bash
# 建冷层 target（RF=1 链的存储侧实体）。
#
# 【必须人工确认后执行】本脚本会修改生产集群。
# 前置：02/03 的 upload-chains 必须先执行完（create-target 要求 chain 已存在）。
#
# 参数说明：
#   --add-chunk-size 让新 target 具备与热层相同的 chunk 尺寸列表，
#   否则新 target 可能缺少 512KB/1MB 等尺寸，写入会报错。
set -euo pipefail

TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

run() { kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC $*"; }

echo '=== 建冷层 target ==='
echo "--- target 101000000300 (node 10000, disk 0) ---"
run create-target --node-id 10000 --disk-index 0 --target-id 101000000300 --chain-id 900300001 --add-chunk-size
echo "--- target 101000100400 (node 10001, disk 1) ---"
run create-target --node-id 10001 --disk-index 1 --target-id 101000100400 --chain-id 900300002 --add-chunk-size
echo "--- target 101000200300 (node 10002, disk 0) ---"
run create-target --node-id 10002 --disk-index 0 --target-id 101000200300 --chain-id 900300003 --add-chunk-size
echo "--- target 101000000400 (node 10000, disk 1) ---"
run create-target --node-id 10000 --disk-index 1 --target-id 101000000400 --chain-id 900300004 --add-chunk-size
echo "--- target 101000100300 (node 10001, disk 0) ---"
run create-target --node-id 10001 --disk-index 0 --target-id 101000100300 --chain-id 900300005 --add-chunk-size
echo "--- target 101000200400 (node 10002, disk 1) ---"
run create-target --node-id 10002 --disk-index 1 --target-id 101000200400 --chain-id 900300006 --add-chunk-size
echo "--- target 101000000301 (node 10000, disk 0) ---"
run create-target --node-id 10000 --disk-index 0 --target-id 101000000301 --chain-id 900300007 --add-chunk-size
echo "--- target 101000100401 (node 10001, disk 1) ---"
run create-target --node-id 10001 --disk-index 1 --target-id 101000100401 --chain-id 900300008 --add-chunk-size
echo "--- target 101000200301 (node 10002, disk 0) ---"
run create-target --node-id 10002 --disk-index 0 --target-id 101000200301 --chain-id 900300009 --add-chunk-size
echo "--- target 101000000401 (node 10000, disk 1) ---"
run create-target --node-id 10000 --disk-index 1 --target-id 101000000401 --chain-id 900300010 --add-chunk-size
echo "--- target 101000100301 (node 10001, disk 0) ---"
run create-target --node-id 10001 --disk-index 0 --target-id 101000100301 --chain-id 900300011 --add-chunk-size
echo "--- target 101000200401 (node 10002, disk 1) ---"
run create-target --node-id 10002 --disk-index 1 --target-id 101000200401 --chain-id 900300012 --add-chunk-size
echo "--- target 101000000302 (node 10000, disk 0) ---"
run create-target --node-id 10000 --disk-index 0 --target-id 101000000302 --chain-id 900300013 --add-chunk-size
echo "--- target 101000100402 (node 10001, disk 1) ---"
run create-target --node-id 10001 --disk-index 1 --target-id 101000100402 --chain-id 900300014 --add-chunk-size
echo "--- target 101000200302 (node 10002, disk 0) ---"
run create-target --node-id 10002 --disk-index 0 --target-id 101000200302 --chain-id 900300015 --add-chunk-size
echo "--- target 101000000402 (node 10000, disk 1) ---"
run create-target --node-id 10000 --disk-index 1 --target-id 101000000402 --chain-id 900300016 --add-chunk-size
echo "--- target 101000100302 (node 10001, disk 0) ---"
run create-target --node-id 10001 --disk-index 0 --target-id 101000100302 --chain-id 900300017 --add-chunk-size
echo "--- target 101000200402 (node 10002, disk 1) ---"
run create-target --node-id 10002 --disk-index 1 --target-id 101000200402 --chain-id 900300018 --add-chunk-size
echo "--- target 101000000303 (node 10000, disk 0) ---"
run create-target --node-id 10000 --disk-index 0 --target-id 101000000303 --chain-id 900300019 --add-chunk-size
echo "--- target 101000100403 (node 10001, disk 1) ---"
run create-target --node-id 10001 --disk-index 1 --target-id 101000100403 --chain-id 900300020 --add-chunk-size
echo "--- target 101000200303 (node 10002, disk 0) ---"
run create-target --node-id 10002 --disk-index 0 --target-id 101000200303 --chain-id 900300021 --add-chunk-size
echo "--- target 101000000403 (node 10000, disk 1) ---"
run create-target --node-id 10000 --disk-index 1 --target-id 101000000403 --chain-id 900300022 --add-chunk-size
echo "--- target 101000100303 (node 10001, disk 0) ---"
run create-target --node-id 10001 --disk-index 0 --target-id 101000100303 --chain-id 900300023 --add-chunk-size
echo "--- target 101000200403 (node 10002, disk 1) ---"
run create-target --node-id 10002 --disk-index 1 --target-id 101000200403 --chain-id 900300024 --add-chunk-size

echo '=== 完成。下一步：等待 target 进入 SERVING（可能需要分钟级）==='
run list-targets | grep -E 'SYNCING|SERVING' | head -20
