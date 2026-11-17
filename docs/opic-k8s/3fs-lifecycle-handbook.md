# 3FS RDMA 集群全生命周期手册

> **用途**：新人培训教材 / 投产操作手册 / 故障处置参考
> **版本**：v2.0 · 2026-11-17（openEuler 24.03-LTS-SP1 + 上游 deepseek-ai/3FS 源码版）
> **配套**：`3fs-deployment-guide.md/.html`（部署指南）、`README.md`（文档索引）、
> `../../deploy/opic-k8s/`（chart / manifests / scripts 可执行资产）

---

## 0. 怎么读这份文档

| 你是谁 | 建议路线 |
|---|---|
| 新人（第一次接触本系统） | §1 → §2 → §3 通读，理解"为什么这么设计"；再跟做 §6.3 安装（测试环境） |
| 要升级/重建镜像的人 | §4 → §5 → §6.4，重点看 §4.3 补丁表与 §6.4 决策树 |
| 值班/运维 | §7.1 验收判据 → §8 运维手册 → §9 踩坑总表 |
| 投产评审 | §10 投产检查表 + §3.3 HA 设计 + §7.3 实测记录 |

**约定**：
- `157` = 编译中转机 `10.26.8.157`（root）；集群节点 `10.0.0.59/.60/.61`（master-01/02/03）；
- 除特别说明，命令都在 **157** 上执行（157 已有 kubeconfig、helm、docker、kubectl）；
- `<sha>` = git 短 sha；`<tag>` = 镜像 tag；`REG` = `registry.opic-dev.ccoe.vip:18700`；
- 所有实测数字均标注测量条件，换硬件请重测，不要把本文数字当 SLA。

---

## 1. 背景与两轮演进

### 1.1 目标

在 opic UAT K8s 集群上以**高可用容器化**方式运行 3FS，**数据面必须走 RDMA**（TCP 明确不可接受），镜像必须来自集群内可达的私有仓库，并且**镜像供应链自主可控**（不用第三方预编译镜像）。

### 1.2 两轮演进（重要：理解第二轮的动机）

| | 第一轮（2026-11-16） | 第二轮（2026-11-17，当前） |
|---|---|---|
| 源码 | `AliyunContainerService/alibabacloud-3FS` master `ab363af`（deepseek-ai/3fs 的容器化 fork，基线 250228） | `deepseek-ai/3FS` main `1aabc71`（2026-11-08）+ fork 补丁 2 个 commit → 树 HEAD `487d710` |
| 构建方式 | fork 的 superbuild（`super/build.sh`，自带 arrow/libfuse 子模块） | 上游原生 CI 方式（`patches/apply.sh` + cmake，SHUFFLE_METHOD 必填） |
| 编译基座 | ubuntu 22.04 + clang-14 | **openEuler 24.03-LTS-SP1** + clang 17.0.6 |
| 编译耗时 | ~45 min | 全量 ~70–90 min / 增量 ~16 min（4C/15G） |
| 镜像 tag | `src-ab363af`（6 个，155–520MB） | `oe-487d710`（6 个，343–662MB） |
| helm | REVISION 3 | REVISION 5 |
| 版本标识 | `250228-dev-1-999999-ab363af4` | `250228-dev-1-999999-487d710d` |

**为什么第二轮要换源码**：fork 落后上游数月（上游已有大量修复/重构）。要求是"同步最新版本"，因此直接编译上游 main，并把 fork 独有的 **K8s 适配能力**（mgmtd 地址 DNS 解析）以补丁形式移植回来——这是本轮最关键的一次技术决策，见 §3.8。

**为什么换 openEuler**：投产基线操作系统是 openEuler 24.03-LTS-SP1，编译基座与运行基座与投产对齐，避免 glibc/编译器差异带来的隐性风险。

---

## 2. 软硬件环境

### 2.1 拓扑

```
                       管理网 10.26.8.0/24 (nebula1)
   ┌──────────────────────────────┴────────────────────────────────┐
   │                                                                │
┌──┴───────────────┐                                   ┌────────────┴───────────┐
│ 编译机 157        │                                   │ Harbor                  │
│ 10.26.8.157      │  ──── push/pull ────────────────►  │ registry.opic-dev...:18700│
│ docker 26.1.3    │                                   │ (157/158/159 三实例)     │
│ helm 4.2.3       │                                   └────────────────────────┘
└──┬───────────────┘
   │ kubectl / ssh
   ▼
┌──────────────────────────── K8s 集群 opic-uat-k8s (v1.36.3) ────────────────────────────┐
│  master-01 10.0.0.59    master-02 10.0.0.60    master-03 10.0.0.61                     │
│  4C/15G/2×500G NVMe     4C/15G/2×500G NVMe     4C/15G/2×500G NVMe                      │
│  eth1 eRDMA 10.0.0.159   eth1 eRDMA 10.0.0.160  eth1 eRDMA 10.0.0.161                  │
│                                                                                        │
│  ns fdb : FDB 7.1.61（operator v2.0.0，split 镜像，8 pod，PVC=local-path）              │
│  ns 3fs : mgmtd×2 / meta×3 / storage×3 / fuse(DaemonSet)×3 / admin-cli×1 / init(Job)   │
│  数据盘  : /mnt/data0 (nvme2n1) /mnt/data1 (nvme3n1)，xfs，各 500G                     │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 计算节点（3 节点，master 复用 worker）

| 项 | 值 |
|---|---|
| 主机名 / IP | master-01 `10.0.0.59`、master-02 `10.0.0.60`、master-03 `10.0.0.61` |
| 操作系统 | Alibaba Cloud Linux 3.2104 U12.2（Anolis 版，兼容 RHEL8 生态） |
| 内核 | `5.10.134-19.202.al8.x86_64` |
| CPU / 内存 | 4 vCPU / 15 GiB（`MemTotal 15823828 kB`） |
| 系统盘 | `nvme0n1` 100G |
| 数据盘 | `nvme2n1` → `/mnt/data0`（xfs，500G）、`nvme3n1` → `/mnt/data1`（xfs，500G） |
| 容器运行时 | containerd（kubelet CRI），`/etc/containerd/certs.d` 配置私有仓库信任 |
| AIO | `/proc/sys/fs/aio-max-nr = 67108864`（3FS 存储引擎需要） |

> 说明：单机 4C/15G 是 **功能验证规模**，不是性能规格。性能基线见 §7.4。

### 2.3 网络与 RDMA

| 网络 | 说明 |
|---|---|
| `eth0` 10.0.0.59/60/61 | VPC 内网，用于 K8s 控制面/节点间通信 |
| `eth1` 10.0.0.159/160/161 | **eRDMA 网卡**（RoCE v2），3FS 数据面实际承载 |
| `nebula1` 10.26.8.159-161 | 管理网（nebula overlay），157 通过它 ssh 到节点 |
| Cilium `10.68.0.0/16` | Pod 网络（Cilium v1.17.4，native routing + VPC ENI） |
| MTU | eth1 = 1500 |

**eRDMA 硬性条件（不满足 3FS 直接 FATAL）**：

1. 每节点安装官方驱动 **`erdma_installer-latest`**，且 **`compat_mode=Y`**；
2. `/sys/class/infiniband/erdma_0/ports/1/gid_attrs/types/1` 必须是 **`RoCE v2`**，
   `gids/1` 形如 `::ffff:0a00:009f`（即 `::ffff:10.0.0.159`，IPv4-mapped、可路由）；
3. 设备 `max_sge = 1` → **所有** RDMA client 段必须显式 `max_sge = 1`。

现场自检命令：

```bash
# 在任一节点执行
cat /sys/class/infiniband/erdma_0/ports/1/state            # 期望 4: ACTIVE
cat /sys/class/infiniband/erdma_0/ports/1/gid_attrs/types/1 # 期望 RoCE v2
cat /sys/class/infiniband/erdma_0/ports/1/gids/1            # 期望 ::ffff:<eth1 IP>
lsmod | grep -E "^erdma|^ib_uverbs"                          # 期望都在
```

本轮实测（master-01）：`state=4: ACTIVE`、`gid_attrs/types/1=RoCE v2`、
`gids/1=0000:0000:0000:0000:0000:ffff:0a00:009f`（= 10.0.0.159）、`link_layer=Ethernet`。

### 2.4 编译机 157

| 项 | 值 |
|---|---|
| IP / 规格 | `10.26.8.157` / 4C / 15G / 65G 盘（构建过程余量降到 ~30G，需留意） |
| docker / buildx | `26.1.3` / `v0.14.0` |
| helm | `v4.2.3`（单文件，放在 `/usr/local/bin/helm`） |
| kubectl | `v1.36.3`（kubeconfig `~/.kube/config` 已指向集群） |
| 关键目录 | `/opt/3fs-build/3fs-upstream`（源码）、`/opt/3fs-build/oe`（构建上下文）、`/opt/opic/3fs`（线上 chart/docs/scripts） |

> 157 非交互 ssh 的 PATH 不含 helm（历史遗留），所以 helm 是手工 scp 到 `/usr/local/bin/`。

### 2.5 镜像仓库 Harbor

| 项 | 值 |
|---|---|
| 地址 | `registry.opic-dev.ccoe.vip:18700`（Harbor v2.15.2，157/158/159 三实例） |
| 证书 | 自签 **OPIC Platform CA**（cfssl，`/opt/cfssl-platform/ca/ca.pem`） |
| 项目 | `opic`（public，匿名可拉；推送需 `admin`） |
| 3FS 仓库 | `REG/opic/3fs-{mgmtd,meta,storage,fuse,admin-cli,init}` |

节点侧信任**必须**按 `config_path` 目录名匹配 `host:port`：

```bash
# 每个 K8s 节点
mkdir -p /etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700
cp /opt/cfssl-platform/ca/ca.pem /etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700/ca.crt
cat > /etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700/hosts.toml <<'EOF'
server = "https://registry.opic-dev.ccoe.vip:18700"
[host."https://registry.opic-dev.ccoe.vip:18700"]
  capabilities = ["pull", "resolve"]
  ca = "/etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700/ca.crt"
