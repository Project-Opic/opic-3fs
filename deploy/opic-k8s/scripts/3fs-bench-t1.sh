#!/bin/bash
# T1 存储层基准：USRBIO vs FUSE 对照。
#
# 必须在 3fs-bench 容器内运行（依赖 libhf3fs_api_shared.so / hf3fs_usrbio.so）。
# 使用前先按方案 §T0.3.1 启动带 fuse 客户端的容器。
#
# 设计要点：
#   1. 独占守卫：USRBIO 的 iov/ior 是挂载点级资源，多个客户端并发会互相干扰，
#      偶发返回 EIO 且只写部分数据。开始前必须确认没有其它压测在跑。
#   2. 分位口径：USRBIO 的 batch_complete_min 必须为 1，否则 clat 被批完成污染
#      （曾把 qd=16 的 p10 读到 456us，实际是批完成的等待时间）。
#   3. 顺序读不要期望 USRBIO > FUSE：两者都会撞 1.5GB/s 的单客户端上限。
set -u

MOUNT="${FS3_MOUNT:-/mnt/3fs}"
ENGINE="external:/opt/fio-engines/hf3fs_usrbio.so"
RUN_ID="${RUN_ID:-$(date +%Y%m%d-%H%M%S)}"
DIR="$MOUNT/.bench/$RUN_ID"
FILE="$DIR/fio.dat"
RUNTIME="${RUNTIME:-20}"
FILE_SIZE="${FILE_SIZE:-1G}"

log() { printf '\n=== %s ===\n' "$*"; }

# ---- 独占守卫 -------------------------------------------------------------
if pgrep -f 'fio --name' >/dev/null 2>&1; then
  echo "ABORT: 已有 fio 在跑，USRBIO 不允许并发压测（会互相干扰并返回 EIO）" >&2
  pgrep -af 'fio --name' >&2
  exit 2
fi
if pgrep -f 'usrbio_test.py' >/dev/null 2>&1; then
  echo "ABORT: 已有 usrbio_test.py 在跑" >&2
  exit 2
fi

mkdir -p "$DIR"
trap 'echo; echo "[cleanup] 保留 $DIR 供复核（删除请手动 rm -rf）"' EXIT

log "环境"
echo "run_id   = $RUN_ID"
echo "mount    = $MOUNT"
echo "dir      = $DIR"
df -h "$MOUNT" | tail -1

# ---- 准备数据：用 USRBIO 自己写，保证页布局一致 ----------------------------
log "准备 $FILE_SIZE 测试文件（USRBIO 顺序写）"
fio --name=prep --filename="$FILE" --rw=write --bs=1M --size="$FILE_SIZE" --direct=1 \
    --ioengine="$ENGINE" --mountpoint="$MOUNT" \
    --iodepth=8 --iodepth_batch_submit=8 \
    --iodepth_batch_complete_min=8 --iodepth_batch_complete_max=8 \
    --group_reporting 2>&1 | grep -E '^  write:|^  WRITE:'

# ---- 4 KiB 随机读：qd 扫描，USRBIO vs FUSE --------------------------------
log "4 KiB 随机读 qd 扫描"
printf '%-6s %-10s %-10s %-12s %-10s %-10s\n' \
       'qd' 'USRBIO' 'FUSE' 'USRBIO/FUSE' 'u_p99' 'f_p99'
for qd in 1 4 16 32; do
  u=$(fio --name=rr --filename="$FILE" --rw=randread --bs=4k --size=512M --direct=1 \
        --ioengine="$ENGINE" --mountpoint="$MOUNT" --numjobs=1 --iodepth="$qd" \
        --iodepth_batch_submit="$qd" \
        --iodepth_batch_complete_min=1 --iodepth_batch_complete_max="$qd" \
        --runtime="$RUNTIME" --time_based --group_reporting 2>&1)
  f=$(fio --name=rr --filename="$FILE" --rw=randread --bs=4k --size=512M --direct=1 \
        --ioengine=libaio --numjobs=1 --iodepth="$qd" \
        --runtime="$RUNTIME" --time_based --group_reporting 2>&1)

  ui=$(echo "$u" | grep -oE 'IOPS=[0-9.]+k?' | head -1 | cut -d= -f2)
  fi_=$(echo "$f" | grep -oE 'IOPS=[0-9.]+k?' | head -1 | cut -d= -f2)
  up=$(echo "$u" | grep -oE '99\.00th=\[ *[0-9]+' | head -1 | grep -oE '[0-9]+$')
  fp=$(echo "$f" | grep -oE '99\.00th=\[ *[0-9]+' | head -1 | grep -oE '[0-9]+$')

  un=$(awk -v v="$ui" 'BEGIN{ if(v ~ /k$/){sub(/k$/,"",v); printf "%.0f", v*1000} else printf "%.0f", v }')
  fn=$(awk -v v="$fi_" 'BEGIN{ if(v ~ /k$/){sub(/k$/,"",v); printf "%.0f", v*1000} else printf "%.0f", v }')
  ratio=$(awk -v a="$un" -v b="$fn" 'BEGIN{ printf "%.2fx", (b>0? a/b : 0) }')

  printf '%-6s %-10s %-10s %-12s %-10s %-10s\n' \
         "$qd" "${ui:-NA}" "${fi_:-NA}" "$ratio" "${up:-NA}ns" "${fp:-NA}ns"
done

# ---- 顺序读写 --------------------------------------------------------------
log "顺序读写 1 MiB qd=8"
for rw in read write; do
  tgt="$FILE"; [ "$rw" = write ] && tgt="$DIR/seqwrite.dat"
  u=$(fio --name=s --filename="$tgt" --rw="$rw" --bs=1m --size="$FILE_SIZE" --direct=1 \
        --ioengine="$ENGINE" --mountpoint="$MOUNT" --numjobs=1 --iodepth=8 \
        --iodepth_batch_submit=8 --iodepth_batch_complete_min=8 --iodepth_batch_complete_max=8 \
        --runtime="$RUNTIME" --time_based --group_reporting 2>&1 | grep -oE 'BW=[0-9.]+MiB/s' | head -1)
  f=$(fio --name=s --filename="$tgt" --rw="$rw" --bs=1m --size="$FILE_SIZE" --direct=1 \
        --ioengine=libaio --numjobs=1 --iodepth=8 \
        --runtime="$RUNTIME" --time_based --group_reporting 2>&1 | grep -oE 'BW=[0-9.]+MiB/s' | head -1)
  printf '%-6s USRBIO %-16s FUSE %-16s\n' "$rw" "$u" "$f"
done

log "完成。数据目录：$DIR"
