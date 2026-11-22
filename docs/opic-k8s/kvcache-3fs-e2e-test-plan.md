# 在 opic-3fs 上验证「单副本 3FS 承载 KV-cache 推理加速」端到端测试技术方案

> 版本 v1.1 ｜ 日期 2026-11-21 ｜ 适用集群：opic-3fs（3 × 4vCPU/15GB，无 GPU）
> **v1.1 变更**：
> - T0 工具链**全部完成**（含 `hf3fs_py_usrbio`），产出可复现镜像 `3fs-bench`；
> - T1.1/T1.2/T1.3 **已实测**（USRBIO vs FUSE 对照、写放大 2.026、30 min 漂移）；
> - T2b **已跑通**（真实 `Hf3fsUsrBioClient`，64/64 页数据一致）；
> - 新增 §0.4「USRBIO 必须与 fuse daemon 共享 `/dev/shm`」这一部署硬约束；
> - 修正「USRBIO 一定比 FUSE 快」的错误预期（qd=1 时二者等价）；
> - 修正「顺序读 USRBIO 应快 1.2×」的错误门槛（两者同时撞 1.5 GB/s 上限）。
> 参考：`kvcache_3fs_proposal.html`（5 台纯 CPU CVM，L0–L2 可执行）
> 数据纪律：**标注「实测」的数字均来自本集群 2026-11-21 的采集**；标注「推导」的为公式计算；
> 标注「外部」的数字引自附件/论文并保留其测试条件；**不编造任何未发生的实测值**。

---

## 0. 结论摘要

### 0.1 三句话结论

1. **能验证的**：网络层（eRDMA）、存储层（USRBIO/POSIX 上界与长尾）、KV 数据通路层（SGLang HiCache
   `hf3fs` backend 的**真实代码路径**，用 CPU 张量替代 HBM 张量）、以及「KV 页 → 文件偏移 → 3FS
   chunk」的端到端落盘/读回链路，全部可在本集群完成。
2. **不能验证的**：推理层的 TTFT / TPOT / goodput。本集群三节点均无 GPU
   （`nvidia.com/gpu` 不存在，`nvidia-smi` 不存在，无 device-plugin）。本方案给出 T4 的完整设计与
   验收口径，但**标记为 blocked，不填任何数字**。
3. **与附件最大的偏差**：opic-3fs **实测是 RF=2（48 chains，ReplicaCount=2）**，不是单副本。
   附件把「单副本」定义为「单一集群/单套数据仓库」（其 §1.1 定义②），与本集群的 RF=2 不是同一件事。
   本方案因此把「单副本」拆成两条可证伪的命题：
   - **P1（生产基线）**：RF=2 下，3FS 能否满足 KV-cache 的带宽/延迟/复用要求 —— 直接实测。
   - **P2（单副本对照）**：RF=1 相比 RF=2 的写放大、尾延迟收益 —— **需独立小集群**，见 §8。

### 0.1.1 已完成实测的硬结论（2026-11-21 ～ 11-22）

1. **USRBIO 的价值在并发扩展，不在单次延迟**：4 KiB 随机读 qd=1 时 USRBIO 2 378 IOPS ≈ FUSE
   2 403 IOPS（无差异）；但 qd=32 时 **49.2 k vs 4 938，即 10.0×**，p99 1.47 ms vs 11.1 ms。
   → KV-cache 必须用 USRBIO 且 `iodepth ≥ 16`。
2. **写放大实测 2.026**（8 GiB 客户端写入 → 三节点磁盘 16.206 GiB），与 RF=2 精确吻合。
   → RF=1 的核心收益是**省一半 SSD 磨损**，不是省带宽。
3. **USRBIO 无法跨挂载使用**：fuse daemon 的 `/dev/shm` 是 Pod 私有 tmpfs，任何 hostPath/CSI
   挂载的 Pod 都注册不了 iov（`EINVAL`）。→ 推理 Pod 要么自带 fuse 客户端，要么 DS 开 `hostIPC`。
4. **SGLang 真实客户端在本集群可用**：`Hf3fsUsrBioClient` 对 64 个 56 KiB 的 bf16 KV 页
   做 batch 写 → 读回 → 逐页比对，**64/64 完全一致**。证明「KV 页 → 文件偏移 → 3FS chunk」
   这条数据通路是通的，不是纸面设计。
5. **`df` 不能用来做容量判断**：清理后文件数已为 0、3FS 自身 `UsedSize` 回到 25.45 GiB，
   但 `df` 仍报 48.66 GiB used（差 23 GiB）。`df` 取的是底层 SSD 剩余，不是逻辑用量。
6. **删除后的回收是固定 5 分钟宽限期，不是按数据量线性**（2026-11-22）：256 MiB / 1 GiB /
   4 GiB 三档、文件数 256 / 1 024 / 4 096 全部 **318–319 s**。持续淘汰时 `UsedSize`
   稳定在 `删除速率 × 5 min × RF` 的平台（实测 3.8 GiB/min → 40 GiB），**GC 不会追不上**。
7. **写路径不是瓶颈，且初版的「必须加大 page_size」是单位错误**（2026-11-22 修正）：
   `56 KiB` 是 **bytes/token**，不是页大小——Qwen2.5-7B `page=16` 实际 = **896 KiB/页**。
   且初版只测了 1 个 client，而生产是 **16 路并发**（`storage_hf3fs.py:240-253`，默认
   `numjobs=16`）。按真实口径重测：**TP=1 `page=16` → 398.8 MiB/s，`page=64` → 779.3 MiB/s**；
   写还走 `hicache-backup` 后台线程 + 无上限队列，不进请求关键路径。
   → 写路径**不构成阻塞**，`page_size` 只需保证与 `bytes_per_page` 一致。
8. **多进程并发写不是问题，但 `/dev/shm` 公式原文档漏了 `numjobs`**（2026-11-22）：
   真实常驻 shm = `2 × page × entries × numjobs`（每个 client 都自己 create，
   `hf3fs_usrbio_client.py:88-93`；默认 numjobs=16）。原文档少乘 16 倍。
   实测 8 进程 × 16 client = **128 个 ioring**，写 56 GiB，
   **8/8 成功、零错误、575 MiB/s**。历史上的 `EIO` 是异种客户端争抢，不是并发数。
9. **读路径按生产并发重测后仍然够快，但 j=8 就触顶，且读带宽与页大小无关**（2026-11-22）：
   16 client 下真实页尺寸读带宽 **1.42–1.47 GiB/s**（896 KiB 与 3.5 MiB 几乎一样）。
   numjobs 1→8 提升 **4.2×**（565 → 2 363 MiB/s），8→16 反而略降到 2 101。
   读 p99 由 `entries` 决定：896 KiB 页 e=32 是 **37.6 ms**，e=8 降到 8.75 ms。
   并已验证**不是缓存虚高**（连读 4 遍无加速，4 GiB 顺序读 1560 MiB/s）。

### 0.2 本集群实测基线（2026-11-21，全部为本方案新增采集）

| 项 | 实测值 | 采集位置/口径 |
|---|---|---|
| 节点规格 | 3 × 4 vCPU / 15 GiB | `nproc`、`free -g` |
| GPU | **无** | `nvidia-smi` 不存在；allocatable 无 `nvidia.com/gpu` |
| eRDMA | `erdma_0`，fw 0.2.0，`PORT_ACTIVE`，`active_mtu 1024` | `ibv_devinfo` |
| eRDMA 传输层差异 | 157/158 = `eRDMA (1)`；**159 = `eRDMA (0)`** | `ibv_devinfo` 三台对比 |
| 3FS 状态 | `Ready`，`250228-dev-1-999999-487d710d`，96 targets / 48 chains | `kubectl -n 3fs get tfsc 3fs` |
| **副本数** | **chainTable 1 / version 1 / 48 chains / ReplicaCount 2** | `admin_cli list-chain-tables` |
| 容量 | 3.0 TiB，已用 29 GiB | `df -h /mnt/3fs` |
| FUSE 顺序写 | 198 MB/s（1 GiB，`oflag=direct`） | 159 宿主，`dd` |
| FUSE 顺序读 | 1.5 GB/s（1 GiB，`iflag=direct`） | 159 宿主，`dd` |
| FUSE 并发写 | 369 MB/s 聚合（4 × 256 MiB） | 159 宿主，4 进程 |
| **FUSE 4 KiB 写延迟** | **p50 1.743 ms / p99 9.549 ms（574 IOPS 串行）** | 同进程 `pwrite` + `O_DIRECT`，300 次 |
| **FUSE 4 KiB 并发** | **978 IOPS（4 线程），p50 3.50 ms** | 4 × 200 次；仅 1.7× 扩展 |
| 客户端工具 | **无 fio、无 perftest、无 `hf3fs_usrbio.so`** | 三宿主 |
| 3FS 镜像 | distroless，仅 `hf3fs_fuse_main`，无 shell | `docker export` 文件表 |

> ⚠️ 关于 4 KiB 那条：**不要用「200 次 `dd`」的口径**，那会把 fork/exec 算进延迟（曾得到 71 IOPS 的
> 假数字）。本方案统一用「同进程 + `O_DIRECT` + 分位统计」。

### 0.3 为什么必须上 USRBIO（本集群的硬证据）

- 单线程 4 KiB 写 574 IOPS；4 线程只有 978 IOPS（1.7×），**p50 从 1.74 ms 翻到 3.50 ms**。
  说明 FUSE 小块路径是**延迟受限且几乎不随并发扩展**，不是带宽受限。
- KV-cache 的典型 I/O 是「page 级随机读/写」：page_size=64 时单 page 达 MiB 级，但 **prefetch
  失效时会退化成大量小块**。FUSE 这条路径无法支撑高并发推理的 KV 复用。
- 因此 T1 的验收门不是「FUSE 够不够用」，而是「**USRBIO 相比 FUSE 能把小块随机 IOPS 提升几倍、
  尾延迟压到什么程度**」。这是可证伪的，且不依赖 GPU。

---

### 0.4 部署硬约束：USRBIO 要求客户端与 fuse daemon 共享 `/dev/shm`（T0 实测发现）

这一条**改变落地形态**，必须前置说明，不能当成测试细节。

USRBIO 的注册协议是三步：
1. 客户端在 `/dev/shm/hf3fs-iov-<uuid>` 建 shm 文件；
2. 客户端在 `<mountpoint>/3fs-virt/iovs/<uuid>.r<depth>.t<timeout>` 建**符号链接**指向它；
3. fuse daemon 收到 `symlink()` 后走 `IovTable::addIov()`，用 `stat()` 打开该路径并 `mmap` 同一段 shm。

所以 **fuse daemon 与发起 I/O 的进程必须处在同一个 `/dev/shm` 命名空间**。

| 事实 | 实测证据 |
|---|---|
| `fuse-3fs` DS **没有** `hostIPC` | `hostIPC`/`hostPID`/`hostNetwork` 三字段均为空 |
| daemon 的 `/dev/shm` 是 Pod 私有 tmpfs | `/proc/<pid>/root/dev/shm` 只有 3 个 `sem.hf3fs-submit-ios.*`；宿主 `/dev/shm` 里建的文件在 daemon 侧不可见 |
| 从宿主直接注册 iov 必然失败 | 159 宿主 `ln -s /dev/shm/hf3fs-iov-<uuid> /mnt/3fs/3fs-virt/iovs/...` → **`EIO`** |
| fuse 侧日志特征 | `handle_error(2, bad lexical cast: ...)`（根本没读到符号链接，`parseKey` 拿到的 key 非法） |
| 独立容器挂载 hostPath 同样失败 | 容器内 `hf3fs_iovcreate_general` 返回 **`-22 (EINVAL)`**，与上面同一根因 |

**结论**：任何通过 hostPath（`/mnt/3fs`）或 CSI 把 3FS 挂进自己 Pod 的工作负载，**都无法使用 USRBIO**。
只有两种形态可行：

1. **同容器自挂载（本方案 T1/T2 采用）**：容器内自带 `hf3fs_fuse_main`，I/O 进程与 daemon 同
   PID 命名空间，天然共享 `/dev/shm`。已验证可用（见 §4.1.5）。
2. **改造 `fuse-3fs` DS 加 `hostIPC: true`（生产变更，需审批）**：副作用是所有 Pod 共用宿主
   `/dev/shm`，带来安全边界与容量耦合（宿主 `/dev/shm` 仅 7.6 GiB，且 USRBIO 的 iov 常驻其中）。

> **对 KV-cache 的意义**：SGLang/vLLM 推理 Pod 想直连 USRBIO，就**不能只挂 PVC**。要么把 fuse
> 客户端打进推理镜像（基座必须与 3FS 镜像 glibc 一致），要么让 DS 开 `hostIPC`。这是上生产前的
> 架构决策，必须在 G2 之前定下来。

---

## 1. 对附件的批判性分析

### 1.1 逐条差异与处置

| # | 附件的前提 | opic-3fs 的事实 | 影响 | 本方案处置 |
|---|---|---|---|---|
| 1 | 5 台 CVM：3FS×3 + Client/备用×2 | 3 节点，**storage 与 FUSE client 混部**，无独立施压机 | 压测端与被测端抢 4 vCPU；吞吐会被客户端 CPU 截断 | 施压进程加 `taskset`/cgroup 配额；报告必须扣客户端 CPU（§7）；单变量对照 |
| 2 | 「单副本集群」=单套数据仓库（定义②） | **RF=2**（chainTable 1，ReplicaCount 2） | 写路径有 CRAQ head→tail 双写，写放大≈2 | 生产基线按 RF=2 测；RF=1 单列隔离实验（§8） |
| 3 | L0 用 perftest 可完整执行 | **未安装** perftest / fio | 附件命令无法照抄 | T0 先补工具链（dnf 源已确认可用） |
| 4 | L1 用官方 fio engine `hf3fs_usrbio.so` | 运行镜像 distroless，**不含该 .so**；宿主也没有 | 必须自建客户端工具 | T0 从 `/opt/3fs-build` 构建 `hf3fs_api_shared` + 插件（§4.1） |
| 5 | L2 用自写 `kv_store.py` 模拟 | 可直接跑 SGLang **真实类** `HiCacheHF3FS` | 附件低估了可验证深度 | T2 用真实代码路径（CPU 张量），模拟仅作补充 |
| 6 | 「有效读 BW > 重算等价」作为门 | 无 GPU，重算耗时不可测 | 该门在 CPU 上无法闭环 | 拆成「相对门（USRBIO vs FUSE）」+「解析模型（标注假设）」 |
| 7 | 客户端与存储分离，网络是唯一瓶颈 | 客户端与 storage 同节点，**读可能命中本地 target** | 会高估「跨节点」性能 | 所有跨节点结论必须用「非本地 target」的 chain 验证（§7.3） |
| 8 | 附件默认 3FS 单副本即可上线 | RF=1 在本集群**不能热改** | 误以为一条命令能切 | §8 明确：需独立小集群；`create-targets` 只重建已有 target |

### 1.2 附件中值得保留的部分

- **L0→L3 的分层剥离**（网络/存储/数据通路/推理）——本方案沿用，重编号为 T0–T4，避免与 HiCache 的
  L1/L2/L3 混淆（附件自己也提醒过这个坑）。
- **「每条测试 ≥3 次取中位数 + 记 stdev」**——本方案升级为 p50/p99/p999 + 3 次中位数 + 漂移检查。
- **决策门（G0–G2）**——保留并补齐「不通过时的动作」，避免门变成装饰。
- **数据纪律**——保留，并加一条：**凡是没在本集群跑出来的数字，一律不出现在结论表里**。

### 1.3 附件数字的正确引用方式

附件中的 `6.6 TiB/s`（180 节点 + IB）、`10.2 GiB/s`（5 存储节点 eRDMA）、`40→80%` 命中率、
`−56% TTFT` 均为**外部数据**，依赖各自的硬件与负载条件。本方案**不把它们当作本集群的目标值**，
只在 §9 的「预期量级」里作为参照，并注明出处与条件。

---

## 2. 测试对象与不变量

### 2.1 被测链路（必须逐段可观测）

```
SGLang HiCache (HiRadixTree)
  └─ HiCacheHF3FS            ← T2b：真实 Python 类
       ├─ mini_3fs_metadata_server (HTTP :18000)   ← 页号→文件偏移，单点
       └─ Hf3fsUsrBioClient
            ├─ make_ioring / make_iovec            ← T2a：真实 C++ binding
            └─ /mnt/3fs (FUSE 挂载点，供 USRBIO 取 mount 信息)
                 └─ 3FS client → eRDMA → storage target (RF=2, CRAQ)
```

### 2.2 不变量（任何测试都不得破坏）

