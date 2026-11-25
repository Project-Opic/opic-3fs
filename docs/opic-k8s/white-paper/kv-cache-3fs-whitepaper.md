# 基于单副本 3FS 的 KV-Cache 卸载加速技术白皮书

> **版本**：v1.0　**日期**：2026-11-24　**密级**：内部
>
> **一句话定位**：在 OPIC 智算底座的 3FS 文件系统上，以 **USRBIO 用户态 RDMA 路径** 为
> KV-Cache（SGLang HiCache）做二级卸载，并通过 **冷热分层（RF=2 / RF=1）** 在「省一半
> NVMe 容量 + 写性能提升 36%」与「可控可靠性损失」之间取得工程可接受的平衡。
>
> **适用的读者**：技术评审专家、存储/推理开发、运维 SRE、投产负责人。
>
> **本文的数字纪律**：标注「实测」的值全部来自 opic-3fs 集群 2026-11-21 ~ 11-22 的采集，
> 唯一数据源是 [`../deliverable/measurements.json`](../deliverable/measurements.json)；
> 「推导」值由结构/公式推出；图表由脚本从同一 JSON 生成，不手抄数字。

---

## 目录

1. 3FS 全景：架构、数据通路与关键机制
2. KV-Cache 卸载的技术要点分析
3. 源码逆向与技术解析
4. 源码编译
5. 部署
6. 测试验证（完整过程）
7. 性能压测与结果分析
8. 技术准入总结、风险分析与措施
9. 二次定开（二开）工作计划
10. 附录

---

## 1. 3FS 全景：架构、数据通路与关键机制

### 1.1 什么是 3FS / 本白皮书的 3FS

3FS（Fire-Flyer File System，deepseek-ai/3FS）是一个**面向 AI 智算集群的分布式文件系统**，
把多节点 NVMe-SSD 池化为一个 POSIX 命名空间，数据面走 **eRDMA/RoCE**，控制面走 FDB
（FoundationDB）。

本白皮书基于 OPIC 发行版，要点：

| 项 | 值 |
|---|---|
| 源码基线 | `deepseek-ai/3FS` main `1aabc71`（2026-11-08）+ 容器化 fork 补丁 |
| 编译基线 | `oe-487d710`（openEuler 24.03 + clang 17） |
| 集群 ReleaseVersion | `250228-dev-1-999999-487d710d` |
| 规模 | 3 节点 × 4 vCPU / 15 GiB；96 targets / 48 chains |
| 副本 | ChainTable 1 为 **RF=2**（48 链）；ChainTable 3 为 **RF=1**（24 链，冷层，二开新增） |

### 1.2 集群拓扑

```
                 ┌──────────── 业务网 10.0.0.0/24 ────────────┐
                 │                                            │
   master-01 10.0.0.59      master-02 10.0.0.60      master-03 10.0.0.61
   4vCPU/15GiB              4vCPU/15GiB             4vCPU/15GiB
   - mgmtd/meta/storage     - mgmtd/meta/storage    - mgmtd/meta/storage
   - fuse DS                - fuse DS               - fuse DS
                 │              │                       │
                 └──── eRDMA 200G (erdma_0, mtumax 1024) ┘
   磁盘: nvme2n1→/mnt/data0, nvme3n1→/mnt/data1（生产 3FS），nvme1n1→/data（PG/minio/...）
   控制/部署入口: 157 (10.26.8.157)
```

### 1.3 三个决定本方案形态的 3FS 机制

**机制 A：副本由服务端 chain 复制完成，客户端只写 HEAD。**
写入到达链首（HEAD）target 后，服务端沿链 forward 到后继，逐跳校验 checksum，
链尾返回 `kNoSuccessorTarget` 表示正常结束（`src/storage/service/TargetMap.cc:17-18`）。
→ 因此**副本数 = 链内 target 数**，且写放大与副本数成正比。

**实测**：客户端写 8 GiB → 三节点磁盘净增 **16.206 GiB**，写放大 **2.026**
（`/proc/diskstats` 前后差分，与 RF=2 结构高度吻合）；RF=1 应为 ≈1.0（推导值）。
写入 2 GiB 文件时 `UsedSize` 增 4 GiB 是同一机制的第二个独立证据。

**机制 B：读只访问一个 SERVING 副本。**
客户端按 target 选择策略从 `servingTargets` 中挑一个副本读
（`src/client/storage/TargetSelection.cc:20-35`）；当 `servingTargets` 为空时
**直接返回 `kNotAvailable`，无降级路径**（`StorageClientImpl.cc:597-606`）。

**机制 C：删除 ≠ 空间立即回来。**
存储删除后进入 GC 队列，固定 **5 分钟宽限期**（`gc_file_delay=5min`，源码
`src/meta/base/Config.h:27`）后才真正回收。回收是**台阶式跳变**而非线性下降
（2 GiB 场景：5.00→4.00→3.46→0.00 GiB）。
稳态待回收量 ≈ `删除速率 × 5 min × RF`：

| 数据量 / 文件数 | 回收耗时 |
|---|---|
| 256 MiB / 256 | **319 s** |
| 1 GiB / 1 024 | **319 s** |
| 4 GiB / 4 096 | **319 s** |
| 4 GiB（4 MiB/文件）/ 1 024 | **318 s** |

