# 架构决策记录（OPIC 3FS 发行版）

记录"引入/不引入上游资产"的取舍，避免重复讨论。每条给出结论、证据与重评条件。

---

## D1 · 不融合 Aliyun fork 的 `super/` 统一构建

**结论**：不引入 `super/`（CMake ExternalProject 统一构建 zstd / liburing / rocksdb / leveldb /
arrow / fmt / folly / libfuse / mimalloc / jemalloc + 3FS 本体）。构建入口保持
`deploy/opic-k8s/scripts/build-3fs-oe-images.sh`。

**证据**

| 原因 | 事实 |
|---|---|
| 目标环境不同 | `super/build.sh` 硬编码 `CC=clang-14` / `CXX=clang++-14` / `CFLAGS=-msse4.2 -mavx2 -O3`，面向 Ubuntu 22.04；本发行版是 openEuler 24.03-LTS-SP1 + clang 17.0.6 |
| 依赖已不存在 | `super/CMakeLists.txt` 引用 `third_party/arrow`、`third_party/libfuse` 两个子模块，上游 2026-11 树已删除：arrow 改由 `cmake/ApacheArrow.cmake` 以固定 SHA `b7d2f7f` 走 ExternalProject 构建，libfuse 由编译镜像源码安装 3.16.2。直接搬会 configure 阶段即失败 |
| 功能重复 | fmt / zstd / liburing / rocksdb / leveldb / folly / mimalloc 上游 `CMakeLists.txt` 已 `add_subdirectory(EXCLUDE_FROM_ALL)`，jemalloc 走 `cmake/Jemalloc.cmake`；`super/` 再包一层等于同一依赖编两遍 |
| 绕过补丁链 | `patches/apply.sh`（folly / rocksdb）与 clang 17 的两处 sed 补丁作用于源码树；`super/` 用独立 build tree，补丁与 `-Werror` 处理会错位 |
| 可移植性倒退 | 全局 `-mavx2 -O3` 让产物绑定 CPU 指令集；运行镜像依赖 dnf 包 + 固定基座 tag，不需要"自包含前缀" |
| 已停止维护 | fork `main` 最后 push 2025-05-20，`super/` 最后一次改动 2025-05-11；上游任何 CMake 重构都要重写 |

**已有等价能力**：依赖版本由 14 个 submodule gitlink + arrow 固定 SHA + `openeuler:24.03-lts-sp1`
基座 tag 锁定；全流程一条命令（`build-3fs-oe-images.sh all` = compile | package | push）。

**重评条件**：需要摆脱发行版依赖（glibc / boost 版本冲突）或要求多发行版产出同一份产物时，
在 `deploy/opic-k8s/deps/` 自建依赖构建层，不从 `super/` 搬运。

---

## D2 · 不融合 `aliyun/kvc-3fs-operator` 的 CRD / Operator

**结论**：不 vendor 整个仓库，也不引入 `ThreeFsCluster` / `ThreeFsChainTable` CRD。控制面保持
`fdb-kubernetes-operator v2.0.0` + 本仓库 Helm chart + `admin_cli` 脚本。

**证据**

| 原因 | 事实 |
|---|---|
| 无许可证 | 仓库 `/contents/LICENSE` 返回 404；无 license 即默认保留所有权利，代码与 CRD 不能直接复用（可参考设计，不可拷贝） |
| 仓库卫生 | `bin/controller-gen`、`bin/controller-gen-v0.16.1` 各 24 MB、`docker/fdb/*.deb` 105 MB、grafana dashboard 约 700 KB 均入库，融合即把 150 MB+ 塞进源码仓库 |
| 职责冲突 | 它自带 FDB（`spec.fdb.configureNew`）、ClickHouse、Grafana、monitor 的编排，等于替换我们已验收的 FDB operator + local-path + chart 组合，需要把 UAT rev5 状态整体重跑 |
| 平台耦合 | 镜像固定 `vcns-registry.cn-hangzhou.cr.aliyuncs.com/vcns/*:filter-0828` 需重建；节点靠 label（`threefs.aliyun.com/fdb-node` / `storage-node`）与 `/etc/hosts` 主机名解析，与本集群 Service DNS 寻址（NamedAddress）不同 |
| 环境硬编码 | `/storage/data{0..11}`、`/opt/3fs/fdb`、12 盘位、手工设 `erdma compat_mode=Y` |
| 活跃度 | stars 46，最后 push 2026-04-16，无可见 CI/测试，风险自担 |

