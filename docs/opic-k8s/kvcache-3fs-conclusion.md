# 3FS 承载 KV-cache：结论与建议

> 面向决策者。技术细节、原始数据与复现方式见
> [`kvcache-3fs-e2e-test-plan.md`](./kvcache-3fs-e2e-test-plan.md)（1640 行）。
> 本文所有数字均为 **2026-11-21 / 11-22 在 opic-3fs 生产集群实测**，未实测的项一律标注。
>
> **修订记录（2026-11-22）**：初版「必须加大 page_size」的结论基于一个**单位错误**——
> 把 `56 KiB`（bytes/token）当成了 Qwen2.5-7B `page=16` 的页大小（实际是 **896 KiB**），
> 且只测了 1 个客户端（生产是 **16 路并发**）。决策 1 已据实测重写，见下文。

---

## 一、一句话结论

**技术上可行。真正的硬约束只有一个：推理 Pod 如何拿到 USRBIO（决策 2）。**
写路径不是瓶颈——按真实模型配置 + 生产默认并发，落盘带宽 **399–779 MiB/s**，
且写发生在独立后台线程里，**不阻塞推理**。page 尺寸只需「别配错」，不需要为性能妥协。

---

## 二、能力判断

| 问题 | 结论 | 关键证据 |
|---|---|---|
| 3FS 够快吗？ | **够** | 4 KiB 随机读 qd=32：**49.2k IOPS**，p99 1.47 ms |
| 比直接用挂载点（FUSE）快多少？ | **10×（高并发时）**，但**低并发无差异** | qd=1 时 2 378 vs 2 403 IOPS（打平）；qd=32 时 49.2k vs 4 938 |
| 引擎层（SGLang 真实客户端）能用吗？ | **能，数据 100% 正确** | 64 个 bf16 KV 页 batch 写→读→比对，**64/64 一致** |
| 读性能在跨节点场景成立吗？ | **成立，无虚高** | 远端 1578 vs 本地 1481 MiB/s（本地副本无可测收益） |
| 读在真实并发下够快吗？ | **够，但 j=8 触顶** | 生产口径（16 client）：**1.42–1.47 GiB/s**，且与页大小基本无关。numjobs 从 1 加到 8 提升 4.2×，到 16 反而略降 |
| 尾延迟可控吗？ | **可控，但要压 `entries`** | 生产并发下读 p99：56 KiB/e=8 **1.15 ms**；896 KiB/e=32 高达 **37.6 ms**（e=8 时仅 8.75 ms） |
| 读数字会不会是缓存虚高？ | **不会** | 同一批数据连读 4 遍 1817→1691 MiB/s 无加速；4 GiB 顺序读 1560 MiB/s。USRBIO 绕过 FUSE page cache |
| 写入呢？ | **够用，不是瓶颈** | 真实配置（Qwen2.5-7B TP=1 `page=16` = 896 KiB）**399 MiB/s**；`page=64` **779 MiB/s**（16 路并发） |
| 写会不会拖慢推理？ | **不会** | 写走 `hicache-backup` 后台线程 + **无上限队列**（`cache_controller.py:547,1719`），不进请求关键路径 |
| 多 rank（多进程）同时写会互相挤占吗？ | **不会** | 8 进程 × 16 client = **128 个 ioring**，写 **56 GiB**，8/8 成功、零错误、**575 MiB/s** |

---

## 三、一个必须现在决定的事 + 一条需要拨正的认知

只有 **决策 2（USRBIO 接入方式）** 是真硬约束，必须在设计阶段定。
**决策 1（page 尺寸）不是阻塞项**——初版把它列成「必须现在决定」，是建立在错误的性能数据上。

### 决策 1：KV-cache 的 page 尺寸（**已修正，结论反转**）

#### 先纠正一个会误导决策的单位错误

初版把 `56 KiB` 当成「Qwen2.5-7B `page=16` 的实际页大小」，**这是错的**。
`56 KiB` 是 **bytes/token**（每 token 的 KV 字节数），不是页大小：