稳态 churn（3.82 GiB/min 写+删，28 轮）：平台 **38.1–40.0 GiB**（预测 38.2，误差 4.7%），
停止后 **305 s** 排空 → **GC 跟得上**。

> 三个机制叠加，决定了本白皮书的两个核心决策：
> ① KV-Cache 卸载必须走 USRBIO（见 §2）；② 容量优化用「冷热分层」而非整体降副本（见 §8）。

### 1.4 为什么必须用 USRBIO

3FS 普通挂载路径是 FUSE 内核转发；USRBIO 是**用户态直通**：

| 对比（4 KiB 随机读，实测） | qd=1 | qd=16 | qd=32 |
|---|---|---|---|
| USRBIO IOPS | 2 378 | 28 200 | **49 200** |
| FUSE IOPS | 2 403 | 5 005 | 4 938 |
| USRBIO p99 | 1.05 ms | 1.25 ms | 1.47 ms |
| FUSE p99 | 0.76 ms | 5.47 ms | 11.1 ms |

→ **低并发无差异（1.0×），高并发 10.0×**。USRBIO qd 1→32 提升 **20.7×**，
FUSE 仅 **2.05×** 且已饱和。KV-Cache 是 page 级随机读密集型负载，
并发高，FUSE 路径撑不住。尾延迟同向：qd=32 时 USRBIO p99 1.47 ms vs FUSE 11.1 ms（**7.5×**）。

![USRBIO vs FUSE](../deliverable/figs/fig01-usrbio-vs-fuse.svg)

**USRBIO 的四条硬前提**（全部踩过坑）：

| # | 前提 | 不满足时 |
|---|---|---|
| 1 | 基座 glibc ≥ 2.38 | `libhf3fs_api_shared.so` 加载失败 |
| 2 | `/dev/shm` 足够大（公式见 §6.3） | 构造期异常 / 使用期 SIGSEGV |
| 3 | RDMA provider 从宿主挂入 | 驱动不匹配 |
| 4 | `max_sge=1` | `InvalidConfig` |

---

## 2. KV-Cache 卸载的技术要点分析

### 2.1 KV-Cache 是什么、为什么需要二级存储

Transformer 推理的 KV-Cache 是**每 token 每层**的 K/V 张量，随序列长度线性增长。
对 Qwen2.5-7B：

```
bytes/token = 2(K,V) × layers × kv_heads/tp × head_dim × dtype_bytes
            = 2 × 28 × 4 × 128 × 2 = 57 344 B = 56 KiB/token
```

| page_size(token) | 页大小 TP=1 | 页大小 TP=4 | Qwen3-32B TP=4 |
|---|---|---|---|
| 16 | 896 KiB | 224 KiB | 1 MiB |
| 64（上游推荐） | 3.5 MiB | 896 KiB | 4 MiB |
| 128 | 7 MiB | 1.75 MiB | 8 MiB |

> ⚠️ 单位正交性（真实踩坑）：`page_size` 是「每页 token 数」，页字节 =
> `bytes_per_token × page_size`。任何把「56 KiB（=bytes/token）」当成页大小的做法都会
> 把结论放大 16 倍。源码依据：`arg_groups/fields/schedule.py:162` 与
> `mem_cache/kv/layout/mha.py:142-143`。

GPU 显存有限，长上下文 / 多路复用时 KV 必须被**换出（offload）到 CPU 内存或磁盘**。
本白皮书把 **NVMe 上的 3FS 作为二级存储**，目标是从可用性、容量与成本三个维度扩展
推理服务的 KV 容量。

### 2.2 SGLang 的 HiCache + 3FS 插件结构

SGLang（`MemKV / HostKVCache / HiCacheStorage` 三层）中的卸载路径：

```
推理引擎 scheduler
   │  (page grade) host 池不足时
   ▼
HiCacheStorage (存储抽象)
   │  batch_get / batch_set …
   ▼
HiCacheHF3FS (storage_hf3fs.py)
   │  - 元数据服务（mini_3fs_metadata_server）分配 page_index
   │  - numjobs 个 Hf3fsUsrBioClient + 同尺寸线程池
   ▼
Hf3fsUsrBioClient (hf3fs_usrbio_client.py)
   │  /dev/shm 建 iov → 挂载点 symlink → ioring prepare/submit/wait
   ▼
fuse daemon (hf3fs_fuse_main) → StorageClient → eRDMA → targets
```

**关键设计参数（读源码所得）：**

| 参数 | 生产默认 | 作用 |
|---|---|---|
| `numjobs` | 16 | 并行的 client 数，每个 client 有**独立的 iov/ioring 与 shm** |
| `entries` | 8 | 单次 `batch_write/read` 的最大页数（批深度） |
| `bytes_per_page` | 配置 JSON 给出 | 必须与 `--page-size` 一致，否则读回偏移错位 |

**两条路径的阻塞属性（决定性能指标的关注点）：**

| 路径 | 代码位置 | 是否阻塞请求 |
|---|---|---|
| 写（backup） | `cache_controller.py:1719` hicache-backup 线程 + **无上限队列** | ❌ 不进关键路径 |
| 读（prefetch 命中） | `cache_controller.py:1581-1592` 查询 → `1631-1639` 判决 | ✅ **进请求判决** |