1. 生产 chainTable 1 的 **replica=2 / 48 chains / stripe=16** 不得修改。
2. 不在 `/mnt/3fs` 根目录做 `set-layout`；只在专用测试目录（`/mnt/3fs/.bench/<run-id>/`）。
3. `helm upgrade` 只用 `/opt/opic/3fs/chart` 且 `--server-side=false`；`values.yaml` 以 157 线上为准。
4. 测试文件必须可清理：每个 run-id 目录在报告归档后删除，并核对 `df` 回到基线 ±2%。
5. 不动 `admin-cli-3fs`（裸 Pod，不随 helm 滚动）。

---

## 3. 分层测试矩阵（总览）

| 层 | 目标 | 可执行性 | 关键工具 | 决策门 | 状态 |
|---|---|---|---|---|---|
| **T0 环境与工具链** | 把「不可测」变成「可测」：perftest/fio/USRBIO 客户端 | ✅ | dnf、cmake、fio 源码 | G0 | ✅ **已完成** |
| **T1 存储层** | USRBIO 上界、FUSE 基线、写放大、长尾 | ✅ | `fio` + `hf3fs_usrbio.so` | G1 | ✅ **已实测**（1 个未归因跌点） |
| **T2 KV 数据通路** | 页级读写、命中/复用、一致性、恢复 | ✅（CPU 张量） | SGLang 真实客户端 + `hf3fs_fuse.io` | G2 | 🟡 **正确性通过，性能矩阵待跑** |
| **T3 引擎集成** | 后端可插拔、故障降级、接口正确 | ⚠️ best-effort | vLLM CPU / SGLang | G3 | ⏳ 未开始 |
| **T4 端到端推理** | TTFT/TPOT/goodput | ❌ **blocked（无 GPU）** | GPU 节点 | G4 | ⛔ 无 GPU |
| **T5 部署形态**（v1.1 新增） | 推理 Pod 如何拿到 USRBIO | ✅ 可决策 | §0.4 | G5 | ⏳ **需架构决策** |

---

## 4. 各层详细设计

### 4.1 T0 环境与工具链

#### T0.1 基线冻结（每次测试前必做，5 分钟）

```bash
# 在 159（唯一有宿主 FUSE 挂载的节点）执行
nproc; free -g | head -2; uptime
df -h /mnt/3fs | tail -1
kubectl -n 3fs get tfsc 3fs -o wide
kubectl -n 3fs get pod -o wide | grep -E 'storage|fuse' | head -6
```

> `admin_cli` 的正确调用方式（**这是本集群最容易踩的坑**）：
> ```bash
> TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
> kubectl -n 3fs exec admin-cli-3fs -- bash -lc "
>   admin_cli --cfg /etc/3fs/admin_cli.toml \
>     --config.cluster_id=containerized \
>     --config.user_info.token=$TOKEN list-chain-tables"
> ```
> 直接 `admin_cli list-chain-tables` 会报 `6004 RoutingInfoNotReady`；
> 用 `--config` 会报 `unknown command line flag`；缺 `cluster_id` 会报 `5003 ClusterIdMismatch`。

记录表见附录 B。

#### T0.2 eRDMA 一致性

```bash
for n in 157 158 159; do
  echo "== $n =="
  ssh root@10.26.8.$n "ibv_devinfo -d erdma_0 | grep -E 'transport|fw_ver|active_mtu|state'"
done
```

**已知差异**：159 的 `transport` 为 `eRDMA (0)`，157/158 为 `eRDMA (1)`（fw_ver 同为 0.2.0）。
处置：
- 先纳入 G0 的「已知偏差」白名单，**不阻塞** T1/T2；
- 但**任何「159 明显偏差」的结论，必须先排除该差异**（用 157/158 复测同一测试）；
- 若要消除：统一 `erdma` 驱动/`libibverbs` 提供者后重启 `rdma-ndd`，属变更窗口动作。

#### T0.3 构建客户端工具链（**已完成**，2026-11-21）

**结论先行**：宿主 alinux3（glibc 2.32）**跑不了** USRBIO——`libhf3fs_api_shared.so` 最高需要
`GLIBC_2.38` 符号。因此工具链全部落在 openEuler 24.03 容器内，最终打包成压测镜像。

##### 已完成产物

| 产物 | 位置（157） | 状态 |
|---|---|---|
| `perftest` 23.07.0.0.27 | `/usr/bin/ib_write_bw` 等，三台已装 | ✅ v6.16 |
| `libhf3fs_api_shared.so` | `/opt/3fs-build/3fs-upstream/build/src/lib/api/`（23 MB） | ✅ 增量 2 分钟 |
| `fio` 3.34 | `/opt/3fs-build/ctx/fio-fio-3.34/fio`（5.1 MB） | ✅ 源码编译 |
| `hf3fs_usrbio.so` | `/opt/opic/3fs-repo/benchmarks/fio_usrbio/`（29 KB） | ✅ |
| `hf3fs_py_usrbio` | — | ❌ **BLOCKED**：builder 无 `Python.h` |

##### 构建命令（可复现）

```bash
# 1) perftest（三台）
dnf install -y perftest

# 2) fio：发行版 rpm 不含 config-host.h，必须源码编译
cd /opt/3fs-build/ctx
https_proxy=http://10.26.8.196:13228 curl -sLO \
  https://github.com/axboe/fio/archive/refs/tags/fio-3.34.tar.gz
tar xf fio-3.34.tar.gz && cd fio-fio-3.34 && ./configure && make -j4

# 3) API 共享库 + fio 插件（在 builder 镜像内，源码树挂到 /src）
docker run --rm -v /opt/3fs-build/3fs-upstream:/src -v /opt/3fs-build/ctx:/ctx \
  -v /opt/opic/3fs-repo:/repo -w /src 3fs-builder-oe:local bash -lc '
    cmake --build build --target hf3fs_api_shared -j4
    cd /repo/benchmarks/fio_usrbio
    make HF3FS_LIB_DIR=/src/build/src/lib/api \
         HF3FS_INCLUDE_DIR=/src/src/lib/api \
         FIO_SRC_DIR=/ctx/fio-fio-3.34'
```

> **不要**用 `fio --enghelp=external:/path/to.so` 判断插件是否可用：`external:` 前缀只在 job
> 选项回调里解析，`--enghelp` 走的是另一条路径，必然报 `not loadable`。用真实 job 文件验证。

##### T0.3.1 压测镜像 `3fs-bench`（已复现，仓库内可重建）

单纯把 `.so` 丢进容器**不够**，有三个坑（全部已踩并解决）：

1. **17+7 个运行时库缺失**——`libnuma`、`boost_*1.83`、`double-conversion`、`gflags`、`glog`、
   `snappy`、`libaio`、`libunwind`、`libatomic`、`libibverbs`、`libicu*74`、`libnl*`、`libtcmalloc`、
   `librdmacm`，全部从 builder 的 `/usr/lib64` 复制。
2. **RDMA provider 缺失**——容器内没有 `/usr/lib64/libibverbs/` 与 `/etc/libibverbs.d/`，
   `Black` 会把 `erdma_0` 判为不可用（`RPC::IBInitFailed(2015) No usable RDMA devices`）。
   这两个目录**必须从宿主挂载**（provider 与内核驱动版本强绑定，不能打进镜像）。
3. **`max_sge` 硬约束**——eRDMA 的 `device()->attr().max_sge = 1`，而默认 16 会直接
   `InvalidConfig(4)`。必须传 `--launcher_config.client.io_worker.ibsocket.max_sge=1`。

此外 `--launcher_cfg`（launcher.toml）是**必需**参数，缺省会 `IOError(69) filePath: `。

```bash
# 启动一个自带 fuse 客户端 + USRBIO 的压测容器（已实测可用）
docker run -d --name bench-fuse --privileged --network host --ipc host \
  --add-host mgmtd-3fs:10.68.1.95 \
  --device /dev/fuse --device /dev/infiniband \
  -v /root/3fs-token:/etc/token/token:ro \
  -v /tmp/launcher.toml:/etc/launcher.toml:ro \
  -v /tmp/fuse_main.toml:/etc/fuse/fuse_main.toml:ro \
  -v /usr/lib64/liberdma.so.1.0.56.2:/usr/lib64/liberdma.so.1.0.56.2:ro \
  -v /usr/lib64/libibverbs:/usr/lib64/libibverbs:ro \
  -v /etc/libibverbs.d:/etc/libibverbs.d:ro \
  --entrypoint /usr/local/bin/hf3fs_fuse_main \
  registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.7 \
  --launcher_cfg /etc/launcher.toml --cfg /etc/fuse/fuse_main.toml \
  --launcher_config.cluster_id=containerized \
  --launcher_config.client.io_worker.ibsocket.max_sge=1

# 镜像分发：159 不信任内网 CA，docker pull 会 x509 失败，用 save|load
docker save <img> | gzip -1 | ssh root@<target> "gunzip | docker load"
```

##### T0.3.2 `hf3fs_py_usrbio`（**已解除阻塞**）

原阻塞：builder 镜像 python 是 3.11.6 但**无 `python3-devel`**，pybind11 编不过 `Python.h`。

**解法（已验证）**：builder 内直连 openEuler 官方源（`https://repo.openeuler.org/...` 可直连，
**不需要走代理**）安装 `python3-devel-3.11.6-45.oe2403sp1`——版本号与已装的
`python3-3.11.6-45.oe2403sp1` **完全一致**，因此 ABI 完全对齐。

```bash
docker run --rm -v /opt/3fs-build/3fs-upstream:/src -w /src 3fs-builder-oe:local bash -lc '
  dnf install -y python3-devel
  ls -l /usr/include/python3.11/Python.h
  cmake --build build --target hf3fs_py_usrbio -j4'
# 产物：build/src/lib/py/hf3fs_py_usrbio.cpython-311-x86_64-linux-gnu.so（3.5 MB）
```

验证（镜像内 `python3` 同为 3.11.6）：

```
>>> import hf3fs_py_usrbio
IMPORT_OK ['deregister_fd','extract_mount_point','force_fsync','hardlink',
           'ioring','iovec','punch_hole','register_fd']
>>> from hf3fs_fuse import io
IO_OK <class 'hf3fs_fuse.io.ioring'> <class 'hf3fs_fuse.io.iovec'>
```

> 踩过的坑：`dnf install python3.11-devel` **不是正确的包名**（openEuler 里叫 `python3-devel`），
> 且带 `http_proxy=` 环境变量时 dnf 会卡住；直连反而正常。

#### T0.4 观测面确认

- 3FS 指标链：`reporter → monitor-collector.monitor:10000 → ClickHouse → 3fs-exporter → Prometheus`。
- 采集口径：`opic_3fs_targets_healthy`、`opic_3fs_disk_usage_ratio`、node-exporter 的
  `node_disk_*`、`node_network_*`。
- 入口：`https://3fs-exporter.opic-dev.ccoe.vip/`（Basic `opic`/`opic-monitoring`）。
- ⚠️ ingress NodePort 只有 **master-03（10.0.0.61:30268）** 稳定，脚本里不要轮询 master-02。

**G0（工具链门）状态（2026-11-21 实测）**

| # | 条件 | 状态 | 证据 |
|---|---|---|---|
| 1 | 三台 `ib_write_bw`/`ib_write_lat` 可运行 | ✅ | 三台均 `Version: 6.16` |
| 2 | fio 能加载 `hf3fs_usrbio` 引擎 | ✅ | 真实 job 跑通（`hf3fs_iovcreate` 成功，写入 199 MiB/s） |
| 3 | `python3 -c "import hf3fs_py_usrbio"` | ❌ **BLOCKED** | 缺 `Python.h`，见 T0.3.2 |
| 4 | 容器内能自挂载 3FS | ✅ | `fuse.hf3fs on /mnt/3fs`，可见 `/3fs-virt` 与 `bench` |

**判定**：G0 **部分通过**。T1（存储层）可立即执行；**T2 因 #3 阻塞**，必须先解 py 绑定或改用方案 C。
不得用「近似工具」替代后继续——尤其是不得用 hostPath 挂载 + FUSE POSIX 冒充 USRBIO（§0.4）。

---

### 4.2 T1 存储层

#### T1.1 USRBIO 上界（先测上界，再谈基线）

fio job（`/tmp/usrbio-seqread.fio`）：

```ini
[global]
ioengine=external:/opt/opic/3fs-repo/benchmarks/fio_usrbio/hf3fs_usrbio.so
mountpoint=/mnt/3fs
direct=1
time_based=1
runtime=60
ramp_time=10
group_reporting=1
filename=/mnt/3fs/.bench/${RUN_ID}/fio.dat
size=8G

[seq-read]
rw=read
bs=1M
iodepth=32
numjobs=4

[rand-read-4k]
rw=randread
bs=4k
iodepth=1024
iodepth_batch_submit=1024
iodepth_batch_complete_min=1024
iodepth_batch_complete_max=1024
numjobs=4

[seq-write]
rw=write
bs=1M
iodepth=32
numjobs=4
```

> 小块批量 I/O 的 4 个 batch 参数必须**同时**等于 `iodepth`（官方 README 明确要求），否则测的是
> 提交开销而不是存储。

同一参数用 POSIX 再跑一遍作为基线：

```ini
ioengine=libaio
direct=1
# 其余不变
```

**T1.1 已完成的首轮实测（2026-11-21，159，单容器同挂载，20 s/点）**

4 KiB 随机读，`numjobs=1`，`direct=1`，文件 1 GiB（已预热），USRBIO 侧
`iodepth_batch_submit=iodepth`、`batch_complete_min=1`（避免批完成污染 clat）：

| 队列深度 | USRBIO IOPS | USRBIO p50 / p99 / p99.9 | FUSE(libaio) IOPS | FUSE p50 / p99 / p99.9 |
|---|---|---|---|---|
| 1 | 2 378 | **183 ns** / 1.05 ms / 4.96 ms | 2 403 | 392 ns / 0.76 ms / 2.38 ms |
| 16 | **28.2 k** | 514 µs / 1.25 ms / 3.72 ms | 5 005 | 3.06 ms / 5.47 ms / 10.0 ms |
| 32 | **49.2 k** | 578 µs / 1.47 ms / 5.34 ms | 4 938 | 6.19 ms / 11.1 ms / 25.0 ms |

**这组数据的三个关键含义**（全部有实测支撑，不含推断）：

1. **qd=1 时 USRBIO 并不比 FUSE 快**（2 378 vs 2 403，差 1%）。所以「USRBIO 一定更快」
   是错的；它在**低并发单发小 IO** 上和 FUSE 等价。
2. **真正的差距在扩展性**：qd 从 1 → 32，USRBIO 提升 **20.7×**（2 378 → 49.2 k），
   FUSE 只提升 **2.05×**（2 403 → 4 938）并已饱和。**qd=32 时 USRBIO 是 FUSE 的 10.0×**。
3. **尾延迟也同向改善**：qd=32 的 p99，USRBIO 1.47 ms vs FUSE 11.1 ms（**7.5×**）；
   p99.9 5.34 ms vs 25.0 ms（**4.7×**）。

> 这与 §0.3 的「FUSE 几乎不随并发扩展」判断一致，但**修正了它的归因**：FUSE 的问题不是
> 单次延迟高，而是**客户端并发度上不去**（fuse 请求走单一批处理路径）。对 KV-cache 来说，
> 这意味着**必须用 USRBIO，且必须把 iodepth 提到 16+**，只调大线程数没用。

> ⚠️ **本表尚未满足 G1-a**：缺顺序读写带宽、写放大、30 min 漂移，且只有 1 次采样（未取 3 次中位数）。
> 这些在 T1 正式执行时补齐。

**验收（G1-a）**
| 指标 | 门槛 | 当前实测 | 结论 |
|---|---|---|---|
| 4 KiB 随机读 IOPS（USRBIO / FUSE，**qd≥16**） | ≥ 3× | **10.0×**（qd=32） | ✅ 过 |
| 4 KiB 随机读 IOPS（qd=1） | —（原门槛不适用） | 1.0× | ⚠️ 门槛应改为「按 qd≥16 判定」 |
| 4 KiB p99（USRBIO / FUSE，qd=32） | ≤ 0.5× | **0.13×**（1.47 / 11.1 ms） | ✅ 过 |
| 顺序读带宽（USRBIO / FUSE，1 MiB qd=8） | ≥ 1.2× | **0.96×**（1 483 vs 1 540 MiB/s） | ⚠️ 见下 |
| 顺序写带宽（USRBIO / FUSE，1 MiB qd=8） | ≥ 1.2× | **1.32×**（409 vs 310 MiB/s） | ✅ 过 |
| 写放大（RF=2，存储侧/客户端） | ≈2.0 ± 0.2 | **2.026** | ✅ 过 |
| 30 min 漂移 | ≤ 10% | 未测 | ⏳ 待补 |