```
bytes/token = 2(K,V) × layers × kv_heads × head_dim × dtype_bytes
            = 2 × 28 × 4 × 128 × 2  = 57 344 B  = 56 KiB/token   ← Qwen2.5-7B

页大小 = bytes/token × page_size(tokens)
```

源码依据：`page_size` 的语义是「**每页的 token 数**」
（`arg_groups/fields/schedule.py:162`），落盘页字节数是
`page_size × entry_bytes`（`mem_cache/kv/layout/mha.py:142-143`）。

| page_size（token） | Qwen2.5-7B TP=1 | Qwen2.5-7B TP=4 | Qwen3-32B TP=4 |
|---|---|---|---|
| 16 | **896 KiB** | 224 KiB | 1 MiB |
| 64（上游推荐） | **3.5 MiB** | 896 KiB | 4 MiB |
| 128 | 7 MiB | 1.75 MiB | 8 MiB |

所以「Qwen2.5-7B 默认 `page=16`」落盘的是 **896 KiB/页**，
正是初版表里 `896 KiB` 那一行（188–378 MiB/s），**不是 20 MiB/s 那一行**。

#### 再纠正一个测量口径错误

初版的写带宽只测了 **1 个** `Hf3fsUsrBioClient`。但生产路径是
**`numjobs` 个独立 client + 同尺寸线程池**并行提交
（`storage_hf3fs.py:240-253`，默认 `numjobs=16, entries=8`）。
单 client 会把写带宽**低估约 3 倍**。

按生产口径重测（16 路并发，每用例 512 MiB）：

| 配置 | 页大小 | 实测写带宽 |
|---|---|---|
| Qwen2.5-7B TP=1 `page=16` | 896 KiB | **399 MiB/s** |
| Qwen2.5-7B TP=1 `page=64` | 3.5 MiB | **779 MiB/s** |
| Qwen2.5-7B TP=4 `page=16` | 224 KiB | 138 MiB/s |
| Qwen2.5-7B TP=4 `page=64` | 896 KiB | 380 MiB/s |
| （对照）单 client，56 KiB 页 | 56 KiB | 16–43 MiB/s |
| （天花板）对齐 4 MiB | 4 MiB | 809 MiB/s |

#### 所以结论是什么

1. **默认配置没有性能问题**。TP=1 用 `page=16` 就有 399 MiB/s。TP 切分后每 rank 页更小、
   单 rank 带宽随之下降（TP=4 `page=16` → 138 MiB/s），但每个 rank 也**只写自己那一份**，
   所以要看的是「单 rank 写单 rank 的字节数」。上表按固定 512 MiB 总量测，是为了让**页大小**
   成为唯一变量；真实 TP=4 场景的墙钟时间需按 per-rank 字节数换算（推导，未实测）。
   多 rank（多进程）同时落盘**已实测不互相挤占**：8 进程 × 16 client、128 个 ioring、
   写 56 GiB、575 MiB/s、零错误。见第六节。
2. **`page=64` 仍有价值，但收益从「3–6 倍」降到「约 2 倍」**（399 → 779 MiB/s，
   TP=4 是 138 → 380）。且它是**上游官方推荐值**（`hf3fs/docs/README.md:63`）。
3. **不需要为了写性能去改 page 尺寸**。写是后台异步的，队列无上限，慢只会让队列变长。
4. **真正的风险是配错**：`bytes_per_page`（配置 JSON）与 `--page-size` 必须一致，
   否则读回偏移错位。这是正确性问题，不是性能问题。

> **推荐**：沿用上游文档的 `--page-size 64`（TP=1 时 3.5 MiB/页，779 MiB/s），
> 同时满足「性能好」和「与官方配置一致、少踩坑」。若显存/碎片敏感必须用 `page=16`，
> 896 KiB/页（399 MiB/s）同样够用，**不必**为性能让步。

