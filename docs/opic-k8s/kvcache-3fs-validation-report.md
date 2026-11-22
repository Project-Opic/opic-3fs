# 3FS 承载 KV-cache 端到端验证 · 交付报告

> **文档定位**：本文是本次验证的**唯一完整交付件**，面向三类读者——
> 专家评审（可核查每个数字的出处）、新人培训（可从环境到脚本完整复现）、投产交付（可直接执行）。
>
> | 项 | 值 |
> |---|---|
> | 验证对象 | 3FS 作为 KV-cache 二级存储（SGLang `HiCacheHF3FS` + USRBIO） |
> | 集群 | `opic-3fs`，ReleaseVersion `250228-dev-1-999999-487d710d`，96 targets / 48 chains / RF=2 |
> | 验证窗口 | 2026-11-21 ～ 2026-11-22 |
> | 文档版本 | v1.0 |
> | 数据源 | [`deliverable/measurements.json`](deliverable/measurements.json)（所有数字的唯一来源） |
>
> **配套文档**（各有侧重，不重复）：
> [`kvcache-3fs-conclusion.md`](kvcache-3fs-conclusion.md) 是**决策版**；
> [`kvcache-3fs-e2e-test-plan.md`](kvcache-3fs-e2e-test-plan.md) 是**设计与数据全集**；
> 本文是**过程与交付版**。

---

## 目录