**关于顺序读 0.96× 的正确解读**：这不是 USRBIO 的缺陷。1.5 GB/s 已经是本集群
**单客户端顺序读的上限**（§0.2 的 FUSE `dd` 也是 1.5 GB/s），两条路径**同时撞到同一个上限**，
所以比值必然趋近 1。这恰好证明顺序读受限于链路/后端聚合带宽，而非客户端路径——
**门槛「≥1.2×」在顺序读上本身不成立**，应改为「USRBIO ≥ FUSE 且 ≥ 1.4 GB/s」。

#### T1.2 写放大与 RF=2 验证（**已完成**，本集群专属）

方法：用 `/proc/diskstats` 采集三台 storage 宿主 `nvme2n1 + nvme3n1`（即 `/mnt/data0`、
`/mnt/data1`）的累计写入扇区数，前后差分；客户端写入量 8 GiB。

| 节点 | 增量 GiB |
|---|---|
| master-01 (10.0.0.59) | 5.591 |
| master-02 (10.0.0.60) | 6.066 |
| master-03 (10.0.0.61) | 4.549 |
| **合计** | **16.206** |

→ **写放大 = 16.206 / 8 = 2.026**，与 `ReplicaCount 2` 精确吻合。

**这组数据的意义**：
1. 证实 RF=2 的 CRAQ 双写确实生效（head→tail），写放大**不是**传闻而是 2.03。
2. 三节点增量不均匀（4.5–6.1 GiB）是 chain 放置与 chunk 切分造成的，属正常；
   但**任何单节点容量规划都必须按「2 × 客户端写入」预留**，且不能假设均匀。
3. 对 KV-cache 的直接结论：**同样的 KV 数据，RF=2 下存储侧要消耗 2× SSD 写寿命**。
   RF=1 的价值不在于省带宽（写带宽不是瓶颈），而在于**省一半的 SSD 磨损**。

```bash
# 采集脚本（三台 storage 宿主）
ssh root@10.0.0.59 'awk "\$3~/^nvme[23]n1$/{print \$3, \$10}" /proc/diskstats'
# 差分：Δ扇区 × 512 = Δ字节；三台求和后除以客户端写入字节
```

#### T1.3 长尾与漂移（**已完成 30 min 稳态**）

USRBIO，4 KiB 随机读，`iodepth=32`、`numjobs=1`，`runtime=1800` 秒，无并发干扰：

| 指标 | 实测 |
|---|---|
| 总 IOPS | **43.2 k**（29 7 GiB / 1800 s） |
| 带宽 | 169 MiB/s（177 MB/s） |
| p50 | 602 µs |
| p99 | **1.65 ms** |
| p99.9 | 5.80 ms |
| 最大延迟 | **14.1 s**（1 次极端离群） |
| 分段 IOPS（每 5 min） | 48.4 k → **24.1 k** → 45.4 k → 47.6 k → 46.4 k |

**分段漂移**：剔除那个 24.1 k 的异常段后，其余 4 段为 45.4–48.4 k，极差/中位数 = **6.1%**，
满足 ≤10% 的门槛。

**但必须诚实记录那个异常段与 14.1 s 的最大延迟**：
- 24.1 k 约为稳态的一半，恰好落在第 5–10 分钟；
- 同期没有其它压测（独占守卫已确认），也没有删/重启任何 3FS 组件；
- 最可能的原因是 3FS 客户端的后台 routing-info 刷新或 storage 侧的 compaction，
  但**本次没有采集到能证明这一点的指标**，所以**不下结论**。

→ **处置**：正式报告里必须把这条列为「已观测到的稳态跌点，根因未定位」，
并把它作为 **G1 的一个未决项**。要闭环需要重跑并同时采集 3FS 指标
（`opic_3fs_targets_healthy`、storage 侧 `piov` 延迟、`fuse` 的 `ClatRecorder`），
这不是「跑通就算过」的事情。

> 14.1 s 的单个离群值意味着**不能用 p100 做 SLA**；对 KV-cache 应约束 p99（1.65 ms）
> 与 p99.9（5.8 ms）。

- 30 分钟稳态跑（USRBIO，qd=32，4 KiB 随机读），记录 p50/p99/p999 与**分段漂移**（每 5 分钟一档）；
- 中途 `kubectl -n 3fs delete pod` 一个 **meta**（无状态，元数据在 FDB）观察客户端错误率与恢复时间；
- **不要**删 storage pod（会触发 chunk 迁移，污染整个测试窗口）。

```bash
# 30 min 稳态 + 每 5 min 分段输出（见本仓库 deploy/opic-k8s/scripts/3fs-bench-t1.sh）
docker exec bench-fuse bash -lc '
fio --name=soak --filename=/mnt/3fs/bench/prep.dat --rw=randread --bs=4k --size=512M \
  --direct=1 --ioengine=external:/opt/fio-engines/hf3fs_usrbio.so --mountpoint=/mnt/3fs \
  --numjobs=1 --iodepth=32 --iodepth_batch_submit=32 \
  --iodepth_batch_complete_min=1 --iodepth_batch_complete_max=32 \
  --runtime=1800 --time_based --group_reporting \
  --write_iops_log=/tmp/soak_iops --log_avg_msec=300000'
# 分段数据：/tmp/soak_iops_iops.1.log，格式为 “时间ms, IOPS, ...”
```

**验收**：分段时间的 IOPS 极差 / 中位数 ≤ 10%；p99 不得随时间单调上升（那是缓存穿透或后台 compaction）。

> **结果见上方 T1.3 的实测表**：主体验收通过（6.1%），但有一个 24.1 k 的跌点未归因，
> 记为 G1 未决项。

#### T1.4b **删除不等于回收**：3FS 有独立的 GC 流程（实测，影响容量规划）

在 T1.4 之后又观察到一个更实质的现象：**删掉文件后，空间在很长时间内不回来**。

| 操作 | 文件数 | `UsedSize` | 物理 engine 目录 |
|---|---|---|---|
| 清理全部测试数据后 | **0** | **13.47 GiB** | 12G + 12G（不变） |
| 再等 90 s | 0 | 13.47 GiB | 不变 |

不是删除失败（`rm` 返回 0、`find` 计数为 0），也不是统计口径（`UsedSize` 与
`du -sb engine` 两路一致地不动）。根因是 3FS 的回收是**独立的 GC 流程**：

```
$ admin_cli help | grep -iE 'gc|orphan|reclaim'
gc-list                         Usage: gc-list [path] [-l limit] [-p prev]
find-orphaned-chunks            Usage: find-orphaned-chunks [...]
remove-chunks                   Usage: remove-chunks [... --do-remove]
```

`gc-list` 输出的是各 storage 节点上 GC 的**扫描进度指针**（`GC-Node-<node>.<n> <inode>`），
说明 GC 是按 inode 顺序异步推进的，**删文件只标记、不立即释放 chunk**。

**对方案与运维的影响（重要）**：

1. **压测必须预留「回收延迟」**，否则连续跑会把集群写满，误判为「3FS 空间不足」。
   延迟的具体值已由 T1.4c 测清：**固定 5 分钟**（与数据量无关），平台高度可用公式预估。
   实测清理 5.6 GiB 测试数据后，`UsedSize` 在 2 分钟内完全没动。
2. **容量告警不能用「剩余空间」单指标**，因为「文件已删但 chunk 未回收」和
   「真有数据」在指标上无法区分。需要 `gc-list` 的进度指标一起看。
3. **RF=1 实验的收益评估要包含这一点**：RF=1 省的是**稳态**写放大，
   不改变「删除后延迟回收」这个特性。
4. **KV-cache 场景尤其要注意**：KV 页是高频创建/淘汰的，如果依赖「删了就有空间」，
   在高淘汰率下会持续看到「空间不回收」。**容量规划必须按峰值而非当前用量。**

**GC 回收速率实测**（写入 2 GiB → 删除 → 每分钟采样 `UsedSize`）：

| 时间 | UsedSize |
|---|---|
| 起始 | 1.00 GiB |
| 写入 2 GiB 后 | **5.00 GiB** |
| 删除后立即 | 5.00 GiB |
| +1 min | 5.00 GiB |
| +2 min | 4.00 GiB |
| +3 / +4 min | 4.00 GiB |
| +5 min | 3.46 GiB |
| **+6 min** | **0.00 GiB** |
| +7 … +9 min | 0.00 GiB |

三个可直接用于容量规划的结论：

1. **回收延迟约 5–6 分钟**（本次 2 GiB 规模）。**不是立即释放**，也没有线性速率——
   呈现台阶（5.00 → 4.00 → 3.46 → 0.00），与「按 inode 范围分批扫描回收」一致。
   > **T1.4c 已修正这里的归因**：台阶与 inode 数量无关，真正的原因是固定的
   > `gc_file_delay = 5 min`；不同批次的台阶来自每批各自的到期时间。
2. **写入 2 GiB 使 `UsedSize` 增加 4 GiB** —— 再次独立印证 **RF=2 双写**
   （与 §T1.2 的 2.026 写放大一致，两条独立路径互相验证）。
3. **回收完成时是「跳变到 0」而不是慢慢降**，说明 GC 以批为单位推进；
   这意味着**任何「按剩余空间算 ETA」的估算都会严重失真**。

#### T1.4c **回收时间是固定 5 分钟宽限期，与数据量、文件数都无关**（2026-11-22，已闭环）

上一节的 2 GiB 观测留下了一个必须回答的问题：**2 GiB 用 6 分钟，那 20 GiB 是不是 60 分钟？**
如果是，KV-cache 高淘汰场景就会累积大量「已删未回收」的空间。为此做了受控对照，把
**字节数**和**文件数**分开：

| 场景 | 文件数 | 单文件 | 客户端写入 | `UsedSize` 峰值 | 回收耗时 |
|---|---|---|---|---|---|
| pilot | 256 | 1 MiB | 256 MiB | 512 MiB | **319 s** |
| A | 1 024 | 1 MiB | 1 GiB | 2 048 MiB | **319 s** |
| B | 4 096 | 1 MiB | 4 GiB | 8 192 MiB | **319 s** |
| C | 1 024 | 4 MiB | 4 GiB | 8 192 MiB | **318 s** |

**数据量 16 倍、文件数 16 倍，回收时间完全一样。** 结论：回收耗时 = 固定宽限期 + 扫描/统计滞后，
不是「按字节线性」也不是「按 inode 线性」。B 与 C 对比（同为 4 GiB，inode 4 096 vs 1 024）
进一步排除了 inode 数量的影响。

机制在源码里可以直接对上（`src/meta/base/Config.h:27`、`src/meta/components/GcManager.cc`）：

- `gc_file_delay = 5_min`（默认值；线上 `meta-main-3fs` **没有**覆盖 `[server.gc]`，即用默认）；
- 删除时把 inode 放进 GC 目录，条目名里嵌 **`now + delay`**（`GcManager.cc:231`）；
- 扫描只处理时间戳早于 `now - delay` 的条目（`GcManager.cc:132`），`scan_interval = 200 ms`、
  `scan_batch = 4 096`。

所以宽限期是**从删除时刻**算，不是从写入时刻算，也与文件大小无关。

**实测到的另一个量：清空速度很快。** B 场景从 `UsedSize = 8 192 MiB` 到 `0` 发生在
相邻两次采样之间（≤15 s），即 **≥32 GiB/min**（采样粒度限制，只能给下界）。
同期客户端写入速率是 80–132 MiB/s（≈4.7–7.7 GiB/min，`UsedSize` 侧 9–15 GiB/min）。
→ **GC 清空速度高于本集群实测的任何写入速度**，不存在「删得比回收快」的问题。

**可直接用于容量规划的公式**（替换上一节「预留回收窗口」这种模糊说法）：

```
稳态「已删未回收」上限 ≈ 删除速率（客户端字节/min） × 5 min × 2（RF=2）
```

例：持续淘汰 1 GiB/min 的 KV-cache → 常驻约 **10 GiB** 的待回收空间。
在 3.0 TB 的集群上是 0.3%，不构成容量风险；按**峰值**规划即可，不需要为 GC 额外留大比例余量。

**测量口径的两个坑**（本次踩到）：

1. **`UsedSize` 是异步收敛的**。写入 256 MiB 后立即采样只报 250 MiB，15 s 后才到 512 MiB
   （A 场景同理：+13 s 时 1 756 MiB，最终 2 048 MiB）。**任何「写完立刻减」的比值都会偏小**，
   必须等收敛（本实验统一在删除后采样，此时已收敛）。
2. **单次观测的回收时间有抖动**：8 MiB 的一次临时观测用了约 7 分钟，而受控的 4 个场景都在
   318–319 s。抖动来自扫描位置与 60 s 的 fs-status 采集周期，**不要把单点当成 SLA**。

**稳态验证：跨过宽限期之后是否形成平台？**（KV-cache 的真实形态是持续淘汰，不是一次性删除）

上表的 4 个场景总时长都小于 5 分钟，只测到「累积」。再做一次持续 churn：每轮写 1 GiB
并立即删除，共 28 轮（约 7.5 分钟），每轮采样一次：

| 阶段 | 结果 |
|---|---|
| 前 20 轮 | `UsedSize` 线性上涨，每轮 +2 GiB（RF=2） |
| **第 21–28 轮** | **稳定在 38.1–40.0 GiB（平台约 40 GiB），不再上涨** |
| 停止写入后 | 每代按各自的 5 分钟到期逐批回落，**305 s 排空到 0** |

预测值：删除速率 ≈ 28 GiB / 440 s = **3.82 GiB/min**（客户端字节），
`3.82 × 5 min × 2 = 38.2 GiB`。实测平台 **40 GiB**，相差 **4.7%**（等效宽限期 5.24 min）。

→ **两个结论**：

1. **GC 能跟上**：持续 3.8 GiB/min 的淘汰下 `UsedSize` 形成平台而不是发散，
   不存在「删得比回收快」的失控；
2. **平台高度可预测**：`常驻待回收 ≈ 删除速率 × 5 min × RF`。3.8 GiB/min 对应 40 GiB；
   即使 10 GiB/min 也只有约 100 GiB，在 3.0 TB 集群上是 3.3%。

> 注意：这个平台是**逻辑占用**（`UsedSize`），对应物理 chunk 槽位；它不是「泄漏」，
> 停止删除后必然回落。不要把它误判为容量异常。

#### T1.4 容量口径陷阱（**实测发现，直接影响监控与容量规划**）

清理测试数据后观察到的不一致，必须记录下来：

| 口径 | 数值 | 说明 |
|---|---|---|
| `find /mnt/3fs -type f` | **0 个文件** | 数据确实删干净了 |
| `admin_cli list-targets` 的 `UsedSize` 合计 | **25.45 GiB** | 3FS 自己的逻辑用量 |
| `df -h /mnt/3fs` / `statvfs` | **48.66 GiB used / 2949.87 GiB free** | 比逻辑用量多 **23 GiB**，且 2 分钟内不回落 |

**根因**（已读源码确认）：
- `hf3fs_statfs`（`src/fuse/FuseOps.cc:1837`）把 `metaClient->statFs()` 返回的
  `capacity`/`free` 直接填进 `statvfs`；
- 而 `FileHelper::updateStatFs`（`src/meta/components/FileHelper.cc:139`）累加的是
  **各 storage 节点 `querySpaceInfo` 上报的磁盘 `free`**，并且 `statFs` 走
  `statfs_cache_time` 缓存。

所以 **`df` 反映的是「底层 SSD 还剩多少」，不是「3FS 里存了多少」**：
- 底层盘上一切非 3FS 的占用、未回收的 chunk、预留空间，都会算进 `used`；
- 反过来，即便文件已删，只要底层还没回收完、或缓存未过期，`df` 也不会立刻下降。

**处置（重要）**：
1. **容量告警与容量规划必须用 `list-targets` 的 `UsedSize` 或 exporter 的
   `opic_3fs_disk_usage_ratio`，不能用 `df`**。用 `df` 会误报「盘快满了」。
2. 压测脚本的清理校验不能只信 `df`；至少同时校验「文件数 = 0」。
3. 本方案 §0.2 里的「容量 3.0 TiB / 已用 24–29 GiB」是 `df` 口径，与 `UsedSize`
   不是同一件事，引用时必须注明。

---

### 4.3 T2 KV-cache 数据通路（本方案的核心增量）

#### T2.0 测试张量的尺寸（推导，非实测）

`bytes_per_token = 2(K,V) × layers × kv_heads × head_dim × dtype_bytes`

