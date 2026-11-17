#!/usr/bin/env bash
# upgrade-3fs-images.sh — 把 3FS 组件镜像切到 Harbor 源码构建版并滚动升级集群
# 前置：build-3fs-images.sh 已完成推送；节点已配置 /etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700
# 用法（157）：bash upgrade-3fs-images.sh <tag>     例：bash upgrade-3fs-images.sh src-ab363af
set -euo pipefail

TAG=${1:?"usage: $0 <image-tag>, e.g. src-ab363af"}
CHART=${CHART:-/opt/opic/3fs/chart}
NEW_PREFIX=${NEW_PREFIX:-registry.opic-dev.ccoe.vip:18700/opic}

echo "== 1. 确认 Harbor 上 6 个镜像存在 =="
for c in mgmtd meta storage fuse admin-cli init; do
  curl -sk -u admin:"${HARBOR_PASS:-Harbor12345}" \
    "https://registry.opic-dev.ccoe.vip:18700/v2/opic/3fs-${c}/manifests/${TAG}" \
    -H 'Accept: application/vnd.docker.distribution.manifest.v2+json' \
    -o /dev/null -w "  3fs-${c}:${TAG} -> HTTP %{http_code}\n"
done

echo "== 2. 预拉取到 3 个节点（避免升级时拉取超时） =="
for ip in 10.0.0.59 10.0.0.60 10.0.0.61; do
  for c in mgmtd meta storage fuse admin-cli init; do
    ssh -o StrictHostKeyChecking=no $ip "crictl pull ${NEW_PREFIX}/3fs-${c}:${TAG} >/dev/null 2>&1" \
      && echo "  $ip 3fs-$c ok" || echo "  $ip 3fs-$c PULL-FAILED"
  done
done

echo "== 3. 更新 chart values 并 helm upgrade =="
sed -i.bak -E "s|^image3fsPrefix:.*|image3fsPrefix: ${NEW_PREFIX}|; s|^imageTag:.*|imageTag: ${TAG}|" "${CHART}/values.yaml"
grep -E "image3fsPrefix|imageTag" "${CHART}/values.yaml"
helm upgrade 3fs "$CHART" -n 3fs --timeout 20m

echo "== 4. 等待滚动完成 =="
kubectl -n 3fs rollout status statefulset/mgmtd-3fs --timeout=5m || true
kubectl -n 3fs rollout status statefulset/meta-3fs  --timeout=5m || true
kubectl -n 3fs rollout status statefulset/storage-3fs --timeout=10m || true
kubectl -n 3fs rollout status daemonset/fuse-3fs --timeout=5m || true
kubectl -n 3fs delete pod admin-cli-3fs --ignore-not-found
sleep 60

echo "== 5. 验收 =="
kubectl -n 3fs get pods -o wide
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
AC=$(kubectl -n 3fs get pods -l app.kubernetes.io/component=admin-cli -o name | head -1)
kubectl -n 3fs exec ${AC#pod/} -- admin_cli --cfg /etc/3fs/admin_cli.toml \
  --config.cluster_id=containerized --config.user_info.token="$TOKEN" "list-nodes"
kubectl -n 3fs exec ${AC#pod/} -- admin_cli --cfg /etc/3fs/admin_cli.toml \
  --config.cluster_id=containerized --config.user_info.token="$TOKEN" "list-targets" | head -5
echo "提示: list-nodes 的 ReleaseVersion 应显示新构建版本(含 git commit ${TAG#src-})，即证明运行的是源码编译镜像"
echo "      数据面快速校验: 节点 dd 1GiB 读写 MD5 对比（见 README §6.2）"
