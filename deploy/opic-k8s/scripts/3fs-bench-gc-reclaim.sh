#!/usr/bin/env bash
# GC 回收实验：回收延迟是否随「字节数」或「文件数」线性增长？
#
# 背景：已实测「写 2 GiB → 删 → 约 6 分钟台阶式回收」。但 GC 是按 inode 扫描推进的
# （gc-list 的游标是 inode），所以「2 GiB 用 6 分钟」不能线性外推到 20 GiB ——
# 真正决定时间的是「文件数」还是「字节数」，必须用两组对照分开。
#
# 场景（每个场景独立：清空 → 采样 → 写 → 采样 → 删 → 每 15s 采样到回收完成）：
#   A: 1024 × 1 MiB = 1 GiB   (1024 inodes)
#   B: 4096 × 1 MiB = 4 GiB   (4096 inodes, 字节与 inode 同为 4×)
#   C: 1024 × 4 MiB = 4 GiB   (1024 inodes, 字节 4×)
#   判据: B≈C≈4A → 按字节;  B≈4A 且 C≈A → 按 inode
#
# 追加：churn（KV-cache 的真实形态）——连续「写 1 GiB → 立即删」，观察 UsedSize
# 是否单调上涨。若上涨不回落，说明 GC 吞吐低于淘汰速率，这是生产容量风险。
#
# 用法（在 157 宿主执行）：
#   bash 3fs-bench-gc-reclaim.sh 2>&1 | tee /tmp/gc-reclaim.log
set -uo pipefail

NS=${NS:-3fs-bench}
POD=${POD:-3fs-bench-gc}
DIR=${DIR:-/mnt/3fs/gctest}
INTERVAL=${INTERVAL:-15}          # 采样间隔（秒）
TIMEOUT=${TIMEOUT:-2700}          # 单场景最长等待（45 min）
CSV=${CSV:-/tmp/gc-reclaim.csv}
IN_POD=/opt/3fs-bench-gc-write.py

AC=(admin_cli --cfg /etc/3fs/admin_cli.toml \
    --config.cluster_id=containerized \
    --config.user_info.token="$TOKEN")

used_bytes() {
  kubectl -n 3fs exec admin-cli-3fs -- "${AC[@]}" list-targets 2>/dev/null \
    | awk 'NF==8 && $1 ~ /^[0-9]+$/ {s+=$8} END{printf "%d", s+0}'
}

mib_of() { awk -v b="${1:-0}" 'BEGIN{printf "%.1f", b/1048576}'; }

# 记录一行 CSV 并回显
record() {
  local scenario=$1 phase=$2 bytes=$3 t0=$4
  local el=$(( $(date +%s) - t0 ))
  echo "$(date -Is),$scenario,$phase,$bytes,$(mib_of "$bytes"),$el" >> "$CSV"
  printf '  [%s] %-12s UsedSize=%8s MiB (+%ss)\n' "$scenario" "$phase" "$(mib_of "$bytes")" "$el"
}

pod_exec() { kubectl -n "$NS" exec "$POD" -- "$@"; }

# 等到 UsedSize <= limit 连续两次；输出回收耗时（秒）
wait_reclaim() {
  local scenario=$1 limit=$2 t0=$3
  local last=999999999999 stable=0
  while true; do
    local now_b; now_b=$(used_bytes)
    record "$scenario" "poll" "$now_b" "$t0"
    if [ "$now_b" -le "$limit" ]; then
      stable=$((stable + 1))
      if [ "$stable" -ge 2 ]; then
        local el=$(( $(date +%s) - t0 ))
        echo "  [${scenario}] RECLAIMED in ${el}s"
        return 0
      fi
    else
      stable=0
    fi
    if [ $(( $(date +%s) - t0 )) -ge "$TIMEOUT" ]; then
      echo "  [${scenario}] TIMEOUT after ${TIMEOUT}s (UsedSize=$(mib_of "$now_b") MiB)"
      return 1
    fi
    sleep "$INTERVAL"
  done
}

run_scenario() {
  local scenario=$1 nfiles=$2 mib=$3
  echo
  echo "==================== 场景 ${scenario}: ${nfiles} x ${mib} MiB = $((nfiles * mib)) MiB ===================="
  pod_exec rm -rf "$DIR" >/dev/null 2>&1
  sleep 3
  local base; base=$(used_bytes)
  record "$scenario" "baseline" "$base" "$(date +%s)"
  if [ "$base" -gt 1073741824 ]; then
    echo "  !! 基线 UsedSize > 1 GiB，集群上有别人的数据，拒绝继续（会污染测量）"
    return 2
  fi

  local t0; t0=$(date +%s)
  pod_exec python3 "$IN_POD" --dir "$DIR" --nfiles "$nfiles" --mib "$mib" --mode write
  local after_w; after_w=$(used_bytes)
  record "$scenario" "after_write" "$after_w" "$t0"

  pod_exec rm -rf "$DIR"
  local after_d; after_d=$(used_bytes)
  local td; td=$(date +%s)
  record "$scenario" "after_delete" "$after_d" "$td"
  wait_reclaim "$scenario" "$((base + 67108864))" "$td"
}

# ---------- 前置检查 ----------
mkdir -p "$(dirname "$CSV")"
echo "timestamp,scenario,phase,used_bytes,used_mib,elapsed_s" > "$CSV"

kubectl -n "$NS" get pod "$POD" >/dev/null 2>&1 || { echo "Pod ${NS}/${POD} 不存在"; exit 1; }
pod_exec sh -c "grep -q ' /mnt/3fs ' /proc/mounts && echo MOUNT_OK" || { echo "3FS 未挂载"; exit 1; }

echo "=== 前置校验：写 256 MiB 验证测量链路（期望 UsedSize ≈ 512 MiB = RF2）==="
pod_exec rm -rf "$DIR" >/dev/null 2>&1; sleep 2
b0=$(used_bytes); echo "  baseline=$(mib_of "$b0") MiB"
pod_exec python3 "$IN_POD" --dir "$DIR" --nfiles 256 --mib 1 --mode write
b1=$(used_bytes); echo "  after 256 MiB write = $(mib_of "$b1") MiB"
pod_exec rm -rf "$DIR" >/dev/null 2>&1
echo "  校验: $(awk -v a="$b0" -v b="$b1" 'BEGIN{d=(b-a)/1048576; printf "delta=%.1f MiB, ratio=%.2f", d, d/256}')"
echo "  等待前置数据回收..."
tw=$(date +%s); wait_reclaim "pilot" "$((b0 + 67108864))" "$tw" || true

# ---------- 三个对照场景 ----------
run_scenario A 1024 1
run_scenario B 4096 1
run_scenario C 1024 4

# ---------- churn：KV-cache 的真实形态 ----------
echo
echo "==================== churn: 连续「写 1 GiB → 立即删」6 轮 ===================="
pod_exec rm -rf "$DIR" >/dev/null 2>&1; sleep 3
cbase=$(used_bytes)
cstart=$(date +%s)
for i in $(seq 1 6); do
  pod_exec python3 "$IN_POD" --dir "$DIR" --nfiles 1024 --mib 1 --mode write >/dev/null
  w=$(used_bytes)
  pod_exec rm -rf "$DIR" >/dev/null 2>&1
  d=$(used_bytes)
  record "churn$i" "after_write" "$w" "$cstart"
  record "churn$i" "after_delete" "$d" "$cstart"
done
echo "  churn 结束，等待最终回收（GC 能否追上 6 GiB 淘汰）..."
wait_reclaim "churn" "$((cbase + 67108864))" "$(date +%s)" || true

echo
echo "=== 完成，CSV: $CSV ==="
