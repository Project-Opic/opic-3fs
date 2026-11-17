#!/usr/bin/env bash
# =============================================================================
# acceptance.sh — 3FS 集群验收（投产 / 升级后一键核对）
#
# 用法:
#   ./acceptance.sh <expected_tag> [expected_sha8] [--with-io] [--with-rdma]
#   ./acceptance.sh oe-487d710 487d710d              # 只做静态核对
#   ./acceptance.sh oe-487d710 487d710d --with-io    # 追加 1GiB 读写一致性
#
# 环境变量:
#   NS=3fs                   3FS 命名空间
#   ADMIN_POD=admin-cli-3fs  admin_cli 交互 Pod
#   CLUSTER_ID=containerized 3FS cluster_id
#   EXPECTED_TARGETS=96      target 期望数（3 节点 × 2 盘 × 16）
#   EXPECTED_CHAINS=48       chain 期望数
#   EXPECTED_NODES="MGMTD=2 META=3 STORAGE=3"
#
# 退出码: 0 全部通过；1 存在失败项（逐项打印）
# 依赖: kubectl（集群凭证）、bash 4、ssh（仅 --with-rdma）
# =============================================================================
set -uo pipefail

TAG=""; SHA=""; WITH_IO=0; WITH_RDMA=0
for arg in "$@"; do
  case "$arg" in
    --with-io)   WITH_IO=1 ;;
    --with-rdma) WITH_RDMA=1 ;;
    -h|--help)   sed -n '2,22p' "$0"; exit 0 ;;
    *)
      if   [[ -z "$TAG" ]]; then TAG="$arg"
      elif [[ -z "$SHA" ]]; then SHA="$arg"
      else echo "未知参数: $arg" >&2; exit 2
      fi ;;
  esac
done
[[ -n "$TAG" ]] || { echo "用法: $0 <expected_tag> [expected_sha8] [--with-io] [--with-rdma]" >&2; exit 2; }

NS="${NS:-3fs}"
ADMIN_POD="${ADMIN_POD:-admin-cli-3fs}"
CLUSTER_ID="${CLUSTER_ID:-containerized}"
EXPECTED_TARGETS="${EXPECTED_TARGETS:-96}"
EXPECTED_CHAINS="${EXPECTED_CHAINS:-48}"
EXPECTED_NODES="${EXPECTED_NODES:-MGMTD=2 META=3 STORAGE=3}"
FUSE_POD="${FUSE_POD:-}"

FAIL=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAIL=1; }
note() { printf '  ---- %s\n' "$*"; }
section() { printf '\n== %s ==\n' "$*"; }

TOKEN=$(kubectl -n "$NS" get secret root-token-3fs -o jsonpath='{.data.token}' 2>/dev/null | base64 -d || true)
[[ -n "$TOKEN" ]] || { echo "FAIL: 取不到 secret/$NS/root-token-3fs（kubeconfig 或命名空间不对）" >&2; exit 1; }
AC=(admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id="$CLUSTER_ID" --config.user_info.token="$TOKEN")
adm() { kubectl -n "$NS" exec "$ADMIN_POD" -- "${AC[@]}" "$@" 2>/dev/null; }

section "1. 镜像 tag（期望 :$TAG）"
imgs=$(kubectl -n "$NS" get pods -o jsonpath='{range .items[*]}{range .spec.containers[*]}{.image}{"\n"}{end}{end}' 2>/dev/null \
        | grep '/3fs-' | sort -u)
if [[ -z "$imgs" ]]; then
  fail "命名空间 $NS 内没有 3fs-* 镜像"
else
  note "$(tr '\n' ' ' <<<"$imgs")"
  bad=$(grep -v ":$TAG$" <<<"$imgs" || true)
  [[ -z "$bad" ]] && pass "全部 3fs-* 镜像 = :$TAG" || fail "存在非 $TAG 镜像: $(tr '\n' ' ' <<<"$bad")"
fi

section "2. ReleaseVersion（期望尾缀 ${SHA:-<未指定>}）"
vers=$(adm list-nodes | tail -n +2 | awk '{print $NF}' | sort -u)
if [[ -z "$vers" ]]; then
  fail "list-nodes 无输出（admin_cli 通道不通？）"
else
  note "版本: $(tr '\n' ' ' <<<"$vers")"
  if [[ -z "$SHA" ]]; then
    note "未指定 expected_sha8，跳过尾缀比对"
  elif grep -q "$SHA" <<<"$vers"; then
    pass "ReleaseVersion 尾缀命中 $SHA"
  else
    fail "ReleaseVersion 未命中 $SHA"
  fi
fi

section "3. 节点状态（期望 $EXPECTED_NODES，全 HEARTBEAT_CONNECTED，MGMTD 含 PRIMARY）"
nodes=$(adm list-nodes | tail -n +2)
if [[ -z "$nodes" ]]; then
  fail "list-nodes 无数据"
