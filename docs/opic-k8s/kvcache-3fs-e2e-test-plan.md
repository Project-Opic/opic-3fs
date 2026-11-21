# 在 opic-3fs 上验证「单副本 3FS 承载 KV-cache 推理加速」端到端测试技术方案

> 版本 v1.0 ｜ 日期 2026-11-21 ｜ 适用集群：opic-3fs（3 × 4vCPU/15GB，无 GPU）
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

| 层 | 目标 | 可执行性 | 关键工具 | 决策门 | 预计工时 |
|---|---|---|---|---|---|
| **T0 环境与工具链** | 把「不可测」变成「可测」：perftest/fio/USRBIO 客户端 | ✅ | dnf、cmake、fio 源码 | G0 | 0.5–1 d |
| **T1 存储层** | USRBIO 上界、FUSE 基线、写放大、长尾 | ✅ | `fio` + `hf3fs_usrbio.so` | G1 | 2–3 d |
| **T2 KV 数据通路** | 页级读写、命中/复用、一致性、恢复 | ✅（CPU 张量） | SGLang 真实类 + `hf3fs_fuse.io` | G2 | 2–3 d |
| **T3 引擎集成** | 后端可插拔、故障降级、接口正确 | ⚠️ best-effort | vLLM CPU / SGLang（若支持 CPU） | G3 | 1–2 d |
| **T4 端到端推理** | TTFT/TPOT/goodput | ❌ **blocked（无 GPU）** | GPU 节点 | G4 | 待 GPU |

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

#### T0.3 构建客户端工具链（本层最实质的工作）

三件产物：`perftest`、`fio`（含 `config-host.h`）、`hf3fs_usrbio.so`（fio 外部引擎）。

```bash
# 1) perftest：dnf 源已确认可用（版本 23.07.0.0.27）
dnf install -y perftest

# 2) fio：必须源码编译——发行版 rpm 不含 config-host.h（已核对 rpm -qlp）
cd /opt/build && curl -x http://10.26.8.196:13228 -LO https://github.com/axboe/fio/archive/refs/tags/fio-3.34.tar.gz
tar xf fio-3.34.tar.gz && cd fio-fio-3.34 && ./configure && make -j4
# 产物：./fio 与 ./config-host.h

# 3) hf3fs_api_shared + Python binding（增量构建，源码树与 build 目录已存在）
cd /opt/3fs-build/3fs-upstream/build
cmake --build . --target hf3fs_api_shared hf3fs_py_usrbio -j4
ls -l src/lib/api/libhf3fs_api_shared.so
ls -l src/lib/py/hf3fs_py_usrbio*.so

# 4) fio 外部引擎
cd /opt/opic/3fs-repo/benchmarks/fio_usrbio
make HF3FS_LIB_DIR=/opt/3fs-build/3fs-upstream/build/src/lib/api \
     HF3FS_INCLUDE_DIR=/opt/opic/3fs-repo/src/lib/api \
     FIO_SRC_DIR=/opt/build/fio-fio-3.34
ls -l hf3fs_usrbio.so
```

> 构建目标名已在本机 `cmake --build . --target help` 中确认存在：`hf3fs_api_shared`、
> `hf3fs_py_usrbio`（`pybind11_add_module`）。
> 全量重编在 4C/15G 上约 70–90 分钟；**本方案只做增量目标**，实测 build 目录已有
> `build/bin/{mgmtd,meta,storage,admin_cli,hf3fs_fuse_main}`，但 `src/lib/api/` 下**尚无 .so**，
> 所以这一步是必要的。

#### T0.4 观测面确认

- 3FS 指标链：`reporter → monitor-collector.monitor:10000 → ClickHouse → 3fs-exporter → Prometheus`。
- 采集口径：`opic_3fs_targets_healthy`、`opic_3fs_disk_usage_ratio`、node-exporter 的
  `node_disk_*`、`node_network_*`。
- 入口：`https://3fs-exporter.opic-dev.ccoe.vip/`（Basic `opic`/`opic-monitoring`）。
- ⚠️ ingress NodePort 只有 **master-03（10.0.0.61:30268）** 稳定，脚本里不要轮询 master-02。

**G0（工具链门）通过条件**
1. 三台 `ib_write_bw`/`ib_write_lat` 可运行且能互测（**eRDMA Standard 模式需 `-R`**，来自附件/厂商文档，需本机验证）；
2. `fio --enghelp` 能看到 `hf3fs_usrbio`；
3. `python3 -c "import hf3fs_py_usrbio"` 成功（或已知的 import 名）；
4. 上述任一失败 → **停止 T1**，先修工具链，不得用「近似工具」替代后继续。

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