**CRD 与我们 values 的关系**：`ThreeFsCluster` 的 `spec`（stripeSize / chainTableId / chunkSize /
mgmtd.replica / meta.replica / storage.{targetPaths,targetPerDisk,backupNodes} / fdb /
clickhouse）几乎等价于本仓库 `chart/values.yaml`（clusterID / replicas / dataPlacement），
差别在于它额外维护 day-2 状态（`status.unhealthyTargetStatus`、`upgradeInfo`）并驱动自愈。
我们缺的是 day-2 自动化，不是声明式 API。

**值得吸收（backlog，自己实现）**

1. storage 节点替换流程：备用节点 → offline 旧 target → 重建（当前手工 `admin_cli`）；
2. 分批升级：按组件记录 imageVersion 与进度（当前 helm upgrade 一把梭 + 脚本验收）；
3. 故障检测：`unhealthyTargetStatus` 式的 target 健康聚合与新 binlog 对比告警；
4. fuse sidecar 注入（mutating webhook）：仅在业务 Pod 需要按需挂载时再考虑，当前 DaemonSet 够用。

**若将来确需引入**：以独立仓库 `opic-3fs-operator` 承载（确认授权或按 Apache-2.0 重写），
CRD 作为独立 API 组，镜像与配置基线仍由本仓库提供，不放进本仓库。

> 2026-11-17 更新：已建 `Project-Opic/opic-3fs-operator`（Apache-2.0，API 组 `storage.opic.io`），
> 只做 day-2，见 D3。

---

## D3 · day-2 自动化放独立仓库 `opic-3fs-operator`

**结论**：节点替换、分批升级、target 健康聚合、fuse sidecar 注入由
`Project-Opic/opic-3fs-operator` 实现；本仓库（`opic-3fs`）只负责 **源码基线 + day-0/1 部署资产**
（chart / manifests / 构建流水线 / 验收脚本）。

**理由**

| 维度 | 放本仓库 | 独立仓库（选定） |
|---|---|---|
| 发布节奏 | operator 依赖 controller-runtime / client-go，跟随 K8s 版本（集群 v1.36，API 每半年一版）；与 3FS 上游同步节奏不同，绑在一起的话"改一行 RBAC 也要过整套 C++ 编译流水线" | 各自按需发版，tag 互不干扰 |
| 权限边界 | operator 需 cluster-scope 读 Node/Pod、并 exec 进 Pod；这份 RBAC 与"装机 / 部署"权限混在一起，审计困难 | 独立 ServiceAccount / ClusterRole，最小权限可单独评审 |
| 许可证与来源 | 本仓库继承上游 MIT，混入自研代码后许可证边界模糊 | Apache-2.0 + NOTICE，明确"API 设计参考 aliyun/kvc-3fs-operator，无代码复用" |
| 产物 | 6 个 C++ 组件镜像 + 1 个 Go operator 镜像共用一条流水线 | Go 二进制单独构建（分钟级），镜像 `opic/3fs-operator:<ver>` 独立 |
| 仓库定位 | 用户明确本仓库 = OPIC 智算底座专有存储软件 | operator 是控制面产品，单独文档与路线图 |

**契约（避免职责蔓延）**

1. operator **不创建** mgmtd/meta/storage/fuse workload，不接管 Helm；chart 仍由本仓库发布。
2. operator 只做 day-2：通过 `kubectl exec admin-cli-3fs -- admin_cli ...` 操作集群。
3. CRD 独立 API 组 `storage.opic.io/v1alpha1`，与 `threefs.aliyun.com` 无关。
4. 镜像 tag / ReleaseVersion 的对应关系仍由本仓库的 `OPIC-BUILD.md` 与 tag 定义，operator 只读。
5. 部署前提（eRDMA、hostPath 数据盘、FDB）仍写在本仓库手册；operator 不重复实现前置检查之外的自动化。

