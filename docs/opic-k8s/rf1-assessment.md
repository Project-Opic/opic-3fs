# ReplicaCount 2 → 1 可行性与成本评估

> **问题**：KV-cache 的 SLA 要求不高，能否把 3FS 的副本数从 **2** 改成 **1**，
> 省下一半 NVMe 容量？
>
> **结论先行**：**技术上可行，但不建议整体改。** 建议用「分层存储」达成同样的省钱目标，
> 而不是把全集群降为 RF=1。理由见第三节的三条专家意见。
>
> 本文所有判断可追溯到源码行号或本集群实测；推导值均已标注。

---

## 一、先算清账：能省多少

| 项 | 值 | 性质 |
|---|---|---|
| 物理数据盘 | 6 块 × 500 GiB（3 节点 × 2 盘） | 实测 |
| 裸容量 | 3 000 GiB ≈ **2.93 TiB** | 推导 |
| `df` 报的 3.0T | **裸盘总量，不是逻辑可用量** | 实测（`df` 不可用于容量规划） |
| RF=2 逻辑可用 | ~**1 500 GiB ≈ 1.46 TiB** | 推导 |
| RF=1 逻辑可用 | ~**3 000 GiB ≈ 2.93 TiB** | 推导 |
| **净增益** | **+1 500 GiB ≈ +1.5 TiB（翻倍）** | 推导 |
| 写放大实测（RF=2） | **2.026**（8 GiB → 16.206 GiB） | 实测 |
| 额外开销 | 1.3%（元数据/对齐） | 实测反推 |

**所以省成本是真的**：容量翻倍，约 +1.5 TiB。这是一个有分量的收益，值得认真评估。

---

## 二、当前集群的真实布局（决定风险大小的前提）

我先把 48 条链的实际拓扑拉出来，因为**很多关于「RF=2 防什么」的假设与实际不符**：

| 事实 | 实测值 |
|---|---|
| 链数 / 副本数 | 48 条 / ReplicaCount **2** |
| 每条链的 target 数 | 全部 **2**（`Counter({2: 48})`） |
| **跨节点链** | **48 / 48（100%）** |
| 两个副本同节点的链 | **0** |
| 两个副本同盘的链 | **0** |
| 每节点 target 数 | 32 / 32 / 32（每盘 16） |
| 节点映射 | 10000→master-03，10001→master-02，10002→master-01 |

> **重要发现**：这套 RF=2 **真的是跨节点 + 跨盘**的。
> 源码里 `checkChains` 只校验 targetId 不重复，**并不强制节点亲和性**
> （`src/mgmtd/ops/SetChainsOperation.cc:84-92`），如果布局不当是可以退化成「同节点双副本」的。
> 本集群的布局是健康的，这一点值得保持——它意味着 RF=2 能扛**单节点整机故障**。

---

## 三、三个专家理由

### 理由一：RF=1 的故障不是「变慢」，而是「该链整体不可用」，且没有降级路径

这是最硬的一条，有源码级证据。

**当一条链的 `servingTargets` 为空时，客户端直接报错**：

```cpp
// src/client/storage/StorageClientImpl.cc:597-606
if (slimChain.servingTargets.empty()) {
  XLOGF(WARN, "All targets on chain {}@{} not serving/reachable ...");
  setErrorCodeOfOp(op, StorageClientCode::kNotAvailable);
  continue;
}
```

而读路径**只在 `servingTargets` 里挑**：

```cpp
// src/client/storage/TargetSelection.cc:20-35
uint32_t targetIndex = folly::Random::rand32(0, chain.servingTargets.size());
```

| RF | 单个 target 宕机时 | 读能否继续 |
|---|---|---|
| **2** | 剩 1 个仍 `SERVING`，照常读 | ✅ 可读（无感） |
| **1** | `servingTargets` 为空 → `kNotAvailable` | ❌ **该链所有读全部失败** |

**关键**：RF=1 时**没有第二个副本可切**。这不是延迟升高，是**硬失败**。

**影响面**：本集群 3 节点、48 链，每条链 2 副本跨节点。若降为 RF=1，
**1 个节点故障 = 约 1/3（12/48 条链）的 KV-cache 完全不可读**，且**没有自动恢复**——
因为 RF=1 没有任何数据副本可用于重建或对齐。