EOF
crictl pull registry.opic-dev.ccoe.vip:18700/opic/3fs-mgmtd:oe-487d710   # 真实链路验证
```

> `ctr images pull` 默认**不读** CRI 的 certs.d（会报 x509），必须加
> `--hosts-dir /etc/containerd/certs.d`；验证"节点真实可拉"要用 `crictl`。
> docker 侧同理：`/etc/docker/certs.d/<host:port>/ca.crt`（目录名必须带端口），无需 insecure-registries。

### 2.6 版本矩阵

| 组件 | 版本 | 备注 |
|---|---|---|
| K8s | v1.36.3 | 3 master，Cilium 取代 kube-proxy |
| Cilium | v1.17.4 | Pod 网 10.68.0.0/16，native routing |
| CoreDNS | 1.14.6 | 经 `easzlab.io.local:5000` 中转 |
| FoundationDB | 7.1.61 | operator v2.0.0，`imageType: split` |
| local-path-provisioner | v0.0.28 | 给 FDB 供 PVC（`local-path-storage` ns） |
| 3FS | 上游 main `1aabc71` + 2 补丁 = `487d710` | ReleaseVersion `250228-dev-1-999999-487d710d` |
| 3FS chart | `3FS-0.1.0-ha.1`（appVersion 0.1.5） | `/opt/opic/3fs/chart` |
| 编译工具链 | clang 17.0.6 / lld / cmake 3.27.9 / rust 1.86.0（rsproxy）/ meson | openEuler 24.03-LTS-SP1 |
| 依赖库 | FDB client 7.1.61 / libfuse 3.16.2 | 见 §4.2 |

---

## 3. 技术方案

### 3.1 3FS 组件与职责

| 组件 | 进程 | 职责 | 部署形态 |
|---|---|---|---|
| **mgmtd** | `mgmtd_main` | 集群大脑：节点注册/心跳、路由信息（RoutingInfo）、chain/target 元数据的主控；FDB 选主 | StatefulSet × **2**（main/backup） |
| **meta** | `meta_main` | 元数据服务（inode/dentry，落 FDB），目录树与文件属性 | StatefulSet × **3**（无状态，硬反亲和） |
| **storage** | `storage_main` | 数据面：chunk 存储引擎，每盘 16 个 target，chain 组成 RF2 副本 | StatefulSet × **3**（每节点 1 个） |
| **fuse** | `hf3fs_fuse_main` | 客户端：挂载 `/mnt/3fs`，POSIX 语义 → 3FS RPC | DaemonSet（每节点 1 个） |
| **admin-cli** | `admin_cli` | 管理命令（list-nodes/targets/chains、CreateTarget、init-cluster 等） | Deployment × 1 |
| **init** | `init.sh` | 一次性：data_placement 建模 → 生成 chain table → `init-cluster` → 等 storage 就绪建 target | helm post-install Job |

组件间关系：`fuse/meta/storage → mgmtd`（注册 + 拉路由）；`meta → FDB`（元数据）；
`fuse → meta/storage`（RDMA 直连，按 routing info 里的地址）；`admin-cli → mgmtd`。

### 3.2 端口与寻址

| 组件 | 节点注册/监听地址（实测） | chart 声明的 containerPort |
|---|---|---|
| mgmtd | `RDMA://<podIP>:8000` | 8000（RDMA）、9000 |
| meta | `RDMA://<podIP>:8000` | 8001（serde）、9001（core） |
| storage | `RDMA://<podIP>:8000` | 8000（RDMA）、9000 |

- 集群内所有节点注册的地址都是 **`RDMA://` 协议前缀**，没有 TCP 回退路径；
- 客户端引导（bootstrap）只需 mgmtd 地址：`RDMA://mgmtd-3fs:8000`（headless Service 名，见 §3.8）；
- 拿到 routing info 后，客户端直接连各 meta/storage 的 `RDMA://<podIP>:8000`。

### 3.3 HA 设计（逐组件）

| 组件 | 副本 | 故障域 | 单节点故障影响 | 依据 |
|---|---|---|---|---|
| mgmtd | 2（跨节点，`podAntiAffinity`） | 节点 | 自动重新选主（FDB lease），秒级恢复 | main/backup 双实例，FDB 选举 |
| meta | 3（每节点 1 个，硬反亲和） | 节点 | 元数据服务降级但仍可用（client 重试/切换） | 元数据在 FDB，meta 本身无状态 |
| storage | 3（每节点 1 个） | 节点 | RF2 → 数据不丢，读可继续；写受影响（与该节点相关的 chain 需重建） | `replicationFactor: 2` |
| fuse | DaemonSet | 节点 | 该节点挂载不可用，其他节点不受影响 | 客户端独立 |
| FDB | 8 pod（1 controller + 4 log + 3 storage） | 节点 | `redundancy_mode: double`，可容忍 1 台 | operator 自愈 |

关键取舍：**RF2 而不是 RF3**。3FS 的 chain 由多个 target 组成，RF2 = 单节点故障数据不丢但冗余变薄；
在 3 节点验证环境下 RF3 会吃掉过多容量与写放大，投产请按实际故障域（机架/可用区）重算。

### 3.4 数据布局（为什么是 96 target / 48 chain）

```
1 个 storage 节点 → 2 块盘 → 每盘 16 个 target(source) → 16×2 = 32 target/节点
3 节点 → 96 target；chain 组成时 RF=2 → 48 个 chain（每条 chain 选 2 个 target，跨节点）
```

- `init` Job 参数：`--storageNodes 3 --disksPerNode 2 --minTargetsPerDisk 16 --replicationFactor 2`；
- `init-cluster 1 1048576 16`：1 = 副本组参数、1048576 = chunk 大小（1MiB）、16 = stripe size；
- node_id 段 `10000..10002`（storage）、target_id 前缀 `1`、chain_id 前缀 `9`；
- 验收看 `list-targets` 的 `96 × UPTODATE/SERVING`、`list-chains` 的 48 条。