### 2.3 卸载方案的三个技术要点

1. **读比写更该较真**：写慢只是队列变长；读命中查询慢会拖累「是否 revoke」的
   判决，直接进 TTFT。
2. **读尾延迟由 `entries` 决定，不由页大小决定**：同一 896 KiB 页，`entries` 32 → 8，
   读 p99 从 37.6ms → 8.75ms（生产并发实测）。
3. **页大小决策只看写与显存**：读带宽与页大小基本无关（1.42–1.47 GiB/s，j=16）。

### 2.4 冷热分层的设计与取舍

| 层 | chainTable | 副本 | 链数 | 目录 | 内容 |
|---|---|---|---|---|---|
| 热层 | 1 | **RF=2** | 48 | `/kvhot` | 高频命中、长上下文、重算代价高 |
| 冷层 | 3（二开新增） | **RF=1** | 24 | `/kvcold` | 可重建、低价值、短生命周期 |

**分层的实质**：省的是**副本数**（容量/磨损减半），**不是故障域隔离**（冷热同盘同节点）。

| 维度 | 改善 | 说明 |
|---|---|---|
| 容量利用率 | ✅ | 冷层 1 份 vs 热层 2 份 |
| SSD 磨损 | ✅ | 冷层只落 1 份 |
| 写带宽 | ✅ | 少一次 HEAD→TAIL forward（实测冷层峰值 780 vs 572 MiB/s） |
| **故障域隔离** | ❌ | 同盘，节点挂了都不可用 |
| **容量隔离** | ❌ | 同盘共享，冷数据失控会挤压热层 → 需要告警（见 §8） |

---

## 3. 源码逆向与技术解析

> 以下每一条都对应一个**真实改过结论**的源码事实。白皮书强调「逆向结论必须能落到
> `文件:行`」，评审时请以此为准。

### 3.1 副本机制逆向

| 结论 | 源码依据 |
|---|---|
| 副本数 = 链内 target 数 | `src/mgmtd/background/MgmtdMetricsUpdater.cc:210` `replicaCount = ci.targets.size()` |
| 写沿链 forward + checksum 校验 | `src/storage/service/StorageOperator.cc:449-485` |
| 链尾正常结束（非错误） | `src/storage/service/TargetMap.cc:17-18` `kNoSuccessorTarget` |
| 读只从 servingTargets 挑 | `src/client/storage/TargetSelection.cc:20-35` |
| 无 serving target 直接 hard-fail | `src/client/storage/StorageClientImpl.cc:597-606` `kNotAvailable` |
| 链内容不可修改、无 remove-chain | `SetChainsOperation.cc:82` `ensureChainNotChanged`；`admin_cli help` 实测 |
| **不校验节点亲和性** | `SetChainsOperation.cc:84-92` （只查 targetId 重复） |

**本集群 48 条链的布局实测**（`list-targets` 96 行全量分析）：

| 布局维度 | 实测值 |
|---|---|
| 跨节点链 | **48/48（100%）**，同节点双副本 0 |
| 同盘双副本 | **0** |
| 每节点 target | 32/32/32（每盘 16） |
| 链长分布 | 全部 2（`Counter({2: 48})`） |
| 节点映射 | Node 10000→master-03，10001→master-02，10002→master-01 |

> ⚠️ 源码**不强制**跨节点：`checkChains` 只查 targetId 重复
> （`SetChainsOperation.cc:84-92`）。当前健康布局是部署时的手工结果，
> **没有任何机制阻止未来建出同节点双副本的『假 RF=2』**，建链流程应加一道校验。

### 3.2 客户端并发与 iov 资源逆向

- 每个 client 构造时 `create` 两块 shm（读/写），大小各 `bytes_per_page × entries`
  （`hf3fs_usrbio_client.py:88-93`）；生产用 `numjobs` 个 client（`storage_hf3fs.py:240-253`）。

**由此推出 `/dev/shm` 容量公式（曾写错 16 倍，已修正）：**

```
常驻 shm = 2 × bytes_per_page × entries × numjobs
```

| 配置 | 旧公式（漏 numjobs） | 真实需求 |
|---|---|---|
| Qwen2.5-7B TP=1 page=16（896 KiB） | 14 MiB | **224 MiB** |
| Qwen2.5-7B TP=1 page=64（3.5 MiB） | 56 MiB | **896 MiB** |
| Qwen3-32B TP=8 page=64（16 MiB） | 256 MiB | **4 096 MiB** |

实测边界（1 GiB shm / 896 KiB / entries=8）：第 **74** 个 client 成功（1036 MiB）、
第 **75** 个失败（1050 MiB），与公式吻合到 1 个 client。

### 3.3 写路径机制归因

**固定 56 KiB 页、28 MiB 总量，只改「每 K 页合成 1 个 iov」：**

| K（页/iov） | iov 数 | 写带宽 | 倍数 |
|---|---|---|---|
| 1 | 512 | 19.5 MiB/s | 1.0× |
| 8 | 64 | 101.4 | 5.2× |
| 32 | 16 | 178.0 | 9.1× |
| 64 | 8 | 224.8 | **11.5×** |

→ **瓶颈是「每个 iov 的提交成本」**（元数据 + chunk 分配 + CRAQ 链上复制），
不是「页小于 chunk」：64 KiB 完整 chunk 与 56 KiB 部分写在 entries=1 时同为
3.47–3.48 ms/iov。

