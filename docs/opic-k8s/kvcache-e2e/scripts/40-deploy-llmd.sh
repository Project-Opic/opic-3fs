#!/usr/bin/env bash
# 部署 llm-d 1.0.0（Endpoint Picker + Envoy）并验证端到端链路。
#
# 为什么不需要编译 vLLM：
#   llm-d 元仓库的 docker/Dockerfile.cpu 是为「自建全栈镜像」准备的，
#   实际部署只需三个现成镜像：EPP（ghcr.io 预编译 Go 二进制）、
#   Envoy（docker.io 官方镜像）、以及任意 vLLM 后端。
#
# 为什么 EPP 资源要调小：
#   chart 默认请求 8 CPU + 8 GiB，而本集群节点只有 4 vCPU，
#   直接装会 Insufficient cpu 无法调度。EPP 是 Go 静态二进制、
#   Envoy 是 distroless 镜像，实测 200m/256Mi 足够稳定运行。
#
# 为什么后端必须与 InferencePool 同命名空间：
#   EPP 的 Pod 监听只覆盖 InferencePool 所在命名空间。
#   跨命名空间时即使 label 完全匹配也发现不到，且日志只报
#   "failed to find endpoint candidates"，不提示真实原因。
#
# 用法：./40-deploy-llmd.sh [namespace]
set -euo pipefail

NS="${1:-llm-d}"
REPO_ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
export http_proxy="${PROXY:-http://10.26.8.196:13228}"
export https_proxy="${http_proxy}"

echo "=== 1. 安装 CRD ==="
# InferencePool 来自上游 GIE，版本须匹配 llm-d-router 的 go.mod 声明（v1.6.2）
GIE_V=1.6.2
curl -fsSL -o /tmp/gie-crds.yaml \
  "https://github.com/kubernetes-sigs/gateway-api-inference-extension/releases/download/v${GIE_V}/v1-manifests.yaml"
kubectl apply -f /tmp/gie-crds.yaml

# InferenceObjective 由 llm-d 自己提供
curl -fsSL -o /tmp/llmd-crds.yaml \
  "https://github.com/llm-d/llm-d-router/releases/download/v1.0.0/v1-manifests.yaml"
kubectl apply -f /tmp/llmd-crds.yaml

kubectl get crd | grep -E "inferencepools|inferenceobjectives"

echo "=== 2. 取 chart ==="
if [ ! -d /tmp/llm-d-router ]; then
  git clone --depth 1 --branch v1.0.0 \
    https://github.com/llm-d/llm-d-router.git /tmp/llm-d-router
fi
cd /tmp/llm-d-router/config/charts/llm-d-router-standalone
helm dependency build      # standalone 依赖本地 routerlib

echo "=== 3. 部署后端（必须与 InferencePool 同命名空间）==="
kubectl create namespace "${NS}" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "${NS}" apply -f "${HERE}/manifests/llmd/backend.yaml"

echo "=== 4. 部署 llm-d ==="
helm upgrade --install llm-d-router . \
  -f "${HERE}/manifests/llmd/values.yaml" \
  -n "${NS}" --create-namespace

echo "=== 5. 等待就绪 ==="
kubectl -n "${NS}" rollout status deploy/llm-d-router-epp --timeout=300s || true
kubectl -n "${NS}" get pod -o wide

echo "=== 6. 端到端验证 ==="
EPP_SVC=$(kubectl -n "${NS}" get svc llm-d-router-epp -o jsonpath='{.spec.clusterIP}')
curl -s -m 180 -X POST "http://${EPP_SVC}:8081/v1/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"/models-small","prompt":"分布式文件系统是","max_tokens":16,"temperature":0}'
echo

echo "=== 完成。复验：kubectl -n ${NS} get pod -o wide ==="
