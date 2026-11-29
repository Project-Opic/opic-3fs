# KV-Cache 卸载 3FS · 测试案例清单

> 本文是**测试用例设计**，只定义"怎么测、测什么、期望什么"，不写实测值。
> 实测值统一挂在 `results/` 下，由脚本自动产出，避免手抄数字。

## 0. 命名与约定

| 前缀 | 含义 |
|---|---|
| `TC-F-xx` | 功能性案例（Function） |
| `TC-N-xx` | 非功能性案例（Non-functional） |
| `TC-P-xx` | 性能案例（Performance） |

每个案例固定六段：**目的 / 前置 / 输入 / 步骤 / 期望输出 / 实测结果**。
实测结果一栏在报告定稿时回填文件路径与截图编号。

## 1. 被测对象与拓扑

```
            ┌──────────────── 10.0.0.0/24 业务网 ────────────────┐
            │                                                    │
   master-01 (10.26.8.159)   master-02 (10.26.8.160)   master-03 (10.26.8.161)
   4 vCPU / 15.4 GiB         4 vCPU / 15.4 GiB          4 vCPU / 15.4 GiB
   - 3FS mgmtd/meta/storage  - 3FS mgmtd/meta/storage   - 3FS mgmtd/meta/storage
   - fuse DS                 - fuse DS                  - fuse DS
                                       │
                                   eRDMA 200G (erdma_0)

   3FS 命名空间：/mnt/3fs
     ├── kvhot   → chainTable 1，RF=2，48 链（双副本）
     ├── kvcold  → chainTable 3，RF=1，24 链（单副本）
     ├── bench   → 压测临时目录
     └── 3fs-virt
```

## 2. 功能性案例

### TC-F-01 · 3FS 单副本目录可用性

- **目的**：确认 RF=1 的 `kvcold` 可正常读写，作为后续卸载的落点。
- **前置**：3FS 集群 healthy；`/mnt/3fs` 已挂载。
- **输入**：`kvcold` 下写入 64 MiB 随机数据。
- **步骤**：
  1. `stat -f /mnt/3fs/kvcold` 确认挂载点与类型；
  2. `dd` 写入 64 MiB；
  3. `sha256sum` 比对回读。
- **期望输出**：写入成功；回读哈希与源一致；无 EIO。
- **实测**：`results/TC-F-01.txt`

### TC-F-02 · 3FS 双副本目录可用性

- **目的**：确认 RF=2 的 `kvhot` 可正常读写，且写放大符合链长。
- **前置**：同 TC-F-01。
- **输入**：`kvhot` 下写入 64 MiB，重复 3 次取中位数。
- **步骤**：同上，目录换为 `kvhot`，另用 `df` 观察容量变化。
- **期望输出**：写入成功；容量消耗 ≈ 逻辑写入 × RF。
- **实测**：`results/TC-F-02.txt`

### TC-F-03 · SGLang CPU 引擎起服（Qwen3-8B-AWQ）

- **目的**：确认 `sglang 0.5.23` 的 CPU 后端能在本节点把 8B INT4 模型拉起来。
- **前置**：模型权重已就位；`SGLANG_USE_CPU_ENGINE=1`。
- **输入**：`--device cpu --attention-backend intel_amx`，`--tp 1`。
- **步骤**：
  1. 启动 `sglang.launch_server`；
  2. 轮询 `/health_generate` 至 ready；
  3. `POST /generate` 单条短请求。
- **期望输出**：服务 ready；返回非空 completion；日志出现 `intel_amx` 后端。
- **实测**：`results/TC-F-03.log`

### TC-F-04 · vLLM CPU 引擎起服（Qwen3-8B-AWQ）

- **目的**：确认 `vllm 0.34.0` 的 CPU 后端可加载同一份 AWQ 权重。
- **前置**：vllm `+cpu` wheel；`LD_PRELOAD=libiomp5.so`。
- **输入**：`--device cpu --quantization awq_marlin` 或 `awq`（按实测支持定）。
- **步骤**：同 TC-F-03，端口区分。
- **期望输出**：服务 ready；`/v1/completions` 返回非空。
- **实测**：`results/TC-F-04.log`