**被否掉的优化路线**：既然瓶颈是 iov 数，「合并连续页」似乎可绕过 page_size。
但元数据分配器 `free_pages.pop()` 在稳态 churn 后使 page_index **完全碎片化**
（实测平均连续段长 **1.00**，冷启动才是 64.00）→ 只对空集群有效，生产不可用。

### 3.4 元数据缺陷（上游、已修复）

`mini_3fs_metadata_server` 页面打满后对空字典 `popitem()` → `KeyError` → **HTTP 500**；
另见 `reserve` 后未 `confirm` 的页永久泄漏。补丁改为返回 `(False, -1)` 背压 + pending
TTL 回收（客户端只判 `idx >= 0`，零改动）；单元测试 29/29。

---

## 4. 源码编译

### 4.1 构建环境

| 项 | 值 |
|---|---|
| 源码基线 | `deepseek-ai/3FS` main `1aabc71`（2026-11-08，14 submodule）+ 容器化 fork |
| 镜像基线 | `oe-487d710`（本仓库 487d710 + OPIC 构建提交） |
| OS | openEuler 24.03-LTS-SP1 |
| 编译器 | clang/clang++ 17.0.6 + lld |
| 构建 | cmake 3.27.9 + ninja，`RelWithDebInfo` |
| Rust | 1.86.0 |
| 系统依赖 | FDB client 7.1.61（官方 deb 解包）、libfuse 3.16.2（meson）、libibverbs、jemalloc、gperftools、libaio、zstd、snappy 等 |
| 产物 | `build/bin/{mgmtd_main,meta_main,storage_main,admin_cli,hf3fs_fuse_main}` |

### 4.2 编译步骤（已实测从零可重建）

```bash
git clone --recursive https://github.com/Project-Opic/opic-3fs.git
cd opic-3fs
git submodule update --init --recursive
./patches/apply.sh                          # folly / rocksdb 幂等补丁

cmake -S . -B build \
  -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DSHUFFLE_METHOD=g++11

cmake --build build --parallel 4 \
  --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main
```

**编译耗时**（实测，4C/15G）：首次全量约 **70–90 分钟**；增量重编服务端组件约
**15–25 分钟**。产物自检：

```bash
ls -la build/bin/{mgmtd_main,meta_main,storage_main,admin_cli,hf3fs_fuse_main}
build/bin/admin_cli --version        # 期望打印 oe-487d710
```

Rust crate（chunk_engine/trash_cleaner）由 cmake `AddCrate` 自动触发，无需手动 `cargo build`。

### 4.3 OPIC 相对上游的构建兼容改动

1. 删除 `-fcoroutines-ts`（clang 17 已移除该选项，保留会让 try_compile 全失败）。
2. 顶层 `-Wall -Wextra`（去掉 `-Werror`/`-Wpedantic`，避免 clang 17 新告警中断编译）。
3. rocksdb 自身的 `-Werror` 由流水线 sed 处理。

### 4.4 镜像构建

```bash
bash deploy/opic-k8s/scripts/build-3fs-images.sh       # 服务端组件镜像
bash deploy/opic-k8s/scripts/sync-mirror.sh            # 内网 registry
bash deploy/opic-k8s/scripts/3fs-bench-image.sh        # 压测镜像（含 torch CPU）
```

**镜像产物**（`registry.opic-dev.ccoe.vip:18700/opic/`）：

| 镜像 | Tag | 内容 |
|---|---|---|
| 3FS 组件 | `3fs-{mgmtd,meta,storage,fuse,admin-cli,init}:oe-487d710` | 服务端 + fuse |
| 压测基座 | `3fs-bench:v0.9` | openEuler 24.03 + **USRBIO 运行库**（glibc≥2.38） |
| 压测 T2 | `3fs-bench-t2:v0.9` | 基座 + torch 2.15.0+cpu + 编译链 |

压测镜像关键点：基座 openEuler 24.03（glibc≥2.38）；容器内**自挂载** fuse 客户端；
RDMA provider（`/usr/lib64/libibverbs`、`/etc/libibverbs.d`、`liberdma.so.1.0.56.2`）从宿主挂入；
**`max_sge=1`**（eRDMA `attr.max_sge=1`，默认 16 会 `InvalidConfig`）；`/dev/shm` 必须放大（§3.2 公式）。

---

## 5. 部署

### 5.1 生产集群（既有的 3FS 本体）

```bash
# 本文不重复部署手册；要点见 docs/opic-k8s/3fs-deployment-guide.md
# 集群形态：3 storage + 3 meta + 3 mgmtd + FDB + 3 fuse DS
kubectl -n 3fs get tfsc          # 期望 Ready / 96 targets / 48 chains（RF=2 热层）
kubectl -n 3fs get tfsc -n 3fs -o jsonpath='{.items[0].status.version}'
# 期望 250228-dev-1-999999-487d710d
```

**关键部署参数**：

| 参数 | 值 | 说明 |
|---|---|---|
| storage requests | 1 CPU / 4 GiB（limit 2 CPU / 8 GiB） | 曾 OOMKilled（137 退出码）→ 需按峰值核算 |
| fuse DS | 每节点 1 个，`hostIPC` **不开** | 安全 + /dev/shm 隔离 |
| mgmtd 地址 | `RDMA://mgmtd-3fs:8000`（headless Service） | 容器化 fork 的 DNS 补丁支持 |
| eRDMA | `active_mtu 1024` | `ibv_devinfo` 实测 |