> ⚠️ **仍然成立的反向发现**：大页 + 大批会在**读**路径排队。
> 生产并发下实测：896 KiB 在 `entries=32` 时读 p99 升到 **37.6 ms**（`entries=8` 时 8.75 ms）；
> 56 KiB 页在 `entries=8` 时读 p99 仅 **1.15 ms**。
> 该配置 4 次重复为 36.4–38.0 ms，但**长尾能抖到 68.8 ms**（见过 1 次）。
> 这一条与 page 尺寸的关系弱于与 **entries（批深度）** 的关系，优先调 `entries`。

### 决策 1 附：读路径同样要按生产口径看（**2026-11-22 补测**）

读的性能此前也只测了 1 个 client，与写是一模一样的口径错误。按 16 client 重测：

| 项 | 实测 |
|---|---|
| 真实模型页尺寸的读带宽 | **1.42–1.47 GiB/s**，且**与页大小基本无关** |
| 读随 numjobs 放大 | j=1 565 → **j=8 2 363 MiB/s（4.2×）** → j=16 2 101（**已饱和，略降**） |
| 读 p99（生产并发） | 56 KiB/e=8 **1.15 ms**；896 KiB/e=8 8.75 ms；896 KiB/e=32 **37.6 ms**（4 次重复 36.4–38.0，另有 1 次抖到 68.8） |
| 是否缓存虚高 | **否**：连读 4 遍 1817→1691 MiB/s 无加速；4 GiB 顺序读 1560 MiB/s |

**三条工程含义**：

1. **加 client 到 8 就够了**，继续加到 16 不会更快（读的共享瓶颈比写更早到）。
2. **读带宽与页大小无关**，所以读这条不参与 page 尺寸决策——决策只看写和显存。
3. **控读尾延迟靠 `entries` 而不是页大小**：同一 896 KiB 页，`entries` 32→8
   把 p99 从 37.6 ms 压到 8.75 ms。

### 决策 2：推理 Pod 如何拿到 USRBIO

**问题**：USRBIO 要求「发起 I/O 的进程」与「fuse daemon」**共享同一个 `/dev/shm`**。
集群的 `fuse-3fs` DaemonSet 没有 `hostIPC`，其 `/dev/shm` 是 Pod 私有 tmpfs。
因此**任何用 hostPath / CSI 挂载 3FS 的 Pod 都无法使用 USRBIO**（注册 iov 返回 `EINVAL`）。

**已决定并验证**：**推理镜像自带 fuse 客户端**（见 `decisions.md` D4）。
已在本集群以真实 Pod 跑通，集群侧零变更。

**落地时必须注意的 4 个细节**（全部踩过坑，已修复）：

1. **基座必须 glibc ≥ 2.38**（openEuler 24.03）。alinux3 的 2.32 **不行**。
2. **`/dev/shm` 必须显式放大，且公式要乘 `numjobs`**。K8s 默认 64 MiB；
   真实占用是 `2 × page × entries × numjobs`（每个 client 都要自己那一份，
   `hf3fs_usrbio_client.py:88-93` 建 shm，`storage_hf3fs.py:240-242` 建 `numjobs` 个）。
   **只算 `page × entries × 2` 会把需求低估 16 倍**（TP=1 page=16 真实需 224 MiB，不是 14 MiB）。
   不够时两种形态：构造期抛 `ConnectionAbortedError`，或使用期**直接 SIGSEGV**（无 Python 异常）。
   两者都会让 Pod 内挂载变成 `Transport endpoint is not connected`，只能删 Pod 重建。
3. **RDMA provider 必须从宿主挂入**（`/usr/lib64/libibverbs/`、`/etc/libibverbs.d/`），
   不能打进镜像——provider 与内核驱动版本强绑定。
4. **`max_sge` 必须显式设 1**。eRDMA 的 `attr.max_sge = 1`，默认 16 会 `InvalidConfig`。

参考实现：`deploy/opic-k8s/manifests/kvcache-bench-pod.yaml`。

---