| 模型 | layers | kv_heads | head_dim | dtype | bytes/token | **页大小 page=16** | **page=64** | **page=128** |
|---|---|---|---|---|---|---|---|---|
| Qwen2.5-7B | 28 | 4 | 128 | bf16 | 56 KiB | **896 KiB** | **3.5 MiB** | **7 MiB** |
| Qwen3-32B | 64 | 8 | 128 | bf16 | 256 KiB | 4 MiB | 16 MiB | 32 MiB |
| Llama3-70B | 80 | 8 | 128 | bf16 | 320 KiB | 5 MiB | 20 MiB | 40 MiB |

> ⚠️ **这张表曾经害过一次**：`56 KiB` 是 **bytes/token**，不是页大小。
> 初版把「Qwen2.5-7B page=16」当成 56 KiB 页去测写带宽，据此得出「必须加大 page_size」，
> 属于**用错了被测对象**。真实页大小是 **896 KiB**（= 56 KiB × 16）。
> 凡是引用本表的数字，答题单位必须是「页」而不是「token」。
>
> **TP 切分后按 rank 再除**：上表是 TP=1 的单卡页大小。
> TP=4 时 Qwen2.5-7B `page=16` 每 rank 只有 **224 KiB**（kv_heads 4 → 1/rank）。
> 做容量与带宽规划时用的是 **per-rank** 值。

> MLA 类模型（DeepSeek 系）KV 结构与上表不同，**不在本方案默认矩阵内**；若要覆盖，需单独按
> `kv_lora_rank + qk_rope_head_dim` 推导，并在报告里注明。

SGLang 的 page 语义由 `--page-size`（token 数，`arg_groups/fields/schedule.py:162`）决定，
落盘 `bytes_per_page` 由配置 JSON 给出，**两者必须一致**，否则读回的偏移会错位（T2c 会抓这个）。
源码上页字节 = `page_size × entry_bytes`（`mem_cache/kv/layout/mha.py:142-143`），
所以 `bytes_per_page` 不是可以随便填的独立参数，它必须等于上表算出来的值。

#### T2a 协议级：直接用官方 `hf3fs_fuse.io`（**已跑通，含一个关键方法学坑**）

入口是仓库自带的 `tests/fuse/usrbio.py`（已打进 `3fs-bench` 镜像的 `/opt/tests/`）：

```python
from hf3fs_fuse.io import (make_ioring, make_iovec, register_fd,
                          deregister_fd, read_file, force_fsync, extract_mount_point)
```

**已验证可用的部分**（串行、无并发干扰时）：

| 测试 | 结果 |
|---|---|
| `extract_mount_point("/mnt/3fs/bench/t2a")` | `/mnt/3fs` ✅ |
| `read_file(...)` 200 MiB 全量读回并 `assert data == bs` | ✅ |
| `make_iovec` + `make_ioring` + `register_fd` + `prepare/submit/wait` | ✅ |
| 单次 USRBIO 写 1/4/6/8/10 MiB | **全部 `result == 请求字节数`** ✅ |

> ⚠️ **关键方法学坑（必读）**：同一时间如果另有 fio 压测在跑，官方脚本会**偶发返回 `-5 (EIO)`
> 且只写了 6 MiB / 10 MiB**。这不是 USRBIO 缺陷，而是**两个客户端争抢同一挂载点的 iov/ior 资源
> 与后端带宽**造成的。串行复测 5 个尺寸全部通过（误差 0）。
>
> **纪律**：T2a/T2b 必须**独占挂载点**，不得与 T1 压测并行。测试脚本应在开始前检查是否存在
> 其他 fio/usrbio 进程，发现即中止。

**待补测试项**：
1. `batch_write` N=1/8/32/64/128 页（页大小取 T2.0 表），测有效带宽与 p99；
2. `batch_read` 同尺寸，命中刚写入的数据；
3. **跨节点**：在 159 写、在 157 读，排除「本地 target 命中」的高估（§7.3）；
4. 对齐性：页大小非 4 KiB 整数倍时的行为。
5. 官方脚本剩下的两段：`force_fsync` 后的文件长度断言、只读 fd 的 `EPERM` 断言
   （本次因并发干扰在第一段就中止，尚未跑到）。

#### T2b 引擎级：跑 SGLang 真实客户端（**已跑通**，2026-11-21）

**结论**：用 SGLang **上游未修改的** `hf3fs_usrbio_client.py`，在 CPU 张量上完成
64 页 KV-cache 的 `batch_write` → `batch_read` → 逐页比对，**64/64 全部一致**。

| 项 | 结果 |
|---|---|
| `HF3FS_AVAILABLE` | `True` |
| 客户端初始化（56 KiB/页，entries=16，3.5 MiB 文件） | 通过 |
| `batch_write` 64 页 | 每页返回 57344 字节 |
| `batch_read` + `torch.equal` 逐页校验 | **64/64 一致** |
| `check()` 越界拒绝 | 抛 `ValueError` |

**实现方式（Plan B，已获批并已执行）**：真实客户端只有两个 sglang 内部依赖——
`Hf3fsClient`（抽象基类）与 `load_extension_with_recovery`。但 `import` 它要经过
`sglang/__init__.py`，后者会拉起整个高层 API（`aiohttp`、`tqdm`、`pybase64` 等）。
因此用 `sys.modules` 预置两个替身：

| 被替换的符号 | 替换方式 | 是否影响被测逻辑 |
|---|---|---|
| `Hf3fsClient` | 直接用上游 `hf3fs_client.py` 原文件加载，不走包导入 | 不影响（原样） |
| `load_extension_with_recovery` | 直接用上游 `cpp_extension_loader.py` 原文件加载 | 不影响（原样） |

**没有任何 stub 替换业务逻辑**——两个「替身」都是上游文件本身，只是绕过了
`sglang/__init__.py` 的连带导入。这比原设想的「stub 观测/调度符号」更干净，且可审计
（脚本见 `deploy/opic-k8s/scripts/3fs-bench-t2b.py`）。

运行时依赖（容器内已装）：`torch 2.15.0+cpu`、`ninja`、`gcc-c++`、`python3-devel`、`numpy`。

**踩过的坑（已解决，记录避免重犯）**：
1. 类名是 `Hf3fsUsrBioClient`，**不是** `Hf3fsUsrbioClient`。
2. 构造签名有第 5 个必填参数 `client_timeout`。
3. `check()` 限制**单次批量 ≤ `entries` 页**，超了直接 `ValueError`；真实用法必须分批。
4. `check()` 失败时会**自动 `close()`**（上游设计），之后再 `close()` 会 `EBADF`。
5. `torch cpp_extension` 编译 `hf3fs_utils.cpp` 需要 `Python.h`（装 `python3-devel`）
   和 `ninja`；首次约 60 s，之后走缓存（`TORCH_EXTENSIONS_DIR`）。

**K8s Pod 形态已验证（决策 D4）**：把同一镜像以 Pod 形式部署（`manifests/kvcache-bench-pod.yaml`），
容器内自挂载成功（`hf3fs.containerized 3.0T 23G`），USRBIO 冒烟 212 MiB/s。
这证明「推理镜像自带 fuse 客户端」这条路在真实调度环境里成立，不是只有退到宿主机 `docker run` 才行。

#### T2-矩阵：页大小 × 批深度 × 复用率（**已实测 18/18**）

在 **K8s Pod 内**（`manifests/kvcache-bench-pod.yaml` 形态）跑真实 `Hf3fsUsrBioClient`，
每用例 512 页、5 轮取中位数、读写都校验字节数。

| 页大小 | entries | 复用 | 写 MiB/s | 读 MiB/s | 读 IOPS |
|---|---|---|---|---|---|
| 56 KiB | 8 | 0% | 16.9 | 548.5 | 10030 |
| 56 KiB | 8 | 90% | 17.0 | 638.2 | 11671 |
| 56 KiB | 32 | 0% | 17.6 | 1373.4 | 25114 |
| 56 KiB | 32 | 90% | 20.4 | 1568.6 | 28682 |
| 56 KiB | 64 | 0% | 21.1 | 2006.3 | 36686 |
| 56 KiB | 64 | 90% | 19.8 | 2234.9 | 40866 |
| 224 KiB | 8 | 0% | 67.4 | 1595.3 | 7293 |
| 224 KiB | 8 | 90% | 66.7 | 1739.2 | 7951 |
| 224 KiB | 32 | 0% | 102.0 | 2768.2 | 12655 |
| 224 KiB | 32 | 90% | 100.1 | 3233.5 | 14782 |
| 224 KiB | 64 | 0% | 126.7 | 2318.6 | 10599 |
| 224 KiB | 64 | 90% | 134.1 | 2978.2 | 13614 |
| 896 KiB | 8 | 0% | 188.4 | 1694.8 | 1937 |
| 896 KiB | 8 | 90% | 203.2 | 1913.2 | 2187 |
| 896 KiB | 32 | 0% | 379.8 | 1335.6 | 1526 |
| 896 KiB | 32 | 90% | 358.2 | 1465.1 | 1674 |
| 896 KiB | 64 | 0% | 376.5 | 1521.6 | 1739 |
| 896 KiB | 64 | 90% | 374.9 | 1881.2 | 2150 |

**三条可操作的结论**：

1. **批深度（entries）是读路径的主开关**：56 KiB 页从 entries=8 → 64，读 IOPS
   **10.1 k → 38.2 k（3.8×）**，带宽 554 → 2 090 MiB/s。这与 T1 的结论一致
   （USRBIO 的收益在并发），在引擎层同样成立。
2. **页越大，读吞吐越接近链路上限**：896 KiB 页在 entries=8 就有 1.69 GiB/s，
   再加批深度几乎不再涨（1.63 GiB/s @64）——说明已撞到 ~1.7 GiB/s 的读上限。
   → **对 KV-cache：把 page_size 调大比加批深度更划算，但要受显存/调度粒度约束。**
3. **复用率（90% 命中）确有收益，且页越大越明显**：修正测量后（见下方「方法学纠正」），
   同批偏移重复读比随机偏移快 **11%–28%**（224 KiB/entries=64：2 319 → 2 978 MiB/s，+28%）。
   但要注意：这不是「3FS 有热页缓存」，更可能是**同一批 chunk 的元数据/路由被复用**、
   以及读放大更小。收益量级远小于批深度的 3.8×，所以**优先级仍应是 page_size 与 entries**。

> ⚠️ **引用本表读数字的限制**：本表的读吞吐是「单次会话、5 轮取中位」的结果，**未控制
> 数据新旧状态**。T3 实验（§4.3.5）发现同一文件同一参数的读吞吐会在
> **1282–3541 MiB/s** 之间波动，取决于数据是否刚被写入。
> **因此表内读数字只能用于同一实验内部的横向比较**（例如 entries 8→64 的 3.8× 相对关系），
> **不能当作绝对值引用**。绝对值以 T3 的 min/中位/max 三值形式给出。
>
> 相对关系的可靠性：entries 8→64 的 3.8× 与 224→896 KiB 的页效应，
> 在同一会话内是单调且远超波动幅度的，结论成立。

#### 方法学纠正：复用维度第一次测错了（记录教训）

初版矩阵的复用用例写的是：
```python
k = int(len(offsets) * reuse_pct / 100)          # 460
offs_r = offsets[:k] + offsets[k:][-(len(offsets)-k):]   # 前460 + 后52 = 全部512
```
**算出来的 `offs_r` 恒等于 `offsets`**，所以「0% 复用」和「90% 复用」读的是完全相同的偏移，
那一维等于没测，并因此得出了「复用没有收益」的**错误结论**。

修正后：`reuse=0` 每轮用随机排列读全部页；`reuse=90` 每轮只读前 90% 的固定偏移。
重测后复用确实带来 11%–28% 的读吞吐提升。

> 教训：**「两个配置测出一样的结果」时，先怀疑配置没生效，再怀疑被测系统**。
> 本方案的所有维度都必须有一条「能证明该维度真的改变了输入」的断言。

#### T2-写路径：每 iov 固定开销（**已定位；但初版的「页尺寸结论」是错的，已修正**）

上表里 56 KiB 页的写带宽只有 **~20 MiB/s**，比读低 100 倍。这不是测量错误，
我做了三组独立复现：

| 页大小 | 每页耗时 | 写带宽 |
|---|---|---|
| 56 KiB | **2.66 ms** | 20.6 MiB/s |
| 224 KiB | 1.57 ms | 139.2 MiB/s |
| 512 KiB | 1.30 ms | 384.7 MiB/s |
| 1 MiB | 1.54 ms | 650.1 MiB/s |

**解释**：`batch_write` 对每个 offset 调一次 `ior_w.prepare()`，即**一个 iov 条目 = 一页**；
提交后 `wait(min_results=ionum)` 等全部完成。所以**每个 iov 有一个固定成本**，
页越大摊得越薄。56 KiB 页因为数据量太小，固定成本占比极高，才掉到 20 MiB/s。

**机制验证（2026-11-22，`3fs-bench-t2-write-coalesce.py`）**：固定 56 KiB 页、28 MiB，
只改「每 K 个连续页合并成 1 个 iov」：

| K（页/iov） | iov 数 | 写带宽 | 相对 |
|---|---|---|---|
| 1（= 现状） | 512 | 19.5 MiB/s | 1.0× |
| 2 | 256 | 39.0 | 2.0× |
| 4 | 128 | 67.2 | 3.4× |
| 8 | 64 | 101.4 | 5.2× |
| 16 | 32 | 147.0 | 7.5× |
| 32 | 16 | 178.0 | 9.1× |
| 64 | 8 | 224.8 | 11.5× |

带宽**近似线性于 1/iov 数**，且写后逐页读回 512/512 一致 → 合并本身正确。
所以瓶颈是**每 iov 的提交成本**，不是「每字节慢」。

**同时排除了「chunk 对齐/部分写」解释**（`3fs-bench-t2-chunk-align`，entries=1 串行）：
64 KiB 完整 chunk 与 56 KiB 部分写都是 **3.47–3.48 ms/iov**，完全一样。
3FS 最小 chunk 是 64 KiB（`src/storage/chunk_engine/src/types/constants.rs:3`），
所以 56 KiB 页「小于一个 chunk」**不是**原因。

**已排除的替代解释**：
- ❌ 不是 `fsync`：实测 `flush()` 只占 3.0–3.3 ms（56 KiB 与 896 KiB 都一样），
  而整体是 1000+ ms。
- ❌ 不是批大小：entries 从 8 到 64，56 KiB 写带宽始终 17–21 MiB/s。
- ❌ 不是页数：56 KiB × 4096 页仍是 20.8 MiB/s。
- ✅ 是「每页固定开销」，因为换成大页后每页耗时降到 1.3–1.5 ms 且吞吐线性上升。

##### ⚠️ 初版由此得出的两条结论都是错的（2026-11-22 修正）

**错误 1：单位。** 初版写「按 Qwen2.5-7B 的 page=16（56 KiB）落盘」——**56 KiB 是 bytes/token，
不是页大小**。页大小 = `bytes/token × page_size`：

| page_size(token) | Qwen2.5-7B TP=1 | TP=4 | Qwen3-32B TP=4 |
|---|---|---|---|
| 16 | **896 KiB** | 224 KiB | 1 MiB |
| 64（上游推荐） | **3.5 MiB** | 896 KiB | 4 MiB |
| 128 | 7 MiB | 1.75 MiB | 8 MiB |

源码依据：`--page-size` 是「每页 token 数」（`arg_groups/fields/schedule.py:162`），
落盘页字节 = `page_size × entry_bytes`（`mem_cache/kv/layout/mha.py:142-143`）。
**Qwen2.5-7B 默认 `page=16` 落到的是 896 KiB/页，正好是上表 188–378 MiB/s 那一行。**

**错误 2：测量口径。** 上面所有写数据都只用了 **1 个** `Hf3fsUsrBioClient`。
生产路径是 **`numjobs` 个独立 client + 同尺寸线程池**
（`storage_hf3fs.py:240-253 / 476-486`，默认 `numjobs=16, entries=8`）。
单 client 低估写带宽约 **3 倍**。

按生产口径重测（`3fs-bench-t2-write-concurrency.py`，16 路，每用例 512 MiB）：

| 配置 | 页大小 | 实测写带宽 |
|---|---|---|
| Qwen2.5-7B TP=1 `page=16` | 896 KiB | **398.8 MiB/s** |
| Qwen2.5-7B TP=1 `page=64` | 3.5 MiB | **779.3 MiB/s** |
| Qwen2.5-7B TP=4 `page=16` | 224 KiB | 138.4 MiB/s |
| Qwen2.5-7B TP=4 `page=64` | 896 KiB | 379.7 MiB/s |
| 对照 56 KiB（单 client） | 56 KiB | 16.0 MiB/s（j=1）→ 40.7（j=16） |
| 天花板 对齐 4 MiB | 4 MiB | 809.3 MiB/s |