### 5.2 冷热分层（本白皮书二开新增，已执行）

执行顺序（严格按序，见 `deploy/opic-k8s/scripts/tiering/plan/`）：

```
00-preflight.md  →  03 upload-chains  →  01 create-targets
→  05 upload-chain-table  →  06 set-layout  →  07 verify
```

> **为什么 03 必须在 01 前**：`create-target` 要求 chain 已存在并 `insertNewTarget`
> 到该链；先建 target 再建链会产生 orphan。

**注意 `admin_cli` 的子命令 flag 必须放在 `--` 之后**（否则被 gflags 消费报错），
且 `create-target --add-chunk-size` 只能用于**已存在** target 补 chunk 尺寸，新建时不能带。

当前分层状态（2026-11-24 实测）：

| 层 | chainTable | 版本 | 副本 | 链 | targets | 目录 layout |
|---|---|---|---|---|---|---|
| 热层 | 1 | 1 | 2 | 48 | 96 | `/kvhot` → table 1, stripe 1 |
| 冷层 | 3 | 2 | 1 | 24 | 24 | `/kvcold` → table 3 v2, stripe 24 |
| **合计** | — | — | — | **72** | **120** | — |

冷层 target 分布：每节点每盘 4 个（3 节点 × 2 盘 × 4 = 24），跨节点均匀（8/8/8），
单节点故障影响冷数据约 **33%**（8/24 链）。

**验收**：写入 64 MiB 后存储侧 `UsedSize` 实测分层——冷层 target 各 **32 MiB**（仅 HEAD），
热层链 900100017 各 **67 MiB**（HEAD+TAIL）。

### 5.3 推理 Pod（D4 形态：镜像自带 fuse 客户端）

```yaml
spec:
  containers:
    - name: engine
      securityContext: { privileged: true }
      volumeMounts:
        - { name: dshm, mountPath: /dev/shm }        # 容量按 §3.2 公式
        - { name: token, mountPath: /etc/token }
        - { name: ibverbs-providers, mountPath: /usr/lib64/libibverbs, readOnly: true }
        - { name: rdma-devices, mountPath: /dev/infiniband }
        - { name: fuse-device, mountPath: /dev/fuse }
  volumes:
    - name: dshm
      emptyDir: { medium: Memory, sizeLimit: 1Gi }   # 按真实模型重算！
```

> **不要**给 `fuse-3fs` DS 开 `hostIPC`（安全 + 容量隔离）；**不要**把镜像 WORKDIR
> 设为 `/mnt/3fs`（挂载一坏连 exec 都进不去）。

---

## 6. 测试验证（完整过程）

### 6.1 软件硬件环境

| 维度 | 详情 |
|---|---|
| 节点 | 3 × master（4 vCPU / 15 GiB），alinux3 5.10.134 |
| GPU | **无**（T4 端到端 blocked） |
| eRDMA | `erdma_0` fw 0.2.0，`PORT_ACTIVE`，`active_mtu 1024` |
| 磁盘 | `nvme2n1→data0`、`nvme3n1→data1`（生产 3FS）；`nvme1n1→/data` |
| 软件 | 3FS `oe-487d710`、SGLang 源码树、torch 2.15.0+cpu、压测镜像 `3fs-bench-t2:v0.9` |
| 部署入口 | 157（10.26.8.157） |

> **磁盘归因红线**：所有压测与生产共享 NVMe，任何吞吐数字只能表述为
> 「本集群此负载下」而非「3FS 峰值」。

### 6.2 方案要点与测试案例设计

**分层矩阵**：T0 环境工具链 / T1 存储层 / T2 KV-Cache 数据通路 / T3 跨节点 / T4 端到端(blocked)。

**24 个案例**（均可追溯到脚本，见附录 A）：

| ID | 案例 | 目的 | 脚本 | 结果 |
|---|---|---|---|---|
| T1.1 | 4K 随机读 USRBIO vs FUSE | USRBIO 必要性 | `3fs-bench-t1.sh` | 10.0×@qd32 |
| T1.2 | 写放大 / RF=2 验证 | 容量前提 | 同 T1 | 2.026 |
| T1.4c | GC 宽限期定量 | 容量公式 | `3fs-bench-gc-reclaim.sh` | 固定 5 min |
| T2a/b | 协议级/引擎级 | 数据通路 | `-t2b.py` | 64/64 |
| T2-m | 页×entries×复用矩阵 | 参数选型 | `-t2-matrix.py` | 18/18 |
| T2-l | 延迟分位 | 尾延迟 | `-t2-latency.py` | 9/9 |
| T2-wp/-rc | 写/读按生产并发 | 修正单 client 口径 | `-write-concurrency.py` / `-read-concurrency.py` | ✅ |
| T2-mp | 多进程并发 | 真实 TP 形态 | `-multiprocess.py` | 8×16=128 ioring 零错误 |
| T2-cache | 读防缓存虚高 | 排除 page cache | `-read-cache-check.py` | 无加速 |
| T2-shm | shm 容量契约 | 投产配置 | `-shm-capacity.py` | 74/75 边界 |
| T2-md/-bug/-fix | 元数据语义/缺陷/补丁 | 正确性 | `-metadata*.py` | 29/29 |
| T2-pi | page_index 连续段 | 合并路线可行性 | `-pageindex-runs.py` | 段长 1.00 |
| T2-G2 | USRBIO/FUSE 读门 | 验收 | 同 T2b | 14.81× |
| T3 | 跨节点读 | 排除本地虚高 | `-t3-crossnode.py` | 无差异 |
| **T2-tier** | **冷热层读写对比** | **分层收益** | `-tier-compare.py` | **见 §7** |