## 四、运维必须知道的三个「反直觉」事实

这三条都会在故障排查时误导判断，**建议写进值班手册**。

### 1. `df` 不能用来判断容量

清理后文件数为 0、3FS 自身 `UsedSize` 回到 25.45 GiB，但 `df` 仍报 **48.66 GiB**（差 23 GiB）。
因为 `df` 取的是**底层 SSD 剩余**，不是逻辑用量，且带缓存。

→ **容量告警与规划一律用 `list-targets` 的 `UsedSize` 或 exporter 指标**。

### 2. 删除文件 ≠ 空间立即回来，但它是**可预测的**

3FS 的删除不是同步回收：inode 进入 GC 目录后，有 **固定 5 分钟宽限期**
（源码默认 `gc_file_delay = 5_min`，线上 `meta-main-3fs` 未覆盖该配置）。

实测（2026-11-22，受控对照）：

| 客户端写入 | 文件数 | 回收耗时 |
|---|---|---|
| 256 MiB | 256 | 319 s |
| 1 GiB | 1 024 | 319 s |
| 4 GiB | 4 096 | 319 s |
| 4 GiB（4 MiB/文件） | 1 024 | 318 s |

**数据量 16 倍、文件数 16 倍，回收时间完全一样** —— 它是固定宽限期，不是按量线性。

稳态 churn（持续「写 1 GiB → 立即删」，28 轮 / 约 7.5 分钟）：`UsedSize` 涨到
**38–40 GiB 后形成平台**并保持不变，停止淘汰后 **305 s 排空**。
预测值 `删除速率 × 5 min × 2 ≈ 38 GiB`，实测 40 GiB（差 4.7%）。

→ **容量规划用这一条**：

```
常驻待回收上限 ≈ 删除速率（客户端字节/min） × 5 min × 2（RF=2）
```

淘汰 1 GiB/min 的 KV-cache → 常驻约 **10 GiB**；10 GiB/min → 约 100 GiB（3 TB 的 3.3%）。
不需要预留大比例余量，但**不能按「删了立刻有空间」做告警**。

### 3. 写 2 GiB 会让容量涨 4 GiB

这是 **RF=2 双写**，正常。写放大实测 **2.026**（8 GiB 客户端写入 → 三节点磁盘 16.206 GiB）。

→ 容量规划要按**客户端写入量的 2 倍**预留。RF=1 的价值是**省一半 SSD 磨损**，不是省带宽。

---

## 五、发现的缺陷与处置

| 缺陷 | 影响 | 状态 |
|---|---|---|
| `mini_3fs_metadata_server` 页面打满后 **HTTP 500** | KV-cache 高频淘汰场景下元数据服务崩溃 | **已打最小补丁**：改为返回 `-1` 背压 + pending TTL 回收。单元 29/29、端到端、持久化均验证；**PR 草案已就绪** |
| `reserve` 后未 `confirm` 的页**永久泄漏** | 客户端崩溃即泄漏，累积后打满 | 同上补丁一并修复 |
| **我方文档**的 `/dev/shm` 公式漏了 `numjobs` | 按旧公式配 shm 会差 16 倍 → 构造期异常或使用期 SIGSEGV，且**整个 Pod 挂载失效** | **已修正**（`decisions.md` D4 第 7 条、Pod 清单注释、本文决策 2）。这是文档缺陷，不是 3FS 缺陷 |
| `8 进程失败` 曾被误判为并发上限 | 差点写成「生产 TP=8 不可行」 | **已纠正**：实测是坏挂载导致的连锁失败。干净环境下 128 个 ioring 连跑 3 次全通过，见第六节 |

补丁位置：`deploy/opic-k8s/scripts/sglang-patches/`。

> **尚未做**：没有给上游提 PR。需先确认上游接受 `(False, -1)` 这个拒绝语义。
> **上生产前必须二选一**：向上游确认并合入 / 自维护分支。

---

## 六、多 rank 并发写（**已闭环**）与一个必须记住的测试陷阱