**验收（G1-a）**
| 指标 | 门槛 | 依据 |
|---|---|---|
| 4 KiB 随机读 IOPS（USRBIO / FUSE） | **≥ 3×** | FUSE 实测 574 IOPS 串行、978 并发，提升空间明确存在 |
| 顺序读带宽（USRBIO / FUSE） | ≥ 1.2× | FUSE 已 1.5 GB/s，接近链路/盘上限时增幅会收敛，不强求 3× |
| p99 / p50 | ≤ 3 | 超过说明存在排队/重试，不是稳态 |
| 30 min 漂移 | ≤ 10% | 排除缓存逐步命中和 GC 干扰 |

#### T1.2 写放大与 RF=2 验证（本集群专属）

RF=2 意味着每笔写要落两个 target。验证方法（不用改配置）：

```bash
# 客户端写入量（已知：8 GiB）
# 存储侧增量：用 node-exporter 的 node_disk_written_bytes_total 或在宿主看 /proc/diskstats
for n in 157 158 159; do
  ssh root@10.26.8.$n "grep -E 'nvme[23]n1' /proc/diskstats"
done
```

**期望**：存储侧写字节 / 客户端写字节 ≈ **2.0**（允许 1.8–2.4，含 chunk 头与 RocksDB 元数据）。
若显著低于 1.8 → 说明有本地缓存/采样窗口错位；若高于 2.4 → 说明存在重写/COW 放大，需要记录。

**这一步是 P1 命题（RF=2 是否可接受）的核心证据**，也是 RF=1 对照的基线。

#### T1.3 长尾与恢复

- 30 分钟稳态跑，记录 p50/p99/p999；
- 中途 `kubectl -n 3fs delete pod` 一个 **meta**（无状态，元数据在 FDB）观察客户端错误率与恢复时间；
- **不要**删 storage pod（会触发 chunk 迁移，污染整个测试窗口）。

---

### 4.3 T2 KV-cache 数据通路（本方案的核心增量）

#### T2.0 测试张量的尺寸（推导，非实测）

`bytes_per_token = 2(K,V) × layers × kv_heads × head_dim × dtype_bytes`

| 模型 | layers | kv_heads | head_dim | dtype | bytes/token | page=16 | page=64 | page=128 |
|---|---|---|---|---|---|---|---|---|
| Qwen2.5-7B | 28 | 4 | 128 | bf16 | 56 KiB | 0.88 MiB | 3.5 MiB | 7 MiB |
| Qwen3-32B | 64 | 8 | 128 | bf16 | 256 KiB | 4 MiB | 16 MiB | 32 MiB |
| Llama-3-70B | 80 | 8 | 128 | bf16 | 320 KiB | 5 MiB | 20 MiB | 40 MiB |

> MLA 类模型（DeepSeek 系）KV 结构与上表不同，**不在本方案默认矩阵内**；若要覆盖，需单独按
> `kv_lora_rank + qk_rope_head_dim` 推导，并在报告里注明。

SGLang 的 page 语义由 `--page-size`（token 数）决定，落盘 `bytes_per_page` 由配置 JSON 给出，
**两者必须一致**，否则读回的偏移会错位（T2c 会抓这个）。

#### T2a 协议级：直接用官方 `hf3fs_fuse.io`（必定可跑）

```python
# /opt/opic/3fs-repo/tests/fuse/usrbio.py 是可参考的真实用例
from hf3fs_fuse.io import make_ioring, make_iovec, register_fd, deregister_fd
```

测试项：
1. `batch_write` N=1/8/32/64/128 页（页大小取上表），测有效带宽与 p99；
2. `batch_read` 同尺寸，命中刚写入的数据；
3. **跨节点**：在 159 写、在 157 读（157 需先挂载，或通过 pod 内挂载），排除「本地 target 命中」的高估；
4. 对齐性：页大小非 4 KiB 整数倍时的行为（预期报错或降级，需记录）。

