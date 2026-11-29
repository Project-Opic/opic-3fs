#!/usr/bin/env bash
# 构建 KV-Cache 卸载测试镜像。
#
# 底座选型说明（关键，不要随意更换）：
#   底座 = registry.opic-dev.ccoe.vip:18700/opic/3fs-bench-t2:v0.9
#   它已经是 openEuler 24.03 + glibc 2.38 + torch 2.15.0+cpu + hf3fs_fuse(usrbio)
#   + libhf3fs_api_shared.so，正好满足 USRBIO 的全部硬前提：
#     - glibc ≥ 2.38（libhf3fs_api_shared.so 加载条件）
#     - hf3fs_fuse.io 可 import（HiCache hf3fs 后端依赖）
#     - Python 3.11 + 开发头文件（LMCache 的 C++ 扩展需要）
#   不用 lmsysorg/sglang:xeon 作为底座的原因：该镜像 ~2.1 GB，Docker Hub 大层
#   在本网络下反复 unexpected EOF；而本地集群已有上述底座，构建完全离线可控。
#
# 产物：registry.opic-dev.ccoe.vip:18700/opic/kvcache-e2e:<TAG>
set -euo pipefail

BASE="registry.opic-dev.ccoe.vip:18700/opic/3fs-bench-t2:v0.9"
REG="registry.opic-dev.ccoe.vip:18700/opic"
TAG="${1:-v0.1}"
PROXY="${PROXY:-http://10.26.8.196:13228}"

WORK="$(cd "$(dirname "$0")/.." && pwd)"
cd "${WORK}"

cat > Dockerfile <<'DOCKER'
ARG BASE
FROM ${BASE}

# ---- 3FS usrbio 头文件（LMCache 的 hf3fs 扩展编译需要）----
# 运行时库 libhf3fs_api_shared.so 底座已有；这里补 C++ 头文件。
COPY include/hf3fs_usrbio.h /usr/local/include/hf3fs_usrbio.h
COPY include/hf3fs.h        /usr/local/include/hf3fs.h
COPY include/hf3fs_expected.h /usr/local/include/hf3fs_expected.h

# vLLM 依赖筛选脚本（剔除 CUDA 专属包，见该脚本头部说明）
COPY scripts/filter-vllm-deps.py /usr/local/bin/filter-vllm-deps.py
RUN chmod +x /usr/local/bin/filter-vllm-deps.py

ENV LD_LIBRARY_PATH=/usr/local/lib:/usr/lib64:${LD_LIBRARY_PATH}

# ---- 补一个新版 libstdc++ ----
#
# 现象：`import vllm` 时报
#   /usr/lib64/libstdc++.so.6: version `CXXABI_1.3.15' not found
#       (required by .../vllm/_C.abi3.so)
# 原因：底座是 openEuler 24.03 + GCC 12，系统 libstdc++ 只导出到 CXXABI_1.3.13；
#       而 vLLM 官方 wheel 在 GCC 13+ 环境编译，需要 CXXABI_1.3.15。
# 解决：从 conda-forge 的 libstdcxx 16.2.0 取一份新版（约 23 MB），
#       放到 /opt/gcc16/lib 并前置到 LD_LIBRARY_PATH。**不改系统库**，
#       以免影响 3FS 客户端等已链接系统 libstdc++ 的组件。
#
# 说明：extract-gcc16.sh 已在宿主机把 .conda（zip+zstd）解开，
#       libstdc++.so.6.0.36 直接 COPY，避免在镜像里依赖 zstd 工具。
COPY gcc16lib/libstdc++.so.6.0.36 /opt/gcc16/lib/
RUN set -eux; \
    ln -sf /opt/gcc16/lib/libstdc++.so.6.0.36 /opt/gcc16/lib/libstdc++.so.6; \
    ln -sf /opt/gcc16/lib/libstdc++.so.6.0.36 /opt/gcc16/lib/libstdc++.so; \
    ls -la /opt/gcc16/lib