### 6.1 结论：多进程并发不是问题

真实 TP=8 是 **8 个独立进程**，每进程 16 个 client。此前所有并发数据都是单进程内的线程，
与生产形态不同，故单列实测（`3fs-bench-t2-multiprocess.py`，page=896 KiB、entries=8、
每 client 512 页、`/dev/shm` 4 GiB）：

| 并发形态 | 活跃 ioring 对 | 写入总量 | 聚合带宽 | 结果 |
|---|---|---|---|---|
| 1 进程 × 16 client | 16 | 7.0 GiB | 207 MiB/s | 8/8 数据一致 |
| 2 进程 × 16 client | 32 | 14.0 GiB | 336 MiB/s | 数据一致 |
| 4 进程 × 16 client | 64 | 28.0 GiB | 505 MiB/s | 数据一致 |
| **8 进程 × 16 client** | **128** | **56.0 GiB** | **575 MiB/s** | **8/8 成功，零错误，挂载健康** |

结论：**128 个活跃 ioring 下无失败、无 `EIO`、读回零错误**。
历史上的 `EIO` 不是「并发太多」造成的，而是**不同类型的客户端（如 fio 走 FUSE）争抢同一挂载点**。

### 6.2 陷阱：挂载一旦损坏，后续所有测试都会"失败"，且与并发无关

我第一次测 8 进程时得到「8/8 全部失败、`AssertionError: short`、挂载断开」，
差点写成「生产 TP=8 不可行」。实际原因是**前一个实验已把 Pod 内的 fuse 挂载弄坏**
（构造 74 个 client 把 `/dev/shm` 打满），后续测试全都跑在坏挂载上。

在干净 Pod 上重测，同样 8 进程 × 16 client **连续 3 次全部成功**。

**判据必须用 `stat` 而不是读 `/proc/mounts`**：挂载坏掉后，
`/proc/mounts` 里那行**仍然存在**（我最初的 `mount_ok()` 因此误报"可用"），
但 `os.path.exists('/mnt/3fs/3fs-virt/iovs')` 会失败。
现在 `3fs-bench-t2-multiprocess.py` 每轮开跑前都用后者探测，坏就拒跑。

> **另一个运维坑**：`kubectl exec` 的默认 cwd 是镜像的 WORKDIR（这里是 `/mnt/3fs`），
> 挂载一坏，**连 exec 都进不去**（`chdir: transport endpoint is not connected`），
> 必须 `delete pod` 重建。所以压测 Pod 的 WORKDIR 不要设成 3FS 挂载点。

---

## 七、没验证的部分（不要当成已验证）

| 项 | 原因 |
|---|---|
| **端到端推理指标（TTFT / TPOT / goodput）** | 集群**无 GPU**（无 `nvidia-smi`、无 device-plugin）。方案给了完整设计与口径，但**没有任何数字** |
| 完整 `HiCacheHF3FS` 类的引擎级端到端 | 硬依赖 `triton`/GPU 栈，CPU 环境装不上 |
| RF=1 的吞吐/延迟收益 | 需独立硬件。本集群**没有可用 target、也没有干净盘**（96 target 全在 2 副本 chain 上；两块数据盘都被生产占用），且默认资源请求需要 18.4 GiB / 4.1 vCPU，超过全集群空闲的 10.2 GiB / 2.9 vCPU。**未执行**，详见方案 §8 |
| RF=1 的容量收益 | **按 ReplicaCount 结构可确定**：RF=2 实测放大 2.026，RF=1 应为 ≈1.0。这是推导值，不是实测值 |
| ~~GC 速率是否随数据量线性变化~~ | **已闭环（2026-11-22）**：固定 5 分钟宽限期，与数据量/文件数无关；稳态 churn 形成可预测平台，见上文第四节 |
| ~~写路径在多 rank 同时落盘时是否互相挤占~~ | **已闭环（2026-11-22）**：8 进程 × 16 client = **128 个活跃 ioring**，各写 512 页，共 **56 GiB**，**8/8 成功、读回零错误、挂载健康**，聚合 **575 MiB/s**。多 rank 并发不是问题。见第六节 6.1 |
| **多 Pod**（不同节点）同时写 | **未测**。上面 128 个 ioring 都在**同一个 Pod**。多 Pod 会走不同节点的 fuse client 与网卡，属另一维度 |
| 跨节点写（远端 target）的带宽 | **未测**。T3 只测了读。写路径有 CRAQ head→tail，跨节点成本可能不同于读 |
| 30 min 压测中一次 24.1k IOPS 的跌点 | **未归因**，仅记录。生产上会被当成「随机变慢」 |

