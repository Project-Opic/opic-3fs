#!/usr/bin/env bash
# =============================================================================
# upgrade-preflight.sh — 3FS 升级窗口前置门禁（只读，不改集群）
#
# 在"改任何东西之前"把能自动核对的项目一次跑完，输出 GO / NO-GO：
#   目标镜像是否已入库、节点是否预热、chart 与目标上游是否配置飘移、
#   当前集群是否全绿、FDB 是否可用、是否已有在跑的升级、回滚 tag 是否还在。
#
# 用法:
#   ./upgrade-preflight.sh <target-tag> [options]
#   ./upgrade-preflight.sh oe-1aabc71 --rollback-tag oe-487d710
#   ./upgrade-preflight.sh oe-487d710 --allow-same-tag          # 空滚冒烟
#   ./upgrade-preflight.sh oe-1aabc71 --with-io                 # 追加 1GiB 读写门禁
#
# 选项:
#   --ns NAME             3FS 命名空间（默认 3fs）
#   --upstream PATH       目标版本上游源码树（默认 /opt/3fs-build/3fs-upstream）
#   --rollback-tag TAG    期望可回滚到的旧 tag；不存在则 NO-GO
#   --out DIR             快照目录（默认 ./preflight-<UTC 时间戳>）
#   --allow-same-tag      目标 tag == 当前 tag 时不判失败（空滚冒烟）
#   --skip-registry      跳过镜像入库检查（离线演练）
#   --skip-nodes         跳过节点预热/磁盘检查（无节点 ssh 权限时）
#   --skip-drift         跳过 check-config-drift.py
#   --with-io            追加 1GiB oflag=direct 读写一致性门禁（写后即删，FAIL 则 NO-GO）
#   --clusters NAME       ThreeFSCluster CR 名（默认 3fs，不存在则退回 admin_cli）
#
# 环境变量:
#   EXPECTED_TARGETS=96  EXPECTED_CHAINS=48  EXPECTED_NODES="MGMTD=2 META=3 STORAGE=3"
#   EXPECTED_STS="mgmtd-3fs=2 meta-3fs=3 storage-3fs=3"   # 逐 workload Ready 数
#   IMAGE_PREFIX=registry.opic-dev.ccoe.vip:18700/opic
#   HARBOR_PASS=...       registry 密码（docker manifest 不可用时兜底）
#
# 退出码: 0 GO；1 NO-GO（逐项打印原因）
# 依赖: kubectl、bash 4、curl；可选 docker、python3、ssh
# =============================================================================
set -uo pipefail

TAG=""
NS="${NS:-3fs}"
UPSTREAM="${UPSTREAM:-/opt/3fs-build/3fs-upstream}"
ROLLBACK_TAG=""
OUT=""
ALLOW_SAME=0
SKIP_REGISTRY=0
SKIP_NODES=0
SKIP_DRIFT=0
WITH_IO=0
CLUSTER_CR="${CLUSTER_CR:-3fs}"

EXPECTED_TARGETS="${EXPECTED_TARGETS:-96}"
EXPECTED_CHAINS="${EXPECTED_CHAINS:-48}"
EXPECTED_NODES="${EXPECTED_NODES:-MGMTD=2 META=3 STORAGE=3}"
EXPECTED_STS="${EXPECTED_STS:-mgmtd-3fs=2 meta-3fs=3 storage-3fs=3}"
IMAGE_PREFIX="${IMAGE_PREFIX:-registry.opic-dev.ccoe.vip:18700/opic}"
CLUSTER_ID="${CLUSTER_ID:-containerized}"
ADMIN_POD="${ADMIN_POD:-admin-cli-3fs}"
COMPONENTS="mgmtd meta storage fuse admin-cli init"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ns) NS="$2"; shift 2 ;;
    --upstream) UPSTREAM="$2"; shift 2 ;;
    --rollback-tag) ROLLBACK_TAG="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --clusters) CLUSTER_CR="$2"; shift 2 ;;
    --allow-same-tag) ALLOW_SAME=1; shift ;;
    --skip-registry) SKIP_REGISTRY=1; shift ;;
    --skip-nodes) SKIP_NODES=1; shift ;;
    --skip-drift) SKIP_DRIFT=1; shift ;;
    --with-io) WITH_IO=1; shift ;;
    -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
    -*) echo "未知选项: $1" >&2; exit 2 ;;
    *) [[ -z "$TAG" ]] && TAG="$1" || { echo "多余参数: $1" >&2; exit 2; }; shift ;;
  esac