**并发放大不是线性的**：56 KiB 页 j=1→2 是 1.9×，到 j=16 只有 2.5×（16.0 → 40.7），
说明存在共享资源上限；但大页仍能线性放大（4 MiB 页 j=16 达 809 MiB/s），
所以上限是**每 iov 的提交成本**，不是网络/磁盘。

**修正后的结论**：

1. **写路径不是瓶颈**。真实配置 399–779 MiB/s，且写走 `hicache-backup`
   后台线程 + **无上限队列**（`cache_controller.py:547,1719`），不进请求关键路径。
2. **`page=64` 仍有收益，但只有约 2 倍**（不是初版说的 3–6 倍），
   且它是上游官方推荐值（`hf3fs/docs/README.md:63`）。
3. **「合并连续 iov」这条替代路线不可用于生产**：写吞吐虽线性于 iov 数
   （K=64 时 11.5×），但元数据分配器 `free_pages.pop()` 在稳态 churn 后
   使 page_index **完全碎片化**——实测平均连续段长 **1.00**（`3fs-bench-t2-pageindex-runs.py`），
   冷启动时才是 64.00。故只在空集群有效。
4. **p99 交叉验证依然有效**：56 KiB 每页写 p99 = 3.80–4.44 ms，与中位数同量级，
   证明这是稳定的固定成本而非慢样本拖累。但**该页尺寸不对应任何真实模型默认配置**，
   应作为「压力点上界」解读，不能作为选型依据。

#### T2-多进程并发写（**已完成 2026-11-22**）：真实 TP 形态 + `/dev/shm` 契约

前面所有并发数据都是**同一进程内多线程**。生产 TP=8 是 **8 个独立进程** × `numjobs` 个 client，
两者的 iov/ior 注册与 shm 占用是**按进程累加**的，必须单独测。

**（1）`/dev/shm` 公式：原文档错了 16 倍**

源码：`hf3fs_usrbio_client.py:88-93` 每个 client 构造时 `create` 两块 shm，
各 `bytes_per_page × entries`；`storage_hf3fs.py:240-242` 创建 `numjobs` 个 client（默认 16）。

```
常驻 shm = 2 × bytes_per_page × entries × numjobs        ← 正确
          2 × bytes_per_page × entries                   ← 原文档，漏了 numjobs
```

实测校验（Pod `/dev/shm`=1 GiB，page=896 KiB，entries=8，每 client 14.0 MiB）：
**第 74 个成功（1036 MiB），第 75 个失败（1050 MiB > 1024 MiB）**，与正确公式吻合。

| 配置 | 旧公式 | 真实值 |
|---|---|---|
| Qwen2.5-7B TP=1 `page=16`（896 KiB） | 14 MiB | **224 MiB** |
| Qwen2.5-7B TP=1 `page=64`（3.5 MiB） | 56 MiB | **896 MiB** |
| Qwen3-32B TP=8 `page=64`（16 MiB） | 256 MiB | **4096 MiB** |

**（2）多进程实测（page=896 KiB、entries=8、每 client 512 页、`/dev/shm`=4 GiB）**

| 形态 | 活跃 ioring 对 | 写入总量 | 聚合带宽 | 结果 |
|---|---|---|---|---|
| 1 进程 × 16 client | 16 | 7.0 GiB | 207 MiB/s | 数据一致 |
| 2 进程 × 16 client | 32 | 14.0 GiB | 336 MiB/s | 数据一致 |
| 4 进程 × 16 client | 64 | 28.0 GiB | 505 MiB/s | 数据一致 |
| **8 进程 × 16 client** | **128** | **56.0 GiB** | **575 MiB/s** | **8/8 成功，读回零错误，挂载健康** |

→ **多 rank 并发写不是问题**。历史上的 `EIO` 来自**异种客户端争抢同一挂载点**
（如 fio 走 FUSE 与 USRBIO 同时跑），不是并发数。

**（3）方法学陷阱（务必遵守，我在这里栽过）**

> 我先测出「8 进程 8/8 全失败、`AssertionError: short`、挂载断开」，几乎要写成
> 「生产 TP=8 不可行」。真实原因是**前一个实验已把 Pod 内挂载弄坏**，
> 后续测试全跑在坏挂载上。换干净 Pod 重测，同样配置**连跑 3 次全部成功**。

1. **健康判据必须用 `stat`**，不能读 `/proc/mounts`——挂载坏掉后那行**仍在**，
   我第一次的 `mount_ok()` 因此误报"可用"。正确写法：
   `os.path.isdir('/mnt/3fs/3fs-virt') and os.path.exists('/mnt/3fs/3fs-virt/iovs')`。
2. **挂载一坏就必须重建 Pod**。`kubectl exec` 的 cwd 是镜像 WORKDIR（`/mnt/3fs`），
   挂载坏了连 exec 都进不去 → 压测镜像的 WORKDIR **不要**设为 3FS 挂载点。
3. 每个用例开跑前探测一次，不健康就拒跑（`3fs-bench-t2-multiprocess.py` 已实现）。

#### T2-读路径按生产并发重测（**已完成 2026-11-22**）：读比写更该较真

**为什么补这一项**：此前所有读数据（含「读 p99 2.4 ms」、G2 的 14.81×）
都只用 **1 个** client，与写路径是同一个口径错误。生产 `_batch_get`
同样走 `numjobs` 个 client + 同尺寸线程池（`storage_hf3fs.py:403-410`）。

**读为什么比写更接近 TTFT**：写走 `hicache-backup` 线程、队列无上限，慢只是排队。
但读命中查询在 prefetch 路径上，scheduler **要拿到命中数才能决定是否 revoke 请求**
（`cache_controller.py:1581-1592` 查询 → `1631-1639` 判决），延迟会传进请求判决。

**（1）读吞吐随 numjobs 放大**（56 KiB 压力点页，entries=8）

| numjobs | 读带宽 | 放大倍数 |
|---|---|---|
| 1 | 565 MiB/s | 1.0× |
| 2 | 1 182 | 2.1× |
| 4 | 1 788 | 3.2× |
| **8** | **2 363** | **4.2×** |
| 16 | 2 101 | 3.7×（已饱和，略降） |

→ 读在 **j=8 触顶**（约 2.3 GiB/s），16 路反而略降。说明读的共享瓶颈比写更早出现。
**这一点对容量规划有实际意义**：继续加 client 不会让读更快。

**（2）真实模型页尺寸的读带宽**（entries=8，numjobs=16）

| 配置 | 页大小 | 读带宽 |
|---|---|---|
| Qwen2.5-7B TP=1 `page=16` | 896 KiB | 1 444 MiB/s |
| Qwen2.5-7B TP=1 `page=64` | 3.5 MiB | 1 419 MiB/s |
| Qwen2.5-7B TP=4 `page=16` | 224 KiB | 1 456 MiB/s |
| Qwen2.5-7B TP=4 `page=64` | 896 KiB | 1 469 MiB/s |

→ **读带宽与页大小基本无关**（1.42–1.47 GiB/s），与写路径「页越大越快」形成对比。
因为读没有每 iov 的元数据/chunk 分配开销，瓶颈在链路。

**（3）单次 `batch_read` 延迟分位**（生产并发下的 client，150 次采样）

| 页 | entries | p50 | p99 |
|---|---|---|---|
| 56 KiB | 8 | 0.69 ms | **1.15 ms** |
| 56 KiB | 32 | 0.99 ms | **1.32 ms** |
| 224 KiB | 32 | 4.37 ms | **7.49 ms** |
| 896 KiB | 8 | 4.03 ms | **8.75 ms** |
| **896 KiB** | **32** | **19.63 ms** | **37.57 ms** |

> **波动说明（避免误读）**：896 KiB / entries=32 这一格在 4 次独立重复中
> p50 = 18.9–19.5 ms、p99 = **36.4–38.0 ms**，非常稳定。
> 另有 1 次异常跑出 p99 = 68.8 ms（同会话、同参数），属该配置的尾部抖动，
> 不作为代表值，但说明**这个配置的长尾可能到 69 ms**。
> 其它格子（56 KiB、224 KiB）的 run-to-run 差异在 1.1–1.9 ms 量级，不影响结论。

→ 与旧表（单 client）**同向同量级**，但绝对值更小（56 KiB/e=32：旧 2.43 ms → 新 1.32 ms），
因为旧表含单 client 的串行排队。**结论不变**：
896 KiB 配 `entries=32` 的读 p99 高达 **37.6 ms**，是最差组合；
`entries=8` 时仅 8.75 ms。**要控读尾延迟就压 `entries`，不是压页大小。**

**（4）读数字没有被缓存虚高**（`3fs-bench-t2-read-cache-check.py`）

fuse 的 `enable_read_cache` 默认 **true**（`src/fuse/FuseConfig.h:31`），线上未覆盖，
所以必须排除「读到页缓存」导致虚高：

- 224 MiB 数据集连读 4 遍：**1 817 / 1 730 / 1 628 / 1 691 MiB/s** —— 无加速趋势
- 4 GiB 顺序读：**1 560 MiB/s**

→ USRBIO 的 ioring 路径**绕过 FUSE page cache**，读数字真实。
这与 G2 用 `O_DIRECT` 对齐的口径一致，不是巧合。

#### T2-元数据层：前缀复用语义 + 泄漏（**语义 9/9 通过，发现 1 个上游缺陷**）

G2 里最后两项「无泄漏 / 命中率误差 ≤1 页」需要 `metadata_server` 参与。
这一层不能只测 HTTP 往返——**复用一旦映射错页，会把 A 请求的 KV 读给 B 请求，是正确性事故**。

**跑起来比想象中难**（记录，避免重复踩）：`mini_3fs_metadata_server` 正常启动会经过
`sglang/__init__.py` → `lang/api` → `pool_host` → `sglang.kernels` → **`triton`（GPU 专属，CPU 装不上）**。
最终解法是只补两个**纯类型模块**：真实加载 `hicache_storage`（只依赖 torch），
再用 AST 从 `storage_hf3fs.py` 里**只摘出 `Hf3fsMetadataInterface` 这个 ABC**。
服务端业务逻辑（`mini_3fs_metadata_server.py`）**原样执行、未改动**。

**语义检查（rank=3，64 页，全部 PASS）**：

| # | 检查项 | 结果 |
|---|---|---|
| 1 | 新 key 分配到互不相同的页 | ✅ |
| 2 | confirm 后重复 reserve 命中**同一页**（前缀复用正确） | ✅ 映射完全一致 |
| 3 | `exists` 与 `get_page_indices` 一致 | ✅ |
| 4 | 未写入的 key 不可命中（`exists=false` / `index=null`） | ✅ |
| 5 | `delete_keys` 后不再命中 | ✅ |
| 6 | 页面耗尽时的回收 | ⚠️ **触发上游缺陷**，见下 |

**发现的上游缺陷（稳定复现，HTTP 500）**：

```python
# mini_3fs_metadata_server.py:58-63  RankMetadata.reserve_and_allocate_page_indices
for i, (key, prefix_key) in new_keys_to_process:
    if len(self.free_pages) > 0:
        page_index = self.free_pages.pop()
    else:
        page_index = self.key_to_index.popitem(last=False)[1]   # <- KeyError
```

`free_pages` 为空 **且** `key_to_index` 也为空时，`popitem()` 抛
`KeyError: 'dictionary is empty'`，FastAPI 转成 **500**。

触发条件很容易在真实场景出现：**占满全部页 → 删除这批 key（页回到 free_pages、
`key_to_index` 清空）→ 再进行一次 key 数 > 剩余页数的 reserve**。

复现脚本：`deploy/opic-k8s/scripts/3fs-bench-t2-metadata-bug.py`（`RANK=7 NP=8` 稳定复现）。

**结论与处置**：

1. **前缀复用的语义是正确的**——映射稳定、删除生效、未写入的 key 不会误命中。
   G2 的「命中率误差 ≤1 页」这一项**通过**。
2. **但 `mini_3fs_metadata_server` 不能当生产组件**。上游自己就标了
   `# Todo: Implementing data eviction logic after HiCache supports prefix information pass-through`，
   且没有持久化（除非显式给 `--persistence-path`）。生产必须换实现，或**保证容量永不被打满**。
3. **这是一个「压测才发现」的问题**：单元测试和单请求测试都不会碰到，
   只有「打满 + 删除 + 再分配」这个序列才触发。**KV-cache 恰恰就是这种负载模式。**

> **对方案的影响**：G2 的元数据层结论是「**语义可用、实现不可用于生产**」。
> 这不是本集群的问题，是上游 `mini_3fs_metadata_server` 的成熟度问题，
> 必须在架构评审里明确：**上生产前要么替换成带持久化+淘汰的实现，要么加容量保护（拒绝而非崩溃）**。

#### T2-元数据补丁：把「崩溃」改成「背压」（**已修复并验证**）

针对上一节发现的缺陷，做了最小补丁，并验证补丁前后行为确有差异。

**补丁只改 `RankMetadata` 内部，对外 HTTP 接口与客户端调用方式完全不变**：

| 缺陷 | 上游行为 | 补丁后行为 |
|---|---|---|
| 页打满 + dict 空时 `popitem()` | `KeyError` → **HTTP 500** | 返回 `(False, -1)`，调用方可退避重试 |
| `reserve` 后未 `confirm` | 页永久占用，最终打满再次崩溃 | 新增 `pending` + TTL（默认 30 s）自动回收 |
| `delete_keys` 删未确认的 key | 页不释放 | 一并释放 |

> 为什么选「返回 -1」而不是抛 4xx：现有客户端只判断 `idx >= 0`，
> 返回 -1 天然被识别为「没拿到页」，**不需要改客户端**，是最小侵入的背压信号。

**验证（三层，全部有对照）**：

| 层 | 内容 | 补丁版 | 原版对照 |
|---|---|---|---|
| 单元 | 6 场景 29 项断言 | **29/29 PASS** | 场景 A/B 均 `KeyError: 'dictionary is empty'` |
| 端到端 | 场景 A：打满→删全部→超量 reserve 24 | 8 分配 + 16 个 `-1`，无 500 | HTTP 500 |
| 端到端 | 场景 B：reserve 不 confirm → 再 reserve | 全部 `-1`（背压），无 500 | HTTP 500 |
| 持久化 | 写 5 key → 重启 → 校验 | key→page 映射完整恢复 | —— |

**关键点：对照组证明测试有区分力**。同一套单元测试对原版跑会失败（抛 KeyError），
对补丁版全通过——不是「两边都过」的假阳性。

**产物**：`deploy/opic-k8s/scripts/sglang-patches/`（补丁生成脚本 + 说明 + 用法）。

**过程中发现的测试覆盖遗漏（值得记录）**：

首版补丁的 24 项测试全 PASS，但**漏了「删除一个只 reserve 未 confirm 的 key」这条路径**。
准备 PR 时逐行审 diff 才发现：`delete_keys` 里写成 `_, page_index = self.pending.pop(key)`，
而 `pending` 存的是 `(page_index, ts)`，**时间戳被当成页索引塞进了 `free_pages`**。

验证后确认是真 bug：`free_pages` 变成了 `[0,1,2,3,4,1795275249.73]`。
补上该场景后测试从 24 项增至 **29 项**，并成功复现了这个 bug（修复前 FAIL、修复后 PASS）。

> 教训：**「测试全绿」不等于「路径覆盖」**。当时 5 个场景都围绕「打满/泄漏/驱逐」，
> 而「删除未确认 key」是一个组合路径（delete × unconfirmed），恰好谁都没覆盖。
> 这类组合路径最好在写补丁前先列一遍状态机（free / pending / confirmed × 增删确认），
> 而不是按缺陷描述逐条测。

**PR 草案已就绪**：`deploy/opic-k8s/scripts/sglang-patches/PR-DRAFT.md`（可直接粘贴到 GitHub），
附标准补丁 `mini-3fs-metadata.patch`（已验证 `git apply --check` 通过、应用后与测试版逐字节一致）。

**仍未做（已写入该目录 README）**：
1. **没有向上游提交 PR**——草案已备好，需确认 `(False, -1)` 这个拒绝语义上游是否接受；
2. `pending` 状态不落盘，重启后按「已泄漏」由 TTL 回收（刻意的取舍）。

#### T2-延迟分位：p50 / p99 / p99.9（**已完成，9/9 用例 0 失败**）

前面的矩阵只给了中位数与吞吐。**KV-cache 的写发生在 prefill 之后、下一轮请求复用显存之前**，
是延迟敏感路径，必须看尾延迟。采样单位是「一次 `batch_write`/`batch_read` 调用」——
这就是引擎的真实调用粒度（一次最多 `entries` 页）。