---

## 八、建议的下一步

按优先级：

1. **确认元数据服务归属**：向上游提 PR，或决定自维护分支。这是唯一阻塞上生产的技术债。
2. **上 GPU 节点后补端到端**（T4）。这是唯一能回答「到底能省多少 TTFT」的实验。
   并发写已在本集群闭环（128 个 ioring / 575 MiB/s），T4 不必再重复这一项，
   但**多 Pod**（不同节点）同时写仍未测。
   **上 GPU 前先按真实模型重算 `/dev/shm`**（`2 × page × entries × numjobs`），
   参考实现的 1 GiB 只够 `page≤896 KiB`。
3. **page 尺寸按上游默认 `--page-size 64` 起步即可，不阻塞**。若要覆盖默认值，
   注意 TP 切分后每 rank 的页大小（见决策 1 表格），并保证配置 JSON 的
   `bytes_per_page` 与之一致。
4. **RF=1 不必在本集群做实验**：容量收益（省一半 SSD 占用与磨损）由 `ReplicaCount` 结构决定，
   可直接按 1.0 规划；吞吐收益需要独立硬件，本集群所有盘都与生产共享，测出来不可归因。
   详见技术方案 §8。

---

## 九、如何复现

全部脚本在 `deploy/opic-k8s/`：

```bash
# 1) 构建压测镜像（在 157，已实测从零可重建）
TAG=v0.9 bash deploy/opic-k8s/scripts/build-3fs-bench-image.sh

# 2) 以真实 Pod 形态部署（决策 D4 的参考实现）
kubectl apply -f deploy/opic-k8s/manifests/kvcache-bench-pod.yaml

# 3) T1 存储层对照（内置独占守卫，防并发污染）
kubectl -n 3fs-bench exec -it 3fs-bench-t2 -- bash deploy/opic-k8s/scripts/3fs-bench-t1.sh

# 4) T2 写路径（并发 × 真实页尺寸；用来复现决策 1 的数字）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-write-concurrency.py

# 5) 「合并连续页」路线可行性（稳态碎片下不可用，见下文注解）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-pageindex-runs.py

# 6) 多进程并发写（真实 TP 形态；自带挂载健康探测，坏挂载拒跑）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-multiprocess.py

# 7) /dev/shm 容量契约（验证 2×page×entries×numjobs 这个公式）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-shm-capacity.py

# 8) 读路径按生产并发（吞吐 + 延迟分位）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-read-concurrency.py

# 9) 读数字防虚高（连读 4 遍 + 4 GiB 顺序读）
kubectl -n 3fs-bench exec 3fs-bench-t2 -- python3 /tmp/3fs-bench-t2-read-cache-check.py
```

> **为什么记录这条已否决的优化路线**：写吞吐近似线性于 iov 个数，所以理论上
> 「把物理连续的页合并成一个 iov」也能提速（实测 K=64 时 19.5 → 224.8 MiB/s）。
> 但元数据分配器 `free_pages.pop()` 在稳态 churn 后使页号**完全碎片化**
> （实测平均连续段长 = **1.00**），该路线只在空集群有效，生产不可用。
> 保留脚本与结论，避免后续重复投入。

镜像：`registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9`、
`.../3fs-bench-t2:v0.9`（后者含 torch CPU，用于 T2）。
