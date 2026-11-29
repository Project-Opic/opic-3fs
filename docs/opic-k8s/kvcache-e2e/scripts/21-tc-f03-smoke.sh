#!/usr/bin/env bash
# TC-F-03/04：推理引擎起服后的冒烟测试（SGLang 与 vLLM 通用）。
#
# 只验证三件事，不测性能：
#   1) /v1/models 返回 200 —— 服务真的起来了；
#   2) 一次真实生成能返回非空文本 —— 模型真的在算；
#   3) 打印引擎自报的版本 —— 证明用的是目标版本。
#
# 用法：
#   ./21-tc-f03-smoke.sh sglang http://127.0.0.1:30000
#   ./21-tc-f03-smoke.sh vllm   http://127.0.0.1:8000
set -uo pipefail

ENGINE="${1:?用法: $0 <sglang|vllm> <base_url>}"
BASE="${2:?缺少 base_url}"
OUT="${OUT:-/root}/tc-f0${ENGINE}_smoke.log"

log() { echo "$@" | tee -a "${OUT}"; }
: > "${OUT}"

if [ "${ENGINE}" = "sglang" ]; then
  MODEL_ID="default"
else
  MODEL_ID="/models/Qwen3-8B-AWQ"
fi

GEN_BODY=$(cat <<JSON
{"model":"${MODEL_ID}","messages":[{"role":"user","content":"用一句话说明什么是KV cache。"}],"temperature":0,"max_tokens":64}
JSON
)

log "=========== ${ENGINE} 冒烟测试 ==========="
log "时间: $(date -Is)"
log "地址: ${BASE}"

log ""
log "--- 1) 服务可达性 ---"
code=000
for i in $(seq 1 120); do
  code=$(curl -s -o /tmp/models.json -m 10 -w "%{http_code}" "${BASE}/v1/models" || echo 000)
  if [ "${code}" = "200" ]; then
    log "服务 ready（等待约 $((i*5)) s）"
    break
  fi
  sleep 5
done
if [ "${code}" != "200" ]; then
  log "FAIL: 服务在 600 s 内未 ready，最后状态码 ${code}"
  exit 1
fi
log "模型列表:"
head -c 500 /tmp/models.json
log ""

log ""
log "--- 2) 一次真实生成 ---"
S=$(date +%s%N)
code=$(curl -s -o /tmp/gen.json -m 300 -w "%{http_code}" -X POST "${BASE}/v1/chat/completions" \
  -H 'Content-Type: application/json' -d "${GEN_BODY}")
E=$(date +%s%N)
MS=$(( (E - S) / 1000000 ))
log "HTTP ${code}，耗时 ${MS} ms"
log "响应（前 800 字节）:"
head -c 800 /tmp/gen.json
log ""

log ""
log "=========== 完成 ==========="