ENV LD_LIBRARY_PATH=/opt/gcc16/lib:/usr/local/lib:/usr/lib64:${LD_LIBRARY_PATH}

# ---- 系统依赖 ----
# 底座已自带：gcc / g++ / make / pip3 / python3-devel(Python.h) / libhf3fs_api_shared.so
# 只补缺失项，避免拉起 156 个无关 rpm（openeuler 源在本网络很慢）。
# abseil 是 LMCache hf3fs 连接器的硬依赖（sharded_flat_hash_map / flat_hash_map）。
RUN dnf -y install --setopt=install_weak_deps=False \
      cmake git abseil-cpp-devel \
      numactl-devel \
      openssl \
    && dnf clean all

# 为什么需要这几项（都是实测缺了才补的）：
#   numactl-devel —— sgl_kernel（SGLang CPU 内核）的 CMake 强制要求 libnuma
#   openssl       —— torch._inductor 编译期会调用 openssl 命令，
#                    缺了会报 InductorError: FileNotFoundError: 'openssl'
#                    （vLLM 的 warmup/profile_run 会触发 inductor 编译）

# ---- Python 依赖 ----
#
# 两个大轮子（torch 196 MB / vLLM 164 MB）由 scripts/31-fetch-wheels.sh 在宿主机
# 用 curl -C - 断点续传下好，再 COPY 进来。原因见该脚本头部注释：
# 直接 pip install 在本网络下会被截断并触发哈希校验失败，且失败层不保留数据。
COPY wheels/ /tmp/wheels/

# vLLM 的 wheel 文件名带 manylinux_2_39 标签（其构建机是 Ubuntu 24.04 / glibc 2.39），
# 本底座是 openEuler 24.03 / glibc 2.38，pip 会按标签判定「不支持本平台」而拒绝安装。
#
# 实测该 wheel 内全部 .so 的最高符号需求仅为 GLIBC_2.34（低于本机 2.38），
# 二进制层面完全兼容 —— 只是文件名标签不匹配。因此：
#   1) 把文件名标签改写为 manylinux_2_28（本机支持的标签），让 pip 正常处理依赖；
#   2) 安装后用 ldd 逐个校验 .so 的动态链接，凡有 not found 立即构建失败。
# 这样既绕过了标签检查，又用真实链接校验兜住了安全性。
# vLLM CPU wheel 的依赖必须按「只看 CPU」安装。
# 坑：直接 pip install vllm-*.whl 时，pip 不区分 CPU/GPU，会把
#     nvidia-cudnn-cu13 / cuda-toolkit 等数 GB 的 CUDA 包一起拖进来
#     （实测镜像因此膨胀到 7.86 GB 且仍在下载）。CPU 版完全不需要它们。
# 做法：先用 --no-deps 装本体，再从 wheel 的 METADATA 里筛出非 CUDA 依赖单独装。
RUN set -eux; \
    cd /tmp/wheels; \
    for f in vllm-*manylinux_2_39*.whl; do mv "$f" "${f/manylinux_2_39/manylinux_2_28}"; done; \
    pip3 install --no-cache-dir torch-*.whl; \
    pip3 install --no-cache-dir triton-*.whl; \
    pip3 install --no-cache-dir --no-deps vllm-*.whl; \
    python3 /usr/local/bin/filter-vllm-deps.py "/tmp/wheels/vllm-*manylinux_2_28*.whl" > /tmp/deps.txt; \
    head -60 /tmp/deps.txt; \
    pip3 install --no-cache-dir -r /tmp/deps.txt; \
    cd /; rm -rf /tmp/wheels /tmp/deps.txt; \
    echo "== ldd 校验（必须无 not found）=="; \
    for so in $(find /usr/local/lib/python3.11/site-packages/vllm -name "*.so"); do \
      if ldd "$so" | grep -q "not found"; then echo "MISSING DEPS: $so"; ldd "$so"; exit 1; fi; \
    done; \
    echo "ldd 校验通过"

