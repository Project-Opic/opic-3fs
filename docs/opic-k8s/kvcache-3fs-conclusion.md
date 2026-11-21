# 3FS 承载 KV-cache：结论与建议

> 面向决策者。技术细节、原始数据与复现方式见
> [`kvcache-3fs-e2e-test-plan.md`](./kvcache-3fs-e2e-test-plan.md)（1455 行）。
> 本文所有数字均为 **2026-11-21 在 opic-3fs 生产集群实测**，未实测的项一律标注。

---

## 一、一句话结论

**技术上可行，但有两个必须在设计阶段解决的硬约束：写路径的 page 尺寸、以及推理 Pod 如何拿到 USRBIO。**
存储层性能不是瓶颈；瓶颈在「怎么接」和「写多大的块」。

---

## 二、能力判断

| 问题 | 结论 | 关键证据 |
|---|---|---|
| 3FS 够快吗？ | **够** | 4 KiB 随机读 qd=32：**49.2k IOPS**，p99 1.47 ms |
| 比直接用挂载点（FUSE）快多少？ | **10×（高并发时）**，但**低并发无差异** | qd=1 时 2 378 vs 2 403 IOPS（打平）；qd=32 时 49.2k vs 4 938 |
| 引擎层（SGLang 真实客户端）能用吗？ | **能，数据 100% 正确** | 64 个 bf16 KV 页 batch 写→读→比对，**64/64 一致** |
| 读性能在跨节点场景成立吗？ | **成立，无虚高** | 远端 1578 vs 本地 1481 MiB/s（本地副本无可测收益） |
| 尾延迟可控吗？ | **可控** | 读 p99 **2.4 ms**（56 KiB / entries=32） |
| 写入呢？ | **⚠️ 小页写是瓶颈** | 56 KiB 页只有 **~20 MiB/s**；1 MiB 页到 650 MiB/s |

---

## 三、两个必须现在决定的事

### 决策 1：KV-cache 的 page 尺寸

**问题**：3FS 的写路径有**每页 ~1.3–2.7 ms 的固定成本**（元数据 + chunk 分配 + RF=2 双写），
页越小摊得越薄，写吞吐越差。56 KiB 页（Qwen2.5-7B `page=16` 的实际尺寸）只有 **~20 MiB/s**。

| page 尺寸 | 写带宽（entries 8→64） | 每页写 p99（entries 8→64） |
|---|---|---|
| **56 KiB** | **17–21 MiB/s** | **4.44 → 3.80 ms** |
| 224 KiB | 67 → 134 MiB/s | 5.74 → 2.20 ms |
| 896 KiB | 188 → 378 MiB/s | 5.90 → 2.68 ms |
| 1 MiB | 650 MiB/s（单点） | 未测 |

**这意味着**：若按 Qwen2.5-7B 默认 `page=16` 落盘，**写会成为瓶颈**，而 KV 落盘发生在
prefill 之后、下一轮请求复用显存之前，属延迟敏感路径。

**建议**：
- 首选把 `--page-size` 提到 **≥64**（224 KiB 起），写带宽从 ~20 提升到 **67–134 MiB/s**（3–6 倍）；
- 或把落盘放后台异步化，不阻塞主推理路径；
- **不要**沿用 56 KiB 且走同步写——这是最差组合。

> ⚠️ **反向发现**：大页不是无脑更好。896 KiB 在 `entries=32` 时读 p99 升到 **36.9 ms**
> （`entries=8` 时仅 3.22 ms）。大页配大批会在读路径排队。
> **推荐组合：56 KiB + entries=32（读 p99 最优）或 224 KiB + entries=32（读写均衡）。**

### 决策 2：推理 Pod 如何拿到 USRBIO

**问题**：USRBIO 要求「发起 I/O 的进程」与「fuse daemon」**共享同一个 `/dev/shm`**。
集群的 `fuse-3fs` DaemonSet 没有 `hostIPC`，其 `/dev/shm` 是 Pod 私有 tmpfs。
因此**任何用 hostPath / CSI 挂载 3FS 的 Pod 都无法使用 USRBIO**（注册 iov 返回 `EINVAL`）。

**已决定并验证**：**推理镜像自带 fuse 客户端**（见 `decisions.md` D4）。
已在本集群以真实 Pod 跑通，集群侧零变更。

