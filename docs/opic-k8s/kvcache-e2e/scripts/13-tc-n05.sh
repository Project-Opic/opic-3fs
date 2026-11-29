#!/usr/bin/env bash
# TC-N-05：3FS 容量回收时延。
#
# 要验证的事：3FS 删除文件后空间**不是立即**归还，而是进入 GC 队列，
# 有固定宽限期。这直接影响「KV 目录能放多少」的运行容量规划 ——
# 如果按 df 的可用空间做决策，会在高峰期因为待回收量堆积而写失败。
#
# 观测方法：写入 → 记录 df → 删除 → 每 30 s 采样 df，直到稳定。
# 单位：GiB（1 GiB = 1024^3 B）、min（分钟）。
#
# 用法：./13-tc-n05.sh [目录] [大小MB]
set -uo pipefail

DIR="${1:-/mnt/3fs/kvhot/tc-n05}"
MB="${2:-2048}"
OUT="${OUT:-/root}/tc-n05.log"

mkdir -p "${DIR}"
: > "${OUT}"
log() { echo "$@" | tee -a "${OUT}"; }

avail_gib() { df -B1 "${DIR}" | awk 'NR==2{printf "%.3f", $4/1024/1024/1024}'; }
used_gib()  { df -B1 "${DIR}" | awk 'NR==2{printf "%.3f", $3/1024/1024/1024}'; }

log "================ TC-N-05 容量回收 ================"
log "日期: $(date -Is)"
log "目录: ${DIR}"
log "写入量: ${MB} MiB"
log ""

BASE_AVAIL=$(avail_gib)
BASE_USED=$(used_gib)
log "基线: 已用 ${BASE_USED} GiB, 可用 ${BASE_AVAIL} GiB"

log ""
log "--- 写入 ${MB} MiB ---"
S=$(date +%s)
dd if=/dev/zero of="${DIR}/blob.bin" bs=1M count="${MB}" conv=fsync status=none
sync
E=$(date +%s)
log "写入耗时: $((E - S)) s"
AFTER_WRITE_AVAIL=$(avail_gib)
AFTER_WRITE_USED=$(used_gib)
log "写入后: 已用 ${AFTER_WRITE_USED} GiB, 可用 ${AFTER_WRITE_AVAIL} GiB"
log "实际占用增量: $(awk -v a="${AFTER_WRITE_USED}" -v b="${BASE_USED}" 'BEGIN{printf "%.3f", a-b}') GiB"

log ""
log "--- 删除并观测回收（每 30 s 采样，最多 20 分钟）---"
rm -f "${DIR}/blob.bin"
DEL_T=$(date +%s)
log "删除完成时刻: $(date -Is)"

for i in $(seq 1 40); do
  sleep 30
  now_avail=$(avail_gib)
  now_used=$(used_gib)
  elapsed=$(( $(date +%s) - DEL_T ))
  log "  +${elapsed}s: 已用 ${now_used} GiB, 可用 ${now_avail} GiB"
  # 可用空间恢复到基线（±0.05 GiB 容差）即认为回收完成
  if awk -v a="${now_avail}" -v b="${BASE_AVAIL}" 'BEGIN{exit !(a >= b-0.05)}'; then
    log ""
    log "回收完成: 用时约 ${elapsed} s ($(awk -v s="${elapsed}" 'BEGIN{printf "%.1f", s/60}') min)"
    break
  fi
done

log ""
log "================ 结论 ================"
FINAL=$(avail_gib)
log "最终可用: ${FINAL} GiB (基线 ${BASE_AVAIL} GiB)"
log "done -> ${OUT}"