# torchvision / torchaudio 必须与 CPU 版 torch 的 ABI 一致。
#
# 现象：import sglang 时报 `RuntimeError: operator torchvision::nms does not exist`
# 原因：从 PyPI 装到的 torchvision 是 CUDA 构建（配套 nvidia 版 torch），
#       与我们装的 torch 2.14.0+cpu ABI 不一致，其 C++ 算子（nms 等）未注册。
# 解决：改从 PyTorch 官方的 CPU 索引装配套版本。
RUN pip3 install --no-cache-dir --timeout 180 --retries 10 \
      --index-url https://download.pytorch.org/whl/cpu \
      --force-reinstall --no-deps \
      "torchvision==0.29.0" "torchaudio==2.11.0" \
    && python3 -c "import torch, torchvision; print('torch', torch.__version__, '| torchvision', torchvision.__version__)"

# LMCache 0.5.9rc1（18 MB，走 PyPI 即可）
ARG LMCACHE_VERSION=0.5.9rc1
RUN pip3 install --no-cache-dir --timeout 120 --retries 10 "lmcache==${LMCACHE_VERSION}" \
    && python3 -c "import lmcache; print('lmcache', lmcache.__version__)"

# ---- SGLang 0.5.23（CPU）----
#
# 官方 CPU 包名 sglang-cpu，不发布到 PyPI，需从源码按 pyproject_cpu.toml 安装。
# 注意：pip install 会把 pyproject_cpu.toml 的**全部**依赖装上（含 datasets、
# modelscope、IPython 等训练/工具依赖），这会显著增大镜像；但这些都是官方
# CPU 配方的一部分，去掉会导致运行期缺模块，故保留。
#
# 该步骤设计为「可失败」：SGLang 若因网络或编译问题装不上，vLLM 路径仍可
# 单独完成 KV-cache 卸载验证。是否成功会在下方校验步骤里明确打印，
# 报告里也据此如实标注（绝不把装失败写成成功）。
ARG SGLANG_VERSION=0.5.23
RUN set -eux; \
    if git clone --depth 1 --branch "v${SGLANG_VERSION}" \
         https://github.com/sgl-project/sglang.git /opt/sglang-src; then \
      cd /opt/sglang-src/python; \
      cp pyproject_cpu.toml pyproject.toml; \
      pip3 install --no-cache-dir . || echo FAILED > /opt/SGLANG_FAILED; \
    else \
      echo CLONE_FAILED > /opt/SGLANG_FAILED; \
    fi; \
    if [ -f /opt/SGLANG_FAILED ]; then \
      echo "!!! SGLang 安装未完成：$(cat /opt/SGLANG_FAILED)"; \
    else \
      python3 -c "import sglang; print('sglang OK', sglang.__version__)" || echo IMPORT_FAILED >> /opt/SGLANG_FAILED; \
    fi

# 说明：AOT 内核（python/sglang/kernels/aot）本次**未编译**。
# 原因是它的构建依赖会重新下载 torch==2.14.0（196 MB）并现场编译，
# 在 4 vCPU / 剩余磁盘 14 GB 的条件下代价过高且无必要 ——
# 该内核是 CPU 上的性能优化项，不影响功能正确性。
# 报告 §7 会明确标注「AOT 未启用」，不把它写成已启用。