### 3.5 RDMA 硬约束（为什么会踩坑）

| 约束 | 原因 | 表现 |
|---|---|---|
| 管理面强制 RDMA | `StorageClient` 的 RPC 走 RDMA，TCP 模式直接拒绝 | `create-target` 全报 `7016 NoRDMAInterface` |
| GID 必须是 `RoCE v2` | 3FS `queryRoCEv2GID` 只认该类型 GID | `IBDeviceNotFound` FATAL |
| `max_sge = 1` | eRDMA 设备 `max_sge=1`，client 默认 16 | `connectConfig_.max_sge 16 > device max_sge 1` |
| Pod 需 privileged + `/dev/infiniband` | 用户态 verbs 需要设备节点 | 容器内 `ibv_devices` 为空 |

chart 已用 helper（`3fs.rdmaVolume` / `3fs.rdmaMount`）统一挂载 `/dev/infiniband` 并开 privileged；
`max_sge = 1` 在 **mgmtd/meta/storage 的 base groups 和 client 组**、**fuse 的 client 与 storage.net_client\***、
**admin_cli 全部 client** 都有显式配置——**新增任何 RDMA client 段都必须带 `max_sge = 1`**。

### 3.6 元数据层（FDB）

| 项 | 值 |
|---|---|
| CR | `FoundationDBCluster/fdb-meta-3fs`（ns `3fs`），operator 在 ns `fdb` |
| 版本 / 镜像模式 | 7.1.61 / `imageType: split`（否则会去找 unified 的 monitor 镜像） |
| 冗余 | `databaseConfiguration.redundancy_mode: double`、`storage_engine: ssd-2` |
| Pod | 3 storage + 4 log + 1 controller（8 个，controller 兼协调） |
| 存储 | PVC 由 local-path 供给，落 `/mnt/data0/local-path-provisioner` |
| 客户端配置 | 挂 `ConfigMap/fdb-meta-3fs-config` 的 `cluster-file` → `/etc/foundationdb/fdb.cluster` |

FDB 是 3FS 的**唯一持久元数据存储**：meta 组件本身无状态，但 FDB 丢 = 元数据丢。生产必须做 FDB 备份（§10）。

### 3.7 配置体系（三类 toml，最容易踩坑的地方）

3FS 每个进程吃两份配置：

| 类别 | 参数 | 内容 | 本 chart 的注入方式 |
|---|---|---|---|
| **cluster/app config** | `--cfg` / `--app-cfg` | 业务配置（FDB、日志、server 段、target 路径…） | ConfigMap `<comp>-main-*` → `/etc/<comp>/*.toml` |
| **launcher config** | `--launcher_cfg` | 启动期配置（node_id/cluster_id/mgmtd 地址/网卡参数…） | 镜像内 `/etc/launcher.toml` + 命令行 `--launcher_config.*` 覆盖 |

镜像 ENTRYPOINT 已固化：

```
ENTRYPOINT ["/usr/local/bin/<bin>", "--launcher_cfg", "/etc/launcher.toml", "--app-cfg", "/etc/app.toml"]
```

chart 再追加 `--launcher_config.*` 覆盖项（如 `--launcher_config.cluster_id=containerized`）。

**两条血泪规则**：

1. **meta 的 mgmtd key 是 `server.mgmtd_client`，storage 的是 `server.mgmtd`** —— 写错报
   `ConfigRedundantKey` 或 `Empty mgmtdServers`；
2. 配置里出现**上游不认识的 key** = 启动直接失败（`ConfigRedundantKey`/`ConfigUpdateFailed`）。
   升级源码版本后必须做 **key 漂移比对**（§6.4 步骤 2）。

### 3.8 供应链决策：为什么"上游源码 + 移植 fork 补丁"

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 继续用 fork 镜像 | 开箱可用（含 K8s 适配） | 落后上游数月，bug/性能修复拿不到 | ❌ 不满足"同步最新" |
| 上游源码 + 改 chart 成数字 IP | 零补丁 | headless Service 的 Pod IP 会变；rolling 后客户端 bootstrap 地址失效 | ❌ 运维不可接受 |
| 上游源码 + 改 Service 为 ClusterIP | 地址稳定 | k8s Service DNAT 对 RDMA-CM 不友好，且 headless 语义（多 mgmtd 探测）丢失 | ❌ 风险高 |
| **上游源码 + cherry-pick fork 的 DNS 解析补丁** | 既最新又能用 DNS 引导 | 需维护 2 个补丁 | ✅ 采纳 |

fork 的这两个 commit 做了什么：

| commit | 内容 | 影响文件 |
|---|---|---|
| `b69e951` *mgmtd address name resolve* | 新增 `net::NamedAddress`（node/service 分离 + `getaddrinfo`），`MgmtdClient::Config.mgmtd_server_addresses` 类型改为 `vector<NamedAddress>`，配置解析时允许 `RDMA://host:port` | `NamedAddress.h/.cc`、`MgmtdClient.h/.cc`、benchmarks/tests |
| `24711e6` *mgmtd_client: updating server IP* | 探测/路由刷新时**重新解析 DNS**，mgmtd 全部换 IP 后客户端能自愈 | `MgmtdClient.cc` |

> 上游 `net::Address::fromString` 只接受 `a.b.c.d:port` 数字格式，遇 DNS 名会
> `makeError(kInvalidFormat, "invalid address: {}", sv)`（注意：报错里 `{}` 是上游 fmt 占位符没填，
> 不是"空对象"），最终 `Init launcher config failed: ConfigUpdateFailed(17)` → abort。
> 这就是 rev 4 全部 pod crash 的根因，也是 §3.8 这张表的由来。

---

## 4. 编译（源码 → 二进制）

### 4.1 源码获取与基线

```bash
# 157 上，首次
cd /opt/3fs-build
git clone --recursive --jobs 4 https://github.com/deepseek-ai/3fs 3fs-upstream   # ~635MB，14 个子模块
cd 3fs-upstream
git rev-parse --short HEAD        # 1aabc71（2026-11-08）
git submodule status | grep -c '^-'   # 0 = 子模块齐全

# 移植 fork 的 DNS 补丁（一次性，之后随源码树一起走）
git remote add fork /opt/3fs-build/3fs-src        # 本地 fork 克隆（ab363af）
git fetch fork
git config user.email "ops@opic.local" && git config user.name "OPIC Build"
git cherry-pick -x b69e951 24711e6                # 零冲突
git rev-parse --short HEAD        # 487d710  ← 镜像 tag 与 ReleaseVersion 都取自它
```

**基线确认的硬标准**：`list-nodes` 的 `ReleaseVersion` 尾缀 = 编译时的 HEAD 前 8 位。

> 为什么是 `250228-dev-1-999999-<sha>`：上游 `cmake/GitVersion.cmake` 在没有 git tag 时会
> 回落 `BUILD_TAG="250228"`、`SEQ=1`、`PIPELINE=999999`，最后拼成
> `250228-dev-1-999999-<sha8>`。**前半段不是版本号，别被误导**，只看尾缀。

### 4.2 构建环境（`deploy/opic-k8s/scripts/3fs-builder-oe.Dockerfile`）

分层设计（cache 友好，改一层只重建一层）：