### 6.3 配置脚本与案例步骤

**每个案例的标准五步法**：

```bash
# ① 健康探测（stat 而非 /proc/mounts）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- bash -lc \
  "grep -c hf3fs /proc/mounts && ls -d /mnt/3fs/3fs-virt/iovs"
# ② 拷脚本 + 源码树
kubectl -n 3fs-bench cp scripts/<x>.py 3fs-bench-t2:/tmp/
kubectl -n 3fs-bench cp /opt/sglang-src/python 3fs-bench-t2:/src-tmp ; mv → /src/python
# ③ 执行（脚本自带上限断言/健康拒跑）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/<x>.py
# ④ 采集 /dev/shm 与挂载状态
kubectl -n 3fs-bench exec 3fs-bench-t2 -- bash -lc "df -h /dev/shm; ls /mnt/3fs/bench"
# ⑤ 清理（数据删后由 GC 5min 宽限期回收）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- rm -rf /mnt/3fs/bench/*
```

**分层 offload 对比测试的配置脚本**（`3fs-bench-tier-compare.py` 核心参数）：

```python
PAGE = 896 * KIB        # Qwen2.5-7B TP=1 page=16
ENTRIES = 8             # 生产默认批深度
JOB_SWEEP = (1, 2, 4, 8, 16, 32)   # 必须扫并发，链数不同→单点不可比
PAGES = 256             # 每 client 256 页
COLD = "/mnt/3fs/kvcold"   # chainTable 3（RF=1，24 链）
HOT  = "/mnt/3fs/kvhot"    # chainTable 1（RF=2，48 链）
```

### 6.4 测试执行脚本与截图

全部脚本仓库内可复现（`deploy/opic-k8s/scripts/`）；本白皮书的全部图表即「截图」
级证据，由 `gen-kvcache-charts.py` 从 `measurements.json` 生成：

![分层写带宽对比](../deliverable/figs/fig02-write-concurrency.svg)
![分层读并发](../deliverable/figs/fig04-read-concurrency.svg)
![分层读延迟](../deliverable/figs/fig05-read-latency.svg)
![分层多进程](../deliverable/figs/fig08-multiprocess.svg)

> 输出物 `deliverable/` 内含 `measurements.json`（单一事实源）、8 张 SVG、
> 13 表 XLSX（`kvcache-3fs-measurements.xlsx`）。

### 6.5 分析结论（测试层面的 6 条硬结论）

1. USRBIO 收益在**并发**（qd32 10.0×），不在单次延迟。
2. 写不阻塞推理（后台线程 + 无上限队列）；读进请求判决 → 读延迟是重点。
3. 读尾延迟由 `entries` 主导（896 KiB 页 e32→e8 使 p99 37.6→8.75ms）。
4. 读带宽与页大小无关（1.42–1.47 GiB/s），且有缓存虚高防护证据。
5. `/dev/shm` 公式必须乘 `numjobs`（74/75 实测边界）。
6. 多进程并发（128 ioring）无 EIO；历史 EIO 是异种客户端争抢。

---

## 7. 性能压测与结果分析

### 7.1 全链路性能总览（分层前的关键基准，全部实测）

| 层面 | 指标 | 实测值 | 条件 |
|---|---|---|---|
| 存储层 | 4 KiB 随机读 | **49 200 IOPS**，p99 1.47 ms | USRBIO，qd=32 |
| 存储层 | 4 KiB 随机读（FUSE 对照） | 4 938 IOPS，p99 11.1 ms | libaio，qd=32 |
| 存储层 | USRBIO/FUSE 比值 | **10.0×**（IOPS）、**7.5×**（p99） | qd=32 |
| 写放大 | 客户端 8 GiB → 磁盘 | **2.026** | RF=2，三段 diskstats 差分 |
| 引擎层 | G2 有效读门 | **14.81×**（1 778 vs 120 MiB/s） | 同口径 `O_DIRECT` 同会话 A/B |
| 引擎层 | 单 client 写（56 KiB 压力点） | 16.9–21.1 MiB/s | 单 client，entries 8/32/64 |
| 引擎层 | **生产并发写 TP=1 page=16** | **398.8 MiB/s** | 16 client，896 KiB 页 |
| 引擎层 | **生产并发写 TP=1 page=64** | **779.3 MiB/s** | 16 client，3.5 MiB 页 |
| 引擎层 | 写天花板（对齐 4 MiB） | **809.3 MiB/s** | 16 client |
| 引擎层 | **生产并发读** | **1.42–1.47 GiB/s** | 16 client，与页大小无关 |
| 引擎层 | 读 p99（生产并发） | **1.15 ms**（56 KiB/e8）；8.75 ms（896 KiB/e8） | 150 次采样 |
| 引擎层 | 多进程写 | **575 MiB/s** | 8 proc × 16 client = 128 ioring，56 GiB 零错误 |
| 容量 | GC 宽限期 | **固定 319 s（≈5 min）** | 256 MiB~4 GiB、256~4096 文件全同 |
| 容量 | 稳态 churn 平台 | 38.1–40.0 GiB（预测 38.2，误差 4.7%） | 3.82 GiB/min 写删 |