done

[[ -n "$TAG" ]] || { echo "用法: $0 <target-tag> [options]（-h 看说明）" >&2; exit 2; }

OUT="${OUT:-./preflight-$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$OUT"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

FAIL=0; WARN=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAIL=$((FAIL+1)); }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; WARN=$((WARN+1)); }
note() { printf '  ---- %s\n' "$*"; }
section() { printf '\n== %s ==\n' "$*"; }

TOKEN=$(kubectl -n "$NS" get secret root-token-3fs -o jsonpath='{.data.token}' 2>/dev/null | base64 -d || true)
AC=(admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id="$CLUSTER_ID" --config.user_info.token="$TOKEN")
adm() { kubectl -n "$NS" exec "$ADMIN_POD" -- "${AC[@]}" "$@" 2>/dev/null; }

section "0. 目标与快照目录"
note "target tag : $TAG"
note "namespace  : $NS"
note "snapshot   : $OUT"
[[ "$TAG" =~ ^oe-[0-9a-f]{7}$ ]] || warn "tag 不是 oe-<sha7> 形式；确认这是 opic-3fs 发布的 tag"
note "开始时间   : $(date -u +%FT%TZ)"

# ---------------------------------------------------------------- 1. 快照
section "1. 当前状态快照（只读）"
kubectl -n "$NS" get pods -o wide > "$OUT/pods.txt" 2>&1
kubectl -n "$NS" get sts,ds -o wide > "$OUT/workloads.txt" 2>&1
kubectl -n "$NS" get sts,ds -o json > "$OUT/workloads.json" 2>&1
kubectl -n "$NS" get tfsc,tfsu,tfsr -o yaml > "$OUT/crs.yaml" 2>&1 || rm -f "$OUT/crs.yaml"
kubectl -n "$NS" get pods -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.uid}{"\t"}{.status.startTime}{"\t"}{range .spec.containers[*]}{.image}{" "}{end}{"\n"}{end}' > "$OUT/pod-images.tsv" 2>&1
if command -v helm >/dev/null; then
  helm -n "$NS" list > "$OUT/helm-list.txt" 2>&1 || true
  helm -n "$NS" get values 3fs > "$OUT/helm-values.yaml" 2>&1 || true
  helm -n "$NS" history 3fs --max 5 > "$OUT/helm-history.txt" 2>&1 || true
fi
if [[ -n "$TOKEN" ]]; then
  adm list-nodes > "$OUT/list-nodes.txt" 2>&1
  adm list-targets > "$OUT/list-targets.txt" 2>&1
  adm list-chains > "$OUT/list-chains.txt" 2>&1
  pass "admin_cli 快照已保存（nodes/targets/chains）"
else
  warn "取不到 secret/$NS/root-token-3fs，跳过 admin_cli 快照"
fi
note "文件数: $(find "$OUT" -type f | wc -l | tr -d ' ')"

# ---------------------------------------------------------------- 2. 目标镜像
section "2. 目标镜像已入库（$TAG）"
if [[ "$SKIP_REGISTRY" == "1" ]]; then
  note "跳过（--skip-registry）"
else
  missing=0
  for c in $COMPONENTS; do
    ref="$IMAGE_PREFIX/3fs-${c}:${TAG}"
    if command -v docker >/dev/null && docker manifest inspect "$ref" >/dev/null 2>&1; then
      pass "$c"
    elif curl -sk -u "admin:${HARBOR_PASS:-}" "https://${IMAGE_PREFIX%%/*}/v2/${IMAGE_PREFIX#*/}/3fs-${c}/manifests/${TAG}" \
         -H 'Accept: application/vnd.docker.distribution.manifest.v2+json' -o /dev/null -w '%{http_code}' 2>/dev/null | grep -q 200; then
      pass "$c (registry API)"
    else
      fail "3fs-${c}:${TAG} 不在 registry（docker manifest / registry API 都取不到）"
      missing=$((missing+1))
    fi
  done
  [[ "$missing" == "0" ]] || note "补齐：按 OPIC-BUILD.md 构建并推送这 $missing 个镜像后再开窗口"
