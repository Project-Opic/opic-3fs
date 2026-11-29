#!/usr/bin/env bash
# TC-P-01 / TC-P-02：3FS 单/双副本 的写带宽与随机读 IOPS 基线。
#
# 为什么不用 fio 的 hf3fs usrbio engine 做主测：
#   宿主节点未装 fio；usrbio engine 在 3fs-bench 镜像里，需要 Pod 才能用。
#   本脚本用 POSIX 路径（经 fuse）给出「可直接在节点上复现」的基线，
#   与 USRBIO 的对比另见报告 §7。这样新人照抄命令即可复现，不依赖镜像。
#
# 指标单位：MiB/s（1 MiB = 1048576 B）、IOPS（次/秒）、ms。
#
# 用法：./12-tc-p0102.sh
set -uo pipefail

COLD=/mnt/3fs/kvcold/tc-p
HOT=/mnt/3fs/kvhot/tc-p
SIZE_MB=512
BS=1M
OUT="${OUT:-/root}/tc-p0102.log"

mkdir -p "${COLD}" "${HOT}"
: > "${OUT}"

log() { echo "$@" | tee -a "${OUT}"; }

bw() {  # $1=目录 $2=标签 $3=次数
  local dir="$1" tag="$2" n="${3:-3}"
  log "--- 顺序写 ${SIZE_MB} MiB × ${n} 次 : ${tag} ---"
  local best=999999
  for i in $(seq 1 "${n}"); do
    sync
    local s e d
    s=$(date +%s%N)
    dd if=/dev/zero of="${dir}/w.bin" bs=${BS} count=${SIZE_MB} conv=fsync status=none
    sync
    e=$(date +%s%N)
    d=$(( (e - s) / 1000000 ))          # ms
    local mibs
    mibs=$(awk -v s="${SIZE_MB}" -v ms="${d}" 'BEGIN{printf "%.2f", s*1000/ms}')
    log "  第 ${i} 次: ${d} ms -> ${mibs} MiB/s"
    best=$(awk -v a="${best}" -v b="${mibs}" 'BEGIN{print (b<a)?b:a}')
  done
  log "  ${tag} 写带宽(最优): ${best} MiB/s"

  # 冷读
  sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
  local s e d mibs
  s=$(date +%s%N); cat "${dir}/w.bin" > /dev/null; e=$(date +%s%N)
  d=$(( (e - s) / 1000000 ))
  mibs=$(awk -v s="${SIZE_MB}" -v ms="${d}" 'BEGIN{printf "%.2f", s*1000/ms}')
  log "  ${tag} 冷读带宽: ${mibs} MiB/s (${d} ms)"
}

# 随机读：用 dd 的 skip 随机偏移模拟，统计 iops 与平均时延
rand_read() {  # $1=目录 $2=标签 $3=块大小KB $4=次数
  local dir="$1" tag="$2" bskb="$3" n="${4:-200}"
  local total_bytes=$((SIZE_MB * 1024 * 1024))
  local blocks=$((total_bytes / bskb / 1024))
  log "--- 随机读 ${bskb} KiB × ${n} 次 : ${tag} ---"
  local s e
  s=$(date +%s%N)
  for i in $(seq 1 "${n}"); do
    local off=$(( (RANDOM * 32768 + RANDOM) % (blocks - 1) ))
    dd if="${dir}/w.bin" of=/dev/null bs=${bskb}K skip=${off} count=1 status=none 2>/dev/null
  done
  e=$(date +%s%N)
  local ms iops lat
  ms=$(( (e - s) / 1000000 ))
  iops=$(awk -v n="${n}" -v ms="${ms}" 'BEGIN{printf "%.1f", n*1000/ms}')
  lat=$(awk -v ms="${ms}" -v n="${n}" 'BEGIN{printf "%.2f", ms/n}')
  log "  ${tag} bs=${bskb}KiB: ${n} 次 / ${ms} ms -> ${iops} IOPS, 平均 ${lat} ms"
  log "  (注: dd 进程启动开销占比大，绝对值偏低；用于 RF=1 vs RF=2 的相对比较)"
}

log "================ 环境 ================"
log "日期: $(date -Is)"
log "节点: $(hostname) / $(nproc) vCPU / $(awk '/MemTotal/{printf "%.1f GiB", $2/1048576}' /proc/meminfo)"
log "3FS: $(df -hT /mnt/3fs | tail -1)"

log ""
log "================ TC-P-01 RF=1 (kvcold) ================"
bw "${COLD}" "RF=1" 3
log ""
log "================ TC-P-01 RF=2 (kvhot) ================"
bw "${HOT}" "RF=2" 3

log ""
log "================ TC-P-02 随机读 ================"
rand_read "${COLD}" "RF=1" 4 200
rand_read "${HOT}"  "RF=2" 4 200
rand_read "${COLD}" "RF=1" 64 100
rand_read "${HOT}"  "RF=2" 64 100

log ""
log "================ 清理 ================"
rm -f "${COLD}/w.bin" "${HOT}/w.bin"
log "done -> ${OUT}"