**验证记录**

- 2026-11-17（157，operator `v0.1.1`，ns `opic-system`）：`ThreeFSCluster/3fs` 报 `Ready`，
  `VERSION=250228-dev-1-999999-487d710d`、`TARGETS=96`、`CHAINS=48`，`ProbeSucceeded` /
  `NodesHealthy` / `TargetsHealthy` 三项 Condition 全 True。
- 空滚冒烟：`ThreeFSUpgrade` 目标 tag 设为当前 `oe-487d710`，返回 `Succeeded`，
  20 个 Pod 的 UID 与 4 个工作负载的 generation / partition 均未变化——只验证状态机，未触发变更。
- 镜像 `opic/3fs-operator:v0.1.1`（scratch 基础镜像，静态二进制，UID 65532）；157 到不了 `gcr.io`，
  构建方式见 operator 仓库 `docs/build.md`。

---

## D4 · 推理/训练负载用「镜像自带 fuse 客户端」接入 3FS，不给 fuse DS 开 hostIPC

**结论**：需要使用 USRBIO 的工作负载（KV-cache、训练 checkpoint 等）在**自己的镜像里内置
`hf3fs_fuse_main` + `libfuse3` + USRBIO 运行库**，容器内自挂载 3FS；**不**给 `fuse-3fs`
DaemonSet 加 `hostIPC: true`。

**背景**：USRBIO 的 iov 注册要求「发起 I/O 的进程」与「fuse daemon」共享同一个 `/dev/shm`
命名空间。集群的 `fuse-3fs` DS 没有 `hostIPC`，其 `/dev/shm` 是 Pod 私有 tmpfs，因此任何通过
hostPath（`/mnt/3fs`）或 CSI 挂载的 Pod **无法使用 USRBIO**（`symlink()` 返回 `EIO`，
fuse 侧日志为 `bad lexical cast`）。两条可行路径只能二选一。

**证据**

| 维度 | 自带 fuse 客户端（本决策） | DS 开 `hostIPC`（未采纳） |
|---|---|---|
| 集群变更 | **零** | 改 DS → 三节点 fuse 滚动重启 |
| 安全边界 | 各 Pod 独立 `/dev/shm` | **所有 Pod 共用宿主 `/dev/shm`**（7.6 GiB），可跨 Pod 读写对方 shm |
| 容量耦合 | 每个 Pod 只占自己的 shm | 全局共享，一个泄漏拖垮全员 |
| 镜像要求 | 基座 glibc ≥ 2.38（`libhf3fs_api_shared.so` 需要） | 无 |
| 挂载数量 | 每 Pod 一份 fuse 客户端（多占内存/一个进程） | 复用节点上的 daemon |
| 已有验证 | **已实测**（T1/T2 全部压测都跑在这个形态上） | 未做变更验证 |

**实现契约**

1. 基座必须是 **openEuler 24.03-LTS-SP1**（或任何 glibc ≥ 2.38 的发行版）；
   alinux3（glibc 2.32）**不行**，`libhf3fs_api_shared.so` 最高需要 `GLIBC_2.38`。
2. 镜像需含：`hf3fs_fuse_main`、`libfuse3.so.3`、`libhf3fs_api_shared.so` 及其 25 个运行时依赖、
   `/etc/token/token`（挂 secret `root-token-3fs`）。
3. 启动参数必须是 `--launcher_cfg <launcher.toml> --cfg <fuse_main.toml>
   --launcher_config.cluster_id=<id> --launcher_config.client.io_worker.ibsocket.max_sge=1`。
   **`max_sge=1` 不可省**：eRDMA 的 `attr.max_sge = 1`，默认 16 会 `InvalidConfig(4)`。
4. 容器需要 `--privileged`（或精确到 `--device /dev/fuse --device /dev/infiniband` +
   `CAP_SYS_ADMIN`）与 **宿主 RDMA provider**：
   `/usr/lib64/libibverbs/`、`/etc/libibverbs.d/`、`liberdma.so.*` 必须从**宿主**挂入，
   provider 与内核驱动版本强绑定，不能打进镜像。