else
  for kv in $EXPECTED_NODES; do
    role=${kv%%=*}; want=${kv##*=}
    got=$(awk -v r="$role" '$2==r' <<<"$nodes" | wc -l | tr -d ' ')
    [[ "$got" == "$want" ]] && pass "$role=$got" || fail "$role=$got（期望 $want）"
  done
  unhealthy=$(awk '$3!="HEARTBEAT_CONNECTED" && $3!="PRIMARY_MGMTD"' <<<"$nodes")
  [[ -z "$unhealthy" ]] && pass "无异常节点" || fail "异常节点: $(awk '{print $2"/"$3}' <<<"$unhealthy" | tr '\n' ' ')"
  grep -q 'PRIMARY_MGMTD' <<<"$nodes" && pass "存在 PRIMARY_MGMTD" || fail "无 PRIMARY_MGMTD（选主未完成）"
fi

section "4. target（期望 $EXPECTED_TARGETS × UPTODATE / SERVING）"
targets=$(adm list-targets | tail -n +2)
if [[ -z "$targets" ]]; then
  fail "list-targets 无数据"
else
  total=$(wc -l <<<"$targets" | tr -d ' ')
  up=$(awk '$5=="UPTODATE"' <<<"$targets" | wc -l | tr -d ' ')
  serv=$(awk '$4=="SERVING"' <<<"$targets" | wc -l | tr -d ' ')
  [[ "$up"   == "$EXPECTED_TARGETS" ]] && pass "UPTODATE=$up"   || fail "UPTODATE=$up/$total（期望 $EXPECTED_TARGETS）"
  [[ "$serv" == "$EXPECTED_TARGETS" ]] && pass "SERVING=$serv"  || fail "SERVING=$serv（期望 $EXPECTED_TARGETS）"
fi

section "5. chain（期望 $EXPECTED_CHAINS 条）"
chains=$(adm list-chains | tail -n +2 | wc -l | tr -d ' ')
[[ "$chains" == "$EXPECTED_CHAINS" ]] && pass "chains=$chains" || fail "chains=$chains（期望 $EXPECTED_CHAINS）"

if [[ "$WITH_IO" == "1" ]]; then
  section "6. 读写一致性（1GiB，oflag=direct）"
  FUSE_POD="${FUSE_POD:-$(kubectl -n "$NS" get pods -o name | grep fuse | head -1 | cut -d/ -f2)}"
  if [[ -z "$FUSE_POD" ]]; then
    fail "找不到 fuse pod"
  else
    note "fuse pod: $FUSE_POD"
    if kubectl -n "$NS" exec "$FUSE_POD" -- dd if=/dev/urandom of=/mnt/3fs/acc.bin bs=1M count=1024 oflag=direct 2>/dev/null; then
      H1=$(kubectl -n "$NS" exec "$FUSE_POD" -- md5sum /mnt/3fs/acc.bin | awk '{print $1}')
      H2=$(kubectl -n "$NS" exec "$FUSE_POD" -- md5sum /mnt/3fs/acc.bin | awk '{print $1}')
      [[ -n "$H1" && "$H1" == "$H2" ]] && pass "MD5 一致 ($H1)" || fail "MD5 不一致 ($H1 vs $H2)"
      kubectl -n "$NS" exec "$FUSE_POD" -- rm -f /mnt/3fs/acc.bin
    else
      fail "1GiB direct 写失败（容量/挂载/权限）"
    fi
  fi
else
  section "6. 读写一致性（跳过，--with-io 开启）"
fi

if [[ "$WITH_RDMA" == "1" ]]; then
  section "7. RDMA 数据面（eRDMA hw_rx_bytes_cnt 差分，512MiB）"
  FUSE_POD="${FUSE_POD:-$(kubectl -n "$NS" get pods -l app.kubernetes.io/component=fuse -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)}"
  STORAGE_NODE="${STORAGE_NODE:-$(kubectl -n "$NS" get pods -l app.kubernetes.io/component=storage -o jsonpath='{.items[0].spec.nodeName}' 2>/dev/null)}"
  if [[ -z "$STORAGE_NODE" || -z "$FUSE_POD" ]]; then
    fail "定位不到 storage 节点（label app.kubernetes.io/component=storage）或 fuse pod"
  else
    IP=$(kubectl get node "$STORAGE_NODE" -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
    C=/sys/class/infiniband/erdma_0/ports/1/hw_counters/hw_rx_bytes_cnt
    B=$(ssh -o StrictHostKeyChecking=no "$IP" "cat $C" 2>/dev/null || echo "")
    if [[ -z "$B" ]]; then
      fail "读不到 $IP:$C（无 ssh 或节点无 eRDMA）"
    else
      kubectl -n "$NS" exec "$FUSE_POD" -- dd if=/dev/zero of=/mnt/3fs/rdma.bin bs=1M count=512 oflag=direct 2>/dev/null
      A=$(ssh -o StrictHostKeyChecking=no "$IP" "cat $C")
      kubectl -n "$NS" exec "$FUSE_POD" -- rm -f /mnt/3fs/rdma.bin
      delta=$(( A - B ))
      note "node=$STORAGE_NODE delta=$delta 字节"
      [[ "$delta" -gt 0 ]] && pass "eRDMA 有走量" || fail "eRDMA 计数未增长（数据面可能走了 TCP）"
    fi
  fi
else
  section "7. RDMA 数据面（跳过，--with-rdma 开启）"
fi

section "结果"
if [[ "$FAIL" == "0" ]]; then
  echo "  全部通过（tag=$TAG${SHA:+, sha=$SHA}）"
else
  echo "  存在失败项，见上方 FAIL 行" >&2
fi
exit "$FAIL"
