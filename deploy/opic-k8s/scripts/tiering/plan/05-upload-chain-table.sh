#!/usr/bin/env bash
# 建 chainTable 3，把冷层链编成一张表。
# 【必须人工确认后执行】
#
# 注意：--desc 只是备注；tableId 一旦使用不可删除。
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

kubectl -n 3fs cp deploy/opic-k8s/scripts/tiering/plan/04-chain-table.csv admin-cli-3fs:/tmp/04-chain-table.csv
kubectl -n 3fs exec admin-cli-3fs -- bash -lc \
  "$AC upload-chain-table 3 /tmp/04-chain-table.csv --desc cold-rf1"