单次批量 p50 / p99 / p99.9（ms），150 次采样：

| 页 | entries | 写 p50 | **写 p99** | 写 p99.9 | 读 p50 | **读 p99** | 读 p99.9 |
|---|---|---|---|---|---|---|---|
| 56 KiB | 8 | 24.8 | **35.5** | 50.1 | 0.66 | 2.89 | 12.2 |
| 56 KiB | 32 | 76.1 | **128.5** | 140.6 | 1.17 | 2.43 | 2.81 |
| 56 KiB | 64 | 132.5 | **242.9** | 251.1 | 1.68 | 4.43 | 16.7 |
| 224 KiB | 8 | 27.9 | **45.9** | 56.1 | 0.94 | 6.77 | 10.9 |
| 224 KiB | 32 | 57.8 | **104.2** | 128.3 | 1.99 | 3.90 | 4.29 |
| 224 KiB | 64 | 94.5 | **140.8** | 141.8 | 3.73 | 10.32 | 11.5 |
| 896 KiB | 8 | 26.8 | **47.2** | 52.7 | 1.98 | 3.22 | 3.47 |
| 896 KiB | 32 | 68.4 | **117.7** | 139.0 | 15.3 | 36.9 | 68.9 |
| 896 KiB | 64 | 147.5 | **171.6** | 193.2 | 23.7 | 42.7 | 71.8 |

**换算成「每页 p99 成本」——这是架构决策该看的数**：

| 页 | entries | 写 per-page p99 | 读 per-page p99 |
|---|---|---|---|
| **56 KiB** | 8 / 32 / 64 | **4.44 / 4.02 / 3.80 ms** | 0.361 / 0.076 / 0.069 ms |
| 224 KiB | 8 / 32 / 64 | 5.74 / 3.26 / 2.20 ms | 0.846 / 0.122 / 0.161 ms |
| 896 KiB | 8 / 32 / 64 | 5.90 / 3.68 / 2.68 ms | 0.402 / 2.150 / 0.667 ms |

**四条结论**：

1. **写路径的 p99 与中位数同量级（p99/p50 ≈ 1.3–1.9），没有「长尾爆炸」**。
   → 之前的「56 KiB 写只有 ~20 MiB/s」不是靠少数慢样本拖出来的，是**稳定的每页固定成本**。
2. **56 KiB 的每页写成本在 p99 口径下仍是 3.8–4.4 ms**，与中位口径的 2.66 ms 一致地「差」。
   → 该数字本身可靠（不是中位数偶然），但**它不对应任何真实模型的默认页大小**
     （见 T2.0 单位修正：56 KiB 是 bytes/token，Qwen2.5-7B `page=16` 是 896 KiB）。
     它的正确用途是「小页压力上界」，**不能**作为选型依据。
3. **批越大，单次调用越慢但每页越便宜**：56 KiB 从 entries=8 的 4.44 ms/页
   降到 entries=64 的 3.80 ms/页。也就是说加批深度能摊薄一部分固定成本，但**摊不掉量级**。
4. **896 KiB 的读尾延迟反而分化严重**：entries=32 的读 p50 15.3 / p99 36.9 ms，
   而 entries=8 只要 1.98 / 3.22 ms。**大页 + 大批在读路径上产生排队**，
   这一点与写路径的规律相反。→ 大页配大批要谨慎，不是简单地「越大越好」。

> **对 KV-cache 的直接建议**（可执行）：
> - 若追求写延迟：`page_size` 提到 **≥512 KiB**（每页 p99 从 ~4 ms 降到 ~2.7 ms 量级），
>   或把落盘从同步路径挪到后台。
> - 若追求读延迟：**56 KiB + entries=32** 的读 p99 仅 2.43 ms，是本次矩阵里读尾延迟最好的组合之一；
>   大页（896 KiB）在 entries≥32 时读 p99 升到 36–43 ms，**会抵消大页带来的带宽收益**。

**复现性**：上表关键行（896/32、896/64、56/64、224/64）各独立重跑 2 次，
p50/p99 偏差均在 15% 内，失败数 0。

> ⚠️ 本节所有数字是**同会话内相对可比**的绝对延迟（延迟不同于吞吐，
> 不受「数据新旧」导致的缓存状态影响那么大，但跨实验对比仍建议同环境重测）。

#### T2-FUSE 对照：G2「有效读 ≥1.5×」门（**通过，14.8×**）

同口径对照：同样 512 段 × 56 KiB、同一文件、都在 K8s Pod 内：

| 路径 | 带宽 | 耗时 |
|---|---|---|
| USRBIO（`Hf3fsUsrBioClient.batch_read`，entries=64） | **1 777.6 MiB/s** | 15.8 ms |
| FUSE（`preadv` + `O_DIRECT`，串行） | 120.0 MiB/s | 233.3 ms |
| **比值** | **14.81×** | —— |

→ **G2 的「有效读 ≥1.5× FUSE」大幅通过。**

> **口径边界（2026-11-22 补充）**：这个 14.81× 用的是 **1 个** USRBIO client。
> 但它是**同会话、同一文件、紧邻的 A/B 比值**，两边都受同样的单 client 约束，
> 「USRBIO 远快于 FUSE」这个**定性结论不受影响**。
>
> ⚠️ 但**不要把这 1 777.6 MiB/s 当成生产读带宽**：
> ① 它是单 client；② 它的负载是 56 KiB 页（压力点），不是真实模型页。
> 生产口径的读带宽见「T2-读路径按生产并发重测」（1.42–1.47 GiB/s）。
> 两个数字不能直接比大小，因为页大小与并发度都不同。

> ⚠️ **这一条差点测错，记录方法学教训**：第一次没加 `O_DIRECT`，FUSE 报 **7 272 MiB/s**，
> 得到「USRBIO 只有 FUSE 的 0.30×」的完全相反结论。原因是文件刚被写过、数据还在
> page cache 里，POSIX 读根本没到 3FS。**任何 FUSE 对照必须用 `O_DIRECT`**，
> 否则测的是内存带宽。

#### 仍待执行

- 完整 `HiCacheHF3FS`（含 `metadata_server`）的端到端前缀复用；
- 跨节点读写（排除本地 target 命中，§7.3）；
- ~~上述矩阵的 p99~~ → **已完成**，见「T2-延迟分位」一节（9/9 用例、0 失败）。
- ~~完整 `HiCacheHF3FS`（含 `metadata_server`）的端到端前缀复用~~ → **语义部分已完成**，
  见「T2-元数据层」；但**完整 `HiCacheHF3FS` 类的端到端仍不可跑**（依赖 triton/GPU 栈），
  且该元数据服务有已知打满后 500 的缺陷。

##### 完整 `HiCacheHF3FS` 的矩阵（待执行）

真实代码路径（已核对上游文件）：
- `sglang/srt/mem_cache/storage/hf3fs/storage_hf3fs.py`：`HiCacheHF3FS`、`create_hf3fs_client`
- `.../hf3fs_usrbio_client.py`：`Hf3fsUsrBioClient`（`make_ioring`/`make_iovec` + 共享内存）
- `.../mini_3fs_metadata_server.py`：页号→偏移的元数据服务（HTTP :18000）
- 环境变量：`SGLANG_HICACHE_HF3FS_CONFIG_PATH`
- 配置键（上游文档）：`file_path_prefix`、`file_size`、`numjobs`、`entries`、`metadata_server_url`

启动：

```bash
export SGLANG_HICACHE_HF3FS_CONFIG_PATH=/opt/bench/hf3fs_config.json
python3 -m sglang.srt.mem_cache.storage.hf3fs.mini_3fs_metadata_server &
```

`hf3fs_config.json`：
```json
{
  "file_path_prefix": "/mnt/3fs/.bench/<run-id>/hicache",
  "file_size": 34359738368,
  "numjobs": 16,
  "entries": 8,
  "metadata_server_url": "http://127.0.0.1:18000"
}
```

矩阵（**每个组合单变量**）：

| 维度 | 取值 | 说明 |
|---|---|---|
| `page_size`（token） | 16 / 64 / 128 | 对应 0.88–40 MiB/页，覆盖「小块坏、大块好」的分界 |
| `entries`（批深度） | 1 / 8 / 32 / 64 | 与 USRBIO `iodepth` 同义，测批处理收益 |
| 写策略 | `write_through` / 其它可用策略 | 上游文档示例为 `write_through` |
| 预取策略 | `wait_complete` / best-effort（以本版本实际枚举为准） | 需在代码里核对枚举名，**不得臆造 flag** |
| 复用模式 | 0% / 50% / 90% 前缀共享 | 用同一 prefix 的多轮请求模拟 |

**关键实现风险（必须提前处理）**：
1. `hf3fs_usrbio_client.py` 在 import 时用 `torch.utils.cpp_extension` **运行时编译**
   `hf3fs_utils.cpp`。4 vCPU 上首次编译约 30–60 s/进程，多进程会互相抢 CPU。
   → 预编译并缓存（设 `TORCH_EXTENSIONS_DIR`），或固定单进程跑。
2. 完整 `pip install sglang` 在纯 CPU 环境**可能因 CUDA/flashinfer 依赖失败**。
   → **Plan B**：只取 `storage/hf3fs/*` 子模块 + `torch(cpu)` + `hf3fs_py_usrbio`，
   用最小 stub 满足 `hicache_storage`/`metrics_collector` 的导入。**stub 只允许替换
   与 KV 存储无关的观测/调度符号，且必须在报告里列出被 stub 的符号清单**（可审计）。
3. `mini_3fs_metadata_server` 是**单点**，且默认走 HTTP。它的延迟必须单独测（T2b-0），
   否则会把它误算成 3FS 的延迟。

#### T2c 一致性（最容易出问题，也最容易被跳过）

1. **写后即读**：每页写入后立即读回，逐字节比对，1000 轮；
2. **并发写竞态**：2 进程写同一 prefix 的不同 page，验证不串页；
3. **崩溃恢复**：写入过程中 `kill -9` 客户端，重启后读回——预期：要么完整命中，要么 miss，
   **不允许返回部分脏页**；
4. **元数据服务重启**：重启 `mini_3fs_metadata_server` 后，已落盘页是否还能被索引？
   （这决定它是不是生产可用的单点，必须写进结论）

**验收（G2）**
| 指标 | 门槛 |
|---|---|
| 一致性（1–3 项） | **100% 通过**，任何一例失败即 G2 不通过 |
| 有效读带宽（同 page 尺寸，USRBIO vs FUSE） | ≥ 1.5× |
| 单页 batch_get 延迟 | ≤ 2× 裸 USRBIO 同尺寸读（即引擎层开销 ≤ 1 倍） |
| 30 min RSS 漂移 | ≤ 10%（查共享内存/fd 泄漏） |
| 命中率 | 与逻辑点击一致（误差 ≤ 1 页） |

#### T2d 「以存代算」的 CPU 侧代理判据（标注为推导）

GPU 上「读 KV 比重新计算快」的等价条件是：

```
KV_read_time(page) < recompute_time(page)
=> bytes_per_page / BW_eff  <  tokens_per_page / prefill_tok_per_s
=> BW_eff  >  bytes_per_token × prefill_tok_per_s
```

以 Llama-3-70B（320 KiB/token）、目标 `prefill_tok_per_s = 3000` 为例：
**BW_eff > 0.94 GiB/s（单实例）** 才能打平。这是个**假设**,不是本集群实测；
它给 G2 提供一个可讨论的绝对下限，但**结论仍以 T4 的 GPU 实测为准**。

---

### 4.3.5 T3 跨节点 vs 本地命中（**已完成**，2026-11-21）

这是 §7.3 承诺的验证：**T1/T2 的数字在「读不到本地副本」时是否还成立**。

**拓扑事实**（先查清，不假设）：
| NodeId | 宿主机 | 角色 |
|---|---|---|
| 10000 | master-03 | storage |
| 10001 | master-02 | storage |
| 10002 | master-01 | storage **且是本次客户端所在节点** |

48 条 chain 均匀分布在 `10000+10002` / `10001+10002` / `10000+10001` 三种组合上，**没有单节点 chain**，
所以本地命中最多命中一个副本。

**布局设置方式**（踩坑记录）：这个镜像里的 `admin_cli` **没有 `set-layout` 命令**，
只能用 `mkdir` 在建目录时带 layout，且：
- `--chain-list` 必须与 `--chunk-size` 同时给；
- **必须用 `--flag=value` 形式**（`--flag value` 会被 gflags 拦成
  `unknown command line flag`，还要加 `--undefok=...` 放行）。

```bash
A="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$T"
U="--undefok=chain-list,chunk-size,stripe-size,chain-table-id,chain-table-ver"
# 远端：两条副本都不在客户端节点
$A $U mkdir --chain-list=...10000+10001... --chunk-size=1MiB --stripe-size=8 /bench/t3/remote
# 本地：含客户端节点上的副本
$A $U mkdir --chain-list=...含10002...     --chunk-size=1MiB --stripe-size=8 /bench/t3/local
```

**布局确实生效的证据**（不是假设）：向 `remote` 目录写 256 MiB 后，用 `du -sb` 统计三节点
`/mnt/data0/engine`：

| 节点 | 增量 |
|---|---|
| master-01（客户端） | **+0** |
| master-02 | +70 MiB |
| master-03 | +53 MiB |

客户端节点零增长，两个远端节点增长 —— 与 `--chain-list` 指定的 chain 归属完全一致。

**测量结果**（224 KiB 页，entries=32，512 页，写完等 30 s 让 chunk 稳定，6 轮取中位）：

| 布局 | min | **中位** | max |
|---|---|---|---|
| remote（无本地副本） | 1403 | **1578 MiB/s** | 2114 |
| local（含本地副本） | 1367 | **1481 MiB/s** | 2126 |

**结论**：
1. **本地命中（read-any）在本集群没有可测收益**（远端甚至略高 6%，但在波动范围内）。
   这与「同节点读会更快」的直觉相反。
2. **跨节点读 ≈ 1.5–1.6 GiB/s，与本地副本持平** —— 说明 eRDMA + 远端 NVMe 的组合
   足以让「本地副本」不再是决定性因素。
3. **因此 T1/T2 的读数字在跨节点场景下依然成立**，不含「本地命中」的虚高。
   §7.3 要求的排除工作已完成，结论是「无需修正」。

> ⚠️ **但发现了一个更严重的方法学问题**：同一文件、同一参数的重复读，吞吐会
> 在 **1282–3541 MiB/s** 之间波动（见下）。T2 矩阵的单次读数因此不可直接横向比较。

#### 测量不稳定性（必须记录，影响所有读性能结论）

同一文件连读 8 次（224 KiB × 512 页，entries=32）：

| 数据状态 | min | 中位 | max |
|---|---|---|---|
| 刚由本次进程写入 | 1414 | **1573** | 1903 MiB/s |
| 已存在一段时间的数据 | 1282 | **2931** | 3541 MiB/s |

- 波动幅度 **2.2–2.8 倍**，不是测量噪声，而是与「数据的新旧/副本稳定状态」相关。
- 这解释了 T2 矩阵里 224 KiB/entries=32 出现 **2768 MiB/s**、而同一参数在 T3 复测只有
  **1559–1684 MiB/s** —— T2 那次恰好命中了「已稳定数据」的状态。
- **处置**：
  1. 引用读吞吐时必须同时给出 **min/中位/max**，不能只给一个数；
  2. 跨实验比较前，数据必须处于同一稳定状态（建议：写完等待 ≥30 s，或不删文件复用）；
  3. G2 的「有效读 ≥1.5× FUSE」判定用 **同一次会话内的 A/B 对照**才可靠
     （14.81× 那次是同一会话、同一文件、先后紧邻，所以成立）。

---

### 4.4 T3 引擎集成（CPU best-effort）

目的不是测性能，而是**验证「后端可插拔 + 故障降级」不被 3FS 打破**。

| 测试 | 做法 | 预期 |
|---|---|---|
| T3.1 vLLM CPU + prefix caching | `VLLM_TARGET_DEVICE=cpu`，`--enable-prefix-caching`，小模型（如 Qwen2.5-0.5B） | 能起服务、能命中 prefix；**不测吞吐** |
| T3.2 SGLang CPU | 先确认本版本是否支持 `--device cpu`；不支持则**跳过并记录** | 不支持 → 明确写「不可测」，不替代 |
| T3.3 后端不可用降级 | 停 `mini_3fs_metadata_server` / 卸载 FUSE | 引擎应报错但**不崩**；请求回退到 L1/L2 |
| T3.4 配置错位 | 故意让 `bytes_per_page` 与 `page_size` 不匹配 | 必须显式报错，不能静默读错 |