### TC-F-05 · SGLang HiCache 挂载 3FS（单副本）

- **目的**：验证 `--hicache-storage-backend hf3fs` 能把 KV 页真正落到 `kvcold`。
- **前置**：TC-F-01 通过；`hf3fs_fuse.io` 可 import；`libhf3fs_api_shared.so` 在路径内。
- **输入**：`--enable-hierarchical-cache --hicache-storage-backend hf3fs`
  + `buffer_only` 模式（见 §4 选型说明）。
- **步骤**：
  1. 记录 `kvcold` 初始占用；
  2. 发起一批固定前缀请求；
  3. 记录占用增量与 `storage_write` 指标；
  4. 重启引擎后再发同前缀请求，观察 `storage_hit`。
- **期望输出**：目录出现 KV 文件；写入指标 > 0；重启后命中指标 > 0，TTFT 低于冷启动。
- **实测**：`results/TC-F-05/`

### TC-F-06 · SGLang HiCache 挂载 3FS（双副本）

- **目的**：同 TC-F-05，落点换为 `kvhot`，对比 RF 对性能与容量的影响。
- **输入**：路径指向 `kvhot`。
- **期望输出**：功能一致；写带宽低于单副本（写放大），容量消耗约 2×。
- **实测**：`results/TC-F-06/`

### TC-F-07 · KV 数据正确性（逐页比对）

- **目的**：证明卸载到 3FS 的 KV 读回后与写入一致，不是"写成功就算过"。
- **前置**：TC-F-05 已产生 KV 文件。
- **输入**：同一前缀两次请求，一次冷、一次热。
- **步骤**：
  1. 冷请求后记录输出 token 序列；
  2. 清空设备侧缓存（重启引擎）后热请求；
  3. 固定 `temperature=0`，比对两次输出。
- **期望输出**：两次输出 token 完全一致。
- **实测**：`results/TC-F-07.txt`

### TC-F-08 · LMCache 加载与 CPU 设备可用

- **目的**：确认 `LMCache 0.5.9rc1` 在无 GPU 环境可 import 并识别 CPU 设备。
- **输入**：`import lmcache`；打印版本与 device 列表。
- **期望输出**：版本 `0.5.9rc1`；device 含 `cpu`。
- **实测**：`results/TC-F-08.txt`

### TC-F-09 · LMCache hf3fs L2 adapter 可加载

- **目的**：确认 `BUILD_WITH_HF3FS=1` 编出的 C++ 扩展可 import。
- **前置**：`libhf3fs_api_shared.so` 与 `hf3fs_usrbio.h` 就位。
- **输入**：`from lmcache.v1.distributed.l2_adapters.hf3fs_l2_adapter import ...`
- **期望输出**：import 成功，无 `ImportError`。
- **实测**：`results/TC-F-09.txt`

### TC-F-10 · llm-d 1.0.0 组件就位

- **目的**：确认 llm-d v1.0.0 的 CPU 镜像可构建/运行，版本号可读出。
- **输入**：`docker/Dockerfile.cpu` 或源码 pip 安装。
- **期望输出**：版本 `1.0.0`；endpoint picker / gateway 组件可启动。
- **实测**：`results/TC-F-10/`

### TC-F-11 · llm-d 前置单引擎（端到端链路）

- **目的**：llm-d 作为路由层，后端挂 SGLang，完成一次真实推理。
- **输入**：llm-d gateway + 1 个 SGLang worker。
- **期望输出**：经 gateway 的请求返回正确 completion。
- **实测**：`results/TC-F-11/`

## 3. 非功能性案例

### TC-N-01 · 单副本故障可见性

- **目的**：RF=1 下停掉一个 storage target，观察读是否立即失败（无降级）。
- **前置**：`kvcold` 有数据。
- **步骤**：停目标 target → 读该目录 → 恢复 target。
- **期望输出**：读返回错误码而非静默错误数据；恢复后可读。
- **注意**：**该案例会短暂影响集群，须在测试窗口末尾执行并留恢复记录**。
- **实测**：`results/TC-N-01/`

