#!/usr/bin/env bash
# 稳态 churn：持续「写 1 GiB → 立即删」超过 GC 宽限期（5 min），观察 UsedSize
# 是停在「删除速率 × 5 min × RF」的平台，还是继续上涨。
#
# 这是 KV-cache 的真实形态：页在持续创建和淘汰，删除速率稳定。
# 瞬态实验（总时长 < 5 min）只能看到累积；只有跨过宽限期才能看到平台。
#
# 用法（在 157 宿主执行）：
#   bash 3fs-bench-gc-churn.sh
set -uo pipefail

NS=${NS:-3fs-bench}
POD=${POD:-3fs-bench-gc}
DIR=${DIR:-/mnt/3fs/gctest}
ROUNDS=${ROUNDS:-28}          # 每轮 1 GiB；28 轮 ≈ 7 min，跨过 5 min 宽限期
MAX_USED_MIB=${MAX_USED_MIB:-120000}   # 安全阀：超过 117 GiB 立即停止
SAMPLE_EVERY=${SAMPLE_EVERY:-10}
CSV=${CSV:-/tmp/gc-churn.csv}
IN_POD=/opt/3fs-bench-gc-write.py

AC=(admin_cli --cfg /etc/3fs/admin_cli.toml \
    --config.cluster_id=containerized \
    --config.user_info.token="$TOKEN")

used_bytes() {
  kubectl -n 3fs exec admin-cli-3fs -- "${AC[@]}" list-targets 2>/dev/null \
    | awk 'NF==8 && $1 ~ /^[0-9]+$/ {s+=$8} END{printf "%d", s+0}'
}
mib_of() { awk -v b="${1:-0}" 'BEGIN{printf "%.1f", b/1048576}'; }

pod_exec() { kubectl -n "$NS" exec "$POD" -- "$@"; }

echo "timestamp,round,phase,used_bytes,used_mib,elapsed_s" > "$CSV"
t0=$(date +%s)

pod_exec rm -rf "$DIR" >/dev/null 2>&1; sleep 3
base=$(used_bytes)
echo "baseline=$(mib_of "$base") MiB, rounds=$ROUNDS"

for i in $(seq 1 "$ROUNDS"); do
  pod_exec python3 "$IN_POD" --dir "$DIR" --nfiles 1024 --mib 1 --mode write >/dev/null || break
  pod_exec rm -rf "$DIR" >/dev/null 2>&1 || break
  u=$(used_bytes)
  el=$(( $(date +%s) - t0 ))
  echo "$(date -Is),$i,churn,$u,$(mib_of "$u"),$el" >> "$CSV"
  printf '  round %2d  UsedSize=%8s MiB  (+%ss)\n' "$i" "$(mib_of "$u")" "$el"
  if [ "$(awk -v b="$u" 'BEGIN{print (b/1048576 > '"$MAX_USED_MIB"')?1:0}')" -eq 1 ]; then
    echo "  !! UsedSize 超过安全阀 ${MAX_USED_MIB} MiB，停止"
    break
  fi
done

echo "churn 结束，等待排空..."
while true; do
  u=$(used_bytes)
  el=$(( $(date +%s) - t0 ))
  echo "$(date -Is),0,drain,$u,$(mib_of "$u"),$el" >> "$CSV"
  printf '  drain   UsedSize=%8s MiB  (+%ss)\n' "$(mib_of "$u")" "$el"
  [ "$u" -le $((base + 67108864)) ] && break
  [ "$el" -gt 3600 ] && { echo "  !! 排空超时"; break; }
  sleep "$SAMPLE_EVERY"
done

echo "=== 完成，CSV: $CSV ==="