#### T2b 引擎级：跑 SGLang 真实 `HiCacheHF3FS`（CPU 张量）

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
| **G0** 工具链 | perftest/fio/usrbio 三件套可用；eRDMA 互测通过 | 停止 T1；先修工具链。**禁止**用 FUSE 代替 USRBIO 交差 |
| **G1** 存储层 | 4 KiB IOPS ≥3× FUSE；顺序读 ≥1.2×；p99/p50 ≤3；30 min 漂移 ≤10%；写放大 1.8–2.4 | 调 `stripe/iodepth/numjobs` 重测；仍不过则记录「3FS 小块不达标」，转 T2 只测大页 |
| **G2** 数据通路 | 一致性 100%；有效读 ≥1.5× FUSE；引擎开销 ≤1×；无泄漏；命中率误差 ≤1 页 | 定位是 `mini_3fs_metadata_server`、共享内存还是 3FS；必要时降 `entries` 重测 |
| **G3** 引擎集成 | 至少一条 CPU 引擎可跑；降级/错配行为正确 | 记「未闭环」，不外推 |
| **G4** 端到端 | 见 §4.5 | **无 GPU 时为 N/A** |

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

## 8. RF=1 隔离实验（可选，需审批）

### 8.1 为什么不能「热改」

- `create-targets` 的语义是**为已存在的 target 补建 chunk 引擎**，不新建 chain、不改副本数
  （已核对 `CreateTargets.cc`：请求里的 `chainId` 来自现有 routing info）；
- 副本数 = chain 内 target 数，由 mgmtd 的 routing info 决定，**不是 chainTable 里的一个开关**；
- 因此在本集群把 RF 从 2 降到 1，等价于**重建一套 chain/target**，会动生产数据面。

**结论**：RF=1 不作为生产变更执行；只作为**独立小集群**的对照实验。

### 8.2 方案 A（推荐）：独立 namespace 小集群

| 项 | 配置 |
|---|---|
| 隔离 | 独立 namespace（如 `3fs-rf1`）+ 独立 FDB + 独立 mgmtd/meta |
| 存储 | 每节点 `/data/rf1/target{0,1}`（**loop 文件或目录**，各 100 GiB） |
| 副本 | 3 chains × 1 target（每节点 1 个），RF=1 |
| 组件 | 1 mgmtd + 1 meta + 3 storage + 1 fuse（够用即可） |
| 资源预算 | 约 6–8 GiB RAM、4–6 vCPU；**与生产 3FS 共享物理盘，必须串行跑** |
| 回滚 | `kubectl delete ns 3fs-rf1` + 删除 `/data/rf1` |
| 风险 | 4C/15G 上再起一套控制面，可能触发生产 pod OOM；**必须在变更窗口执行并设 ResourceQuota** |

**对照指标**：写放大（期望 ≈1.0）、4 KiB 写 IOPS、p99、顺序写带宽。
**产出**：`RF=1 / RF=2` 的比值 + 置信区间；若资源不足则明确写「未执行」，**不得用理论值冒充实测**。

### 8.3 方案 B（不推荐，仅记录）

在现有集群新建 chainTable 2，把测试目录 layout 指过去。**这不会改变副本数**（chain 仍是 2 副本），
只能验证「layout 切换不影响正确性」，不能验证 RF=1。**不要把它写成 RF=1 实验**。

---

## 9. 风险登记表

| ID | 风险 | 影响 | 概率 | 处置 |
|---|---|---|---|---|
| R1 | 无 GPU | T4 不可执行 | 确定 | 明确 blocked；T1–T3 交付「存储侧充分性」结论 |
| R2 | 159 `transport eRDMA (0)` | 引入不可比因素 | 中 | G0 记录；偏差结论必须 157/158 复测 |
| R3 | 4C/15G 上 client 与 storage 混部 | 吞吐被客户端 CPU 截断 | 高 | cgroup/taskset 限流；P5 探针；报告扣除 |
| R4 | 缺 USRBIO/fio | T1 无法开始 | 确定（当前） | T0 增量构建；这是本方案第一优先级 |
| R5 | `torch cpp_extension` 运行时编译 | 首次 import 慢/失败 | 高 | 预编译 + `TORCH_EXTENSIONS_DIR`；单进程 |
| R6 | 完整 sglang 在纯 CPU 装不上 | T2b 受阻 | 中 | Plan B：子模块 + stub（列出被 stub 符号） |
| R7 | `mini_3fs_metadata_server` 单点 | 生产不可用；测出的延迟失真 | 高 | 单独压测并写入结论；不作为生产建议 |
| R8 | 误改生产 chainTable/stripe | 数据面风险 | 低/高 | 只读命令白名单；`set-layout` 仅测试目录；变更双人复核 |
| R9 | 本地 target 命中导致高估 | 结论错误 | 高 | §7.3 固定非本地 chain |
| R10 | RF=1 小集群资源不足 | 对照实验做不了 | 中 | 变更窗口 + ResourceQuota；做不了就写「未执行」 |
| R11 | 测试文件残留 | 占满 3 TiB | 中 | run-id 目录 + 结束清理 + `df` 校验 |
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