**落地时必须注意的 4 个细节**（全部踩过坑，已修复）：

1. **基座必须 glibc ≥ 2.38**（openEuler 24.03）。alinux3 的 2.32 **不行**。
2. **`/dev/shm` 必须显式放大**。K8s 默认 64 MiB；USRBIO 的 iov 按
   `page × entries × 2` 常驻。超了会**直接 SIGSEGV，无任何 Python 异常**。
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

### 2. 删除文件 ≠ 空间立即回来

实测写入 2 GiB → 删除 → `UsedSize` 从 5.00 GiB 回落用 **约 6 分钟**，且是**台阶式跳变**
（5.00 → 4.00 → 3.46 → 0.00），不是线性释放。3FS 有独立的 GC 流程（`gc-list` 可看进度）。

→ **连续压测必须预留回收窗口**；容量按**峰值**规划。KV-cache 高频淘汰场景尤其要注意。

### 3. 写 2 GiB 会让容量涨 4 GiB

这是 **RF=2 双写**，正常。写放大实测 **2.026**（8 GiB 客户端写入 → 三节点磁盘 16.206 GiB）。

→ 容量规划要按**客户端写入量的 2 倍**预留。RF=1 的价值是**省一半 SSD 磨损**，不是省带宽。

---

## 五、发现的缺陷与处置

| 缺陷 | 影响 | 状态 |
|---|---|---|
| `mini_3fs_metadata_server` 页面打满后 **HTTP 500** | KV-cache 高频淘汰场景下元数据服务崩溃 | **已打最小补丁**：改为返回 `-1` 背压 + pending TTL 回收。单元 29/29、端到端、持久化均验证；**PR 草案已就绪** |
| `reserve` 后未 `confirm` 的页**永久泄漏** | 客户端崩溃即泄漏，累积后打满 | 同上补丁一并修复 |

补丁位置：`deploy/opic-k8s/scripts/sglang-patches/`。

> **尚未做**：没有给上游提 PR。需先确认上游接受 `(False, -1)` 这个拒绝语义。
> **上生产前必须二选一**：向上游确认并合入 / 自维护分支。

---

## 六、没验证的部分（不要当成已验证）

| 项 | 原因 |
|---|---|
| **端到端推理指标（TTFT / TPOT / goodput）** | 集群**无 GPU**（无 `nvidia-smi`、无 device-plugin）。方案给了完整设计与口径，但**没有任何数字** |
| 完整 `HiCacheHF3FS` 类的引擎级端到端 | 硬依赖 `triton`/GPU 栈，CPU 环境装不上 |
| RF=1 的实际收益 | 需独立小集群（RF 不能热改），**未执行** |
| GC 速率是否随数据量线性变化 | 只测了 2 GiB 规模；高淘汰率下 GC 能否跟上未验证 |
| 30 min 压测中一次 24.1k IOPS 的跌点 | **未归因**，仅记录。生产上会被当成「随机变慢」 |

---

## 七、建议的下一步

按优先级：

1. **拍板 page 尺寸**（决策 1）。这影响引擎配置，越早越好。
2. **确认元数据服务归属**：向上游提 PR，或决定自维护分支。
3. **上 GPU 节点后补端到端**（T4）。这是唯一能回答「到底能省多少 TTFT」的实验。
4. （可选）RF=1 隔离实验：需审批建独立小集群，收益是省一半 SSD 磨损。

---

## 八、如何复现

全部脚本在 `deploy/opic-k8s/`：

```bash
# 1) 构建压测镜像（在 157，已实测从零可重建）
TAG=v0.9 bash deploy/opic-k8s/scripts/build-3fs-bench-image.sh

# 2) 以真实 Pod 形态部署（决策 D4 的参考实现）
kubectl apply -f deploy/opic-k8s/manifests/kvcache-bench-pod.yaml

# 3) T1 存储层对照（内置独占守卫，防并发污染）
kubectl -n 3fs-bench exec -it 3fs-bench-t2 -- bash deploy/opic-k8s/scripts/3fs-bench-t1.sh
```

镜像：`registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9`、
`.../3fs-bench-t2:v0.9`（后者含 torch CPU，用于 T2）。
