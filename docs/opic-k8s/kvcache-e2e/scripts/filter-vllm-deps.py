#!/usr/bin/env python3
"""从 vLLM CPU wheel 的 METADATA 里筛出「CPU 环境真正需要」的依赖。

为什么需要这个脚本：
    直接 pip install vllm-0.34.0+cpu-*.whl 时，pip 只读 Requires-Dist，
    不区分 CPU/GPU 构建，会把 nvidia-cudnn-cu13 / cuda-toolkit 等
    数 GB 的 CUDA 包一并装上。实测镜像因此膨胀到 7.86 GB 仍在下载。
    CPU 版推理完全不需要这些，必须显式剔除。

用法：
    python3 filter-vllm-deps.py /path/to/vllm-*.whl > deps.txt
"""
import glob
import re
import sys
import zipfile

# 这些要么由本镜像单独安装（torch/triton），要么是 CUDA 专属，一律跳过
SKIP_PATTERN = re.compile(
    r"^(nvidia|cuda|triton|torch|torchvision|torchaudio|torchcodec)", re.IGNORECASE
)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: filter-vllm-deps.py <wheel路径>", file=sys.stderr)
        return 2

    paths = glob.glob(sys.argv[1])
    if not paths:
        print(f"找不到 wheel: {sys.argv[1]}", file=sys.stderr)
        return 1

    with zipfile.ZipFile(paths[0]) as zf:
        metas = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
        if not metas:
            print("wheel 内没有 METADATA", file=sys.stderr)
            return 1
        text = zf.read(metas[0]).decode("utf-8", "replace")

    for line in text.splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        req = line.split(":", 1)[1].strip()
        # 可选依赖（extras）不装
        if "; extra ==" in req:
            continue
        # 带环境标记的，保留原始标记交给 pip 判断
        name = re.split(r"[<>=!\[ ;]", req, 1)[0].strip()
        if SKIP_PATTERN.match(name):
            continue
        print(req)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