> **必须澄清一个容易被误用的说法**：「KV-cache 的 SLA 要求不高」这句话**部分成立**：
> KV 的源数据在 GPU 显存里，落盘只是二级缓存，读不到可以回退重算 prefill，**不是数据丢失**。
>
> 但它**不成立**的部分同样重要：**1/3 的缓存同时失效，会把 1/3 的流量瞬间压回 GPU 重算**。
> 对一个已经在跑推理的集群，这不是「一点点降级」，而是**可能引发雪崩的并发尖峰**。
> 「可容忍丢缓存」不等于「可容忍 1/3 缓存同时消失」。

---

### 理由二：RF=1 的变更在本集群**不可逆**，且无法灰度回滚

RF=2 → RF=1 不是改一个参数，而是要重建 chain。三个事实叠加：

| 事实 | 依据 |
|---|---|
| 副本数 = 链内 target 数 | `MgmtdMetricsUpdater.cc:210`：`replicaCount = ci.targets.size()` |
| 已存在的链**不允许改动** | `checkChains` → `ensureChainNotChanged`，链内容变化直接报错 |
| **没有 `remove-chain`** | `admin_cli help` 只有 `update-chain` / `rotate-*` / `shutdown-all-chains` / `remove-target` |
| 生成新链必须用**全新 targetId** | `checkChains` 拒绝复用已有 target（`duplicated`） |

**这意味着**：一旦为省容量建了 RF=1 的链，**想退回去没有命令可用，只能重建集群**。

- 无法灰度：不能「先 10% 数据用 RF=1 试试水」，因为链是布局级对象，不是文件级属性；
- 无法快速回滚：删链的命令不存在；
- 变更窗口风险：重建期间生产数据不可用。

> 对比：如果是 RF=1 → RF=2（加副本）反而是安全的，因为可以新增 target。
> **省钱的方向恰好是不可逆的那个方向。**

---

### 理由三：RF=2 的价值已被本集群的**真实故障**验证过，而 RF=1 会直接失去它

这是我原本打算回避的一条，但实测数据让我必须写进来。

**事件（2026-11-22 13:55:30，master-01）**：发生了一次**全局 OOM**，同时杀掉：

```
hf3fs_fuse_main   vm=4.4 GB
meta_main         vm=1.0 GB
storage_main      vm=7.3 GB   ← 3FS storage 节点
clickhouse-serv   vm=44 GB
metrics-server / 3fs-exporter / promtail / node_exporter / python3 x3
```

> ⚠️ **归因修正（重要）**：这次 OOM 的**触发者是我方压测进程 `python3`**（内核日志：
> `python3 invoked oom-killer`，`global_oom`），**不是生产自身故障**。
> 我原本想把它写成「生产已发生过节点故障」，核对内核日志后**否掉了这个说法**。
> 它不能作为「生产稳定性差」的证据。

但这次事故仍然提供了**极有价值的真实数据**：

| 观察 | 结果 |
|---|---|
| `storage-3fs-10002` 重启 | **2 次**（lastReason=OOMKilled, exit 137） |
| FDB 组件重启 | **3 次** |
| 最终数据状态 | **96/96 target 全部回到 `SERVING` / `UPTODATE`** |
| 数据丢失 | **0** |

**这正是 RF=2 在起作用**：一个 storage 节点被杀掉、重启，另一个副本还在，
恢复后自动对齐回 `UPTODATE`。

**如果当时是 RF=1**：那 1/3 的链在 storage 重启期间会持续返回 `kNotAvailable`，
且重启后**没有任何副本可供对齐**，只能等待客户端重新填充。

---

## 四、那到底该怎么省这个钱？

**不建议整体 RF=1，但完全可以达成同样的容量目标。** 三条替代路径，按推荐度排序：

### 方案 A（推荐）：分层存储——按数据价值分配副本

| 层 | 内容 | 副本 | 理由 |
|---|---|---|---|
| 热层 | 高频命中、长上下文、昂贵的 KV | **RF=2** | 故障时不能回退（重算代价高） |
| 冷层 | 可重建、低价值、短生命周期的 KV | **RF=1** | 丢了就重算，成本可接受 |