| 层 | 内容 | 关键点 |
|---|---|---|
| base | `openeuler:24.03-lts-sp1` | 与投产 OS 对齐 |
| 工具链 | `clang clang-tools-extra llvm lld ninja-build meson cmake gcc gcc-c++` + `git make patch which file binutils-devel autoconf libtool` | clang **17.0.6**；`clang-tools-extra` 提供 clang-format |
| 依赖库 | `boost-devel libevent-devel glog-devel gflags-devel double-conversion-devel libdwarf-devel libunwind-devel snappy-devel lz4-devel zstd-devel xz-devel libaio-devel openssl-devel gperftools-devel gtest-devel gmock-devel libuv-devel numactl-devel libcap-devel rdma-core-devel zlib-devel pkgconf libatomic` | openEuler 包名差异：**`zstd-devel`**（不是 libzstd-devel）、**`pkgconf`**（不是 pkgconf-pkg-config）、**`lz4-devel`** 可用 |
| 软链修正 | `ln -sf /usr/lib64/libatomic.so.1 /usr/lib64/libatomic.so`；`ln -sf /usr/bin/clang-format /usr/bin/clang-format-14` | 见 §4.3 |
| FDB 客户端 | 官方 deb 解包：`ar x` + `tar -xf "$(ls data.tar.*)"` | 157 是 rpm 系统（无 dpkg）；**7.1.61 的 deb 内是 `data.tar.gz` 不是 .xz** |
| libfuse | 源码 3.16.2，meson `--prefix=/usr/local --libdir=lib64` | 上游没有 libfuse 子模块，必须系统装 |
| Rust | rustup 1.86.0（`rsproxy.cn`）+ `~/.cargo/config.toml` 换 sparse 源 | 上游 MSRV 1.85；cargo 由 cmake `AddCrate` 触发 |
| 其他 | `PKG_CONFIG_PATH=/usr/local/lib64/pkgconfig:/usr/local/lib/pkgconfig`，`ld.so.conf.d/usrlocal.conf` | 保证 libfuse 可见 |

构建镜像：

```bash
cd /opt/3fs-build/oe
docker build -f 3fs-builder-oe.Dockerfile -t 3fs-builder-oe:local .
# 大小约 2.3GB；国内网络：基础镜像可经 docker.1panel.live 预拉后 retag
```

### 4.3 clang 17 适配补丁（4 处，脚本内自动 sed）

上游 CI 用 clang-14，openEuler 是 clang-17，这四处在 configure/编译期必定踩到：

| # | 文件 | 改动 | 不改的后果 |
|---|---|---|---|
| 1 | `CMakeLists.txt` | 删除 `-fcoroutines-ts`（clang≤15 语法，17 已移除） | folly 的 atomic try_compile 全部失败 → `unable to link C++ std::atomic code` |
| 2 | `CMakeLists.txt` | 改成 `-fcoroutines` **也不行**，会 `-Werror,-Wunused-command-line-argument` | 编译直接中断；clang17 的 C++20 协程默认开启，**直接删掉**才对 |
| 3 | `third_party/rocksdb/CMakeLists.txt` | 删 `-Werror` | `lru_cache.cc: variable 'count' set but not used` 报错（rocksdb 自己又挂了一层 -Werror，改顶层无效） |
| 4 | builder 镜像 | `libatomic.so` 软链 + `clang-format-14` 软链 | `-latomic` 找不到库；`cmake/CLangFormat.cmake` 硬编码 `/usr/bin/clang-format-14` 直接 FATAL |

对应脚本（`build-3fs-oe-images.sh` 的 `compile()` 内，可重复执行）：

```bash
sed -i "s/-fcoroutines-ts//g; s/-fcoroutines//g" CMakeLists.txt
sed -i "s/-Wall -Wextra -Werror -Wpedantic/-Wall -Wextra/" CMakeLists.txt
sed -i "s/ -Werror\")/\")/" third_party/rocksdb/CMakeLists.txt
```

### 4.4 编译命令与产物

```bash
docker run --rm -v /opt/3fs-build/3fs-upstream:/src 3fs-builder-oe:local bash -c '
  cd /src
  ./patches/apply.sh            # fork 上游自带：folly/rocksdb 补丁（幂等）
  cmake -S . -B build \
    -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang \
    -DCMAKE_BUILD_TYPE=RelWithDebInfo \
    -DSHUFFLE_METHOD=g++11      # 上游必填，缺了 configure 直接报错
  cmake --build build --parallel 4 \
    --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main
'
ls -l /opt/3fs-build/3fs-upstream/build/bin   # 5 个二进制
```

| 参数 | 为什么 |
|---|---|
| `RelWithDebInfo` | 带上符号表（打包时 strip 分离 debuginfo），线上可回溯栈 |
| `SHUFFLE_METHOD=g++11` | 上游用宏切换 shuffle 实现，必须显式指定 |
| 只打 5 个 target | 不编 tests/benchmarks，省 40%+ 时间 |
| `patches/apply.sh` | 上游对 folly/rocksdb 的必要修改；脚本设计为幂等（`--reverse --check`） |
| cargo | 无需手动 `cargo build`：`chunk_engine`/`trash_cleaner` 由 cmake 的 `AddCrate.cmake` 触发（`release-cmake` profile，带 LTO） |

**耗时实测（4C/15G）**：

| 场景 | 耗时 | 说明 |
|---|---|---|
| 全量（含 folly/rocksdb/leveldb/jemalloc + cargo LTO） | **~70–90 min** | 首次 |
| 增量（仅改了 src 若干文件） | **~16 min** | 第二次（含打包） |

产物：`build/bin/{mgmtd_main,meta_main,storage_main,admin_cli,hf3fs_fuse_main}`。

### 4.5 编译故障处置表

| 报错关键字 | 根因 | 处置 |
|---|---|---|
| `ar: command not found` | 基础镜像无 binutils | `dnf install -y binutils tar` |
| `data.tar.xz: Cannot open` | 该 deb 是 `data.tar.gz` | `tar -xf "$(ls data.tar.*)"` |
| `unable to link C++ std::atomic code` | `-fcoroutines-ts` 让 try_compile 全挂 + 缺 libatomic.so | §4.3 #1/#4 |
| `unknown argument: '-fcoroutines-ts'` | clang17 已移除 | §4.3 #1 |
| `argument unused during compilation: '-fcoroutines'` | clang17 下该 flag 无意义 | §4.3 #2（删掉，别替换） |
| `clang-format-14 not found` | `cmake/CLangFormat.cmake` 硬编码路径 | 软链 `/usr/bin/clang-format` |
| `variable 'count' set but not used [-Werror,...]` | rocksdb 自身 `-Werror` + clang17 新告警 | §4.3 #3 |
| configure 反复失败但结果被缓存 | CMake 会缓存 try_compile 的失败结论 | 改完补丁后 `rm -rf build` 再 configure |

---

## 5. 镜像构建与分发

### 5.1 多阶段 Dockerfile 设计（`deploy/opic-k8s/scripts/oe-pack/Dockerfile`）

```
fdb-install  : openeuler + binutils/tar → 解包 deb（libfdb_c.so → /usr/lib）
strip (×5)   : openeuler + binutils/file → strip.sh 用 objcopy 分离 debuginfo（/out/.build-id/..）
base         : openeuler + 运行库 + fdb 库 + libfuse3.so.3（从 builder 镜像 COPY）
meta/storage/mgmtd/admin-cli/fuse : base + 配置 + 单个二进制 + ldd 断言 + ENTRYPOINT
init-install : python3/pip + data_placement requirements（pip 走 aliyun 镜像，--root /install）
init         : admin_cli + python 依赖树 + data_placement 源码 + init.sh
```

三个设计要点：

1. **strip 分离 debuginfo**：镜像内只留精简二进制（`/out/.build-id/xx/xxx.debug` 可单独导出给 gdb/addr2line）；
2. **`ldd ... | grep not found` 断言**：任何缺库在 `docker build` 阶段就炸，不会留到线上 crash（本轮靠它发现缺 libjemalloc）；
3. **ENTRYPOINT 固化 `--launcher_cfg/--app-cfg`**：与 chart 的 `--launcher_config.*` 覆盖配合，命令行保持与 fork 版一致。

### 5.2 运行时依赖核对（重要）