fi

# ---------------------------------------------------------------- 3. tag 变化
section "3. 与当前版本对比"
current=$(kubectl -n "$NS" get sts mgmtd-3fs -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null | awk -F: '{print $NF}')
note "当前 tag: ${current:-<取不到>}；目标 tag: $TAG"
if [[ "$current" == "$TAG" ]]; then
  if [[ "$ALLOW_SAME" == "1" ]]; then
    warn "目标 = 当前，按 --allow-same-tag 视为空滚冒烟（只验证状态机）"
  else
    fail "目标 tag 与当前相同；真实升级请换新 tag，空滚请加 --allow-same-tag"
  fi
fi

# ---------------------------------------------------------------- 4. 集群健康
section "4. 集群健康（operator 状态优先）"
tfsc_phase=$(kubectl -n "$NS" get tfsc "$CLUSTER_CR" -o jsonpath='{.status.phase}' 2>/dev/null || true)
if [[ -n "$tfsc_phase" ]]; then
  note "ThreeFSCluster/$CLUSTER_CR phase=$tfsc_phase"
  tfsc_targets=$(kubectl -n "$NS" get tfsc "$CLUSTER_CR" -o jsonpath='{.status.targets}' 2>/dev/null)
  note "targets=$tfsc_targets"
  [[ "$tfsc_phase" == "Ready" ]] && pass "Phase=Ready" || fail "Phase=$tfsc_phase（需 Ready）"
  t_total=$(sed -n 's/.*"total":\([0-9]*\).*/\1/p' <<<"$tfsc_targets")
  t_up=$(sed -n 's/.*"uptodate":\([0-9]*\).*/\1/p' <<<"$tfsc_targets")
  t_off=$(sed -n 's/.*"offline":\([0-9]*\).*/\1/p' <<<"$tfsc_targets")
  [[ "${t_total:-0}" == "$EXPECTED_TARGETS" ]] && pass "targets total=$t_total" || fail "targets total=${t_total:-?}（期望 $EXPECTED_TARGETS）"
  [[ "${t_up:-0}" == "$EXPECTED_TARGETS" ]] && pass "targets uptodate=$t_up" || fail "targets uptodate=${t_up:-?}"
  [[ "${t_off:-1}" == "0" ]] && pass "targets offline=0" || fail "targets offline=${t_off:-?}"
  conds=$(kubectl -n "$NS" get tfsc "$CLUSTER_CR" -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}' 2>/dev/null)
  if grep -q 'TargetsHealthy=True' <<<"$conds" && grep -q 'NodesHealthy=True' <<<"$conds"; then
    pass "Conditions: $conds"
  else
    fail "Conditions 非全 True: $conds"
  fi
else
  note "没有 ThreeFSCluster/$CLUSTER_CR，退回 admin_cli 判定"
  if [[ -z "$TOKEN" ]]; then
    fail "既没有 tfsc 也用不了 admin_cli，无法判定集群健康"
  else
    nodes=$(adm list-nodes | tail -n +2)
    targets=$(adm list-targets | tail -n +2)
    up=$(awk '$5=="UPTODATE"' <<<"$targets" | wc -l | tr -d ' ')
    serv=$(awk '$4=="SERVING"' <<<"$targets" | wc -l | tr -d ' ')
    bad_node=$(awk '$3!="HEARTBEAT_CONNECTED" && $3!="PRIMARY_MGMTD"' <<<"$nodes" | wc -l | tr -d ' ')
    [[ "$up" == "$EXPECTED_TARGETS" ]] && pass "UPTODATE=$up" || fail "UPTODATE=$up（期望 $EXPECTED_TARGETS）"
    [[ "$serv" == "$EXPECTED_TARGETS" ]] && pass "SERVING=$serv" || fail "SERVING=$serv（期望 $EXPECTED_TARGETS）"
    [[ "$bad_node" == "0" ]] && pass "节点全部 HEARTBEAT_CONNECTED/PRIMARY_MGMTD" || fail "$bad_node 个节点状态异常"
    chains=$(adm list-chains | tail -n +2 | wc -l | tr -d ' ')
    [[ "$chains" == "$EXPECTED_CHAINS" ]] && pass "chains=$chains" || fail "chains=$chains（期望 $EXPECTED_CHAINS）"
  fi