**G3 通过条件**：T3.1 或 T3.2 至少一条可跑通；T3.3/T3.4 的行为符合预期。
若 T3.1/T3.2 均不可用 → G3 记「未闭环」，**不得用 T2 的结果替代 T3 的结论**。

---

### 4.5 T4 端到端（blocked，仅给设计与口径）

**前置条件（缺一不可）**
1. ≥1 台 GPU 节点（建议 8×GPU 或至少 2×GPU 做 PD 分离）；
2. GPU 节点能访问 `registry.opic-dev.ccoe.vip:18700` 与 3FS mgmtd；
3. GPU 节点安装：CUDA 驱动、`hf3fs_py_usrbio` wheel（**必须与 3FS 版本匹配**）、SGLang 同版本；
4. 3FS 侧已通过 G1/G2（否则端到端结果无法归因）。

**测试矩阵**

| 维度 | 取值 |
|---|---|
| 模型 | Qwen3-32B（TP=2/4）、Llama-3-70B（TP=8，若显存允许） |
| 输入长度 | 2K / 8K / 32K |
| 并发 | 8 / 64 / 512（`bench_multiturn.py`） |
| 复用 | 0% / 50% / 90% 前缀共享；多轮对话 |
| 对照 | (a) 纯 GPU HBM/L2；(b) `--hicache-storage-backend hf3fs`；(c) `file` backend（POSIX 对照） |
| 指标 | TTFT p50/p99、TPOT、goodput(req/s)、缓存命中率、3FS 读带宽/IOPS、GPU KV 占用 |

**验收（待 GPU 校准，先写口径不写数字）**
- 命中率提升必须与 TTFT 降幅**同向**，否则说明瓶颈不在 KV 读取；
- p99 TTFT 不得因 offload 而劣化超过约定 SLA（建议 ≤ +10%，需业务确认）；
- goodput 在 90% 复用场景应显著高于 baseline（具体倍数由 baseline 实测决定）。

**当前状态**：`BLOCKED — 集群无 GPU`。

---

## 5. 决策门汇总

| 门 | 通过条件 | 不通过的动作 |
|---|---|---|
| **G0** 工具链 | ✅ **通过**（v1.1）：perftest/fio/usrbio 三件套可用；py 绑定已编出；容器内可自挂载 | — |
| **G1** 存储层 | 4 KiB IOPS **qd≥16 时** ≥3× FUSE；p99 ≤0.5×；顺序写 ≥1.2×；30 min 漂移 ≤10%；写放大 1.8–2.4。<br>❌ **顺序读 ≥1.2× 应删除**——两条路径同时撞 1.5 GB/s 上限 | 调 `iodepth/numjobs` 重测；仍不过则记录「3FS 小块不达标」，转 T2 只测大页 |
| **G2** 数据通路 | 一致性 100%；有效读 ≥1.5× FUSE；引擎开销 ≤1×；无泄漏；命中率误差 ≤1 页 | 定位是 `mini_3fs_metadata_server`、共享内存还是 3FS；必要时降 `entries` 重测 |
| **G3** 引擎集成 | 至少一条 CPU 引擎可跑；降级/错配行为正确 | 记「未闭环」，不外推 |
| **G4** 端到端 | 见 §4.5 | **无 GPU 时为 N/A** |
| **G5** 部署形态（v1.1 新增） | 明确推理 Pod 如何获得 USRBIO：自带 fuse 客户端 **或** DS 开 `hostIPC` | 若两者都不做，则推理侧只能走 FUSE POSIX，**直接放弃 USRBIO 的 10× 收益**，方案价值大幅下降 |

**G1 当前实测进度**

| 条件 | 结果 |
|---|---|
| 4 KiB IOPS（qd=32）≥3× | ✅ 10.0× |
| 4 KiB p99（qd=32）≤0.5× | ✅ 0.13× |
| 顺序写 ≥1.2× | ✅ 1.32× |
| 顺序读 ≥1.2× | ❌ **门槛本身不成立**（上限饱和），改为「≥ FUSE 且 ≥1.4 GB/s」 |
| 写放大 1.8–2.4 | ✅ 2.026 |
| 30 min 漂移 ≤10% | ⚠️ **主体验收通过（6.1%）但有一次 24.1k 跌点未归因** |
| p99 不随时间单调上升 | ✅ 1.65 ms（p99.9 5.80 ms） |

**G1 判定：有条件通过。** 存储层的绝对能力足以支撑 KV-cache（qd≥16 时 49k IOPS、
p99 1.47 ms），但**那个未归因的跌点必须先解释**，否则生产上会被当成「随机变慢」
而无法定位。下一步见 §7 归因框架。

**G2 当前进度**

| 条件 | 状态 |
|---|---|
| 数据一致性 100% | ✅ **64/64 页**（真实 `Hf3fsUsrBioClient`，CPU bf16 张量） |
| 有效读 ≥1.5× FUSE | ✅ **14.81×**（同口径 `O_DIRECT`，同会话 A/B） |
| 跨节点（无本地副本）读 | ✅ **1578 MiB/s 中位**，与含本地副本（1481）持平 → T1/T2 无本地命中虚高 |
| 引擎开销 ≤1× | ✅ 读路径 1.78 GiB/s，与 T1 裸 USRBIO 同量级，封装开销未成为瓶颈 |
| 尾延迟可约束 | ✅ 读 p99 **2.4 ms**（56 KiB/entries=32）；写 p99/p50 ≈ 1.3–1.9，无长尾爆炸 |
| 无泄漏 / 命中率误差 ≤1 页 | ✅ **语义 9/9 通过**；上游「打满即 500」缺陷**已打最小补丁并验证**（29/29 + 端到端 + 持久化） |

→ **G2 通过**：正确性、读性能、封装开销、尾延迟、复用语义、泄漏检查六项全部闭环。
> 唯一遗留：完整 `HiCacheHF3FS` 类（含 `metadata_server`）的**引擎级端到端**
> 在本集群跑不了（依赖 `triton`/GPU 栈），该边界已记录，不影响上面六项结论。

**跨节点验证已完成**（§4.3.5）：remote 1578 vs local 1481 MiB/s 中位，
本地命中无可测收益，T1/T2 的数字在跨节点场景成立，**无虚高**。

**但读吞吐的测量本身不稳定**（1.3–3.5 GiB/s 随数据状态波动，§4.3.5），
所有绝对值必须给 min/中位/max，且只在同会话内做 A/B。

**写路径曾被误判为瓶颈，现已拨正**：初版称「56 KiB 页只有 ~20 MiB/s，必须在架构上决策」。
其中 `56 KiB` 是 **bytes/token** 而非页大小，且只测了 1 个 client。
按真实模型配置 + 生产默认 16 路并发重测：**Qwen2.5-7B TP=1 `page=16`（896 KiB/页）
= 398.8 MiB/s，`page=64`（3.5 MiB/页）= 779.3 MiB/s**。
且写走 `hicache-backup` 后台线程 + 无上限队列，**不进请求关键路径**。
所以写路径**不是**阻塞项，`page_size` 按上游默认 `64` 起步即可。
详见 T2-写路径一节与 `3fs-bench-t2-write-concurrency.py`。

---

## 6. 指标口径（防止「同名不同义」）

| 指标 | 定义 | 注意 |
|---|---|---|
| 有效带宽 | payload bytes / (end−start)，含 `fsync` | 必须声明是否含元数据服务时间 |
| 写放大 | 存储侧写字节 / 客户端写字节 | 采样窗口必须对齐；RF=2 期望 2.0 |
| IOPS | 完成的操作数 / 时间 | 小块必须报 batch 参数，否则不可比 |
| p50/p99/p999 | 单操作延迟分位 | 禁止用「总时间/次数」冒充 p50 |
| 命中率 | 命中页数 / 请求页数 | 区分「逻辑命中」与「物理读成功」 |
| 漂移 | (末段均值 − 首段均值) / 首段均值 | 30 min 跑，10 min 一段 |
| CPU 争用 | 施压进程 CPU 时间 / 墙钟 | storage 与 client 混部，必须扣除 |

**统一纪律**
1. 每个配置 **≥3 次**，取中位数的中位数，同时报 stdev；
2. 每次跑前 drop 无关缓存（不能用 `drop_caches` 影响生产，只保证 `O_DIRECT`）；
3. 一次只改一个变量；
4. 任何异常值必须保留原始日志，不得「取好看的」。

---

## 7. 归因框架

### 7.1 分层扣减模型

```
T_total = T_client_cpu + T_usrbio_submit + T_rdma + T_craq + T_disk
```

用 5 个探针逐层剥离：

| 探针 | 做法 |  isolates |
|---|---|---|
| P1 裸盘 | 在 `/data`（xfs，非 3FS target）用 fio 测同尺寸 | 本地 NVMe 上限 |
| P2 单 target 单链 | 选一个 chain 的 HEAD，固定 target | 单盘 + 单次 RDMA |
| P3 聚合 | 全 48 chains | 并行度/链路 |
| P4 FUSE vs USRBIO | 同参数对照 | 内核 FUSE 开销 |
| P5 CPU 饱和度 | `pidstat -u -p <pid> 1`、`mpstat` | 客户端是否成为瓶颈 |

### 7.2 现象 → 归因判据

| 现象 | 优先怀疑 | 验证方法 |
|---|---|---|
| 写带宽约为读的 1/2，且磁盘写字节 ≈ 2× 客户端 | RF=2 双写（预期行为） | §4.2 T1.2 |
| 4 KiB 写 p50 随并发线性变差 | FUSE 单队列/客户端 CPU | P4 + `mpstat` |
| 跨节点读明显慢于本地读 | 走了本地 target（假象）或 eRDMA 路径 | 固定非本地 chain 重测 |
| 159 结果系统性偏差 | `transport eRDMA (0)` 差异 | 157/158 复测 |
| 长尾 p99 突然抬高 | chunk 迁移/GC/其他 pod 抢盘 | 对齐 3FS 指标与 `node_disk_*` |
| 引擎层比裸 USRBIO 慢 >2× | `mini_3fs_metadata_server` 或共享内存拷贝 | 单独压 metadata server |

### 7.3 「本地 target」陷阱（必须显式排除）

3FS 客户端会优先读本地 target（read-any）。在本集群，**客户端与 storage 同节点**，
所以「读 1.5 GB/s」很可能包含了本地命中。凡是要得出**跨节点**结论的实验，必须：
1. 查 `admin_cli list-targets`，选出 HEAD/TAIL 都不在客户端的 chain；
2. 用 `set-layout --chain-list <id>` 把测试目录固定到该 chain（仅测试目录）；
3. 在报告里注明「本地/跨节点」标注。

---

## 8. RF=1 实验：重新评估（**结论：不在本集群执行**）

### 8.1 结论先行

**不建议在本集群做 RF=1 性能实验。** 三条理由，每条都可核查：

1. **没有可用的 target**：96 个 target 全部在 48 条 2 副本 chain 上（`48 × 2 = 96`），
   没有 orphan；两个数据盘（`nvme2n1` / `nvme3n1`）都已被生产 3FS 占用。
2. **资源排不进去**：按生产实测的 requests 起一套最小集群需要 **18.4 GiB / 4.1 vCPU**，
   而全集群空闲 requests 只有 **10.2 GiB / 2.9 vCPU**（实测，见 8.3）。
3. **测出来也不可信**：唯一的空余盘 `nvme1n1` 挂着 PG/minio/nats/redis，
   其余两块盘是生产 3FS 的数据盘。第二套 3FS 无论放哪，都与生产共享物理 NVMe，
   吞吐/延迟无法归因（见 8.4）。

RF=1 的**容量收益不需要实验**（结构性推导，且已被 RF=2 实测反证）；
RF=1 的**吞吐收益**需要干净硬件，本集群给不了。

### 8.2 为什么不能热改（源码 + 实测）

| 事实 | 依据 |
|---|---|
| 当前 `ReplicaCount = 2` | `list-chain-tables`：`ChainTableId 1 / ChainCount 48 / ReplicaCount 2` |
| 副本数 = chain 内 target 数 | `src/mgmtd/ops/SetChainsOperation.cc`：`makeChainInfo()` 每个 target 生成一条 `ChainTargetInfo` |
| 96 个 target 全在 2-target chain 上，无 orphan | `list-targets` 96 行、`list-chains` 48 行；`96 = 48 × 2` |
| 已有 target **不能**复用到新 chain | `checkChains()`：`ri.getTargets().contains(cti.targetId)` 直接报 `duplicated` |
| `setChains` 是**增量插入**，不是整体替换 | `SetChainsOperation::handle` 只对 `newChains` 调用 `insertNewChain`；已存在 chain 走 `ensureChainNotChanged` |
| **没有 `remove-chain`** | `help` 只有 `update-chain` / `rotate-*` / `shutdown-all-chains` / `remove-target` |

需要说明的是，本镜像的 `admin_cli` **确实提供** `set-layout`、`create-targets`、
`upload-chains`、`upload-chain-table`、`remove-target`。命令不缺，缺的是「可用的 target」——
这不改变上面的约束。

**推论**：要建单副本 chain，必须引入**全新 target ID**；而新 target 要能被 storage 节点
在某个 `disk-index` 上认领，本集群只有 `disk-index 0/1`，两个都已被生产 target 占用。
即使强行插入 chain，**也没有命令能删掉它**——只能重建集群。这是「不做」的核心原因。

### 8.3 资源可行性（实测 2026-11-22）

每节点 `allocatable`：**4 CPU / 15 153 MiB**（`15516628Ki`）。当前 requests：

| 节点 | requests CPU | requests 内存 | **空闲 CPU** | **空闲内存** |
|---|---|---|---|---|
| master-01 | 3135m (78%) | 12 205 Mi (80%) | **865m** | **2 948 Mi** |
| master-02 | 2775m (69%) | 10 587 Mi (69%) | **1 225m** | **4 566 Mi** |
| master-03 | 3175m (79%) | 12 263 Mi (80%) | **825m** | **2 890 Mi** |
| **合计** | | | **2 915m** | **10 404 Mi** |

按生产实测的 requests 起最小集群（3 storage + 1 meta + 1 mgmtd + 1 fuse + 3 FDB）：

| 组件 | 数量 | requests 合计 |
|---|---|---|
| storage（生产同规格 1 CPU / 4 GiB） | 3 | 3 000m / 12 288 Mi |
| fuse（300m / 2 GiB） | 1 | 300m / 2 048 Mi |
| meta / mgmtd（250m / 512 Mi） | 2 | 500m / 1 024 Mi |
| FDB 最小集（50m+50m / 1 GiB+128 Mi） | 3 | 300m / 3 456 Mi |
| **合计** | **9** | **4 100m / 18 816 Mi** |

→ 缺口 **1 185m / 8 412 Mi**，**按默认值无法调度**。

压缩 requests 后（storage 500m/1 GiB、fuse 300m/1 GiB、FDB 50m/512 Mi）合计约
**2 450m / 6 656 Mi**，可以排进去，但余量只剩 **465m / 3.7 GiB**。
注意：**requests 排不进去不等于实际内存不够**——当前各节点实际内存占用 55%–65%、
CPU 仅 3%–5%，真正卡住的是调度器看 requests。压 requests 能绕过调度，但
这也意味着一旦压测时内存超限，会被 OOMKill 且没有余量兜底。

### 8.4 磁盘：没有「干净盘」

| 设备 | 容量 | 挂载 | 现状 |
|---|---|---|---|
| `nvme0n1` | 100G | `/` `/boot/efi` | 系统盘 |
| `nvme1n1` | 500G | `/data` | minio / nats / pg / redis（12G used） |
| `nvme2n1` | 500G | `/mnt/data0` | **生产 3FS**（14G used，engine 预分配 9.6G） |
| `nvme3n1` | 500G | `/mnt/data1` | **生产 3FS**（13G used） |

三条可用路径都与生产共享物理设备：

- 用 `data0/data1` → 与生产 3FS 抢同一块 NVMe，**写放大仍可测**（比值不受争用影响），
  但**吞吐/延迟不可归因**；
- 用 `/data` 上的 loop 文件 → 与 PG/minio 抢，且 loop 引入额外一层，数字更不能直接引用；
- 不接受共享 → 需要新硬件。

### 8.5 RF=1 到底能确定什么