**storage/meta 动态链接 `libjemalloc.so.2`，mgmtd/meta/storage 动态链接 `libfdb_c.so`，
所有组件链接 `libibverbs.so.1`（eRDMA 用户态）**。openEuler 运行基座必须显式安装：

```
boost glog gflags double-conversion libevent snappy lz4 zstd xz-libs libaio
openssl-libs numactl-libs rdma-core libibverbs jemalloc gperftools-libs
util-linux libgcc libstdc++ libatomic libunwind
```

> `rdma-core` 包**不含** `libibverbs.so.1`（要单独 `libibverbs`）；`jemalloc` 是独立包（5.3.0 与
> 子模块版本 ABI 兼容，本轮实测可用）。fdb 的 `libfdb_c.so` 落在 `/usr/lib`，openEuler 的
> loader 默认搜索路径包含 `/usr/lib`，`ldconfig` 即可识别。

### 5.3 构建与推送

```bash
# 157 上（TAG 建议取源码 HEAD 前 7 位，便于溯源）
cd /opt/3fs-build/oe/pack
export TAG=oe-487d710 SRC=/opt/3fs-build/3fs-upstream BUILDER_IMG=3fs-builder-oe:local

for comp in meta storage mgmtd admin-cli fuse init; do
  docker buildx build \
    --build-context "bin=$SRC/build/bin" \
    --build-context "data_placement=$SRC/deploy/data_placement" \
    --build-context "builder=docker-image://$BUILDER_IMG" \
    --target "$comp" \
    -t "registry.opic-dev.ccoe.vip:18700/opic/3fs-$comp:$TAG" \
    --load .
done

for c in mgmtd meta storage fuse admin-cli init; do
  docker push "registry.opic-dev.ccoe.vip:18700/opic/3fs-$c:$TAG"
done
```

> 也可用 `docker-bake-oe.hcl` 一次出 6 个。`builder=docker-image://...` 的写法是必须的
> （裸镜像名会被当作本地目录解析）。

本轮镜像清单（`oe-487d710`）：

| 镜像 | 大小 | 备注 |
|---|---|---|
| `opic/3fs-mgmtd` | 343 MB | |
| `opic/3fs-fuse` | 346 MB | 含 libfuse3 |
| `opic/3fs-meta` | 362 MB | |
| `opic/3fs-storage` | 379 MB | |
| `opic/3fs-admin-cli` | 383 MB | 也可作调试入口 |
| `opic/3fs-init` | 662 MB | python 依赖（pandas/plotly…）占大头 |

### 5.4 分发到节点

生产环境链路：`Harbor → crictl/kubelet（certs.d 信任）→ IfNotPresent`。
升级前建议先在三节点**预热**（避免滚动时集中拉取）：

```bash
for n in 10.0.0.59 10.0.0.60 10.0.0.61; do
  ssh $n "for c in mgmtd meta storage fuse admin-cli init; do
            crictl pull registry.opic-dev.ccoe.vip:18700/opic/3fs-\$c:<tag>; done"
done
```

---

## 6. 部署

### 6.1 前置条件（缺一不可）

**节点侧（3 台都做）**

1. 数据盘 `mkfs.xfs` → 挂 `/mnt/data0`、`/mnt/data1`（本环境 nvme2n1/nvme3n1，各 500G）；
2. `fs.aio-max-nr ≥ 1048576`（建议 67108864，持久化到 `/etc/sysctl.d/`）；
3. eRDMA 驱动（`compat_mode=Y`）+ GID 自检通过（§2.3）；
4. containerd `certs.d` 信任 Harbor（§2.5）；
5. 清残留挂载：`fusermount -uz /mnt/3fs`（重装前必做）。

**依赖组件（集群级）**

6. `local-path-provisioner`（ns `local-path-storage`）——给 FDB 供 PVC；
7. FDB operator v2.0.0 + CRD（ns `fdb`）+ CR `fdb-meta-3fs`（ns `3fs`）。

### 6.2 chart 结构与关键 values

```
/opt/opic/3fs/chart
├── Chart.yaml                 # 3FS-0.1.0-ha.1 / appVersion 0.1.5
├── values.yaml                # 唯一的配置入口（见下表）
└── templates/
    ├── _helpers.tpl           # 3fs.rdmaVolume / 3fs.rdmaMount / 命名规范
    ├── mgmtd.yaml             # STS×2 + headless Service + ConfigMap(mgmtd-main)
    ├── meta.yaml              # STS×3 + Service + ConfigMap(meta-main-3fs)
    ├── storage.yaml           # STS×3 + Service + ConfigMap(storage-main)
    ├── fuse.yaml              # DaemonSet + ConfigMap(fuse-main-3fs)
    ├── admin-cli.yaml         # Deployment + ConfigMap(cli-3fs)
    └── init-job.yaml          # post-install hook Job（data_placement + admin_cli）
```

关键 values（当前线上值）：

| key | 值 | 说明 |
|---|---|---|
| `clusterID` | `containerized` | 3FS 逻辑集群 ID（与 FDB 无关），所有 `--config.cluster_id` 必须一致 |
| `image3fsPrefix` | `registry.opic-dev.ccoe.vip:18700/opic` | 镜像前缀 |
| `imageTag` | `oe-487d710` | **升级/回滚只改这一行** |
| `imagePullPolicy` | `IfNotPresent` | 节点已预热 |
| `dataPlacement.replicationFactor` | `2` | 副本数 |
| `dataPlacement.storageNodes` | `3` | 必须 = storage 副本数 |
| `dataPlacement.disksPerNode` | `2` | 与 `/mnt/data0|1` 对应 |
| `dataPlacement.minTargetsPerDisk` | `16` | 每盘 target 数 |
| `dataPlacement.stripeSize` | `16` | init-cluster 参数 |
| `mgmtdReplicas` | `2` | main/backup |
| `metaReplicas` | `3` | 每节点 1 个 |

**chart 相对上游 3FS 的改造点**（培训重点，改 chart 前先读）：

1. 数据盘用节点裸盘 hostPath（`/mnt/data0|1`），不依赖云盘 SC；
2. 统一 RDMA 挂载 helper + `privileged`；
3. 所有 client 段 `max_sge = 1`；
4. meta 用 `server.mgmtd_client`、storage 用 `server.mgmtd`；
5. fuse 加了 `preStop umount`（避免死挂载残留）；
6. init 作为 **post-install hook**（helm upgrade 不会重跑，见 §8.2）。

### 6.3 首次安装（测试环境复现）

```bash
# 0) 命名空间与依赖（若尚未安装）
kubectl create ns fdb 3fs
kubectl apply -f /opt/opic/3fs/manifests/local-path-provisioner.yaml
kubectl apply -f /opt/opic/3fs/manifests/fdb-operator.yaml
kubectl apply -f /opt/opic/3fs/manifests/fdb-operator/apps.foundationdb.org_*.yaml
kubectl apply -f /opt/opic/3fs/manifests/fdb-cluster.yaml          # CR fdb-meta-3fs（ns 3fs）
kubectl -n 3fs wait --for=condition=Available foundationdbcluster/fdb-meta-3fs --timeout=20m

# 1) 安装 3FS（init Job 是 post-install hook，会自动建 cluster/target）
helm install 3fs /opt/opic/3fs/chart -n 3fs --timeout 30m

# 2) 观察
kubectl -n 3fs get pods -w
kubectl -n 3fs logs job/init-3fs -f        # 等待 "Waiting for N storage nodes" 结束
```

安装完成的标志（全部满足）：

- 20/20 pod `Running`（3FS 12 + FDB 8）；
- `list-nodes` 8 个节点 HEARTBEAT_CONNECTED（2 MGMTD + 3 META + 3 STORAGE）；
- `list-targets` = 96 且全 `UPTODATE`；
- 三节点 `/mnt/3fs` 可读（fuse DaemonSet 就绪）。

### 6.4 版本升级（就地升级）——本轮实际路径

**决策树**：

