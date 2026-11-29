#!/usr/bin/env bash
# 从 ModelScope 直接下载 Qwen3-8B-AWQ（INT4）权重到本地数据盘。
#
# 为什么不用官方 BF16 的 Qwen3-8B：
#   本集群三个节点均为 15.4 GiB 内存，且 3FS 的 storage/meta/fuse 常驻占去
#   约 5–5.8 GiB，实际可用仅 2.6–6.3 GiB。Qwen3-8B 的 BF16 权重为 16.4 GiB，
#   物理上无法装入任一节点。AWQ(INT4) 权重约 6.1 GB，才落在可行区间内。
#   报告中必须把这一点作为「环境约束」显式声明，不能当作默认选择。
#
# 用法：./01-download-model.sh <目标目录>
set -euo pipefail

DEST="${1:?用法: $0 <目标目录>}"
MODEL="Qwen/Qwen3-8B-AWQ"
BASE="https://modelscope.cn/models/${MODEL}/resolve/master"
API="https://modelscope.cn/api/v1/models/${MODEL}/repo/files?Revision=master"

mkdir -p "${DEST}"
cd "${DEST}"

# 先用 API 取文件清单（含大小），避免遗漏分片
curl -fsSL "${API}" | python3 -c '
import sys, json
d = json.load(sys.stdin)
for f in d["Data"]["Files"]:
    print(f["Path"], f["Size"])
' > files.txt

echo "=== 待下载文件 ==="
cat files.txt

while read -r path size; do
  case "${path}" in
    *.safetensors|*.json|*.txt|*.model|*.py) ;;
    *) continue ;;
  esac
  if [ -f "${path}" ] && [ "$(stat -c%s "${path}")" = "${size}" ]; then
    echo "[skip] ${path} (已完整)"
    continue
  fi
  echo "[get ] ${path} (${size} bytes)"
  curl -fL --retry 5 --retry-delay 3 -C - -o "${path}.part" "${BASE}/${path}"
  mv "${path}.part" "${path}"
done < files.txt

echo "=== 校验 ==="
while read -r path size; do
  [ -f "${path}" ] || continue
  actual=$(stat -c%s "${path}")
  if [ "${actual}" = "${size}" ]; then
    echo "OK   ${path} ${actual}"
  else
    echo "FAIL ${path} 期望 ${size} 实际 ${actual}"
  fi
done < files.txt