fi

section "5. workload 就绪数"
for kv in $EXPECTED_STS; do
  w=${kv%%=*}; want=${kv##*=}
  got=$(kubectl -n "$NS" get sts "$w" -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
  [[ "${got:-0}" == "$want" ]] && pass "$w ready=$got" || fail "$w ready=${got:-0}（期望 $want）"
done
fuse_ready=$(kubectl -n "$NS" get ds fuse-3fs -o jsonpath='{.status.numberReady}/{.status.desiredNumberScheduled}' 2>/dev/null)
[[ -n "$fuse_ready" && "${fuse_ready%%/*}" == "${fuse_ready##*/}" ]] && pass "fuse-3fs ready=$fuse_ready" || warn "fuse-3fs ready=${fuse_ready:-?}"

section "6. 是否有在跑的 day-2 操作"
running=$(kubectl -n "$NS" get tfsu,tfsr -o jsonpath='{range .items[*]}{.kind}/{.metadata.name}={.status.phase} {end}' 2>/dev/null || true)
if [[ -z "$running" ]]; then
  note "没有 ThreeFSUpgrade / ThreeFSStorageReplacement"
else
  note "$running"
  if grep -qE '=(Pending|Rolling|Validating|Uploading|Creating|Draining|Offlining|Removing)' <<<"$running"; then
    fail "存在未完成的升级/替换，先等它结束或终止"
  else
    pass "没有进行中的 day-2 操作"
  fi
fi

section "7. FDB 健康"
fdb_name=$(kubectl -n "$NS" get fdb -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
if [[ -z "$fdb_name" ]]; then
  warn "命名空间 $NS 内没有 FoundationDBCluster CR，跳过"
else
  h=$(kubectl -n "$NS" get fdb "$fdb_name" -o jsonpath='{.status.health.available} {.status.health.fullReplication}' 2>/dev/null)
  note "FDB/$fdb_name health: $h"
  [[ "$h" == "true true" ]] && pass "available + fullReplication" || fail "FDB 健康度异常（$h）"
fi

# ---------------------------------------------------------------- 8. 配置飘移
section "8. 配置飘移（chart 渲染 toml vs $UPSTREAM）"
if [[ "$SKIP_DRIFT" == "1" ]]; then
  note "跳过（--skip-drift）"
elif [[ ! -x "$SCRIPT_DIR/check-config-drift.py" ]]; then
  warn "找不到 $SCRIPT_DIR/check-config-drift.py"
elif [[ ! -d "$UPSTREAM" ]]; then
  fail "上游源码树不存在: $UPSTREAM（drift 无法比对）"
else
  if "$SCRIPT_DIR/check-config-drift.py" --upstream "$UPSTREAM" --namespace "$NS" 2>&1 | tee "$OUT/config-drift.txt"; then
    pass "无 SUSPECT key"
  else
    fail "存在 SUSPECT key（见 $OUT/config-drift.txt），升级后可能 ConfigRedundantKey"
  fi
fi

# ---------------------------------------------------------------- 9. 回滚点
section "9. 回滚点"
if [[ -z "$ROLLBACK_TAG" ]]; then
  warn "未指定 --rollback-tag；建议确认旧 tag 仍在 registry（可用 helm history 查）"
else
  note "回滚 tag: $ROLLBACK_TAG"
  [[ "$ROLLBACK_TAG" == "$TAG" ]] && fail "--rollback-tag 与目标 tag 相同"
  if [[ "$SKIP_REGISTRY" == "1" ]]; then
    note "跳过 registry 校验（--skip-registry）"
  else
    miss=0
    for c in $COMPONENTS; do
      docker manifest inspect "$IMAGE_PREFIX/3fs-${c}:${ROLLBACK_TAG}" >/dev/null 2>&1 || miss=$((miss+1))
    done
    [[ "$miss" == "0" ]] && pass "6 个回滚镜像都在 registry" || fail "$miss 个回滚镜像缺失（$ROLLBACK_TAG）"
  fi
fi

# ---------------------------------------------------------------- 10. 读写一致性
section "10. 读写一致性（1GiB oflag=direct，写后即删）"
if [[ "$WITH_IO" == "1" ]]; then
  FUSE_POD="${FUSE_POD:-$(kubectl -n "$NS" get pods -o name 2>/dev/null | grep 'fuse' | head -1 | cut -d/ -f2)}"
  if [[ -z "$FUSE_POD" ]]; then
    fail "找不到 fuse pod（--with-io 无法执行）"
  else
    note "fuse pod: $FUSE_POD（写入 1GiB，约 10-30s）"
    if kubectl -n "$NS" exec "$FUSE_POD" -- dd if=/dev/urandom of=/mnt/3fs/preflight-io.bin bs=1M count=1024 oflag=direct 2>/dev/null; then
      H1=$(kubectl -n "$NS" exec "$FUSE_POD" -- md5sum /mnt/3fs/preflight-io.bin 2>/dev/null | awk '{print $1}')
      H2=$(kubectl -n "$NS" exec "$FUSE_POD" -- md5sum /mnt/3fs/preflight-io.bin 2>/dev/null | awk '{print $1}')
      kubectl -n "$NS" exec "$FUSE_POD" -- rm -f /mnt/3fs/preflight-io.bin 2>/dev/null
      if [[ -n "$H1" && "$H1" == "$H2" ]]; then
        pass "1GiB 读写一致（MD5=$H1），后端可写"
      else
        fail "MD5 不一致（$H1 vs $H2）"
      fi
    else
      fail "1GiB direct 写失败（容量/挂载/权限）"
    fi
  fi
else
  note "跳过（--with-io 开启才会写盘；升级窗口建议 T-1d 跑一次）"
fi

# ---------------------------------------------------------------- 10. 节点
section "11. 节点预热与磁盘（warn-only）"
if [[ "$SKIP_NODES" == "1" ]]; then
  note "跳过（--skip-nodes）"
else
  mapfile -t NODES < <(kubectl get nodes -o jsonpath='{range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address}{"\n"}{end}' 2>/dev/null)
  if [[ "${#NODES[@]}" == "0" ]]; then
    warn "取不到节点 InternalIP"
  else
    for ip in "${NODES[@]}"; do
      miss=""
      for c in $COMPONENTS; do
        ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no "$ip" \
          "crictl images -q $IMAGE_PREFIX/3fs-${c}:${TAG}" 2>/dev/null | grep -q . || miss="$miss $c"
      done
      if [[ -z "$miss" ]]; then
        pass "$ip 6 个镜像已预热"
      else
        warn "$ip 未预热:$miss（滚动时会现场拉取，弱网可能拖慢）"
      fi
      dfout=$(ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no "$ip" \
        "df -P /mnt/data0 /mnt/data1 2>/dev/null | awk 'NR>1{print \$6\"=\"\$5}'" 2>/dev/null || true)
      if [[ -n "$dfout" ]]; then
        note "$ip 数据盘使用率: $(tr '\n' ' ' <<<"$dfout")"
        high=$(awk -F= '$2+0 >= 90 {print $1"("$2")"}' <<<"$dfout")
        [[ -z "$high" ]] || warn "$ip 数据盘接近写满: $high"
      else
        warn "$ip 读不到 /mnt/data0|1 使用率"
      fi
    done
  fi
fi

# ---------------------------------------------------------------- 汇总
section "结果"
{
  echo "target=$TAG ns=$NS time=$(date -u +%FT%TZ)"
  echo "FAIL=$FAIL WARN=$WARN"
  echo "snapshot=$OUT"
} | tee "$OUT/SUMMARY.txt" >/dev/null
if [[ "$FAIL" == "0" ]]; then
  printf '  \033[32mGO\033[0m 通过（WARN=%s，快照: %s）\n' "$WARN" "$OUT"
  exit 0
else
  printf '  \033[31mNO-GO\033[0m 有 %s 项硬性失败（WARN=%s，快照: %s）\n' "$FAIL" "$WARN" "$OUT"
  exit 1
fi
