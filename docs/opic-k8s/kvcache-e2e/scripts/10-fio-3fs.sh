#!/usr/bin/env bash
# 3FS 单/双副本目录的带宽与 IOPS 基线（TC-P-01 / TC-P-02）。
#
# 在 3FS-bench Pod 内执行，或宿主机上装有 fio + hf3fs usrbio engine 时执行。
# 使用 POSIX 路径（经 fuse）以保证可复现；USRBIO 结果另行记录。
#
# 用法：./10-fio-3fs.sh /mnt/3fs/kvcold /mnt/3fs/kvhot
set -uo pipefail

COLD="${1:-/mnt/3fs/kvcold}"
HOT="${2:-/mnt/3fs/kvhot}"
OUT="${OUT:-./fio-results}"
mkdir -p "${OUT}"

run_seq_write() {
  local dir="$1" tag="$2"
  echo "=== 顺序写 1 MiB × 2 GiB, iodepth=16, numjobs=4 : ${tag} ==="
  fio --name="seqw-${tag}" --directory="${dir}" --rw=write --bs=1M \
      --size=2G --numjobs=4 --iodepth=16 --ioengine=libaio --direct=1 \
      --group_reporting --output-format=json --output="${OUT}/$3"
}

run_rand_read() {
  local dir="$1" tag="$2" bs="$3" qd="$4"
  echo "=== 随机读 bs=${bs} qd=${qd} : ${tag} ==="
  fio --name="rr-${tag}-${bs}-${qd}" --directory="${dir}" --rw=randread \
      --bs="${bs}" --size=1G --numjobs=1 --iodepth="${qd}" \
      --ioengine=libaio --direct=1 --time_based --runtime=30 \
      --group_reporting --output-format=json --output="${OUT}/$5"
}

# 准备一个已有数据的文件集供随机读
prepare() {
  local dir="$1"
  if [ ! -f "${dir}/seed.bin" ]; then
    dd if=/dev/urandom of="${dir}/seed.bin" bs=1M count=1024 status=none
  fi
}

prepare "${COLD}"
prepare "${HOT}"

run_seq_write "${COLD}" cold "tp01-seqw-cold.json"
run_seq_write "${HOT}"  hot  "tp01-seqw-hot.json"

for qd in 1 8 32; do
  run_rand_read "${COLD}" cold 4k  "${qd}" "tp02-rr4k-q${qd}-cold.json"
  run_rand_read "${HOT}"  hot  4k  "${qd}" "tp02-rr4k-q${qd}-hot.json"
done

echo "=== 结果在 ${OUT} ==="
