# OPIC 3FS 源码基线

本仓库是 OPIC 环境 3FS 的源码基线：在上游 deepseek-ai/3FS 的基础上，移植容器化
fork 的两个 K8s 适配补丁，并固定 openEuler 24.03-LTS-SP1 + clang 17 的编译兼容性。

## 1. 来源

| 来源 | 版本 | 用途 |
|---|---|---|
| `deepseek-ai/3FS` | main `1aabc71`（2026-11-08） | 基础源码；14 个 submodule 锁定上游 SHA |
| `AliyunContainerService/alibabacloud-3FS` | `ab363af` | 容器化 fork；cherry-pick 2 个 mgmtd DNS 补丁 |
| 本仓库 | `487d710` + OPIC 构建提交 | 实际编译基线，镜像 tag `oe-487d710` |

cherry-pick 的两个 commit（`git log` 中保留 `(cherry picked from ...)` 行）：

| commit | 内容 | 必要性 |
|---|---|---|
| `b69e951` *mgmtd address name resolve* | 新增 `net::NamedAddress`，允许 `RDMA://<dns-name>:port` 配置 | chart 用 headless Service 名 `RDMA://mgmtd-3fs:8000` 引导；上游 `net::Address` 只接受数字 IPv4，否则 `invalid address: {}` FATAL |
| `24711e6` *mgmtd_client: updating server IP* | 探测/路由刷新时重新解析 DNS | mgmtd Pod 全部换 IP 后客户端自愈 |

## 2. 构建环境

- OS：openEuler 24.03-LTS-SP1
- 编译器：clang / clang++ **17.0.6**，lld
- 构建：cmake 3.27.9 + ninja，`-DCMAKE_BUILD_TYPE=RelWithDebInfo`
- Rust：1.86.0（rsproxy 镜像）
- 系统依赖：FDB client 7.1.61（官方 deb 解包）、libfuse 3.16.2（meson 源码安装）
- 运行依赖：boost / glog / gflags / double-conversion / libevent / snappy / lz4 / zstd /
  libaio / openssl / numactl / **libibverbs** / **jemalloc** / gperftools / libunwind / libatomic

可复现的 builder 镜像与打包流水线见 Project-Opic 仓库 `opic-k8s/3fs/scripts/`
（`3fs-builder-oe.Dockerfile`、`build-3fs-oe-images.sh`、`oe-pack/`）。

## 3. 编译

```bash
git clone --recursive https://github.com/Project-Opic/opic-3fs.git
cd opic-3fs
git submodule update --init --recursive     # 14 个 submodule

./patches/apply.sh                          # 上游补丁：folly / rocksdb（幂等）

cmake -S . -B build \
  -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DSHUFFLE_METHOD=g++11                    # 上游必填

cmake --build build --parallel 4 \
  --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main
```

产物：`build/bin/{mgmtd_main,meta_main,storage_main,admin_cli,hf3fs_fuse_main}`。

Rust crate（`chunk_engine` / `trash_cleaner`）由 cmake `AddCrate` 自动触发，无需手动
`cargo build`；首次全量构建在 4C/15G 上约 70–90 分钟。

## 4. 本仓库相对上游的构建兼容改动

`CMakeLists.txt` 一处提交（clang 17 必需）：

1. 删除 `-fcoroutines-ts` —— clang 17 已移除该选项（C++20 协程默认开启），
   保留会让 folly 的 `try_compile` 全部失败；也不能替换为 `-fcoroutines`
   （触发 `-Werror,-Wunused-command-line-argument`）。
2. 顶层编译选项改为 `-Wall -Wextra`（去掉 `-Werror` 与 `-Wpedantic`，避免 clang 17 新告警直接中断编译）。

`third_party/rocksdb` 自身的 `-Werror` 由 `patches/apply.sh` 之外的构建脚本处理
（openEuler 流水线中 sed 删除），如手工编译遇
`lru_cache.cc: variable 'count' set but not used`，需同样处理。

## 5. 版本与镜像对应

| 项 | 值 |
|---|---|
| 镜像 tag | `oe-487d710` |
| 仓库 tag | `oe-487d710` |
| `list-nodes` ReleaseVersion | `250228-dev-1-999999-487d710d` |

`250228-dev-1-999999-` 前缀来自上游 `cmake/GitVersion.cmake` 在无 git tag 时的回落常量
（`BUILD_TAG=250228`、`SEQ=1`、`PIPELINE=999999`），**不是版本号**；验收只看尾缀
`487d710d`。

## 6. 部署与文档

容器化部署资产与全部文档都在本仓库内，不再依赖外部仓库：

- [`docs/opic-k8s/README.md`](docs/opic-k8s/README.md) —— 文档索引（版本对应、资产清单）
- [`docs/opic-k8s/3fs-lifecycle-handbook.md`](docs/opic-k8s/3fs-lifecycle-handbook.md) / `.html` —— 环境、方案、编译、镜像、部署、验收、运维、22 条踩坑
- [`docs/opic-k8s/3fs-deployment-guide.md`](docs/opic-k8s/3fs-deployment-guide.md) / `.html` —— 部署指南
- [`deploy/opic-k8s/`](deploy/opic-k8s) —— Helm chart、manifests（FDB operator / local-path）、openEuler 编译与打包脚本