实现方式：**独立的 chainTable + 独立的 target/盘**，用 `--chain-table-id` 把冷层目录指过去。
这样既省钱，又不必让全集群承担 RF=1 的风险。

### 方案 B：只降「可丢弃」数据的副本

把 KV-cache 的落盘目录单独放到 RF=1 的链上，而元数据、其他数据保持 RF=2。
本质与 A 相同，粒度更细——但要求 3FS 支持按目录指定 chain table（`set-layout` 已支持）。

### 方案 C：不改副本，改「留多少」

如果真实痛点是容量，**先确认是否真的需要那么多缓存**：

- GC 回收是**固定 5 分钟**宽限期（已实测），稳态常驻 = 删除速率 × 5 min × RF；
- 把 RF 从 2 降到 1 省的是一半，但**调整缓存上限/淘汰策略**可能省更多，且无可靠性代价。

> **建议顺序**：先做 C（零风险）→ 不够再做 A（可控风险）→ 最后才考虑整体 RF=1（不可逆）。

---

## 五、如果仍然决定要整体 RF=1：必须接受的四条前提

1. **明确写入 SLA**：接受「单节点故障期间，约 1/3 的 KV 请求失败并回退重算」。
   必须评估回源尖峰 GPU 是否扛得住。
2. **接受不可逆**：变更后无回滚命令，需重建集群才能恢复 RF=2。
3. **变更窗口**：必须停机窗口，且提前备份（RF=1 期间无冗余可依）。
4. **监控补齐**：必须有 `ChainStatus` 的 `SERVING-PARTIAL` / `UNAVAILABLE` 告警
   （`MgmtdMetricsUpdater.cc:217-231` 已提供该指标）。

**执行顺序**（若要做）：
```
1. 新增 48 个全新 targetId 的 target（每节点 16，跨节点成对）
2. upload-chains 生成 48 条 1-target chain（新 chainTable）
3. 用 set-layout 把 KV 目录切到新 chainTable（旧数据不动）
4. 观察 SERVING-PARTIAL/UNAVAILABLE 告警，确认无异常
5. 确认后再回收旧 chainTable 的 target（remove-target --force）
```

> ⚠️ 第 3 步切 layout 只影响**新写入**；旧数据仍在 RF=2 链上，需等自然淘汰。
> 不要误以为切完就立刻省了一半——**实际节省要等旧数据被 GC 回收完**。

---

## 六、给决策者的一句话

> **省 1.5 TiB 是真的，但代价是「单节点故障时 1/3 缓存硬失效 + 不可逆 + 无自动恢复」。**
> 建议用**分层存储**拿回这 1.5 TiB：把真正怕丢的那部分 KV 留在 RF=2，
> 把可重建的放 RF=1。两者都有现成命令支持，且**可灰度、可回滚**。

---

## 附录：证据索引

| 论点 | 证据位置 |
|---|---|
| 副本数 = 链内 target 数 | `src/mgmtd/background/MgmtdMetricsUpdater.cc:210` |
| 空白 serving 直接报错 | `src/client/storage/StorageClientImpl.cc:597-606` |
| 读只从 servingTargets 选 | `src/client/storage/TargetSelection.cc:20-35` |
| 写需 forward + checksum | `src/storage/service/StorageOperator.cc:449-485` |
| RF=1 时链尾是正常结束 | `src/storage/service/TargetMap.cc:17-18` |
| 链内容不可改 | `src/mgmtd/ops/SetChainsOperation.cc:79-82`（`ensureChainNotChanged`） |
| 不校验节点亲和性 | `src/mgmtd/ops/SetChainsOperation.cc:84-92` |
| 无 remove-chain | `admin_cli help`（实机输出） |
| 48 链全跨节点、无同盘 | `list-targets` 96 行分析（实测） |
| 全局 OOM 事件与恢复 | `journalctl -k` + `kubectl get pod`（实测） |
| 写放大 2.026 | T1.2 实测 |
| 容量账 | 6 × 500 GiB，推导 |
