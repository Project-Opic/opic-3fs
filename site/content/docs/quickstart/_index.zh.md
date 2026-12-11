---
title: 快速开始
linkTitle: 快速开始
weight: 2
description: >-
  子模块、补丁、编译、镜像与最小部署。
---

## 前置条件

| 工具 / 资源 | 版本 | 用途 |
|---|---|---|
| OS | openEuler 24.03-LTS-SP1 | 与生产基线一致 |
| clang / clang++ | 17.0.6 | 编译器 |
| cmake + ninja | 3.27.9 | 构建 |
| Rust | 1.86.0 | 部分组件 |
| FoundationDB client | 7.1.61 | 元数据依赖 |
| libfuse | 3.16.2 | FUSE 客户端 |
| K8s + Helm | 1.28+ / 3.x | 部署（或使用预构建镜像） |

## 首次启动

### 1. 克隆与子模块

```bash
git clone --recursive https://github.com/Project-Opic/opic-3fs.git
cd opic-3fs
git submodule update --init --recursive   # 14 个 submodule
./patches/apply.sh                        # folly / rocksdb 补丁（幂等）
```
### 2. 编译核心二进制

```bash
cmake -S . -B build \
  -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DSHUFFLE_METHOD=g++11
cmake --build build --parallel 4 \
  --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main
```
### 3. 构建镜像（可选）

```bash
# 使用仓库提供的 builder 与打包流水线
bash deploy/opic-k8s/scripts/build-3fs-oe-images.sh
# 产出 tag 形如 oe-487d710
```
### 4. 部署 FDB 与 3FS

```bash
kubectl apply -f deploy/opic-k8s/manifests/fdb-operator.yaml
kubectl apply -f deploy/opic-k8s/manifests/local-path-provisioner.yaml
helm upgrade --install 3fs deploy/opic-k8s/chart -n 3fs --create-namespace \
  -f deploy/opic-k8s/chart/values.yaml
```
### 5. 验收

```bash
bash deploy/opic-k8s/scripts/acceptance.sh
```

验收覆盖：Pod 状态、FDB 连通、mgmtd/meta/storage 注册、FUSE 挂载、读写与
`admin_cli` 查询。

## 验证

- `kubectl -n 3fs get pods # mgmtd/meta/storage/fuse 全部 Ready`
- `kubectl -n 3fs exec admin-cli-3fs -- admin_cli cluster info`
- `bash deploy/opic-k8s/scripts/check-config-drift.py # 配置无漂移`
- `在 fuse 挂载点执行 dd/fio 读写冒烟`

## 注意

- 生产部署必须先准备 RDMA 驱动、hostNetwork/设备插件与大页内存。
- FDB 的副本数与故障域独立规划，不要与 3FS storage 混在同一批节点。
- 镜像 tag 与源码 commit 必须对应；升级前跑 `upgrade-preflight.sh`。
