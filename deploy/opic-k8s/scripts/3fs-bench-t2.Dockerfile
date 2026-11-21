# T2 矩阵专用镜像：在 3fs-bench 基础上加 torch(CPU) 与 cpp_extension 编译链。
#
# 为什么单独一层：torch CPU wheel 约 200MB，只有跑 T2b/T2 矩阵才需要，
# 不要把 T1 压测镜像也撑大（T1 只用 fio）。
#
# 构建（在 157）：
#   docker build -f 3fs-bench-t2.Dockerfile \
#     --build-arg BASE=registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9 \
#     -t registry.opic-dev.ccoe.vip:18700/opic/3fs-bench-t2:v0.9 .
FROM ${BASE:-registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9}

# hf3fs_utils.cpp 的 JIT 编译需要 Python.h + ninja + C++ 编译器
RUN dnf install -y python3-devel ninja-build gcc-c++ python3-pip >/dev/null 2>&1 \
 && python3 -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch >/dev/null 2>&1 \
 && python3 -m pip install --no-cache-dir ninja >/dev/null 2>&1 \
 && python3 -c "import torch; print('torch', torch.__version__)"

ENV TORCH_EXTENSIONS_DIR=/opt/torchext
RUN mkdir -p /opt/torchext