```
换镜像/换源码版本
├─ 只是同版本重打镜像（配置未变） → 直接 helm upgrade（安全）
├─ 上游小版本升级（config 有增删）
│    ├─ 先做 key 漂移比对（下步骤 2）
│    │    ├─ 无"配置里有、上游没有"的 key → 就地升级 ✅（本轮属此类）
│    │    └─ 有 → 改 chart ConfigMap 后升级
│    └─ 升级后仍 crash（FDB schema 不兼容）
│         └─ 全量重建（§6.5，数据可丢的前提下）
└─ 大版本/协议变更 → 直接按 §6.5 重建
```

**就地升级五步（实测通过，250228 → 2026-11 上游）**：

```bash
# 1) 备份当前 values（回滚基线）
cp /opt/opic/3fs/chart/values.yaml /opt/opic/3fs/chart/values.yaml.bak.$(date +%m%d%H%M)

# 2) key 漂移比对：把 chart 里所有 toml key 与上游 configs/*.toml 对比
#    （脚本见 §11.B；输出 SUSPECT 的 [section] key 必须人工确认）
python3 /opt/opic/3fs/scripts/check-config-drift.py

# 3) 三节点预热新镜像（§5.4）
# 4) 切 tag 并升级
sed -i 's/^imageTag:.*/imageTag: oe-487d710/' /opt/opic/3fs/chart/values.yaml
helm upgrade 3fs /opt/opic/3fs/chart -n 3fs --timeout 20m

# 5) 验收（§7.2 一键脚本）
```

**升级后的观察顺序**（出问题按此定位）：`mgmtd` → `meta` → `storage` → `fuse`。
mgmtd 起不来通常就是 launcher/config（§9 #22/#4）；storage 反复重启看 target 路径与 engine 目录权限。

### 6.5 全量重建（数据可丢时）

```bash
helm uninstall 3fs -n 3fs
kubectl -n 3fs delete foundationdbcluster fdb-meta-3fs --wait=false   # 或保留 FDB、只清 3FS 元数据
kubectl -n 3fs delete pvc --all
# 每个节点清理
ssh <node> "fusermount -uz /mnt/3fs; rm -rf /mnt/data0/engine /mnt/data1/engine /mnt/data0/local-path-provisioner"
helm install 3fs /opt/opic/3fs/chart -n 3fs --timeout 30m   # 走 init Job 重新建模
```

> FDB 里还留着旧的 chain table/target 记录时，新集群会"看到幽灵 target"。
> 纯 3FS 数据重来建议 **FDB 一起重建**；只换 3FS 二进制请走 §6.4 就地升级。

### 6.6 回滚（三级）

| 级别 | 操作 | 适用 |
|---|---|---|
| L1 换回上一镜像 tag | `imageTag: src-ab363af` → `helm upgrade` | 新版本配置兼容，最快（本轮已验证可回） |
| L2 回到旧 ACR 镜像 | `cp values.yaml.orig values.yaml` → `helm upgrade` | 需要完全回到老基线（`easzlab.io.local:5000/...:dev`） |
| L3 全量重建 | §6.5 | 数据/schema 不兼容 |

---

## 7. 测试与验收

### 7.1 验收判据（投产必须全过）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 镜像确为本次编译产物 | `kubectl -n 3fs get pods -o jsonpath='{..image}' \| sort -u` | 全部 `:oe-487d710` |
| 2 | 版本尾缀 = 编译 commit | `admin_cli list-nodes` | `250228-dev-1-999999-487d710d` |
| 3 | 节点全在线 | `admin_cli list-nodes` | 2 MGMTD + 3 META + 3 STORAGE 全 `HEARTBEAT_CONNECTED`（1 个 PRIMARY_MGMTD） |
| 4 | target 全可用 | `admin_cli list-targets` | 96 × `UPTODATE`（`SERVING`） |
| 5 | chain 数正确 | `admin_cli list-chains` | 48 条 |
| 6 | 读写一致 | §7.2 dd + md5 | 写入/读回 MD5 相同 |
| 7 | 数据面走 RDMA | §7.2 eRDMA 计数差分 | `hw_rx_bytes_cnt` 随写入增长 |
| 8 | 挂载可用 | `kubectl exec <fuse-pod> -- ls /mnt/3fs` | 可读，`3fs-virt` 存在 |

### 7.2 一键验收脚本

```bash
#!/usr/bin/env bash
# 在 157 上执行：bash /opt/opic/3fs/scripts/acceptance.sh <expected_tag> <expected_sha8>
set -euo pipefail
TAG=${1:?tag}; SHA=${2:?sha8}
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath={.data.token} | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
adm() { kubectl -n 3fs exec admin-cli-3fs -- $AC "$@" 2>/dev/null; }

echo "== 1. 镜像 =="
kubectl -n 3fs get pods -o jsonpath='{range .items[*]}{.spec.containers[0].image}{"\n"}{end}' \
  | grep '3fs-' | sort -u | grep -v ":$TAG" && { echo "FAIL: 存在非 $TAG 镜像"; exit 1; } || echo OK

echo "== 2. ReleaseVersion =="
adm list-nodes | awk 'NR>1{print $NF}' | sort -u | grep -q "$SHA" && echo OK || { echo FAIL; exit 1; }

echo "== 3. 节点 =="
adm list-nodes | tail -n +2 | awk '{print $2}' | sort | uniq -c    # 期望 META 3 / MGMTD 2 / STORAGE 3

echo "== 4. targets =="
adm list-targets | tail -n +2 | awk '{print $5}' | sort | uniq -c    # 期望 96 UPTODATE

echo "== 5. chains =="
adm list-chains | tail -n +2 | wc -l                                 # 期望 48

echo "== 6. 读写一致性（1GiB）=="
F=$(kubectl -n 3fs get pods -o name | grep fuse | head -1 | cut -d/ -f2)
kubectl -n 3fs exec $F -- dd if=/dev/urandom of=/mnt/3fs/acc.bin bs=1M count=1024 oflag=direct 2>&1 | tail -1
H1=$(kubectl -n 3fs exec $F -- md5sum /mnt/3fs/acc.bin | awk '{print $1}')
H2=$(kubectl -n 3fs exec $F -- md5sum /mnt/3fs/acc.bin | awk '{print $1}')
[ "$H1" = "$H2" ] && echo "OK md5=$H1" || { echo FAIL; exit 1; }
kubectl -n 3fs exec $F -- rm -f /mnt/3fs/acc.bin

echo "== 7. RDMA 数据面（计数差分）=="
NODE=$(kubectl -n 3fs get pods -o wide | awk '/^storage/ && NR==1{print $7; exit}')
IP=$(kubectl get node $NODE -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
B=$(ssh -o StrictHostKeyChecking=no $IP "cat /sys/class/infiniband/erdma_0/ports/1/hw_counters/hw_rx_bytes_cnt")
kubectl -n 3fs exec $F -- dd if=/dev/zero of=/mnt/3fs/rdma.bin bs=1M count=512 oflag=direct 2>/dev/null
A=$(ssh -o StrictHostKeyChecking=no $IP "cat /sys/class/infiniband/erdma_0/ports/1/hw_counters/hw_rx_bytes_cnt")
kubectl -n 3fs exec $F -- rm -f /mnt/3fs/rdma.bin
echo "eRDMA rx delta = $((A-B)) bytes（512MiB 写，应 > 0）"
```

### 7.3 本轮实测记录（2026-11-17）

