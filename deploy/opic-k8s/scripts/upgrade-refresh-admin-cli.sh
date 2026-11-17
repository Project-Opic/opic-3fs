#!/usr/bin/env bash
# =============================================================================
# upgrade-refresh-admin-cli.sh — 升级后把 admin-cli Pod 切到新 tag
#
# 为什么需要单独一步：
#   chart 里的 admin-cli 是**裸 Pod**（templates/admin-cli.yaml，kind: Pod），
#   既不是 Deployment 也不是 StatefulSet。裸 Pod 的镜像不会随 helm upgrade 滚动，
#   也没有控制器替你重建；而 OPIC operator 的所有 admin_cli 调用都 exec 进这个 Pod。
#   所以升级完成后必须显式重建它，否则：
#     - acceptance.sh 第 1 项（全部 3fs-* 镜像 = 新 tag）失败；
#     - 管控通道仍是旧二进制（新版本 admin_cli 的 flag 变化无法用上）。
#
# 做法：用 helm template 只渲染 admin-cli 这一个模板（ConfigMap + Pod），
#       删掉旧 Pod 后 apply，不影响 mgmtd/meta/storage/fuse 任何工作负载。
#
# 用法:
#   ./upgrade-refresh-admin-cli.sh <tag>              # tag 与当前相同则直接退出
#   ./upgrade-refresh-admin-cli.sh <tag> --force      # 强制重建（同 tag 也重建）
#   ./upgrade-refresh-admin-cli.sh <tag> --dry-run    # 只渲染并打印计划
#
# 选项: --ns NAME(3fs) --chart PATH(/opt/opic/3fs/chart) --release NAME(3fs)
# 退出码: 0 已就绪；1 渲染/重建/健康检查失败
# =============================================================================
set -euo pipefail

TAG=""; FORCE=0; DRY_RUN=0
NS="${NS:-3fs}"; CHART="${CHART:-/opt/opic/3fs/chart}"; RELEASE="${RELEASE:-3fs}"
POD="${POD:-admin-cli-$RELEASE}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ns) NS="$2"; shift 2 ;;
    --chart) CHART="$2"; shift 2 ;;
    --release) RELEASE="$2"; POD="admin-cli-$RELEASE"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    -*) echo "未知选项: $1" >&2; exit 2 ;;
    *) TAG="$1"; shift ;;
  esac
done
[[ -n "$TAG" ]] || { echo "用法: $0 <tag> [--force] [--dry-run]" >&2; exit 2; }

section() { printf '\n== %s ==\n' "$*"; }
note() { printf '  ---- %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; exit 1; }

MANIFEST="/tmp/admin-cli-${TAG}.yaml"
trap 'rm -f "$MANIFEST"' EXIT

section "1. 渲染 admin-cli 模板（imageTag=$TAG）"
[[ -d "$CHART" ]] || fail "chart 目录不存在: $CHART"
helm template "$RELEASE" "$CHART" -n "$NS" --set imageTag="$TAG" \
  --show-only templates/admin-cli.yaml > "$MANIFEST"
grep -q "/3fs-admin-cli:$TAG" "$MANIFEST" || fail "渲染结果里没有 3fs-admin-cli:$TAG"
note "渲染 $(grep -c '^kind:' "$MANIFEST") 个对象，镜像已核对"

section "2. 当前 Pod 状态"
cur=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.spec.containers[0].image}' 2>/dev/null || true)
note "current: ${cur:-<不存在>}"
note "target : $TAG"
if [[ "${cur##*:}" == "$TAG" && "$FORCE" != "1" ]]; then
  echo "  admin-cli 已是 $TAG，无需重建（--force 可强制）"
  exit 0
fi

if [[ "$DRY_RUN" == "1" ]]; then
  section "3. dry-run：将执行"
  echo "  kubectl -n $NS delete pod $POD --ignore-not-found --wait=true"
  echo "  kubectl -n $NS apply -f $MANIFEST"
  echo "  kubectl -n $NS wait --for=condition=Ready pod/$POD --timeout=120s"
  sed -n '/^kind: Pod/,$p' "$MANIFEST" | grep -E '^\s+(image|name):' | head -6
  exit 0
fi

section "3. 重建 Pod"
kubectl -n "$NS" delete pod "$POD" --ignore-not-found --wait=true
kubectl -n "$NS" apply -f "$MANIFEST"

section "4. 等待 Ready"
kubectl -n "$NS" wait --for=condition=Ready "pod/$POD" --timeout=120s
img=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.spec.containers[0].image}')
[[ "${img##*:}" == "$TAG" ]] || fail "重建后镜像仍是 $img"
note "$POD -> $img"

section "5. 管控通道自检"
TOKEN=$(kubectl -n "$NS" get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
if kubectl -n "$NS" exec "$POD" -- admin_cli --cfg /etc/3fs/admin_cli.toml \
    --config.cluster_id="${CLUSTER_ID:-containerized}" --config.user_info.token="$TOKEN" \
    list-nodes 2>/dev/null | head -3; then
  echo "  admin_cli list-nodes 可用"
else
  fail "admin_cli 通道不可用（新 Pod 起不来或 CLI 参数变化，需人工介入）"
fi