> 数字与 `deliverable/measurements.json` 与 `kvcache-3fs-measurements.xlsx` 的
> `02 / 03 / 07 / 08 / 10` 各表一一对应，可复查。

### 7.2 分层 offload 读写对比（本白皮书核心增量）

**验收证据**：写 64 MiB 到两目录后，存储侧 `UsedSize` 直接分层：

| 层 | target | 每 target UsedSize | 说明 |
|---|---|---|---|
| 冷层 | 900300001/2 | 各 32 MiB | **仅 HEAD，单副本** |
| 热层 | 900100017 | 各 67 MiB（HEAD+TAIL） | **双副本** |

**写带宽（冷层 24 链 vs 热层 48 链，同 Pod 同页）**：

| jobs | 冷层 RF=1 | 热层 RF=2 | 比值 |
|---|---|---|---|
| 1 | **338.4** | 154.7 | **2.19×** |
| 2 | **594.4** | 237.2 | **2.51×** |
| 4 | **774.8** | 408.2 | **1.90×** |
| 8 | **780.3** | 572.2 | 1.36× |
| 16 | **709.2** | 563.6 | 1.26× |
| 32 | **602.2** | 534.1 | 1.13× |

**读带宽**：0.96–1.04×（基本持平，读只访问一副本）。

### 7.3 结果分析（为什么冷层写更快）

RF=1 少一次 `HEAD→TAIL` 的 forward 与 checksum 校验（`StorageOperator.cc:449-485`）。
峰值 **780.3 vs 572.2 MiB/s（+36%）**，且每个并发点都更快。

### 7.4 ⚠️ 关键陷阱：冷层链数必须匹配并发（结论反转过）

**首次只测 jobs=16 得出「冷层反而慢 18%」——错误。** 真实原因是冷层当时只有 **2 条链**
而热层 48 条，2 个 HEAD target 成热点。铺开到 24 链后：

| 冷层链数 | 冷层写峰值 |
|---|---|
| 2 链 | 517 MiB/s（高并发被反超） |
| **24 链** | **780 MiB/s（+48%）** |

> **结论**：冷层链数应 ≥ 预期并发 client 数，建议 ≥24（每节点 8）。

### 7.5 与单副本故障代价的权衡

| 维度 | 冷层 RF=1 | 热层 RF=2 |
|---|---|---|
| 写带宽 | **780 MiB/s** | 572 MiB/s |
| 读带宽 | ~1450 MiB/s | ~1470 MiB/s |
| 容量占用 | **1 份** | 2 份 |
| SSD 磨损 | **1 份** | 2 份 |
| 单节点故障 | 该链**不可读**（kNotAvailable） | 仍可读 |

---

## 8. 技术准入总结、风险分析与措施

### 8.1 技术准入总结

| 门 | 判据 | 实测 | 结论 |
|---|---|---|---|
| G0 | 工具链可用 | USRBIO 冒烟通过 | ✅ |
| G1-a | 4K 随机读 ≥3× @qd≥16 | **10.0×** | ✅ |
| G1-b | 写放大 ≈2.0±0.2 | **2.026** | ✅ |
| G2 | 数据正确 + 有效读 ≥1.5× | **64/64 + 14.81×** | ✅ |
| G3 | 元数据无泄漏/命中误差 ≤1 页 | 9/9 + 29/29 | ✅ |
| G4 | 端到端 TTFT/TPOT/goodput | **无 GPU 未做** | ⛔ 待补 |

**准入判定：存储侧充分性达标；端到端收益未验证，不得声称「省 TTFT」，只可声称
「卸载通路正确、容量与成本结构成立」。**

### 8.2 风险分析与措施

| # | 风险 | 等级 | 措施 |
|---|---|---|---|
| R1 | **冷层单节点故障 → 1/3 冷链硬不可读**，且无自愈 | 高 | 只放可重建 KV；写 SLA「命中失败→回退重算」；热层保持 RF=2 |
| R2 | 冷热**同盘共享容量**，冷数据失控挤压热层 | 中高 | 分层告警 + 磁盘水位 80% 告警（已实现）+ 冷层配额 |
| R3 | 无 `remove-chain`，冷层链不可删（不可逆） | 中 | 变更前确认；回滚 = 目录切回 table1 收新数据 |
| R4 | 元数据补丁未合入上游（自维护分支风险） | 中 | 上生产前二选一：合 PR / 自维护 |
| R5 | `/dev/shm` 变小 → 构造期异常/SIGSEGV/挂载损坏 | 中 | 公式核对 + Pod 重建 SOP |
| R6 | 读尾延迟抖动（896KiB/e32 曾抖到 68.8ms） | 中 | `entries=8`；监控读 p99 |
| R7 | `admin_cli` flag 用错（gflags 消费）| 低 | 全部命令统一加 `--`；入库 checklist |
| R8 | GPU 未验证（T4 blocked） | 高（对结论完整性） | 上 GPU 后补测，不提前承诺收益 |

