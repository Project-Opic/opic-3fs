#!/usr/bin/env bash
# 取一份新版 libstdc++，解决 CXXABI_1.3.15 缺失。
#
# 背景：底座 openEuler 24.03 用 GCC 12，系统 libstdc++ 最高只到 CXXABI_1.3.13；
#       vLLM 0.34.0 的官方 wheel 在 GCC 13+ 编译，需要 CXXABI_1.3.15，
#       否则 `import vllm` 直接失败（_C.abi3.so 加载不了）。
#
# 做法：从 conda-forge 取 libstdcxx 16.2.0（约 6.4 MB 压缩），
#       解开后只取 libstdc++.so.6.0.36，放进 gcc16lib/ 供镜像 COPY。
#       .conda 是「zip 内嵌 zstd 压缩的 tar」，需要 zstandard 模块。
#
# 用法：./32-fetch-libstdcxx.sh [输出目录]
set -euo pipefail

OUT="${1:-./gcc16lib}"
PROXY="${PROXY:-http://10.26.8.196:13228}"
PKG="libstdcxx-16.2.0-h934c35e_4.conda"
URL="https://conda.anaconda.org/conda-forge/linux-64/${PKG}"

mkdir -p "${OUT}"
cd "${OUT}"

if [ ! -f "${PKG}" ]; then
  echo "[get ] ${PKG}"
  http_proxy="${PROXY}" https_proxy="${PROXY}" \
    curl -fL --retry 5 --retry-delay 3 -C - -o "${PKG}" "${URL}"
fi

echo "[info] 解包 ${PKG}（zip → zstd tar）"
python3 - <<PY
import io, os, sys, tarfile, zipfile

try:
    import zstandard
except ImportError:
    sys.exit("需要 zstandard 模块：pip install zstandard")

pkg = "${PKG}"
with zipfile.ZipFile(pkg) as zf:
    inner = [n for n in zf.namelist() if n.endswith(".tar.zst") and n.startswith("pkg-")]
    if not inner:
        sys.exit("包内找不到 pkg-*.tar.zst")
    raw = zf.read(inner[0])

data = zstandard.ZstdDecompressor().decompress(raw, max_output_size=512 * 1024 * 1024)
tf = tarfile.open(fileobj=io.BytesIO(data))

want = [n for n in tf.getnames() if os.path.basename(n).startswith("libstdc++.so.6.")]
if not want:
    sys.exit("包内找不到 libstdc++.so.6.*")

for n in want:
    src = tf.extractfile(n)
    if src is None:
        continue
    dst = os.path.basename(n)
    with open(dst, "wb") as f:
        f.write(src.read())
    print("[ok  ]", dst, os.path.getsize(dst), "bytes")
PY

echo "=== 校验 CXXABI 版本 ==="
SO=$(ls libstdc++.so.6.* | head -1)
strings "${SO}" | grep -E "^CXXABI_1\.3\.[0-9]+$" | sort -uV | tail -3

echo "=== 结果 ==="
ls -la "${OUT}"