### TC-N-02 · 内存上限下的稳定性

- **目的**：证明在可用内存仅 2.6–6.3 GiB 时，引擎不会因 OOM 崩溃。
- **步骤**：连续 200 请求，采样 RSS 与 `/proc/meminfo`。
- **期望输出**：无 OOM kill；RSS 稳定不单调增长。
- **实测**：`results/TC-N-02.txt`

### TC-N-03 · KV 目录并发写不冲突

- **目的**：多请求并发写 3FS 时无键冲突/覆盖。
- **输入**：8 并发 × 32 请求，不同前缀。
- **期望输出**：写入条数 = 预期；无错误日志。
- **实测**：`results/TC-N-03.txt`

### TC-N-04 · 重启后缓存可复用

- **目的**：验证 KV 在引擎重启后仍在 3FS，可被新进程复用（跨实例共享）。
- **步骤**：起服→写 KV→停服→起服→同前缀请求。
- **期望输出**：`storage_hit` 增长；TTFT 明显低于首次。
- **实测**：`results/TC-N-04/`

### TC-N-05 · 容量回收时延

- **目的**：确认删除后空间回收符合 3FS 的 GC 宽限期特性。
- **步骤**：删除 1 GiB KV → 每 30 s 采样 `df` 至稳定。
- **期望输出**：回收完成时间可解释（固定宽限期模型），不是立即。
- **实测**：`results/TC-N-05.txt`

## 4. 性能案例

### TC-P-01 · 3FS 顺序写带宽（单/双副本对照）

- **目的**：给出 RF=1 vs RF=2 的写带宽基线。
- **输入**：`fio` 顺序写，`bs=1M`，`size=2G`，`iodepth=16`，`numjobs=4`。
- **期望输出**：两者均有稳定 MB/s；双副本因写放大应低于单副本。
- **单位**：**MiB/s（1 MiB = 1 048 576 B）**，报告中一律注明。
- **实测**：`results/TC-P-01/`

### TC-P-02 · 3FS 随机读 IOPS（页级）

- **目的**：模拟 KV 页随机读，给出 IOPS 与尾延迟。
- **输入**：`fio` `randread`，`bs=4k`/`bs=56k`，`iodepth=1/8/32`。
- **期望输出**：IOPS 随 qd 上升；给出 p50/p99。
- **单位**：IOPS（次/秒）、ms。
- **实测**：`results/TC-P-02/`

### TC-P-03 · TTFT：冷 vs 热（单副本）

- **目的**：量化"以存代算"的直接收益。
- **输入**：固定 4K token 前缀；冷启动一次，热命中若干次。
- **期望输出**：热 TTFT < 冷 TTFT；给出降幅百分比与绝对值（ms）。
- **实测**：`results/TC-P-03/`

### TC-P-04 · TTFT：冷 vs 热（双副本）

- **目的**：同 TC-P-03，对比 RF 对热路径的影响。
- **实测**：`results/TC-P-04/`

### TC-P-05 · 吞吐与 TPOT

- **目的**：给出 decode 阶段 token/s 与每 token 时延。
- **输入**：并发 1/2/4，输出 128 token。
- **期望输出**：records token/s 与 TPOT（ms/token）。
- **实测**：`results/TC-P-05/`

### TC-P-06 · 卸载写对推理的干扰

- **目的**：证明后台写 3FS 不阻塞请求关键路径。
- **步骤**：稳态推理中开启/关闭卸载，比较 P99 TTFT。
- **期望输出**：差异在噪声范围内。
- **实测**：`results/TC-P-06/`

## 5. 选型说明：为什么用 `buffer_only`

节点可用内存不足以按常规 `cache` 模式（host pool = 2× device pool）预留大块主机内存。
SGLang 0.5.23 提供 `--hicache-host-memory-mode buffer_only`：主机内存只作为
GPU↔存储的在飞暂存区（默认 ratio 1.2），而不是常驻二级缓存。这与本环境的
"存储充足、内存稀缺"形态一致，因此 L2/L3 用例统一采用该模式，并在报告中
说明其对命中率的影响（L2 不保留 → 命中主要来自 L3）。