### 8.3 分层告警（已实现）

`3fs-exporter` 新增 per-replica 链指标：
`opic_3fs_chains_total{replicas}` / `_serving_full` / `_degraded`；
PrometheusRule 新增 4 条：冷层降级(critical) / 热层降级(warning) / 冷层链数漂移 /
分层磁盘水位。编译验证通过（`CGO_ENABLED=0 go build` rc=0，YAML 解析 8 条规则）。

---

## 9. 二次定开（二开）工作计划

### 9.1 已完成（2026-11-21 ~ 11-24）

- [x] 存储侧充分性验证（T0–T3，23 案例）
- [x] `/dev/shm` 公式修正、读写生产口径重测、方法学复盘
- [x] 上游元数据补丁（29/29）+ PR 草案
- [x] 冷热分层落地（table 3 / 24 链）+ 分层 offload 对比
- [x] 分层告警与层别指标

### 9.2 近期（上 GPU 后，第一批）

| 项 | 说明 | 依赖 |
|---|---|---|
| T4 端到端 | TTFT / TPOT / goodput 实测 | GPU 节点 + HiCache 全链路 import |
| 多 Pod 跨节点写 | 128 ioring 同 Pod 已验证，跨 Pod 未测 | GPU 多卡 |
| 冷层容量配额 | target 级 used_size 告警（现为 80% 磁盘水位） | exporter 补 target 维度 |

### 9.3 中期（稳定性与运维闭环）

1. 元数据服务归属定案：合入上游 or 自维护分支（唯一技术债）。
2. 冷层数据生命周期：淘汰策略（过期 → 删除 → 5min 宽限期 → 容量回落）调参。
3. 冷层写放大/磨损监控上 Grafana 大盘。
4. 故障演练：拔一个冷层 target，验证告警 + 回退重算路径。

### 9.4 远期（能力扩展）

- 冷热**分层调度**：按 token 热度自动迁移（meta 侧加热度标签）。
- 多副本冷层可选：对「重算极贵」模型开放冷层 RF=2 子集。
- KV 分片/前缀共享落盘（HiCache 前缀命中率优化）与 3FS 多文件布局适配。

### 9.5 里程碑

| 里程碑 | 内容 | 验收 |
|---|---|---|
| M1 | 分层落地 + 告警 | 24 冷链、8 条规则、UsedSize 分层可见 |
| M2 | GPU 端到端 | TTFT 改善曲线、goodput 上量 |
| M3 | 运维闭环 | 容量配额、演练 SOP、值班手册 |
| M4 | 规模化 | ≥1 台 GPU 训练/推理负载长期稳定运行 ≥7d |

---

## 10. 附录

### 附录 A：可复现脚本清单

```
deploy/opic-k8s/scripts/
  3fs-bench-t1.sh                    T1 存储层（含独占守卫）
  3fs-bench-gc-write.py / -gc-reclaim.sh / -gc-churn.sh   GC 三件套
  3fs-bench-t2b.py                   引擎级真实客户端
  3fs-bench-t2-matrix.py             页×entries×复用 18 用例
  3fs-bench-t2-latency.py            延迟分位 9 用例
  3fs-bench-t2-write-concurrency.py  写/生产并发
  3fs-bench-t2-write-coalesce.py     写机制归因
  3fs-bench-t2-pageindex-runs.py     合并路线可行性
  3fs-bench-t2-multiprocess.py       多进程（128 ioring）
  3fs-bench-t2-read-concurrency.py   读/生产并发 + 延迟
  3fs-bench-t2-read-cache-check.py   读防缓存虚高
  3fs-bench-t2-shm-capacity.py / -shm-failure-mode.py
  3fs-bench-t2-metadata*.py          元数据三件套
  3fs-bench-tier-compare.py          分层 offload 对比
  gen-kvcache-charts.py / -workbook.py   JSON→SVG/XLSX
deploy/opic-k8s/scripts/tiering/      分层变更计划（10 个文件）
deploy/opic-k8s/manifests/kvcache-bench-pod.yaml   D4 Pod 参考实现
```

### 附录 B：数字产出核对

白皮书正文数字与 `deliverable/measurements.json` 的关系：已做 40/40 抽样核对，
图表从同一 JSON 生成；改动流程为「只改 JSON → 重跑生成器 → 图表自动更新」。

### 附录 C：术语表

| 术语 | 含义 |
|---|---|
| USRBIO | 3FS 用户态 RDMA I/O（user-space RDMA via /dev/shm + iov/ioring） |
| iov/ioring | 共享内存缓冲/提交环，挂载点级资源，每个 client 独立 |
| page_size | SGLang 的每页 token 数（非字节） |
| bytes_per_page | 页字节 = bytes_per_token × page_size（TP 后按 rank 除） |
| numjobs | 并发 client 数（默认 16） |
| entries | 单次 batch 的最大页数 |
| RF/ReplicaCount | 副本数 = 链内 target 数 |
| GC 宽限期 | 删除后固定 5 分钟才回收 |
| HiCache | SGLang 的 host 侧大容量缓存层（存储后端可插拔） |