5. `mgmtd` 地址需可解析：容器内用 `--add-host mgmtd-3fs:<mgmtd-ip>`，
   或把 mgmtd 暴露为可路由地址。
6. **多副本部署时每 Pod 自挂一份**，不要试图共享宿主挂载点。
7. **`/dev/shm` 必须显式放大，且公式必须乘 `numjobs`**。K8s 默认只有 **64 MiB**。

   ⚠️ **本条曾写错，2026-11-22 实测修正**：原公式是 `bytes_per_page × entries × 2`，
   **漏了 `numjobs`**，把需求低估了 16 倍。真实情况是
   `hf3fs_usrbio_client.py:88-93` 里**每个 client 都 create 自己那两块 shm**
   （读、写各一块，各 `bytes_per_page × entries`），而 `storage_hf3fs.py:240-242`
   会创建 `numjobs` 个 client（默认 16）：

   ```
   常驻 shm = 2 × bytes_per_page × entries × numjobs
   ```

   | 配置 | 旧公式（错） | 真实值 | 差 |
   |---|---|---|---|
   | Qwen2.5-7B TP=1 `page=16`（896 KiB） | 14 MiB | **224 MiB** | 16× |
   | Qwen2.5-7B TP=1 `page=64`（3.5 MiB） | 56 MiB | **896 MiB** | 16× |
   | Qwen3-32B TP=8 `page=64`（16 MiB） | 256 MiB | **4096 MiB** | 16× |

   实测校验（Pod 内 `/dev/shm` = 1 GiB，page=896 KiB / entries=8）：
   每 client 14.0 MiB，**第 74 个成功（1036 MiB），第 75 个失败（1050 MiB > 1024 MiB）**，
   与公式吻合到 1 个 client 的精度。

   **两种失败形态**（都会让本 Pod 的挂载变成 `Transport endpoint is not connected`）：
   - **构造期耗尽**（client 数 × 每 client 需求 > tmpfs）→ 抛
     `ConnectionAbortedError: [Errno 103]`，同时 iovec 析构 `os.unlink` 报 `EIO`（[Errno 107]）。
   - **使用期越界**（单 client 的 `write_shm` 超过 iov 大小）→ **SIGSEGV**，无任何 Python 异常。

   → Pod 里挂 `emptyDir: {medium: Memory}` 到 `/dev/shm`，容量按 **真实公式** 再留 2 倍余量。
   参考实现里的 1 GiB 对「TP=1、numjobs=16、page≤896 KiB」够用（用 212 MiB）；
   Qwen3-32B 这类 16 MiB 页的模型需要 **≥8 GiB**，必须重算。
8. `fuse_main.toml` 里通常写死了 `mgmtd-3fs` 这类集群内主机名，推理 Pod 里**解析不了**。
   entrypoint 必须把该行改写成 mgmtd 的 IP（参考实现已这么做）。

**参考实现**：`deploy/opic-k8s/scripts/3fs-bench.Dockerfile`、
`deploy/opic-k8s/scripts/3fs-bench-entrypoint.sh`、`deploy/opic-k8s/manifests/kvcache-bench-pod.yaml`
（压测镜像即该形态，**已在 K8s Pod 内实测可用**）。

**验证记录**

- 2026-11-21（`3fs-bench` v0.9，ns `3fs-bench`，Pod 调度到 master-01）：容器内自挂载成功
  `hf3fs.containerized 3.0T ... /mnt/3fs`，USRBIO 冒烟写 212 MiB/s，`import hf3fs_py_usrbio` 正常。
- 同形态跑完 T2 矩阵 18/18 用例（页大小 × entries × 复用率），读 1.78–2.81 GiB/s。
- 未开 `hostIPC`，集群侧零变更。

**已知代价**

- 每 Pod 多一个 fuse 客户端进程（实测 RSS 约百 MB 级，未精确计量）与一次冷启动挂载（约 10–20 s）；
- 客户端会话、routing info 刷新由每个 Pod 各自维护，节点上会话数随 Pod 数线性增长。

**重评条件**：Pod 数量增长到使 mgmtd/客户端会话成为瓶颈，或需要让「无法改镜像」的
第三方负载也用 USRBIO 时，再评估 `hostIPC` 或 CSI + sidecar 方案。