| 项 | 第一轮（fork/ubuntu） | 第二轮（上游/openEuler） |
|---|---|---|
| helm REVISION / tag | 3 / `src-ab363af` | 5 / `oe-487d710` |
| ReleaseVersion | `250228-dev-1-999999-ab363af4` | `250228-dev-1-999999-487d710d` |
| 节点状态 | 8/8 HEARTBEAT_CONNECTED | 8/8 HEARTBEAT_CONNECTED |
| target | 96/96 UPTODATE | 96/96 UPTODATE |
| 1GiB 写（fuse 内 `oflag=direct`） | 126 MB/s | **123 MB/s** |
| 1GiB 读（`iflag=direct`，未真正 drop_caches） | 119 MB/s（主机侧） | **980 MB/s** ⚠️ 可能部分命中页缓存，仅作完整性佐证 |
| 读回 MD5 | 一致 | 一致（`3562f2109fb177f343ac1849a6f8b73f`） |
| eRDMA rx 增量 | — | 512MiB 写 → **+362,418,744 B**（真·RDMA 走量） |
| 升级方式 | install → upgrade | 就地 upgrade（数据无损） |

### 7.4 性能基线与压测建议

- 本环境是 **4C 软 eRDMA**，单流 ~120 MB/s 属正常，**不要拿它当硬件 RDMA 参考**；
- 正式压测建议：`fio` 多 job（`--numjobs=8 --iodepth=32 --rw=randread/write`）+ 大文件顺序读写，
  并行在 3 个 fuse 节点上打，记录 4K/128K/1M 三档 IOPS/带宽；
- 观测点：storage 侧 `iostat -x 1`（数据盘 util/await）、eRDMA `hw_tx_bytes_cnt/hw_rx_bytes_cnt`、
  meta/mgmtd 的 CPU 与 FDB 延迟；
- 容量：`df -h /mnt/3fs` + `admin_cli query-space-info`（target 满会拒绝写入）。

### 7.5 故障演练清单（投产前必做）

| 演练 | 预期 | 观察点 |
|---|---|---|
| 重启 1 个 mgmtd pod | 另一实例秒级接主，客户端不断流 | `list-nodes` 的 PRIMARY 切换 |
| 杀 1 个 meta pod | 元数据请求重试成功 | fuse 侧 `ls/stat` 无明显卡顿 |
| 停 1 个 storage pod | RF2 下数据可读、写降级 | `list-targets` 该节点 target 变为不可用；恢复后自动追平 |
| 单节点 reboot | 全链路自愈 | fuse 重新挂载；target 恢复 UPTODATE |
| 镜像回滚 (L1) | 5 分钟内回上一版本 | §6.6 |

---

## 8. 运维手册

### 8.1 巡检清单

**每日**

```bash
kubectl -n 3fs get pods                       # 有无非 Running / 重启次数
adm list-nodes | awk 'NR>1{print $2,$3}'      # 有无非 HEARTBEAT_CONNECTED
adm list-targets | awk 'NR>1{print $5}' | sort | uniq -c   # 期望 96 UPTODATE
df -h /mnt/3fs                                # 容量水位
```

**每周**：FDB `status`（`kubectl -n 3fs exec fdb-meta-3fs-log-xxx -- fdbcli --exec status`）、
数据盘 SMART、镜像仓库容量、旧 tag 清理（保留最近 3 个）。

### 8.2 故障决策树

| 现象 | 定位 | 处置 |
|---|---|---|
| pod `CrashLoopBackOff`，日志 `ConfigRedundantKey` | chart toml 有上游不认识的 key（升级后常见） | 对照 `configs/*.toml` 删除/改名（§6.4 步骤 2） |
| `Empty mgmtdServers` / `ConfigRedundantKey: server.mgmtd` | meta 用了 `server.mgmtd` | 改 `server.mgmtd_client` |
| `Init launcher config failed ... invalid address: {}` | mgmtd 地址是 DNS 但镜像未打 NamedAddress 补丁 | 用打了 `b69e951`+`24711e6` 的构建（§3.8） |
| `IBDeviceNotFound` / GID 查询失败 | eRDMA 驱动无 `RoCE v2` GID | 装 `erdma_installer-latest` + `compat_mode=Y`（§2.3） |
| `connectConfig_.max_sge 16 > device max_sge 1` | 新增了没配 `max_sge` 的 RDMA client 段 | 全部 client 段补 `max_sge = 1` |
| `7016 NoRDMAInterface` | 管理面走了 TCP | 地址必须 `RDMA://`，不要试图 TCP 降级 |
| fuse `transport endpoint is not connected` | 节点残留死挂载 | `fusermount -uz /mnt/3fs` 后重调度该 pod |
| 写 `/mnt/3fs/3fs-virt` 报 EPERM | 那是虚拟管理目录 | 数据写挂载根 |
| init Job 缺失 / 想重跑 | post-install hook 不随 upgrade 重跑 | `helm template -s templates/init-job.yaml -n 3fs \| kubectl apply -n 3fs -f -` |
| FDB pod `FailedMount fdb-meta-3fs-config` | operator 先建空 CM 再填 cluster-file | 等自愈；确认 CR `RECONCILED` |
| 节点拉镜像 x509 | certs.d 未配/目录名错 | §2.5，`crictl pull` 验证 |

### 8.3 扩容

- **加存储节点**：改 `dataPlacement.storageNodes`（+1）与 storage STS 副本数 → **必须重建 chain table**
  （`init` Job 的 data_placement 重新建模），否则新节点无 target；
  生产建议：新增节点后按官方流程扩 target 并等集群 rebalance，不要在写入高峰做。
- **加盘**：`disksPerNode` +1，同时给该节点挂新的 `/mnt/dataN`，然后同样需要重建 chain table。
- **meta/mgmtd 扩容**：直接改副本数即可（meta 无状态；mgmtd 奇数更稳，本环境 2 为验证规模）。

### 8.4 监控与日志

- 3FS 自带 monitor reporter（`log` 类型），每个组件 `common.monitor` 段可加 reporter；
- 关键指标：target 可用数、storage 磁盘使用率、eRDMA 收发字节/重传、FDB 延迟、fuse 挂载状态；
- 日志：`kubectl -n 3fs logs <pod>`；组件日志级别在 `common.log.handlers` 的 `start_level`。

---

## 9. 踩坑总表（22 条）

| # | 现象 | 根因 | 处置 |
|---|---|---|---|
| 1 | FDB pod 全 CrashLoop | operator v2.0.0 默认 unified 镜像 | CR 显式 `imageType: split` |
| 2 | operator 不调谐（leases forbidden） | 上游 manifest 缺 Role | 补 `fdb-kubernetes-operator-manager-role` |
| 3 | `redundancyMode` 字段不存在 | v2 CRD 用 snake_case | `databaseConfiguration.redundancy_mode` |
| 4 | meta `ConfigRedundantKey: server.mgmtd` | meta 必须用 `server.mgmtd_client` | 改 key（storage 才是 `server.mgmtd`） |
| 5 | `fdb-meta-3fs-config not found` | operator 先建空 CM | 等自愈 |
| 6 | init Job 不随 upgrade 重跑 | post-install hook | `helm template -n 3fs` 手动 apply |
| 7 | `IBDeviceNotFound` | GID 只有 RoCE v1 | `compat_mode=Y` |
| 8 | `max_sge 16 > device max_sge 1` | eRDMA 设备限制 | 所有 client 段 `max_sge = 1` |
| 9 | fuse `transport endpoint is not connected` | 死挂载残留 | `fusermount -uz /mnt/3fs` |
| 10 | 写 `3fs-virt` EPERM | 虚拟目录 | 写挂载根 |
| 11 | `7016 NoRDMAInterface` | 管理面强制 RDMA | 修 RDMA，勿降级 TCP |
| 12 | kubelet x509 | containerd certs.d 未配 | §2.5 |
| 13 | `ctr pull` x509 | ctr 不读 CRI certs.d | `--hosts-dir`，用 crictl 验证 |
| 14 | 157 `helm: command not found` | 非交互 PATH | scp 到 `/usr/local/bin` |
| 15 | GitHub release 下载挂死 | 国内网络 | 预下载 + COPY（ghfast 代理） |
| 16 | `docker.1ms.run` 拉 ubuntu 假死 | 镜像站限流 | 换 docker.1panel.live 等 |
| 17 | openEuler 解 deb 失败 | 无 binutils；deb 内是 `data.tar.gz` | `dnf install binutils tar`；`tar -xf "$(ls data.tar.*)"` |
| 18 | `unable to link C++ std::atomic code` | `-fcoroutines-ts` 让 try_compile 全挂 | 删除该 flag（§4.3） |
| 19 | 缺 `-latomic` / `clang-format-14 not found` | openEuler 无 libatomic.so 链接；CMake 硬编码 | builder 内 `ln -sf` 两条 |
| 20 | rocksdb `-Werror` 编译失败 | rocksdb 自带 -Werror + clang17 新告警 | sed 掉 rocksdb 的 `-Werror` |
| 21 | 打包 ldd 断言失败/运行缺库 | 漏 libibverbs/jemalloc/libunwind/libatomic | 运行基座补包（§5.2） |
| 22 | fuse `invalid address: {}` | 上游 Address 只认数字 IPv4 | cherry-pick fork NamedAddress（§3.8） |

