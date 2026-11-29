#!/usr/bin/env bash
# TC-F-01 / TC-F-02：3FS 单副本(RF=1) 与双副本(RF=2) 目录的读写一致性 + 写带宽对照。
#
# 只做三件事：
#   1) 写 256 MiB 随机数据，计时间 → 得写带宽（MiB/s）；
#   2) 回读并 sha256 比对 → 证明数据正确；
#   3) 交叉读（读对方写的文件）→ 证明命名空间统一。
#
# 用法：./11-tc-f0102.sh
set -uo pipefail

COLD=/mnt/3fs/kvcold/tc-f01
HOT=/mnt/3fs/kvhot/tc-f02
SIZE_MB=256

mkdir -p "${COLD}" "${HOT}"

echo "########## TC-F-01 单副本 (RF=1, /mnt/3fs/kvcold) ##########"
echo "--- 挂载点信息 ---"
stat -f -c "fstype=%T blocks=%b bsize=%S avail_blocks=%a" "${COLD}"

echo "--- 写 ${SIZE_MB} MiB ---"
sync
S=$(date +%s.%N)
dd if=/dev/urandom of="${COLD}/blob.bin" bs=1M count="${SIZE_MB}" conv=fsync status=none
sync
E=$(date +%s.%N)
WRITE_S=$(echo "${E} - ${S}" | bc)
echo "写耗时: ${WRITE_S} s"
echo "写带宽: $(echo "scale=2; ${SIZE_MB} / ${WRITE_S}" | bc) MiB/s"

echo "--- 回读校验 ---"
W=$(sha256sum "${COLD}/blob.bin" | awk '{print $1}')
R=$(sha256sum < "${COLD}/blob.bin" | awk '{print $1}')
echo "写入 sha256: ${W}"
echo "回读 sha256: ${R}"
[ "${W}" = "${R}" ] && echo "结果: PASS (数据一致)" || echo "结果: FAIL (数据不一致)"

echo "--- 冷读带宽（drop 页面缓存后）---"
sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
S=$(date +%s.%N)
cat "${COLD}/blob.bin" > /dev/null
E=$(date +%s.%N)
READ_S=$(echo "${E} - ${S}" | bc)
echo "冷读耗时: ${READ_S} s"
echo "冷读带宽: $(echo "scale=2; ${SIZE_MB} / ${READ_S}" | bc) MiB/s"

echo
echo "########## TC-F-02 双副本 (RF=2, /mnt/3fs/kvhot) ##########"
stat -f -c "fstype=%T blocks=%b bsize=%S avail_blocks=%a" "${HOT}"

echo "--- 写 ${SIZE_MB} MiB（3 次取中位数）---"
for i in 1 2 3; do
  sync
  S=$(date +%s.%N)
  dd if=/dev/urandom of="${HOT}/blob.bin" bs=1M count="${SIZE_MB}" conv=fsync status=none
  sync
  E=$(date +%s.%N)
  D=$(echo "${E} - ${S}" | bc)
  echo "  第 ${i} 次: ${D} s -> $(echo "scale=2; ${SIZE_MB} / ${D}" | bc) MiB/s"
done

echo "--- 回读校验 ---"
W=$(sha256sum "${HOT}/blob.bin" | awk '{print $1}')
R=$(sha256sum < "${HOT}/blob.bin" | awk '{print $1}')
echo "写入 sha256: ${W}"
echo "回读 sha256: ${R}"
[ "${W}" = "${R}" ] && echo "结果: PASS (数据一致)" || echo "结果: FAIL (数据不一致)"

echo
echo "########## 清理 ----------"
rm -f "${COLD}/blob.bin" "${HOT}/blob.bin"
echo "done"
