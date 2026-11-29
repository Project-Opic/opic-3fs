#!/usr/bin/env bash
# 在宿主机上把大 wheel 下载到本地（支持断点续传 + 循环重试），再 COPY 进镜像。
#
# 为什么不在 Dockerfile 里直接 pip install：
#   本网络到 download.pytorch.org / github releases 的速率约 480–560 kB/s，
#   单个 torch 轮子 196 MB 需 6–7 分钟，中途极易被截断。一旦截断，
#   pip 会报 "THESE PACKAGES DO NOT MATCH THE HASHES" 并让整层构建失败，
#   而 Docker 层失败不会保留已下载的数据，等于每次从零开始。
#   改为「宿主机 curl -C - 续传 → COPY 进镜像」，中断可续，成本可控。
#
# 用法：./31-fetch-wheels.sh [目标目录]
set -uo pipefail

DEST="${1:-/root/wheels}"
mkdir -p "${DEST}"
cd "${DEST}"

PROXY="${PROXY:-http://10.26.8.196:13228}"
export http_proxy="${PROXY}" https_proxy="${PROXY}"

TORCH_WHL="torch-2.14.0+cpu-cp311-cp311-manylinux_2_28_x86_64.whl"
TORCH_URL="https://download.pytorch.org/whl/cpu/torch-2.14.0%2Bcpu-cp311-cp311-manylinux_2_28_x86_64.whl"

VLLM_WHL="vllm-0.34.0+cpu-cp38-abi3-manylinux_2_39_x86_64.whl"
VLLM_URL="https://github.com/vllm-project/vllm/releases/download/v0.34.0/vllm-0.34.0%2Bcpu-cp38-abi3-manylinux_2_39_x86_64.whl"

# vLLM 0.34.0+cpu 会强制拉 triton-cpu 3.8.0（268 MB），同样容易断流
TRITON_WHL="triton-3.8.0+cpu-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
TRITON_URL="https://github.com/triton-lang/triton-cpu/releases/download/v3.8.0/triton-3.8.0%2Bcpu-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"

fetch() {  # $1=url $2=输出文件名 $3=期望字节数（0=不校验）
  local url="$1" out="$2" want="${3:-0}"
  local tries=0
  while :; do
    local have=0
    [ -f "${out}" ] && have=$(stat -c%s "${out}")
    if [ "${want}" -gt 0 ] && [ "${have}" -eq "${want}" ]; then
      echo "[ok  ] ${out} (${have} bytes) 已完整"; return 0
    fi
    tries=$((tries + 1))
    if [ "${tries}" -gt 40 ]; then
      echo "[fail] ${out} 重试超过 40 次，放弃"; return 1
    fi
    echo "[get ] ${out} 已有 ${have} bytes，第 ${tries} 次尝试..."
    # -C - 断点续传；--retry 只对连接级错误生效，外层再兜一层
    curl -fL -C - --retry 3 --retry-delay 2 --connect-timeout 30 \
         --max-time 1800 -o "${out}" "${url}" || true
    have=$(stat -c%s "${out}" 2>/dev/null || echo 0)
    if [ "${want}" -gt 0 ] && [ "${have}" -ge "${want}" ]; then
      echo "[ok  ] ${out} (${have}/${want})"; return 0
    fi
    sleep 2
  done
}

echo "=== 下载 torch（196 MB）==="
fetch "${TORCH_URL}" "${TORCH_WHL}" 196227330 || true

echo "=== 下载 vLLM（239 MB）==="
fetch "${VLLM_URL}" "${VLLM_WHL}" 163849325 || true

echo "=== 下载 triton-cpu（268 MB）==="
fetch "${TRITON_URL}" "${TRITON_WHL}" 268170335 || true

echo "=== 下载 vLLM 其余依赖（PyPI，小包）==="
# 只下载、不安装：把依赖解析结果固化下来，镜像内可完全离线安装。
pip3 download -d "${DEST}/deps" --only-binary=:all: \
    --no-deps vllm==0.34.0 2>/dev/null || true

echo "=== 结果 ==="
ls -la "${DEST}"/*.whl 2>/dev/null
for f in "${DEST}"/*.whl; do
  [ -f "$f" ] || continue
  echo "$(basename "$f"): $(stat -c%s "$f") bytes"
done
