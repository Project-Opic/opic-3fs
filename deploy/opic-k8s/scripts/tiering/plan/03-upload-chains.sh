#!/usr/bin/env bash
# 上传冷层链（RF=1：每行只有 1 个 TargetId）。
#
# 【必须人工确认后执行】
# 这一步只写 mgmtd 路由，**不创建存储侧 target**；
# 存储侧由 01-create-targets.sh 创建。
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

kubectl -n 3fs cp deploy/opic-k8s/scripts/tiering/plan/02-upload-chains.csv admin-cli-3fs:/tmp/02-upload-chains.csv
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC upload-chains /tmp/02-upload-chains.csv"