1. [执行摘要](#1-执行摘要)
2. [结论与投产建议](#2-结论与投产建议)
3. [软硬件环境](#3-软硬件环境)
4. [技术方案要点](#4-技术方案要点)
5. [测试案例设计](#5-测试案例设计)
6. [案例步骤与执行脚本](#6-案例步骤与执行脚本)
7. [实测结果与图表](#7-实测结果与图表)
8. [关键发现与缺陷](#8-关键发现与缺陷)
9. [方法学教训（评审重点）](#9-方法学教训评审重点)
10. [未验证边界](#10-未验证边界)
11. [投产交付清单](#11-投产交付清单)
12. [新人复现指南](#12-新人复现指南)
13. [附录](#13-附录)

---

## 1. 执行摘要

在无 GPU 的 3FS 生产集群上，完成了 KV-cache 落盘通路的**除端到端推理指标以外的全部验证**：
存储层性能、引擎层真实客户端、并发形态、容量与回收、元数据正确性、缺陷修复。

**核心判断：技术上可行。唯一的硬约束是「推理 Pod 如何拿到 USRBIO」，不是存储性能。**

| 维度 | 结论 | 关键实测 |
|---|---|---|
| 读性能 | **够** | 4 KiB 随机读 qd=32 达 **49.2k IOPS**（FUSE 仅 4 938，**10.0×**） |
| 读带宽（生产并发） | **够** | 真实页尺寸 **1.42–1.47 GiB/s**，j=8 触顶 |
| 写带宽（生产并发） | **够，不是瓶颈** | TP=1 `page=16`（896 KiB）**399 MiB/s**；`page=64` **779 MiB/s** |
| 写是否阻塞推理 | **不阻塞** | 后台线程 + 无上限队列，不进请求关键路径 |
| 多 rank 并发 | **无问题** | 8 进程 × 16 client = **128 ioring**，写 56 GiB 零错误 |
| 读尾延迟 | **可控** | 56 KiB/e=8 读 p99 **1.15 ms**；靠 `entries` 调，不靠页大小 |
| 容量回收 | **可预测** | 固定 **5 分钟**宽限期；稳态平台 = 删除速率 × 5 min × RF |
| 数据正确性 | **100%** | 引擎层批量写→读→逐页比对，**64/64 一致** |

**本次验证推翻了一个原方案的核心建议**：原方案（及我方初版结论）要求「必须加大 `page_size`」，
实测证明该结论建立在**单位错误**（把 `56 KiB` 当成页大小，实为 bytes/token）和
**测量口径错误**（单 client 代表 16 路并发）之上。详见第 8、9 节。

---

## 2. 结论与投产建议

### 2.1 可直接执行的决策

| # | 事项 | 决定 | 依据 |
|---|---|---|---|
| D1 | KV-cache 的 `page_size` | **按上游默认 `--page-size 64` 起步**，不阻塞 | 写 779 MiB/s，且是官方推荐值 |
| D2 | 推理 Pod 如何拿 USRBIO | **推理镜像自带 fuse 客户端**（D4，已固化为决策） | 集群零变更；Pod 独立 `/dev/shm` |
| D3 | `/dev/shm` 容量 | **按 `2 × page × entries × numjobs` 配置**，再留 2 倍余量 | 实测边界吻合该公式 |
| D4 | 客户端并发度 | **`numjobs=16` 可用；读在 j=8 已饱和**，无需再加 | 读 4.2× 后不再增长 |
| D5 | 读尾延迟 | **压 `entries` 而非页大小** | 同页 e32→e8，p99 37.6→8.75 ms |
| D6 | 容量规划 | **按峰值 + GC 待回收量**，不用 `df` | GC 固定 5 min；`df` 与逻辑用量差 23 GiB |

### 2.2 必须在投产前完成的事

1. **元数据服务补丁归属**（**唯一技术债**）：向上游提 PR 或自维护分支。
   缺陷是「页面打满 → HTTP 500」，补丁已就绪、29/29 测试通过，但**尚未合入**。
2. **按真实模型重算 `/dev/shm`**：参考实现的 1 GiB 只够 `page ≤ 896 KiB`；
   Qwen3-32B 这类 16 MiB 页需 **≥4 GiB**（详见 3.4）。
3. **确认 `bytes_per_page` 与 `--page-size` 一致**：这是**正确性**问题（读回偏移错位），不是性能问题。

### 2.3 上 GPU 后再补的事

端到端指标（TTFT / TPOT / goodput）是唯一能回答「到底省多少」的实验，本集群无 GPU 无法做。
建议一并补测 **多 Pod（跨节点）同时写**。

---

## 3. 软硬件环境

### 3.1 集群拓扑

```
                     ┌──────────────────────────── 10.0.0.0/24 (业务网) ───────────────────────────┐
                     │                                                                          │
        ┌────────────┴───────────┐          ┌──────────────────────┐        ┌─────────────────────┐
        │  master-01 10.0.0.59   │          │ master-02 10.0.0.60  │        │ master-03 10.0.0.61 │
        │  4 vCPU / 15 GiB       │          │ 4 vCPU / 15 GiB      │        │ 4 vCPU / 15 GiB     │
        │  - mgmtd               │          │ - mgmtd              │        │ - mgmtd             │
        │  - meta-main           │          │ - meta-main          │        │ - meta-main         │
        │  - storage (nvme2/3)   │          │ - storage (nvme2/3)  │        │ - storage (nvme2/3) │
        │  - fuse DS             │          │ - fuse DS            │        │ - fuse DS           │
        └────────────┬───────────┘          └──────────┬───────────┘        └──────────┬──────────┘
                     │                                 │                               │
                     └──────────── eRDMA 200G (erdma_0) ┴───────────────────────────────┘
                                        (active_mtu 1024, fw 0.2.0)

        控制/部署入口：157 (10.26.8.157)   资源池：96 targets / 48 chains / RF=2 / 3.0 TiB
```

| 项 | 实测值 | 采集方式 |
|---|---|---|
| 节点规格 | 3 × 4 vCPU / 15 GiB | `nproc`、`free -g` |
| OS / 内核 | Alibaba Cloud Linux 3.2104 U12.2 / 5.10.134-19.202.al8 | `kubectl get nodes -o wide` |
| 容器运行时 | containerd 2.3.3，k8s v1.36.3 | 同上 |
| **GPU** | **无**（无 `nvidia-smi`、无 device-plugin） | `kubectl get nodes -o json` |
| eRDMA | `erdma_0`，fw 0.2.0，`PORT_ACTIVE`，`active_mtu 1024` | `ibv_devinfo` |
| eRDMA 差异 | 157/158 `eRDMA (1)`；**159 `eRDMA (0)`** | 三台对比 |
| 3FS 容量 | 3.0 TiB | `df -h /mnt/3fs` |
| 副本 | 48 chains / **ReplicaCount 2** | `admin_cli list-chain-tables` |

### 3.2 磁盘拓扑（影响所有压测归因）

| 设备 | 挂载点 | 用途 | 是否可用于干净压测 |
|---|---|---|---|
| `nvme1n1` | `/data` | minio / nats / pg / redis | ❌ 生产占用 |
| `nvme2n1` | `/mnt/data0` | **3FS storage** | ❌ 生产占用 |
| `nvme3n1` | `/mnt/data1` | **3FS storage** | ❌ 生产占用 |

> **这条很重要**：所有盘的 IO 都与生产共享，**任何吞吐数字都不能归因到「3FS 本身能跑多快」**，
> 只能说「本集群在此负载下跑出了多少」。RF=1 实验因此无法在本集群做（详见第 10 节）。

### 3.3 软件栈与依赖

| 组件 | 版本 | 作用 |
|---|---|---|
| 3FS | `oe-487d710`（源码 tag） | 被测系统 |
| 压测基座 | **openEuler 24.03-LTS-SP1**（glibc ≥ 2.38） | **硬要求**：`libhf3fs_api_shared.so` 需要 `GLIBC_2.38` |
| alinux3（glibc 2.32） | ❌ | 实测无法加载 USRBIO 运行库 |
| SGLang | `/opt/sglang-src`（源码树） | 提供真实客户端 `Hf3fsUsrBioClient` |
| torch | 2.15.0+cpu | 仅需 CPU 版 |
| 压测镜像 | `registry.opic-dev.ccoe.vip:18700/opic/3fs-bench-t2:v0.9` | 含 torch + 编译链 |

### 3.4 USRBIO 的四个硬性前提（踩过的坑）

| # | 前提 | 不满足时的现象 |
|---|---|---|
| 1 | glibc ≥ 2.38 | 加载 `libhf3fs_api_shared.so` 失败 |
| 2 | `/dev/shm` 足够大 | **构造期** `ConnectionAbortedError`；**使用期 SIGSEGV** |
| 3 | RDMA provider 从宿主挂入 | 与内核驱动版本不匹配 → 初始化失败 |
| 4 | `max_sge=1` | eRDMA 的 `attr.max_sge=1`，默认 16 → `InvalidConfig` |

**`/dev/shm` 容量公式（本次修正，务必按此配置）**：

```
常驻 shm = 2 × bytes_per_page × entries × numjobs
```

| 配置 | 旧公式（漏 numjobs） | **真实需求** | 参考实现 1 GiB 是否够 |
|---|---|---|---|
| Qwen2.5-7B TP=1 `page=16`（896 KiB） | 14 MiB | **224 MiB** | ✅ 够（用 212 MiB） |
| Qwen2.5-7B TP=1 `page=64`（3.5 MiB） | 56 MiB | **896 MiB** | ⚠️ 勉强 |
| Qwen2.5-7B TP=4 `page=64`（896 KiB） | 14 MiB | **224 MiB** | ✅ 够 |
| **Qwen3-32B TP=8 `page=64`（16 MiB）** | 256 MiB | **4 096 MiB** | ❌ **不够，需 ≥8 GiB** |

实测边界（1 GiB `/dev/shm`、896 KiB 页、entries=8）：**第 74 个 client 成功（1036 MiB），
第 75 个失败（1050 MiB > 1024 MiB）**。见 [图 7](#fig7)。

---

## 4. 技术方案要点

### 4.1 被测链路（必须逐段可观测）

```
推理引擎
   │  page 级 KV 读写（batch_read / batch_write，一次 ≤ entries 页）
   ▼
SGLang HiCacheHF3FS（storage_hf3fs.py）
   │  numjobs 个独立 client + 同尺寸线程池；key→page_index 由元数据服务分配
   ├──────────────► 元数据服务（mini_3fs_metadata_server，HTTP）
   ▼
Hf3fsUsrBioClient（hf3fs_usrbio_client.py）
   │  /dev/shm 里建 iov → 挂载点建符号链接 → ioring prepare/submit/wait
   ▼
fuse daemon（hf3fs_fuse_main）
   │  IovTable::addIov → mmap 同一段 shm → RDMA 提交
   ▼
存储层（96 targets / 48 chains / RF=2，CRAQ head→tail 双写）
```

### 4.2 四个必须理解的设计要点

**要点 1：USRBIO 要求客户端与 fuse daemon 共享 `/dev/shm`**

注册是三步：客户端建 shm 文件 → 在 `<mnt>/3fs-virt/iovs/` 建符号链接 → daemon `stat()` 打开并 `mmap` 同一段。
所以**任何 hostPath / CSI 挂载的 Pod 都无法使用 USRBIO**（`EINVAL`）。

→ 这是决策 D2（镜像自带 fuse 客户端）的根本原因，也是**本次唯一的硬约束**。

**要点 2：写走后台线程，读走 prefetch 判决路径**

| 路径 | 代码位置 | 是否进请求关键路径 |
|---|---|---|
| 写 | `cache_controller.py:1719` `hicache-backup` 线程 + **无上限队列** | ❌ 不进（慢只排队） |
| 读 | `cache_controller.py:1581-1592` 查询 → `1631-1639` 判决 | ✅ **进**（scheduler 等命中数决定是否 revoke） |

→ **读延迟比写延迟更值得较真**，这是本次补测读路径的原因。

**要点 3：page 大小的正确算法**

```
bytes_per_token = 2(K,V) × layers × kv_heads/tp × head_dim × dtype_bytes
bytes_per_page  = bytes_per_token × page_size(tokens)
```

源码依据：`--page-size` 是「每页 token 数」（`arg_groups/fields/schedule.py:162`），
页字节 = `page_size × entry_bytes`（`mem_cache/kv/layout/mha.py:142-143`）。

| page_size | Qwen2.5-7B TP=1 | TP=4 | Qwen3-32B TP=4 |
|---|---|---|---|
| 16 | **896 KiB** | 224 KiB | 1 MiB |
| 64（上游推荐） | **3.5 MiB** | 896 KiB | 4 MiB |
| 128 | 7 MiB | 1.75 MiB | 8 MiB |

**要点 4：测试 Pod 必须自挂载，且不能把挂载点设为 WORKDIR**

`kubectl exec` 的 cwd 是镜像 WORKDIR。若设为 `/mnt/3fs`，**挂载一坏连 exec 都进不去**，
只能删 Pod。参考实现故意不挂 hostPath。

### 4.3 不变量（任何测试都不得破坏）

1. 不修改 `values.yaml`（以 157 线上为准）；helm upgrade 只用 `/opt/opic/3fs/chart` 且 `--server-side=false`。
2. 不给 `fuse-3fs` DS 开 `hostIPC`（会破坏安全边界与容量隔离）。
3. 不触碰生产数据的 target；压测数据统一放 `/mnt/3fs/bench/` 并在结束后清零。
4. 每轮测试前探测挂载健康（`stat`，不是 `/proc/mounts`）。

---

## 5. 测试案例设计

### 5.1 分层矩阵

| 层 | 目标 | 案例数 | 状态 |
|---|---|---|---|
| **T0** 环境与工具链 | 基线冻结、eRDMA 一致性、工具链可用 | 4 | ✅ |
| **T1** 存储层 | USRBIO 上界、写放大、长尾、GC、容量口径 | 6 | ✅ |
| **T2** KV-cache 数据通路 | 协议级、引擎级、矩阵、延迟、并发、元数据 | 12 | ✅ |
| **T3** 跨节点 | 远端 vs 本地命中 | 1 | ✅ |
| **T4** 端到端推理指标 | TTFT / TPOT / goodput | 1 | ⛔ **无 GPU，未执行** |

### 5.2 测试案例清单（可追溯到脚本）

| ID | 案例 | 目的 | 脚本 | 结果 |
|---|---|---|---|---|
| T1.1 | 4 KiB 随机读 USRBIO vs FUSE | 证明 USRBIO 的必要性 | `3fs-bench-t1.sh` | ✅ 10.0× @qd32 |
| T1.2 | 写放大 / RF=2 验证 | 容量规划前提 | 同上（diskstats 采集） | ✅ 2.026 |
| T1.3 | 30 min 长尾与漂移 | 稳定性 | `3fs-bench-t1.sh` | ✅ |
| T1.4b | 删除≠回收（观察） | 发现 GC 独立流程 | `3fs-bench-gc-write.py` | ✅ |
| T1.4c | GC 宽限期定量 | 容量规划公式 | `3fs-bench-gc-reclaim.sh` / `-churn.sh` | ✅ 固定 5 min |
| T2a | 协议级 `hf3fs_fuse.io` | 验证 USRBIO 原语 | 官方 `tests/fuse/usrbio.py` | ✅ |
| T2b | 引擎级真实客户端 | 端到端数据通路 | `3fs-bench-t2b.py` | ✅ 64/64 |
| T2-m | 页 × 批深度 × 复用率矩阵 | 参数选型 | `3fs-bench-t2-matrix.py` | ✅ 18/18 |
| T2-l | 延迟分位 p50/p99/p99.9 | 尾延迟 | `3fs-bench-t2-latency.py` | ✅ 9/9 |
| T2-wc | 写路径 iov 机制 | 归因瓶颈 | `3fs-bench-t2-write-coalesce.py` | ✅ |
| T2-wp | 写路径生产并发 | 修正测量口径 | `3fs-bench-t2-write-concurrency.py` | ✅ |
| T2-mp | 多进程并发写 | 真实 TP 形态 | `3fs-bench-t2-multiprocess.py` | ✅ 8×16 |
| T2-rc | 读路径生产并发 | 修正测量口径 | `3fs-bench-t2-read-concurrency.py` | ✅ |
| T2-cache | 读数字防虚高 | 排除缓存 | `3fs-bench-t2-read-cache-check.py` | ✅ |
| T2-shm | `/dev/shm` 容量契约 | 投产配置 | `3fs-bench-t2-shm-capacity.py` | ✅ 74/75 边界 |
| T2-shm2 | shm 耗尽失败形态 | 故障排查 | `3fs-bench-t2-shm-failure-mode.py` | ✅ 两种形态 |
| T2-md | 元数据语义 | 正确性 | `3fs-bench-t2-metadata.py` | ✅ 9/9 |
| T2-mdbug | 元数据缺陷复现 | 缺陷确认 | `3fs-bench-t2-metadata-bug.py` | ✅ 复现 |
| T2-mdfix | 补丁验证 | 修复确认 | `3fs-bench-t2-metadata-fix-test.py` | ✅ 29/29 |
| T2-pi | page_index 连续性 | 合并路线可行性 | `3fs-bench-t2-pageindex-runs.py` | ✅ 段长 1.00 |
| T2-G2 | USRBIO/FUSE 读门 | 验收门 | 同 T2b 口径 | ✅ 14.81× |
| T3 | 跨节点读 | 排除本地命中虚高 | `3fs-bench-t3-crossnode.py` | ✅ |
| T4 | 端到端推理 | TTFT/TPOT | ⛔ 无 GPU | **未执行** |

### 5.3 决策门（Go / No-Go）

| 门 | 判据 | 实测 | 结论 |
|---|---|---|---|
| G0 | 工具链可用 | USRBIO 冒烟通过 | ✅ |
| G1-a | 4 KiB 随机读 qd≥16 ≥ 3× | **10.0×** | ✅ |
| G1-b | 写放大 ≈ 2.0 ± 0.2 | **2.026** | ✅ |
| G1-c | 30 min 漂移 ≤ 10% | 通过 | ✅ |
| **G2** | 引擎层数据 100% 正确 + 有效读 ≥ 1.5× | **64/64** + **14.81×** | ✅ |
| G3 | 元数据无泄漏、命中率误差 ≤1 页 | 9/9 | ✅ |
| G4 | 端到端 TTFT 改善 | — | ⛔ 无 GPU |

---

## 6. 案例步骤与执行脚本

### 6.1 环境准备（一次性）

```bash
# 1) 构建压测镜像（在 157，已实测从零可重建）
TAG=v0.9 bash deploy/opic-k8s/scripts/build-3fs-bench-image.sh

# 2) 分发到节点（内网 CA 不受信，docker pull 会 x509 失败）
docker save registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9 | gzip -1 \
  | ssh root@10.26.8.159 "gunzip | docker load"

# 3) 部署压测 Pod（D4 参考实现，自带 fuse 客户端）
kubectl create ns 3fs-bench --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f deploy/opic-k8s/manifests/kvcache-bench-pod.yaml
kubectl -n 3fs-bench wait --for=condition=Ready pod/3fs-bench-t2 --timeout=240s
```

### 6.2 每个案例的标准步骤（五步法）

```bash
# ① 健康探测（必做，用 stat 不用 /proc/mounts）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- bash -lc \
  "grep -c hf3fs /proc/mounts && ls -d /mnt/3fs/3fs-virt/iovs"

# ② 拷贝脚本与源码树进 Pod
kubectl -n 3fs-bench cp deploy/opic-k8s/scripts/<script>.py 3fs-bench-t2:/tmp/

# ③ 执行（脚本内自带前置断言）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/<script>.py

# ④ 采集 /dev/shm 与挂载状态（排除资源耗尽导致的假失败）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- bash -lc "df -h /dev/shm; ls /mnt/3fs/bench"

# ⑤ 清理数据（不等 GC，直接删；GC 会按 5 min 宽限期回收）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- rm -rf /mnt/3fs/bench/*
```

### 6.3 Pod 清单要点（为什么这样写）

```yaml
spec:
  containers:
    - name: bench
      image: registry.opic-dev.ccoe.vip:18700/opic/3fs-bench-t2:v0.9
      securityContext: { privileged: true }     # 需要 mount FUSE + 访问 RDMA
      volumeMounts:
        - { name: dshm, mountPath: /dev/shm }   # 必须放大，公式见 3.4
        - { name: ibverbs-providers, mountPath: /usr/lib64/libibverbs, readOnly: true }
        - { name: erdma-lib, mountPath: /usr/lib64/liberdma.so.1.0.56.2, readOnly: true }
        - { name: rdma-devices, mountPath: /dev/infiniband }
        - { name: fuse-device, mountPath: /dev/fuse }
  volumes:
    - name: dshm
      emptyDir: { medium: Memory, sizeLimit: 1Gi }   # 按真实公式重算！
  # 注意：故意 *不* 挂 /mnt/3fs hostPath —— 那会破坏 USRBIO
```

### 6.4 关键脚本说明

| 脚本 | 读什么 | 输出什么 | 判据 |
|---|---|---|---|
| `3fs-bench-t1.sh` | 裸 USRBIO/FUSE | IOPS、延迟分位 | qd≥16 时 ≥3× |
| `3fs-bench-t2-matrix.py` | 真实客户端 | 18 用例吞吐/IOPS | 单调性 + 字节数校验 |
| `3fs-bench-t2-write-concurrency.py` | numjobs 并发 | 真实页尺寸写带宽 | 与单 client 对比 |
| `3fs-bench-t2-multiprocess.py` | 多进程 | 聚合带宽、错误数 | 零错误 + 挂载健康 |
| `3fs-bench-t2-read-concurrency.py` | numjobs 并发 | 读带宽 + p99 | j 饱和点 |
| `3fs-bench-t2-shm-capacity.py` | 构造 client | 成功/失败边界 | 与公式吻合 |
| `3fs-bench-t2-metadata-fix-test.py` | 补丁 | 29 项断言 | 全绿 |

---

## 7. 实测结果与图表

> 所有图由 `deploy/opic-k8s/scripts/gen-kvcache-charts.py` 从
> `deliverable/measurements.json` 生成，**数字不手抄**。

### <a id="fig1"></a>7.1 USRBIO 的价值在并发，不在单次延迟

![USRBIO vs FUSE](deliverable/figs/fig01-usrbio-vs-fuse.svg)

| qd | USRBIO IOPS | FUSE IOPS | 比值 | USRBIO p99 | FUSE p99 |
|---|---|---|---|---|---|
| 1 | 2 378 | 2 403 | **1.0×** | 1.05 ms | 0.76 ms |
| 16 | 28 200 | 5 005 | 5.6× | 1.25 ms | 5.47 ms |
| **32** | **49 200** | 4 938 | **10.0×** | **1.47 ms** | 11.1 ms |

**三条含义**：
1. **qd=1 时 USRBIO 不比 FUSE 快**（1.0×）——「USRBIO 一定更快」是错的。
2. 差距在**扩展性**：USRBIO 提升 20.7×，FUSE 只 2.05× 且已饱和。
3. → **必须用 USRBIO，且 `iodepth ≥ 16`**；只加线程没用。

### <a id="fig2"></a>7.2 写带宽：单 client 低估 3 倍，页大小仍是主因

![写并发](deliverable/figs/fig02-write-concurrency.svg)

| 配置 | 页大小 | 写带宽（16 client） |
|---|---|---|
| Qwen2.5-7B TP=1 `page=16` | 896 KiB | **398.8 MiB/s** |
| Qwen2.5-7B TP=1 `page=64` | 3.5 MiB | **779.3 MiB/s** |
| Qwen2.5-7B TP=4 `page=16` | 224 KiB | 138.4 MiB/s |
| Qwen2.5-7B TP=4 `page=64` | 896 KiB | 379.7 MiB/s |
| 天花板（对齐 4 MiB） | 4 MiB | 809.3 MiB/s |

对照：同一 56 KiB 压力点页，单 client 16 MiB/s → 16 client 仅 40.7 MiB/s（放大 2.5× 就饱和）。

### <a id="fig3"></a>7.3 写机制归因：瓶颈是每个 iov 的提交成本

![iov 机制](deliverable/figs/fig03-iov-mechanism.svg)

固定 56 KiB 页、28 MiB 总量，只改「每 K 页合并成 1 个 iov」：

| K | iov 数 | 写带宽 | 倍数 |
|---|---|---|---|
| 1（现状） | 512 | 19.5 MiB/s | 1.0× |
| 8 | 64 | 101.4 | 5.2× |
| 32 | 16 | 178.0 | 9.1× |
| **64** | **8** | **224.8** | **11.5×** |

**已排除 chunk 对齐解释**：64 KiB 完整 chunk 与 56 KiB 部分写都是 **3.47–3.48 ms/iov**（entries=1）。
→ 是**每 iov 的固定提交成本**，不是「页小于 chunk」。

> **一条被否掉的优化路线**：既然瓶颈是 iov 数，「合并连续页」理论上可绕过 page_size。
> 但元数据分配器 `free_pages.pop()` 在稳态 churn 后使 page_index **完全碎片化**
> （实测平均连续段长 **1.00**，冷启动才是 64.00），故**只在空集群有效，生产不可用**。

### <a id="fig4"></a>7.4 读带宽：j=8 触顶，且与页大小无关

![读并发](deliverable/figs/fig04-read-concurrency.svg)

| numjobs | 读带宽 | 放大 |
|---|---|---|
| 1 | 565 MiB/s | 1.0× |
| 4 | 1 788 | 3.2× |
| **8** | **2 363** | **4.2×** |
| 16 | 2 101 | 3.7×（已饱和，略降） |

真实页尺寸在 16 client 下都是 **1.42–1.47 GiB/s**（896 KiB 与 3.5 MiB 几乎一样）。
→ **读没有每 iov 的元数据开销，瓶颈在链路**；加 client 到 8 就够。

### <a id="fig5"></a>7.5 读尾延迟由 `entries` 决定，不是页大小

![读延迟](deliverable/figs/fig05-read-latency.svg)

| 页 | entries | p50 | p99 |
|---|---|---|---|
| 56 KiB | 8 | 0.69 ms | **1.15 ms** |
| 56 KiB | 32 | 0.99 ms | 1.32 ms |
| 224 KiB | 32 | 4.37 ms | 7.49 ms |
| 896 KiB | 8 | 4.03 ms | **8.75 ms** |
| **896 KiB** | **32** | 19.63 ms | **37.57 ms** |

> 896 KiB/e=32 在 4 次重复中 p99 = 36.4–38.0 ms（稳定），另有 1 次抖到 **68.8 ms**。
> 如实记录：该配置的长尾可能到 69 ms。

### <a id="fig6"></a>7.6 容量回收：固定 5 分钟宽限期

![GC](deliverable/figs/fig06-gc-reclaim.svg)

| 客户端写入 | 文件数 | 回收耗时 |
|---|---|---|
| 256 MiB | 256 | 319 s |
| 1 GiB | 1 024 | 319 s |
| 4 GiB | 4 096 | 319 s |
| 4 GiB（4 MiB/文件） | 1 024 | 318 s |

**数据量 16 倍、文件数 16 倍，回收时间完全一样** → 是固定宽限期（`gc_file_delay = 5_min`）。

稳态 churn（3.82 GiB/min）：`UsedSize` 稳定在 **38.1–40.0 GiB**（预测 38.2，误差 4.7%），
停止后 **305 s** 排空 → **GC 能跟上**。

**容量公式**：`常驻待回收 ≈ 删除速率 × 5 min × RF`

### <a id="fig7"></a>7.7 `/dev/shm` 容量契约

![shm](deliverable/figs/fig07-shm-capacity.svg)

1 GiB 容量、896 KiB 页、entries=8，每 client 14.0 MiB：
**第 74 个成功（1036 MiB），第 75 个失败（1050 MiB > 1024 MiB）** —— 与
`2 × page × entries × numjobs` 吻合到一个 client 的精度。

### <a id="fig8"></a>7.8 多进程并发（真实 TP 形态）

![多进程](deliverable/figs/fig08-multiprocess.svg)

| 形态 | ioring 对 | 写入量 | 带宽 | 结果 |
|---|---|---|---|---|
| 1 进程 × 16 | 16 | 7.0 GiB | 207 MiB/s | 数据一致 |
| 2 进程 × 16 | 32 | 14.0 GiB | 336 MiB/s | 数据一致 |
| 4 进程 × 16 | 64 | 28.0 GiB | 505 MiB/s | 数据一致 |
| **8 进程 × 16** | **128** | **56.0 GiB** | **575 MiB/s** | **8/8 零错误** |

→ **多 rank 并发不是问题**。历史上的 `EIO` 来自**异种客户端争抢同一挂载点**（如 fio 走 FUSE
与 USRBIO 同时跑），不是并发数。

### 7.9 读数字不是缓存虚高（本图无，数据如下）

fuse 的 `enable_read_cache` 默认 **true** 且生产未覆盖，故必须排除：

| 检查 | 结果 |
|---|---|
| 同一 224 MiB 连读 4 遍 | 1 817 / 1 730 / 1 628 / 1 691 MiB/s（**无加速**） |
| 4 GiB 顺序读 | 1 560 MiB/s |

→ USRBIO 的 ioring 路径**绕过 FUSE page cache**，读数字真实。

### 7.10 跨节点与时延稳定性

- **跨节点**：远端 1 578 vs 本地命中 1 481 MiB/s → 本地副本**无可测收益**，数字无虚高。
- **不稳定性（必须记录）**：同一文件同一参数的读吞吐会在 **1 282–3 541 MiB/s** 间波动，
  取决于数据是否刚被写入。**因此矩阵表内的读数字只能用于同一实验内部横向比较，
  不能当绝对值引用。**

---

## 8. 关键发现与缺陷

### 8.1 上游缺陷（已修复，待合入）

| 缺陷 | 根因 | 影响 | 状态 |
|---|---|---|---|
| 页面打满后 **HTTP 500** | `RankMetadata.reserve_and_allocate_page_indices` 对空字典 `popitem()` → `KeyError` | KV 高频淘汰时元数据服务崩溃 | **补丁就绪**：改为返回 `(False, -1)` 背压；29/29 测试通过 |
| `reserve` 后未 `confirm` 的页**永久泄漏** | 无 TTL 回收 | 客户端崩溃即泄漏 | 同上补丁修复 |

**为什么用 `(False, -1)` 而不是 4xx**：现有客户端只判 `idx >= 0`，返回背压可**客户端零改动**。

### 8.2 我方文档缺陷（已修正，评审重点）

| 缺陷 | 严重性 | 修正 |
|---|---|---|
| `/dev/shm` 公式漏 `numjobs` | **高**（低估 16 倍 → 生产 Pod 挂死） | 已改 `decisions.md` D4、Pod 清单、结论报告 |
| 把 `56 KiB` 当页大小 | **高**（结论反转） | 已改 T2.0 表 + 单位说明 |
| 单 client 代表 16 路并发 | **高**（低估写 3 倍） | 已补生产口径重测 |
| 读路径同样单 client | 中 | 已补读并发重测 |

### 8.3 三个反直觉的运维事实（建议写进值班手册）

1. **`df` 不能判断容量**：清理后 `UsedSize` 回 25.45 GiB，`df` 仍报 48.66 GiB（差 23 GiB）。
   → 一律用 `list-targets` 的 `UsedSize` 或 exporter 指标。
2. **删除 ≠ 空间立即回来**：固定 5 分钟宽限期，稳态平台 = 删除速率 × 5 min × RF。
3. **写 2 GiB 会让容量涨 4 GiB**：RF=2 双写，写放大实测 2.026。

---

## 9. 方法学教训（评审重点）

> 这一节是**最有培训价值**的部分。本次验证多次因方法学缺陷得出**方向性错误**的结论，
> 全部记录在此，避免重犯。

### 9.1 单位错误导致结论反转

把 `56 KiB`（bytes/token）当成 Qwen2.5-7B `page=16` 的页大小（实为 **896 KiB**），
据此得出「必须加大 page_size」。**错误的影响不是 10%，是 16 倍。**

> **教训**：任何「每 X」的量，先确认 X 是什么。写下来、让第二个人看。

### 9.2 测量对象与生产形态不一致

只测 1 个 client，而生产是 `numjobs` 个。**写带宽低估 3 倍。**

> **教训**：测之前先读生产代码的构造与提交路径，确认「我测的就是它跑的」。

### 9.3 在已损坏的环境上继续测试，把环境问题误判为系统缺陷

8 进程测试「8/8 全失败」，差点写成「TP=8 不可行」。真实原因是**前一个实验把 Pod 挂载弄坏了**。

> **教训**：
> ① 健康判据用 `stat`，不要读 `/proc/mounts`（挂载死了那行还在）；
> ② 每个用例前探测，不健康就拒跑；
> ③ 出现「全失败」时先怀疑环境，再怀疑被测系统。

### 9.4 两个配置测出一样的结果，先怀疑配置没生效

矩阵的「复用率」维度第一次测错：`reuse_pct` 的计算实际把 512 个 offset 全包含了，
所以 0% 与 90% 必然一样。

> **教训**：每个维度都要有一条「能证明该维度真的改变了输入」的断言。

### 9.5 测试全绿 ≠ 路径覆盖

补丁第一版 29 项测试全绿，但仍有一个 bug：`_, page_index = self.pending.pop(key)`
把时间戳当成了页索引。加场景 F 后暴露。

> **教训**：测试绿只证明「测到的路径没问题」，不证明「该测的都测了」。

### 9.6 缓存导致的假数字

第一次没加 `O_DIRECT`，FUSE 报 7 272 MiB/s，得出「USRBIO 只有 FUSE 的 0.30×」的相反结论。
文件刚写过，数据还在 page cache。

> **教训**：任何 FUSE 对照必须 `O_DIRECT`，否则测的是内存带宽。
> 同理，USBIO 的读数字也要显式验证「不是缓存」（本次已做，见 7.9）。

---

## 10. 未验证边界

> **不要把这一节的内容当成已验证。** 评审时应把这四条作为已知风险接受。

| 项 | 为什么没做 | 风险 | 建议 |
|---|---|---|---|
| **端到端 TTFT/TPOT/goodput** | 集群**无 GPU** | 高：唯一能回答「省多少」的实验 | 上 GPU 后立即补测 |
| 完整 `HiCacheHF3FS` 引擎级端到端 | 硬依赖 `triton`/GPU 栈 | 中 | 同上 |
| **多 Pod（跨节点）同时写** | 本次 128 ioring 都在同一 Pod | 中 | 上 GPU 后一并测 |
| RF=1 的吞吐/延迟收益 | 需独立硬件（无干净盘、资源不足） | 低（容量收益可由结构确定） | 需独立环境 |

**RF=1 的结论**：容量收益 ≈ 1.0 可由 `ReplicaCount` 结构确定（**推导值，非实测**）；
吞吐收益**未测**。本集群 96 target 全在 2 副本 chain 上，且两块数据盘都被生产占用，
默认资源请求需 18.4 GiB / 4.1 vCPU，超过全集群空闲的 10.2 GiB / 2.9 vCPU。

---

## 11. 投产交付清单

### 11.1 投产前必查（逐项打勾）

- [ ] 推理镜像基座 **glibc ≥ 2.38**（openEuler 24.03）
- [ ] 镜像内含 `hf3fs_fuse_main`、`libfuse3.so.3`、`libhf3fs_api_shared.so`
- [ ] **`/dev/shm` 按 `2 × page × entries × numjobs` 配置**，并留 2 倍余量
- [ ] RDMA provider 从宿主挂入（`/usr/lib64/libibverbs/`、`/etc/libibverbs.d/`）
- [ ] `max_sge = 1`
- [ ] `fuse_main.toml` 里的 `mgmtd-3fs` 已改写为可路由 IP
- [ ] **镜像 WORKDIR 不是 3FS 挂载点**
- [ ] 配置 JSON 的 `bytes_per_page` 与 `--page-size` **一致**
- [ ] 元数据服务补丁已合入（或已决定自维护分支）
- [ ] 容量告警基于 `UsedSize`，不是 `df`
- [ ] 容量规划含 GC 待回收量（删除速率 × 5 min × RF）

### 11.2 推荐参数（Qwen2.5-7B 类）

| 参数 | 推荐值 | 理由 |
|---|---|---|
| `--page-size` | **64** | 上游默认；写 779 MiB/s |
| `numjobs` | **16** | 写满血；读在 8 已饱和，16 无害 |
| `entries` | **8** | 读尾延迟最优（e=32 时 p99 达 37.6 ms） |
| `/dev/shm` | `2 × 3.5 MiB × 8 × 16 × 2 = 1.75 GiB` | 公式 + 2 倍余量 |

### 11.3 监控指标

| 指标 | 来源 | 告警建议 |
|---|---|---|
| 逻辑用量 | `list-targets` 的 `UsedSize` | 容量阈值 + 增长速率 |
| GC 进度 | `admin_cli gc-list` | 长时间不推进 |
| 读 p99 | 客户端 metrics（`enable_storage_metrics`） | 按 SLO |
| 写队列长度 | `hicache-backup` 队列 | **持续增长说明写入跟不上** |

---

## 12. 新人复现指南

### 12.1 从零复现的最小路径（约 1 小时）

```bash
# 前置：能 ssh 到 157，有 kubectl 权限
ssh root@10.26.8.157

# ① 确认集群健康
kubectl -n 3fs get tfsc                 # 期望 Ready / 96 targets / 48 chains

# ② 建压测 Pod
kubectl apply -f /tmp/kvcache-t2-pod.yaml
kubectl -n 3fs-bench wait --for=condition=Ready pod/3fs-bench-t2 --timeout=240s

# ③ 拷源码树（脚本依赖 /src/python）
kubectl -n 3fs-bench cp /opt/sglang-src/python 3fs-bench-t2:/src-tmp
kubectl -n 3fs-bench exec 3fs-bench-t2 -- bash -lc "mkdir -p /src; mv /src-tmp /src/python"

# ④ 跑一个最快出结果的案例：读并发
kubectl -n 3fs-bench cp deploy/opic-k8s/scripts/3fs-bench-t2-read-concurrency.py \
  3fs-bench-t2:/tmp/
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-read-concurrency.py

# ⑤ 清理
kubectl -n 3fs-bench exec 3fs-bench-t2 -- rm -rf /mnt/3fs/bench/*
kubectl -n 3fs-bench delete pod 3fs-bench-t2
```

### 12.2 复现时的自检清单

- [ ] 挂载健康（`stat` 三个路径都通）
- [ ] `/dev/shm` 容量够（`df -h /dev/shm` vs 公式）
- [ ] 脚本报的页大小与 `bytes_per_page` 一致
- [ ] 数据目录写完后已清理
- [ ] `UsedSize` 回到 0（或等待 GC 5 分钟）

### 12.3 常见故障与处置

| 现象 | 原因 | 处置 |
|---|---|---|
| `Transport endpoint is not connected` | 挂载已坏（常见于 shm 打满后） | **删 Pod 重建**；exec 会因 WORKDIR 失败 |
| `SIGSEGV` 无 Python 异常 | shm 使用期越界 | 检查 `2 × page × entries × numjobs` |
| `ConnectionAbortedError` | shm 构造期耗尽 | 同上 |
| `EINVAL` 注册 iov | hostPath 挂载的 Pod 用 USRBIO | 改用自带 fuse 客户端形态 |
| 读带宽异常高 | 命中 page cache | 用 `O_DIRECT` 或分层验证 |
| 8 进程全失败 | **先查挂载是否已坏** | 重启 Pod 重测 |

---

## 13. 附录

### 附录 A：交付物清单

| 类别 | 路径 | 说明 |
|---|---|---|
| **本文档** | `docs/opic-k8s/kvcache-3fs-validation-report.md` | 交付主文档 |
| 数据源 | `deliverable/measurements.json` | 所有数字的唯一来源 |
| 图表 | `deliverable/figs/*.svg` | 8 张，矢量可打印 |
| 图表生成 | `deploy/opic-k8s/scripts/gen-kvcache-charts.py` | 从 JSON 重新生成 |
| 决策版 | `docs/opic-k8s/kvcache-3fs-conclusion.md` | 面向管理层 |
| 设计全集 | `docs/opic-k8s/kvcache-3fs-e2e-test-plan.md` | 24 个案例的完整设计 |
| 架构决策 | `docs/opic-k8s/decisions.md` | D4 等决策记录 |
| 脚本 | `deploy/opic-k8s/scripts/3fs-bench-*.py` | 22 个可复现脚本 |
| Pod 清单 | `deploy/opic-k8s/manifests/kvcache-bench-pod.yaml` | D4 参考实现 |
| 上游补丁 | `deploy/opic-k8s/scripts/sglang-patches/` | 补丁 + PR 草案 |

### 附录 B：术语表

| 术语 | 含义 |
|---|---|
| **USRBIO** | 3FS 用户态 RDMA I/O 接口，绕过内核，收益在并发 |
| **iov / ioring** | USRBIO 的共享内存缓冲 / 提交环，**挂载点级资源** |
| **page_size** | SGLang 的**每页 token 数**，不是字节数 |
| **bytes_per_page** | 页字节数 = `bytes_per_token × page_size`，TP 切分后再除 |
| **numjobs** | 生产并发 client 数（默认 16），每个都有自己的 shm 与 ioring |
| **entries** | 单次 batch 的最大页数（批深度） |
| **RF / ReplicaCount** | 副本数，本集群 = 2 |
| **GC 宽限期** | 删除后固定 5 分钟才真正回收 |

### 附录 C：外部数字的引用条件

原方案附件中的数字**不能直接当成本集群目标值**，因为测试条件不同：

| 附件数字 | 出处条件 | 本集群 |
|---|---|---|
| 「单副本」 | 单套数据仓库 | **RF=2**（写放大 2.026） |
| 各种吞吐 | 未给出硬件/并发 | 必须按本集群实测值 |
| 1600 GB/s 级 | 大集群 | 本集群 3.0 TiB |

**原则**：未实测的数字一律标注；外部数字必须带测试条件；推导值必须标注为推导值。

---

## 文档维护

| 项 | 说明 |
|---|---|
| 数字变更流程 | 只改 `measurements.json` → 重跑 `gen-kvcache-charts.py` → 图表自动更新 |
| 新增案例 | 在 `measurements.json` 加节 + 在本文件第 5 节登记 + 脚本入 `scripts/` |
| 评审关注点 | 第 8、9 节（缺陷与方法学教训）是本次最有价值的部分 |
| 关联文档 | 三份文档数字如有冲突，以 `measurements.json` 为准 |