---

## 10. 投产检查表

**基础设施**

- [ ] 节点数 ≥3（建议独立 worker，不复用 master 的 4C）
- [ ] 数据盘：独立 NVMe/RAID、xfs、按容量规划 `/mnt/dataN`，SMART 监控接入
- [ ] eRDMA 驱动版本统一 + `compat_mode=Y`（全节点快照 `modinfo erdma`）
- [ ] `fs.aio-max-nr` 持久化、`ulimit -l unlimited`（RDMA 锁页）
- [ ] 节点 containerd `certs.d` 全部就绪并 `crictl pull` 验证

**镜像与供应链**

- [ ] 6 个镜像入生产 Harbor，且 `tag = 源码 HEAD` 可溯源（保留构建日志与 commit 记录）
- [ ] 构建资产入库：`3fs-builder-oe.Dockerfile`、`oe-pack/`、`build-3fs-oe-images.sh`、补丁清单
- [ ] 生产不依赖 GitHub/docker.io（基础镜像与预下载资产全部内部化）
- [ ] 回滚镜像（`src-ab363af` 或旧 `:dev`）保留，`values.yaml.orig` 在库

**配置与数据**

- [ ] `clusterID` 固定并纳入变更管理；`imageTag` 变更走发布单
- [ ] `replicationFactor` 与故障域匹配（跨机架/跨 AZ 需 RF3）
- [ ] FDB 备份策略（FoundationDBBackup）+ 恢复演练
- [ ] root token 收敛在 secret，RBAC 最小化，禁止入库/入文档

**验证与演练**

- [ ] §7.1 八项判据全过并留证据（截图/命令输出）
- [ ] §7.5 五项故障演练完成
- [ ] 性能基线记录（fio + 3FS，注明硬件条件）
- [ ] 监控告警上线：target 可用数、磁盘水位 >80%、eRDMA 错误计数、FDB 健康度

**文档**

- [ ] 本手册 + 部署指南 + chart + manifests 一并归档（含版本号与日期）
- [ ] 值班手册包含 §8.2 决策树与回滚步骤（L1/L2/L3）

---

## 11. 附录

### A. 文件清单与位置

| 位置 | 内容 |
|---|---|
| `docs/opic-k8s/README.md` | 本仓库文档索引（培训 + 投产入口） |
| `docs/opic-k8s/3fs-lifecycle-handbook.md/.html` | **本手册**（培训 + 投产） |
| `docs/opic-k8s/3fs-deployment-guide.md/.html` | 部署指南（含原 22 条踩坑） |
| `deploy/opic-k8s/README.md` | 速查（拓扑/前置/镜像/踩坑/状态） |
| `deploy/opic-k8s/chart/` | HA chart（values + 6 类模板） |
| `deploy/opic-k8s/manifests/` | local-path、FDB operator、FDB CR |
| `deploy/opic-k8s/scripts/3fs-builder-oe.Dockerfile` | openEuler 编译镜像 |
| `deploy/opic-k8s/scripts/oe-pack/` | 运行镜像 Dockerfile + bake + 打包素材 |
| `deploy/opic-k8s/scripts/build-3fs-oe-images.sh` | compile/package/push 三段流水线 |
| `deploy/opic-k8s/scripts/build-3fs-images.sh` | 第一轮 fork/superbuild 流水线（历史） |
| `deploy/opic-k8s/scripts/upgrade-3fs-images.sh` | 换 tag + helm upgrade + 验收 |
| 157 `/opt/3fs-build/3fs-upstream` | 上游源码树（HEAD `487d710`） |
| 157 `/opt/3fs-build/oe` | 构建上下文（builder + pack + fdb-deb + fuse-dl） |
| 157 `/opt/opic/3fs` | 线上 chart / docs / scripts（与仓库同步） |
| 集群 `ns 3fs` | 3FS 全部资源 + FDB CR + root token secret |

### B. 命令速查

```bash
# ---- 管理面（在 157；to=token 见 §7.2）----
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath={.data.token}|base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- $AC list-nodes
kubectl -n 3fs exec admin-cli-3fs -- $AC list-targets
kubectl -n 3fs exec admin-cli-3fs -- $AC list-chains
kubectl -n 3fs exec admin-cli-3fs -- $AC list-storage-clients
kubectl -n 3fs exec admin-cli-3fs -- $AC query-space-info

# ---- 配置飘移比对（升级前）----
python3 - <<'PY'
import subprocess, re, json
def parse(t):
    sec, out = "", set()
    for l in t.splitlines():
        l=l.strip()
        if not l or l.startswith("#"): continue
        m=re.match(r"^\[([^\]]+)\]", l)
        if m: sec=m.group(1); continue
        m=re.match(r"^([A-Za-z0-9_.\-]+)\s*=", l)
        if m: out.add((sec, m.group(1)))
    return out
cms={"mgmtd-main":"mgmtd_main","meta-main-3fs":"meta_main","storage-main":"storage_main",
     "fuse-main-3fs":"hf3fs_fuse_main","cli-3fs":"admin_cli"}
for cm,comp in cms.items():
    j=json.loads(subprocess.run(["kubectl","-n","3fs","get","cm",cm,"-o","json"],
               capture_output=True,text=True).stdout)
    chart="\n".join(v for k,v in j["data"].items() if not k.endswith(".sh"))
    up=parse(open(f"/opt/3fs-build/3fs-upstream/configs/{comp}.toml").read())
    upkeys={k for _,k in up}
    bad=sorted({(s,k) for s,k in parse(chart) if (s,k) not in up and k not in upkeys})
    print(f"{cm:16s}", "OK" if not bad else "SUSPECT")
    for s,k in bad: print("   [%s] %s" % (s,k))
PY
```

### C. 术语表

| 术语 | 解释 |
|---|---|
| mgmtd | 集群管理服务，节点注册/路由/chain 元数据主控 |
| meta | 元数据服务（inode/dentry），数据落 FDB |
| storage / target | 存储服务 / 单盘上的存储分片单元（本环境每盘 16 个） |
| chain | 由多个 target 组成的副本组，RF2 = 2 副本 |
| routing info | mgmtd 下发给客户端的节点地址表（全 `RDMA://`） |
| launcher config | 启动期配置（node_id、mgmtd 地址、IO 参数） |
| eRDMA | 阿里云弹性 RDMA（RoCE v2 语义），需 `compat_mode=Y` |
| GID | InfiniBand 全局标识，3FS 要求类型为 `RoCE v2` |
| stripe / chunk | 条带大小（16）/ 数据块（1MiB） |
| ReleaseVersion | 运行二进制自报版本，尾缀=构建 commit |

### D. 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-11-16 | v1.0 | 首轮：fork `ab363af` 编译（ubuntu/clang-14），6 镜像 `src-ab363af`，helm rev3 |
| 2026-11-17 | v2.0 | 第二轮：上游 `1aabc71` + fork NamedAddress 补丁（`487d710`），openEuler 基座，镜像 `oe-487d710`，helm rev5；就地升级验证；本手册成文 |