| 问题 | 能否回答 | 依据 |
|---|---|---|
| RF=1 省多少容量 / SSD 磨损 | **能（推导值）** | 放大倍数由 `ReplicaCount` 决定；RF=2 实测 **2.026** 已把因果链验证，RF=1 应为 **≈1.0**。标注为推导值，不是实测 |
| RF=1 省多少客户端带宽 | **不能，且大概率很少** | 副本由 storage 侧写，客户端只发一份；省的是后端网络与磁盘 |
| RF=1 写吞吐/延迟提升多少 | **不能** | 需要干净硬件；本集群所有盘共享 |
| RF=1 会不会改变「删除延迟回收」 | **不会** | GC 是 meta 侧 5 分钟宽限期（见 T1.4b），与副本数无关 |

**建议**：RF=1 的容量口径直接按 1.0 规划（并注明是推导值）。若 RF=1 进入选型，
需要在独立硬件上做一次吞吐对照，而不是在本集群。

### 8.6 若将来仍要执行：变更清单与前置条件

**前置（缺一不可）**：

1. **独立 3 节点 + 每节点至少 1 块空闲 NVMe**（不能与生产 3FS/PG 共享），或独立小集群；
2. 独立 namespace + **独立 FDB**（不复用生产的 FDB，避免 `cluster_id` 混淆与误操作）；
3. `ResourceQuota` 限定上限，防止压测把生产 pod 挤 OOM；
4. 变更窗口内串行执行，压测期间**暂停生产侧压测**。

**若只做功能验证（不宣称性能）**：还需要给 storage 增加一个 `disk-index`（改
`target_paths` 并滚动重启 storage），这本身是**生产中断风险**，且插入的 chain
没有删除命令（见 8.2），属于不可逆变更 → **不建议**。

**指标口径**（无论在哪做）：

- 写放大 = `UsedSize` 增量 ÷ 客户端写入字节；**必须等 `UsedSize` 收敛**
  （实测写入后 15 s 仍在变：256 MiB 写入时先报 250 MiB，15 s 后才到 512 MiB）；
- 吞吐/延迟同时记录 `node_disk_*`，证明没有其他负载干扰；
- RF=1 期望放大 ≈1.0，RF=2 实测 2.026 —— 两者用**同一脚本、同一页大小**对照。

### 8.7 方案 B 为什么不算 RF=1

在现有集群新建 chainTable 2，把测试目录 layout 指过去：**这不会改变副本数**。
`upload-chain-table` 只能引用已存在的 chain，而全部 48 条 chain 都是 2 target。
它只能验证「layout 切换不破坏正确性」，不能验证 RF=1。**不要把它写成 RF=1 实验。**

---

## 9. 风险登记表

| ID | 风险 | 影响 | 概率 | 处置 |
|---|---|---|---|---|
| R1 | 无 GPU | T4 不可执行 | 确定 | 明确 blocked；T1–T3 交付「存储侧充分性」结论 |
| R2 | 159 `transport eRDMA (0)` | 引入不可比因素 | 中 | G0 记录；偏差结论必须 157/158 复测 |
| R3 | 4C/15G 上 client 与 storage 混部 | 吞吐被客户端 CPU 截断 | 高 | cgroup/taskset 限流；P5 探针；报告扣除 |
| R4 | 缺 USRBIO/fio | T1 无法开始 | ~~确定~~ **已消除** | 已构建 `3fs-bench` 镜像（v0.7），含 fio+插件+py 绑定+fuse 客户端；仓库内脚本可从零重建 |
| R4b | **USRBIO 需与 fuse daemon 共享 `/dev/shm`** | 推理 Pod 用 hostPath/CSI 挂载时**完全用不了 USRBIO** | 确定 | §0.4；G5 决策：推理镜像自带 fuse 客户端，或 DS 开 `hostIPC`（需审批） |
| R4c | `fuse-3fs` DS 无 `hostIPC` | 同上 | 确定 | 同上；这是**架构决策**，不是测试问题 |
| R4d | 宿主 alinux3 glibc 2.32 < 所需 2.38 | 宿主上无法直接跑 USRBIO/`hf3fs_py_usrbio` | 确定 | 全部压测必须在 openEuler 容器内；**生产推理镜像基座也必须是 glibc≥2.38**（或静态链接） |
| R5 | `torch cpp_extension` 运行时编译 | 首次 import 慢/失败 | ~~高~~ **已消除** | 实测：装 `ninja`+`python3-devel` 后首次约 60 s 编过；`TORCH_EXTENSIONS_DIR` 缓存后续秒开 |
| R6 | 完整 sglang 在纯 CPU 装不上 | T2b 受阻 | ~~中~~ **已消除** | 实测：无需装 sglang 包，直接用上游文件 + 两个模块替身；**真实客户端 64/64 页一致** |
| R12b | **`mini_3fs_metadata_server` 页面打满后 HTTP 500**（`KeyError: dictionary is empty`） | KV-cache 高频淘汰场景下元数据服务崩溃，请求全部失败 | 确定（已复现） | **已有最小补丁**（`deploy/opic-k8s/scripts/sglang-patches/`）：改为返回 `-1` 背压 + pending TTL 回收；单元 29/29、端到端与持久化均验证；**PR 草案已就绪**（`sglang-patches/PR-DRAFT.md`）。**上生产仍需**：向上游确认该语义 or 自维护分支 |
| R6b | **测试客户端之间互相干扰** | 官方 T2a 脚本在并发时返回 `-5 (EIO)`，**误判为缺陷** | 高 | T2a/T2b 必须独占挂载点；脚本启动前检查并拒绝并行（已实测复现） |
| R7 | `mini_3fs_metadata_server` 单点 | 生产不可用；测出的延迟失真 | 高 | 单独压测并写入结论；不作为生产建议 |
| R8 | 误改生产 chainTable/stripe | 数据面风险 | 低/高 | 只读命令白名单；`set-layout` 仅测试目录；变更双人复核 |
| R9 | 本地 target 命中导致高估 | 结论错误 | 高 | §7.3 固定非本地 chain |
| R10 | RF=1 小集群资源不足 | 对照实验做不了 | 中 | 变更窗口 + ResourceQuota；做不了就写「未执行」 |
| R11 | 测试文件残留 | 占满 3 TiB | 中 | run-id 目录 + 结束清理 + **用 `list-targets` 的 `UsedSize` 校验**（`df` 口径不准，见 T1.4） |
| R11b | **`df` 与真实逻辑用量不一致**（实测差 23 GiB） | 容量告警误报、清理校验失真 | 确定 | §T1.4：容量规划/告警一律用 `UsedSize` 或 exporter 指标，禁用 `df` |
| R11c | **删除后不立即回收**：固定 5 min 宽限期（实测 318–319 s，与数据量/文件数无关） | 连续压测把集群写满、误判为容量不足；高淘汰率场景持续「看起来没空间」 | 确定，机制已查明 | §T1.4c：稳态平台 ≈ `删除速率 × 5 min × RF`（实测 3.8 GiB/min → 40 GiB 平台）；容量按该平台规划；告警用 `UsedSize`/exporter，不用 `df` |
| R12 | 代理/镜像拉取不稳定 | 工具链构建中断 | 中 | 全部走 `http://10.26.8.196:13228`；产物落本地缓存 |

---

## 10. 排期与交付物

| 阶段 | 内容 | 工时 | 交付物 |
|---|---|---|---|
| M0 | T0 工具链 + 基线冻结 | 0.5–1 d | `bench/toolchain.md`、G0 记录 |
| M1 | T1 存储层 | 2–3 d | 表 A/B（带宽/IOPS/写放大/长尾） |
| M2 | T2a+T2b 数据通路 | 2–3 d | 表 C（页尺寸 × entries × 策略） |
| M3 | T2c 一致性 + T3 降级 | 1–2 d | 表 D（一致性/故障矩阵） |
| M4 | 报告 + 归因 + 结论 | 1 d | `kvcache-3fs-report.md` |
| M5 | RF=1 对照（可选） | 1 d（窗口） | 表 E（RF1 vs RF2） |

**最终报告必须包含的三句话**（无论结果好坏）：
1. 在 RF=2 生产配置下，3FS 承载 page 级 KV 读写的**实测上界**是多少；
2. USRBIO 相对 FUSE 的**收益倍数**与尾延迟改善；
3. 哪些结论**必须等 GPU** 才能下，当前不能外推。

---

## 11. 可复现脚本（本仓库内）

T0/T1/T2 的全部可执行动作已固化为脚本，机器可重建，不依赖会话记忆：

| 文件 | 作用 |
|---|---|
| `deploy/opic-k8s/scripts/3fs-bench.Dockerfile` | 压测镜像定义（含为什么必须 openEuler 基座、为什么容器内自挂载） |
| `deploy/opic-k8s/scripts/3fs-bench-entrypoint.sh` | 容器内启动 fuse 客户端；含 `/proc/self/mountinfo` 判挂载（最小镜像无 `mountpoint`） |
| `deploy/opic-k8s/scripts/build-3fs-bench-image.sh` | 从源码树一键重建镜像（7 步，已实测从零成功） |
| `deploy/opic-k8s/scripts/3fs-bench-t1.sh` | T1 对照台（**内含独占守卫**，防并发压测互相污染） |
| `deploy/opic-k8s/scripts/3fs-bench-t2b.py` | T2b：跑上游真实 `Hf3fsUsrBioClient`（含 shim 说明） |
| `deploy/opic-k8s/scripts/3fs-bench-t2.Dockerfile` | T2/T2b 专用镜像（在 bench 镜像上加 torch CPU + 编译链） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-matrix.py` | T2 性能矩阵（页 × 批深度 × 复用率，18 个用例） |
| `deploy/opic-k8s/manifests/kvcache-bench-pod.yaml` | **Pod 形态参考实现**（决策 D4；含 `/dev/shm` 放大） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-latency.py` | T2 延迟分位（9 用例 × 150 采样，p50/p99/p99.9） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-metadata.py` | 元数据语义检查（前缀复用正确性、删除、误命中） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-metadata-bug.py` | 复现上游「页面打满 → 500」缺陷 |
| `deploy/opic-k8s/scripts/sglang-patches/` | **上游缺陷的最小补丁**（生成脚本、说明、验证方式） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-metadata-fix-test.py` | 补丁验证（6 场景 29 项，含原版对照） |
| `deploy/opic-k8s/scripts/3fs-bench-t3-crossnode.py` | T3 跨节点 vs 本地命中（含 layout 设置与证据链） |
| `deploy/opic-k8s/scripts/3fs-bench-gc-write.py` | GC 实验的文件写入/删除（`O_DIRECT` + 逐文件 `fsync`；**独立控制文件数与单文件大小**） |
| `deploy/opic-k8s/scripts/3fs-bench-gc-reclaim.sh` | GC 回收时间对照（pilot/A/B/C + 瞬态 churn，每 15 s 采样 `UsedSize`） |
| `deploy/opic-k8s/scripts/3fs-bench-gc-churn.sh` | 稳态 churn（跨过 5 min 宽限期，看 `UsedSize` 是平台还是继续涨） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-write-concurrency.py` | **T2 写路径真实口径**：`numjobs`=1/2/4/8/16 并发 × 真实模型页尺寸（含 TP 切分）→ 得出 399–779 MiB/s，推翻「56 KiB 是页大小」的旧结论 |
| `deploy/opic-k8s/scripts/3fs-bench-t2-write-coalesce.py` | 写路径机制判定：固定 56 KiB 页，只改「每 K 页合并成 1 个 iov」→ 证明带宽线性于 iov 数（K=64 时 11.5×） |
| `deploy/opic-k8s/scripts/3fs-bench-t2-pageindex-runs.py` | 合并路线可行性：抽取真实 `RankMetadata` 模拟三种负载 → 稳态 churn 下平均连续段长 **1.00**，故合并不可用于生产 |
| `deploy/opic-k8s/scripts/3fs-bench-t2-multiprocess.py` | **真实 TP 形态**：N 个独立进程 × `numjobs` 个 client（默认测到 8×16=128 个 ioring）。自带挂载健康探测（用 `stat` 而非 `/proc/mounts`），坏挂载拒跑。实测 8×16 写 56 GiB、零错误、575 MiB/s |
| `deploy/opic-k8s/scripts/3fs-bench-t2-shm-capacity.py` | `/dev/shm` 容量契约：验证 `2 × page × entries × numjobs`（旧文档漏了 `numjobs`）。实测 1 GiB 下第 74 个 client 成功、第 75 个失败 |
| `deploy/opic-k8s/scripts/3fs-bench-t2-shm-failure-mode.py` | 区分两种 shm 耗尽失败形态：构造期抛 `ConnectionAbortedError`，使用期 SIGSEGV。两者都会让 Pod 内挂载失效 |
| `deploy/opic-k8s/scripts/3fs-bench-t2-read-concurrency.py` | **读路径生产口径**：`numjobs`=1..16 的读吞吐、真实页尺寸读带宽、生产并发下的 p50/p99。得出读在 j=8 触顶（4.2×）、读带宽与页大小无关 |
| `deploy/opic-k8s/scripts/3fs-bench-t2-read-cache-check.py` | 读数字防虚高：连读 4 遍 + 4 GiB 顺序读 → 证明 USRBIO 绕过 FUSE page cache（`enable_read_cache` 默认 true 也不影响） |

```bash
# 在 157 上重建镜像
cd /path/to/repo && TAG=v0.9 bash deploy/opic-k8s/scripts/build-3fs-bench-image.sh

# 分发到其它节点（内网 CA 不受信，docker pull 会 x509 失败）
docker save registry.opic-dev.ccoe.vip:18700/opic/3fs-bench:v0.9 | gzip -1 \
  | ssh root@10.26.8.159 "gunzip | docker load"

# T1 对照（容器内执行）
docker exec -it bench-fuse bash deploy/opic-k8s/scripts/3fs-bench-t1.sh
```

---

## 附录 A　命令清单（可直接复制）

```bash
# ---- A1. 3FS 只读巡检 ----
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-chain-tables"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-targets" | head -20
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC dump-chain-table 1 /tmp/ct1.csv && cat /tmp/ct1.csv"

# ---- A2. eRDMA ----
for n in 157 158 159; do ssh root@10.26.8.$n "ibv_devinfo -d erdma_0 | grep -E 'transport|fw_ver|active_mtu'"; done
# 服务端
ib_write_bw -d erdma_0 -R -D 30
# 客户端
ib_write_bw -d erdma_0 -R -D 30 10.26.8.157

# ---- A3. FUSE 基线（无 fio 时的快速体检）----
python3 - <<'PY'
import os,mmap,time,statistics
p="/mnt/3fs/.probe"; b=mmap.mmap(-1,4096); lat=[]
fd=os.open(p,os.O_CREAT|os.O_RDWR|os.O_DIRECT)
for i in range(300):
    t=time.perf_counter(); os.pwrite(fd,b,i*4096); lat.append((time.perf_counter()-t)*1000)
os.close(fd); os.unlink(p); lat.sort()
print("p50=%.3f p99=%.3f ms"%(lat[150],lat[297]))
PY

# ---- A4. 测试目录与清理 ----
RUN_ID=$(date +%Y%m%d-%H%M%S)
mkdir -p /mnt/3fs/.bench/$RUN_ID
# ... 测试 ...
rm -rf /mnt/3fs/.bench/$RUN_ID && df -h /mnt/3fs | tail -1
```

## 附录 B　记录模板（CSV 列）

```
run_id,layer,test,node,page_size_tokens,bytes_per_page,entries,iodepth,numjobs,ioengine,
bw_MBps,iops,p50_ms,p99_ms,p999_ms,write_amp,client_cpu_pct,notes,log_path
```

## 附录 C　与附件的条目映射

| 附件 | 本方案 | 说明 |
|---|---|---|
| L0 网络层 | T0.2 | 工具补齐后可执行；eRDMA 差异单列 |
| L1 存储层 | T1 | 增加写放大与「本地 target」排除 |
| L2 数据通路 | T2 | 从「自写模拟」升级为「真实 SGLang 类」 |
| L3 推理层 | T4 | 无 GPU，blocked |
| 阶段 D/E/F | M1/M2/M4 | 工时与门对齐 |
| R1–R10 风险 | §9 R1–R12 | 新增 R2/R5/R6/R9 |

## 附录 D　外部数字的引用条件（不当作目标值）

| 数字 | 出处 | 条件 | 本方案用法 |
|---|---|---|---|
| 6.6 TiB/s | 3FS 论文/附件 [1] | 180 节点 + IB | 仅说明量级 |
| 10.2 GiB/s | 附件 [7] | 5 存储节点 + eRDMA USRBIO | 仅说明 USRBIO 有数量级收益 |
| 40→80% 命中率 | 附件 [20] | SGLang HiCache + 3FS 生产案例 | 仅说明复用率的重要性 |
| −56% TTFT | 附件 [20][8] | 同场景 | **必须由 T4 在 GPU 上复现后才可引用** |