# ---- 修正 SGLang 与 vLLM/LMCache 的版本冲突 ----
#
# 实测冲突（sglang 的 pyproject_cpu.toml 会覆盖若干全局版本）：
#   lmcache  0.5.9rc1 需要 protobuf<7,>=6.31.1   而 sglang 装了 7.36.2
#   vllm     0.34.0 需要 openai>=2.25.0          而 sglang 装了 2.6.1
#   vllm     0.34.0 需要 xgrammar==0.2.8         而 sglang 装了 0.2.7
#   vllm     0.34.0 需要 torchcodec>=0.14        而 sglang 装了 0.12.0
#   vllm     0.34.0 需要 opentelemetry-*>=1.45.1 而实际是 1.40.0
# 按「以 vLLM 的硬性要求为准」回钉，因为 KV-cache 主链路走 vLLM+LMCache。
RUN pip3 install --no-cache-dir --no-deps \
      "openai>=2.25.0" \
      "xgrammar==0.2.8" \
      "opentelemetry-api>=1.45.1" \
      "opentelemetry-sdk>=1.45.1" \
      "opentelemetry-exporter-otlp>=1.45.1" \
      "protobuf>=6.31.1,<7" \
    || echo "PINDOWN_PARTIAL" > /opt/PINDOWN_PARTIAL

# 注意 torchcodec 被**刻意排除**在上面的钉版本列表之外。
# 原因：torchcodec>=0.14 的 wheel 是 CUDA 构建，运行期依赖
# libcudart.so.13 / libnvrtc.so.13，在纯 CPU 环境加载即失败，并连带把
# `import torchvision` → `import sglang` 整条链路打断。
# torchcodec 只用于视频解码，文本推理（本测试的全部场景）不需要它，
# 因此保留 sglang 自带的较低版本（0.12.0），换取 import 链路可用。

ENV SGLANG_USE_CPU_ENGINE=1
ENV PATH=/usr/local/bin:${PATH}

# ---- 校验产物 ----
RUN python3 - <<'PY'
import importlib
print("==== 组件版本校验 ====")
for m in ("torch", "vllm", "lmcache", "sglang"):
    try:
        mod = importlib.import_module(m)
        print(f"  {m}: {getattr(mod, '__version__', '?')}")
    except Exception as e:
        print(f"  {m}: IMPORT_FAILED {e!r}")
try:
    from hf3fs_fuse.io import make_ioring  # noqa: F401
    print("  hf3fs_fuse.io: OK")
except Exception as e:
    print(f"  hf3fs_fuse.io: FAILED {e!r}")
PY
DOCKER

echo "=== 准备 include/ ==="
# 3FS 的 usrbio 头文件直接复用本仓库源码，不重复入库。
# 默认从仓库的 src/lib/api 取；可用 SRC 环境变量指向别处。
mkdir -p include
SRC="${SRC:-$(cd "$(dirname "$0")/../../../../" && pwd)/src/lib/api}"
if [ ! -f "${SRC}/hf3fs_usrbio.h" ]; then
  echo "找不到 3FS 头文件：${SRC}/hf3fs_usrbio.h"
  echo "请用 SRC=/path/to/3fs/src/lib/api 指定"
  exit 1
fi
cp "${SRC}/hf3fs_usrbio.h" "${SRC}/hf3fs.h" "${SRC}/hf3fs_expected.h" include/
ls -la include

echo "=== 检查 wheels/（由 31-fetch-wheels.sh 准备）==="
if ! ls wheels/torch-*.whl >/dev/null 2>&1; then
  echo "缺少 wheels/torch-*.whl —— 请先运行 ./scripts/31-fetch-wheels.sh \$(pwd)/wheels"
  exit 1
fi
ls -la wheels/

echo "=== 检查 gcc16lib/libstdc++（由 32-fetch-libstdcxx.sh 准备）==="
if ! ls gcc16lib/libstdc++.so.6.* >/dev/null 2>&1; then
  echo "缺少 gcc16lib/ —— 请先运行 ./scripts/32-fetch-libstdcxx.sh \$(pwd)/gcc16lib"
  exit 1
fi
ls -la gcc16lib/

echo "=== 构建 ==="
DOCKER_BUILDKIT=0 docker build \
  --build-arg BASE="${BASE}" \
  --build-arg http_proxy="${PROXY}" \
  --build-arg https_proxy="${PROXY}" \
  --network host \
  -t "${REG}/kvcache-e2e:${TAG}" \
  -f Dockerfile .

echo "=== 推送 ==="
docker push "${REG}/kvcache-e2e:${TAG}"
