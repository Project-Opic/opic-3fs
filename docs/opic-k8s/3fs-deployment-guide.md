# 3FS 容器化部署指南（HA · RDMA）

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.0（2026-11-16） |
| 适用对象 | 新人培训 / 部署实施 / 投产验收 |
| 适用环境 | opic-uat-k8s（K8s v1.36.3 · Cilium 1.17.4 · kubeasz），同样适用于同构投产集群 |
| 交付物 | `deploy/opic-k8s/`（chart、manifests、脚本）+ `docs/opic-k8s/`（文档）+ 157 `/opt/opic/3fs/` |
| 基线状态 | UAT 已验收：2 MGMTD / 3 META / 3 STORAGE / 96 target 全在线，RDMA 数据面 1GiB 读写 MD5 一致；**镜像已切换为源码构建版（见 §8）** |

---

## 1. 3FS 简介

3FS（DeepSeek File System）是面向 AI 训练负载的高性能分布式文件系统，特点：

- **数据面走 RDMA**（RoCE v2），管理面为 serde RPC；
- 元数据存于 **FoundationDB（FDB）**，meta 服务本身无状态；
- 存储目标（target）直接落在节点本地 NVMe 盘的 xfs 文件系统上；
- 客户端通过 **FUSE** 挂载（每节点一个挂载点）。

组件一览：

| 组件 | 作用 | 是否必选 |
|---|---|---|
| mgmtd | 集群管理/路由/链表（chain table），支持 main/backup 双实例 | 必选 |
| meta | 文件系统元数据服务（inode/目录/权限），无状态 | 必选 |
| storage | 数据 target 服务，读写 chunk | 必选 |
| fuse | 客户端挂载进程 | 使用方需要 |
| admin-cli / init | 管理工具 / 集群初始化 Job | 必选（初始化） |
| FoundationDB | 元数据 KV 底座（第三方） | 必选 |
| ClickHouse + monitor_collector + Grafana | 监控指标存储/采集/看板 | **可选**（官方容器 chart 不含，指标默认落日志） |

> 结论：若在集群中找不到 ClickHouse，**不算漏装**；它属于可选监控栈。本部署按官方容器 chart 基线，所有组件 `[common.monitor.reporters] type='log'`。

## 2. 架构与 HA 设计

### 2.1 部署拓扑（3 节点 master 复用为工作节点）

```
┌───────────────────────── opic-uat-k8s (Cilium, pod CIDR 10.68.0.0/16) ─────────────────────────┐
│                                                                                                 │
│  master-01 (10.0.0.59)          master-02 (10.0.0.60)          master-03 (10.0.0.61)            │
│  ├ nvme2n1→/mnt/data0 500G      ├ nvme2n1→/mnt/data0 500G      ├ nvme2n1→/mnt/data0 500G        │
│  ├ nvme3n1→/mnt/data1 500G      ├ nvme3n1→/mnt/data1 500G      ├ nvme3n1→/mnt/data1 500G        │
│  ├ eth1=10.0.0.159 (eRDMA)      ├ eth1=10.0.0.160 (eRDMA)      ├ eth1=10.0.0.161 (eRDMA)        │
│  │                                                                                             │
│  │  ns=3fs:                                                                                    │
│  │   mgmtd-3fs-{1,2}(STS,硬反亲和,PDB)   meta-3fs-{100..102}(STS×3)   storage-3fs-{10000..10002}│
│  │   fuse-3fs(DaemonSet×3, 挂载 /mnt/3fs)  admin-cli-3fs(Pod)  init-3fs(Job,post-install hook) │
│  │   fdb-meta-3fs-*(FDB 8 pod: 1cc+4log+3storage, PVC=local-path 16Gi)                         │
│  │  ns=fdb:    fdb-kubernetes-operator ×2 (leader election)                                    │
│  │  ns=local-path-storage: local-path-provisioner ×1                                           │
│  └ RDMA 数据面: pod 内 QP ↔ 对端 GID(::ffff:<eth1 IP>)，L2 走 10.0.0.0/24 eth1 交换网络          │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 HA 设计（逐组件）

| 组件 | 副本 | HA 机制 | 调度约束 |
|---|---|---|---|
| FDB 集群 | 8 pod（1 cc + 4 log + 3 storage） | `redundancy_mode: double`（RF2）；`faultDomain: kubernetes.io/hostname`，3 coordinator 自动分散 3 节点 | 软反亲和（pod 数>节点数，允许故障时重排） |
| FDB operator | 2 | leader election（leases） | 软反亲和 |
| MGMTD | 2（main/backup） | FDB lease 选主，primary 自动漂移，`node_id`=pod 序号 | **硬**反亲和（同组件必不同节点）+ PDB minAvailable=1 |
| META | 3 | 无状态，元数据在 FDB | 硬反亲和 + PDB minAvailable=2 |
| STORAGE | 3 | 数据 RF=2（replicationFactor=2），单节点故障不丢数据 | 硬反亲和 + PDB minAvailable=2 |
| FUSE | DaemonSet ×3 | 每节点独立挂载，节点故障自愈 | — |

> 硬反亲和的取舍：初始调度强制 1 节点 1 副本；某节点宕机时该组件少一副本（其余继续服务），节点恢复后自动回归。投产若节点数 > 副本数，硬反亲和同样成立。

### 2.3 RDMA 数据面（关键设计）

- 3FS **不使用 rdma_cm**：客户端先与对端的 `IBConnectService`（serde over TCP，同端口 8000）交换 QP/GID 信息，再直连 QP 传输数据。
- 客户端通过 `queryRoCEv2GID()` 选择本机 GID：**要求 GID 类型为 `RoCE v2` 且非链路本地地址**——即 `::ffff:<eth1 IP>`（IPv4 映射 GID）。
- pod 只需拿到宿主机 `/dev/infiniband`（chart 已内置 hostPath + privileged），**不需要** ACK eRDMA device plugin、不需要 hostNetwork。
- eRDMA 为 L2 语义：所有节点 eth1 必须在同一二层（本环境 10.0.0.0/24）。

## 3. 环境要求

| 项 | 要求 | 本环境 |
|---|---|---|
| K8s | ≥1.30（pod-index label）、无 ACK 依赖 | v1.36.3（kubeasz） |
| CNI | 任意（pod 网络仅承载控制面 TCP） | Cilium 1.17.4 |
| 节点 | 3 起步；每节点 2 块**裸盘**（无文件系统、未挂载）做数据盘 | nvme2n1 / nvme3n1（500G ×2 ×3 节点） |
| RDMA | 每节点 1 张 eRDMA 网卡（eth1），同二层 | eth1=10.0.0.159/.160/.161 |
| eRDMA 驱动 | 官方 `erdma_installer-latest` 且 **`compat_mode=Y`** | 见 §4.2 |
| 镜像仓库 | 集群可达的私有 registry | `easzlab.io.local:5000`（=157:5000） |
| 工具 | helm v3、kubectl、docker（中转机） | 157（10.0.0.57） |
| sysctl | `fs.aio-max-nr ≥ 67108864` | `/etc/sysctl.d/99-3fs.conf` |

## 4. 部署流程

### 4.1 节点准备（每节点执行）

```bash
# 1) 数据盘格式化与挂载（⚠️ 破坏性操作，确认盘上无数据！未格式化才执行 mkfs）
for spec in "nvme2n1:data0" "nvme3n1:data1"; do
  dev=${spec%%:*}; mnt=${spec##*:}
  blkid /dev/$dev >/dev/null 2>&1 || mkfs.xfs -f -L 3fs-$dev /dev/$dev
  mkdir -p /mnt/$mnt
  mountpoint -q /mnt/$mnt || mount -o noatime,nodiratime /dev/$dev /mnt/$mnt
  grep "3fs-$dev" /etc/fstab || \
    echo "UUID=$(blkid -o value -s UUID /dev/$dev) /mnt/$mnt xfs defaults,noatime,nodiratime 0 0" >> /etc/fstab
done
mkdir -p /mnt/3fs

# 2) AIO 限制（3FS 存储引擎需要）
echo "fs.aio-max-nr = 67108864" > /etc/sysctl.d/99-3fs.conf && sysctl -p /etc/sysctl.d/99-3fs.conf

# 3) eRDMA 驱动（详见 §4.2），验证：
ls /sys/class/infiniband/erdma_0/ports/1/gid_attrs/types/1   # 应输出 RoCE v2
cat /sys/class/infiniband/erdma_0/ports/1/gids/1              # 应输出 ::ffff:<eth1 IP>
```

### 4.2 安装官方 eRDMA 驱动（`deploy/opic-k8s/scripts/install-erdma-driver.sh`）

原理与 ACK `ack-erdma-controller preferDriver=compat` 等效：

```bash
cd /root/erdma-install/erdma_installer
export ERDMA_CM_NO_BOUND_IF=1 ERDMA_FORCE_MAD_ENABLE=1
./install.sh --batch                       # DKMS 构建安装 erdma + rdma-core + eadm
echo "compat_mode=Y" > /etc/modprobe.d/erdma-compat.conf
cat /sys/module/erdma/parameters/compat_mode | grep -q Y || { rmmod erdma; modprobe erdma compat_mode=Y; }
```

**为什么必须 `compat_mode=Y`**：老驱动/默认参数下 GID 表只有一条 MAC 基 `IB/RoCE v1`；3FS 的 `queryRoCEv2GID()` 只认 **`RoCE v2`** 类型，找不到直接 FATAL。开启后 GID 1 = `::ffff:<eth1 IP>`（IPv4 映射、可路由、RoCE v2），正好被 3FS 选中。

> 脚本已做幂等：`/bin/eadm` 存在且 `modinfo erdma` 成功即跳过。安装耗时约 5~8 分钟/节点（源码编译）。

### 4.3 镜像入库（中转机 157 → 本地 registry）

> **2026-11-17 起**：3FS 六镜像改为源码编译推送至 Harbor `registry.opic-dev.ccoe.vip:18700/opic/`（见 §8）。
> 下表保留的是首次交付时的历史路径（旧 `:dev` 镜像仍在本地 registry 作为回滚基线）。

| 镜像 | 来源 | 本地 tag |
|---|---|---|
| `3fs-{mgmtd,meta,storage,fuse,admin-cli,init}:dev` | 公网 ACR `registry.cn-beijing.aliyuncs.com/huweiwen-test/3fs-*:dev` | `easzlab.io.local:5000/huweiwen-test/3fs-*:dev` |
| `foundationdb/fdb-kubernetes-operator:v2.0.0`、`foundationdb/foundationdb:7.1.61`、`foundationdb/foundationdb-kubernetes-sidecar:7.1.61-1` | docker.io（经 `docker.1panel.live` 镜像站） | `easzlab.io.local:5000/foundationdb/*` |
| `rancher/local-path-provisioner:v0.0.28`、`library/busybox:1.36` | docker.io（经 1panel） | `easzlab.io.local:5000/...` |

3FS 六镜像入库路径（节点能直连 ACR 时也可让节点直接拉 ACR；统一走本地 registry 便于投产收敛）：

```bash
# 节点侧导出（containerd 镜像 → tar）
ctr -n k8s.io images export /tmp/3fs-mgmtd.tar \
    registry.cn-beijing.aliyuncs.com/huweiwen-test/3fs-mgmtd:dev
# 157 侧：docker load → tag → push 到 127.0.0.1:5000/...
docker load -i 3fs-mgmtd.tar
docker tag registry.cn-beijing.aliyuncs.com/huweiwen-test/3fs-mgmtd:dev 127.0.0.1:5000/huweiwen-test/3fs-mgmtd:dev
docker push 127.0.0.1:5000/huweiwen-test/3fs-mgmtd:dev
```

> 节点 `/etc/hosts` 已配置 `10.0.0.57 easzlab.io.local`；不要使用 `--all-platforms` 导出（ACR 镜像带 attestation 清单，未下载的 blob 会导致导出报 not found）。

### 4.4 安装 local-path-provisioner（FDB 的 PVC 供给）

```bash
kubectl apply -f manifests/local-path-provisioner.yaml
kubectl -n local-path-storage get pods   # 1/1 Running
kubectl get sc local-path                # WaitForFirstConsumer / Delete
```

定制点（相对官方 manifest）：镜像改本地 registry；`nodePathMap` 指向 `/mnt/data0/local-path-provisioner`；helperPod 镜像改为本地 busybox（默认 `busybox` 走 docker.io 不可达）。

### 4.5 安装 FDB CRD 与 operator（namespace `fdb`）

```bash
kubectl apply -f manifests/fdb-operator/apps.foundationdb.org_foundationdbclusters.yaml
kubectl apply -f manifests/fdb-operator/apps.foundationdb.org_foundationdbbackups.yaml
kubectl apply -f manifests/fdb-operator/apps.foundationdb.org_foundationdbrestores.yaml
kubectl apply -f manifests/fdb-operator.yaml
kubectl -n fdb get pods   # 2/2 Running（双副本 + leader election）
```

定制点（相对 fork 提供的 `deploy/container/fdb-operator/deployment.yaml`）：
- 镜像改本地 registry（operator + init sidecar）；
- 双副本 + 软反亲和；
- **补缺失的 `Role/fdb-kubernetes-operator-manager-role`**（上游只写了 RoleBinding，导致 leader election 拿不到锁、operator 完全不调谐——这是官方文件的 bug）。

### 4.6 3FS chart 相对上游的改造点（`deploy/opic-k8s/chart/`）

| 改造 | 原因 |
|---|---|
| 镜像统一 `easzlab.io.local:5000`，`imagePullPolicy: IfNotPresent` | 无外网依赖；镜像已预热 |
| 删除 `sc.yaml`（ACK 云盘 SC）、删除全部 `aliyun/erdma` 资源 | 无 ACK CSI / device plugin |
| storage 的 `volumeClaimTemplates` → **hostPath** `/mnt/data0`、`/mnt/data1` | 数据落本地 NVMe 裸盘 |
| pod 显式挂载 `/dev/infiniband`（hostPath Directory，只读）+ privileged | 保证任何 runtime 下 RDMA 设备可见 |
| `values.yaml`：`mgmtdReplicas=2`、`metaReplicas=3`（上游 2） | HA 要求 |
| 全组件 pod 反亲和（mgmtd/meta/storage 硬、FDB 软）+ 3 个 PDB | HA |
| fuse：单个裸 Pod → **DaemonSet** | 节点级故障自愈 |
| `admin_cli.toml`/各 client 配置 `max_sge = 1` | eRDMA 设备 `max_sge=1`（见坑 #8） |
| FDB CR：`imageType: split`、`databaseConfiguration.redundancy_mode: double`、`faultDomain: hostname`、镜像 imageConfigs、`storageClassName: local-path` | operator v2 语义 + 本地化 |
| 保持 RDMA 强制（`RDMA://` 地址），不设 `allow_no_usable_devices` | 投产要求 RDMA，失败即暴露 |

### 4.7 安装 3FS（namespace `3fs`）

```bash
# operator/CRD/local-path 就绪后执行；init Job 是 post-install hook，自动运行
helm install 3fs /opt/opic/3fs/chart -n 3fs --create-namespace --timeout 30m
```

流程自愈说明：init Job 会等 FDB 就绪（`fdb-meta-3fs-config` ConfigMap 出现）→ 等 mgmtd primary 产生 → `init-cluster` 建文件系统 → 等 3 个 STORAGE 注册 → `create-target`（RDMA）→ `upload-chains/upload-chain-table` → 生成 root token 写入 secret `root-token-3fs`。

**若 `helm install --wait` 超时失败**（资源已装但 hook 未跑/未完成），按 §6.4 手动补 init Job。

## 5. 验收清单

| # | 检查项 | 命令 | 期望 |
|---|---|---|---|
| 1 | 全 pod Running | `kubectl -n 3fs get pods` | 20 pod 全 Running |
| 2 | 节点注册 | admin-cli `list-nodes` | 2 MGMTD（1 PRIMARY）/ 3 META / 3 STORAGE 均 HEARTBEAT_CONNECTED |
| 3 | target 全在线 | admin-cli `list-targets` | 96 条 UPTODATE（48 chain × RF2） |
| 4 | 容量可见 | meta 日志 `FileHelper statFs` | cap≈2.9TiB（6×500G） |
| 5 | 挂载 | 每节点 `mount \| grep 3fs; ls /mnt/3fs` | `fuse.hf3fs` + `3fs-virt` |
| 6 | 读写 | 见 §6.2 写读脚本 | MD5 一致 |
| 7 | FDB 健康 | `kubectl -n 3fs get fdb -o wide` | RECONCILED/AVAILABLE/FULLREPLICATION = true |
| 8 | RDMA 端点 | pod 日志 transport 标签 | `RDMA://<pod>/erdma_0:1/<qpn>` |

admin-cli 调用模板（token 取自 `secret/root-token-3fs`）：

```bash
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
kubectl -n 3fs exec admin-cli-3fs -- admin_cli --cfg /etc/3fs/admin_cli.toml \
    --config.cluster_id=containerized --config.user_info.token=$TOKEN "list-nodes"
```

## 6. 运维手册

### 6.1 常用命令

```bash
kubectl -n 3fs get pods,fdb                    # 总览
kubectl -n 3fs logs -l app.kubernetes.io/component=mgmtd --tail=50
kubectl -n fdb logs -l app=fdb-kubernetes-operator-controller-manager --tail=50
ls -la /mnt/3fs; df -h /mnt/3fs                # 节点侧挂载检查
eadm stat                                      # 节点侧 eRDMA CM 统计（3FS 不走 CM，多为 0，属正常）
```

### 6.2 读写验证脚本（节点执行）

```bash
dd if=/dev/urandom of=/mnt/3fs/rdma-test.bin bs=1M count=1024
md5sum /mnt/3fs/rdma-test.bin; rm -f /mnt/3fs/rdma-test.bin   # 与 dd 读回对比
# UAT 基线：1GiB，写+读回 MD5 一致，约 119~126 MB/s（4C 软 RDMA，非硬件 RDMA 上限）
```

> 注意：数据写在**挂载根** `/mnt/3fs/...`；`/mnt/3fs/3fs-virt` 是虚拟管理目录（get-conf/iovs/rm-rf），往里写文件会 EPERM。

### 6.3 故障排查决策树

```
pod CrashLoop
├─ mgmtd/meta/storage 报 "Failed to start IBManager: IBDeviceNotFound"
│   └─ RDMA 未就绪：查 compat_mode=Y？gid_attrs/types 有 RoCE v2？/dev/infiniband 挂载？
├─ meta 报 "InvalidConfig Empty mgmtdServers" / "ConfigRedundantKey: server.mgmtd"
│   └─ 配置 key 错误：meta 用 [server.mgmtd_client]（storage 才是 [server.mgmtd]），
│      launcher 的 --launcher_config.mgmtd_client 与 app file 二选一语义见 chart 注释
├─ 报 "invalid config, connectConfig_.max_sge 16 > device max_sge 1"
│   └─ 某 client 段漏配 max_sge=1（eRDMA 只支持 1 个 SGE）
├─ 报 "NoRDMAInterface(7016)"（create-target 等）
│   └─ 试图用 TCP 跑管理面 —— 3FS 管理面强制 RDMA，恢复 RDMA 后重试
├─ storage 报 cluster-file 相关 / kubelet FailedMount fdb-meta-3fs-config
│   └─ FDB 尚未就绪（operator 先建空 CM 后填值），等待自愈；检查 fdb operator 日志
├─ fdb operator 日志 "leases ... forbidden / role not found"
│   └─ manifests/fdb-operator.yaml 缺 Role（本仓已补），重新 apply
└─ fuse 报 "transport endpoint is not connected"
    └─ 节点残留死挂载：fusermount -uz /mnt/3fs 后让 DaemonSet 重建
```

RDMA 快速体检（每节点）：

```bash
cat /sys/module/erdma/parameters/compat_mode                       # Y
grep -l "RoCE v2" /sys/class/infiniband/erdma_0/ports/1/gid_attrs/types/*   # 至少 1 条
cat /sys/class/infiniband/erdma_0/ports/1/state                    # 4: ACTIVE
ls -l /dev/infiniband/                                             # uverbs0 存在
```

### 6.4 init Job 手动重建（hook 不会随 upgrade 重跑）

```bash
helm template 3fs /opt/opic/3fs/chart -s templates/init-job.yaml -n 3fs > /tmp/init-job.yaml
kubectl apply -n 3fs -f /tmp/init-job.yaml      # ⚠️ 必须 -n 3fs：helm template 不注入 namespace
```

> 已初始化的集群重跑 init Job 是安全的（init-cluster 幂等校验）；但不要在存储有数据时随意清 FDB。

### 6.5 升级与扩容

- **组件升级**：改 `values.yaml` 镜像 tag → `helm upgrade`（meta/storage 滚动重启，RF2 保证不丢数据）。
- **可选：operator 分批滚动**：部署 `Project-Opic/opic-3fs-operator` 后，用 `ThreeFSUpgrade` 指定目标 tag，
  由它按 `mgmtd → meta → storage → fuse` 顺序、以 StatefulSet `partition` 逐批下滚，并把进度写进 `status`。
  它只改镜像与 partition，不改 values/chart，因此 **chart 或配置变更仍走 `helm upgrade`**。
  v0.1.1 已在 157 验证：`ThreeFSCluster` 报 `Ready`（96 targets / 48 chains），`ThreeFSUpgrade` 空滚
  （目标 tag = 当前 `oe-487d710`）返回 `Succeeded` 且未改动任何 Pod。
- **FDB 升级**：改 CR `spec.version`，由 operator 滚动（需熟悉 FDB 运维再操作）。
- **扩容 storage 节点/磁盘**：涉及 chain table 重算（`gen_chain_table.py` + `upload-chain-table`），属于高危操作，投产前需在测试集群演练，本指南不展开。
- **备份要点**：真正的持久状态在 FDB（文件系统元数据）与数据盘（chunk）。投产应规划 FDB 备份（operator 支持 FoundationDBBackup）与数据盘的存储侧备份策略；root token 泄露等于 root 权限，妥善保管 secret。

### 6.6 卸载

```bash
helm uninstall 3fs -n 3fs && kubectl delete ns 3fs
kubectl delete -f manifests/local-path-provisioner.yaml
kubectl delete -f manifests/fdb-operator.yaml
kubectl delete -f manifests/fdb-operator/apps.foundationdb.org_*.yaml
# 节点清理：rm -rf /mnt/data{0,1}/engine /mnt/data0/local-path-provisioner
# 如不再用 RDMA：modprobe -r erdma（保留驱动与 /etc/modprobe.d/erdma-compat.conf 亦可）
```

## 7. 踩坑记录（22 条，务必通读）

| # | 现象 | 根因 | 解决 |
|---|---|---|---|
| 1 | FDB pod 全 CrashLoop，sidecar 也跑 fdbserver | operator v2.0.0 默认 **unified 镜像模式**（需 fdb-kubernetes-monitor 镜像） | CR 显式 `imageType: split`（传统 foundationdb + sidecar 镜像组合） |
| 2 | operator 不调谐，日志刷 leases forbidden | 上游 deployment.yaml 引用了未定义的 `Role/fdb-kubernetes-operator-manager-role` | manifests/fdb-operator.yaml 补 Role（leases） |
| 3 | helm apply 报 `.spec.redundancyMode: field not declared in schema` | v2 CRD 字段为 snake_case | 用 `databaseConfiguration.redundancy_mode: double` |
| 4 | meta 启动 `ConfigRedundantKey: server.mgmtd` 或 `Empty mgmtdServers` | meta 的 mgmtd 客户端 key 是 **`server.mgmtd_client`**（storage 是 `server.mgmtd`）；file 与 launcher 双写语义不同 | chart 已固化正确写法，勿随意改 |
| 5 | pods 反复 FailedMount `fdb-meta-3fs-config not found` | operator 先建空 CM 后填 cluster-file | 等待自愈；确认 fdb cluster RECONCILED |
| 6 | init Job 完成但 fuse 报找不到 token / 手动重建 Job 进错 ns | helm template 不注入 namespace；hook 不随 upgrade 重跑 | `helm template -n 3fs` + `kubectl apply -n 3fs` |
| 7 | mgmtd/storage FATAL `IBDeviceNotFound`（query GID 1 失败） | eRDMA 老驱动 GID 表仅 1 条 `IB/RoCE v1`；3FS 只认 `RoCE v2` | 装 `erdma_installer-latest` + **`compat_mode=Y`** |
| 8 | `invalid config, connectConfig_.max_sge 16 > device max_sge 1` | eRDMA 设备 max_sge=1，client 默认 16 | 所有 RDMA client 段显式 `max_sge = 1`（chart 已覆盖） |
| 9 | fuse pod `stat /mnt/3fs: transport endpoint is not connected` | 上一次部署的死挂载残留（hostPath 复用） | 节点 `fusermount -uz /mnt/3fs` |
| 10 | 往 `/mnt/3fs/3fs-virt` 写文件 EPERM | `3fs-virt` 是虚拟管理目录 | 数据写挂载根 |
| 11 | create-target 全部 `7016 NoRDMAInterface` | 3FS 管理面强制 RDMA，TCP 不能替代 | 修复 RDMA（坑 #7/#8）后重来；这也否定了"TCP 降级运行"路线 |
| 12 | 自建 CA registry，kubelet 拉镜像报 x509 unknown authority | containerd 按 `config_path`（certs.d）目录名 `host:port` 匹配信任配置 | 节点放 `/etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700/hosts.toml`（`ca=` 指同目录 ca.crt） |
| 13 | `ctr images pull` 报 x509（hosts.toml 已配） | `ctr` 默认不读 CRI 的 certs.d | `ctr --hosts-dir /etc/containerd/certs.d`；验证真实链路用 `crictl pull`；docker 侧放 `/etc/docker/certs.d/<host:port>/ca.crt` 即可（目录名必须带端口），无需 insecure |
| 14 | 157 上 ssh 执行 `helm` 报 command not found | helm 只装在 master 节点 `/opt/kube/bin/`；157 非交互 PATH 无 | helm 是单文件二进制，scp 到 157 `/usr/local/bin/`（157 `~/.kube/config` 已指向集群） |
| 15 | 编译/打包卡在下载 fdb-clients deb（GitHub release） | 国内直连 GitHub release 超慢 | 预下载（ghfast 等代理）放入构建上下文，builder 与 runtime Dockerfile 改 COPY；syntax 前端镜像 `docker/dockerfile:1.14` 也预拉 |
| 16 | `docker pull ubuntu:22.04` 经 docker.1ms.run 假死（0B 不动） | 该镜像站限流/不稳定 | 换 docker.1panel.live / daocloud 手动 pull 后 retag |
| 17 | openEuler 容器内解 FDB deb 失败（`ar: command not found` / `data.tar.xz: Cannot open`） | 基础镜像无 binutils；7.1.61 deb 的 data 段是 **data.tar.gz** | `dnf install binutils tar`；`tar -xf "$(ls data.tar.*)"` |
| 18 | 上游 CMake configure 挂在 folly atomic 检查（`unable to link C++ std::atomic code`） | 上游 `-fcoroutines-ts` 是 clang≤15 写法，openEuler clang17 已移除该 flag → try_compile 全挂；改 `-fcoroutines` 又触发 `-Werror unused-command-line-argument` | sed 删除该 flag（clang17 C++20 协程默认启用） |
| 19 | folly 报缺 `-latomic`；configure 报 `clang-format-14 not found` | openEuler libatomic 只带 `.so.1` 无 `.so`；上游 CLangFormat.cmake 硬编码 `/usr/bin/clang-format-14` | builder 内 `ln -sf /usr/lib64/libatomic.so.1 /usr/lib64/libatomic.so`、`ln -sf /usr/bin/clang-format /usr/bin/clang-format-14`（装 clang-tools-extra） |
| 20 | rocksdb `lru_cache.cc` 编译报 `[-Werror,-Wunused-but-set-variable]` | rocksdb 自身 CMakeLists 再挂 `-Werror`（顶层删除不生效），clang17 新增告警 | sed 掉 `third_party/rocksdb/CMakeLists.txt` 的 `-Werror` |
| 21 | 打包 `ldd not found` 断言失败 / 二进制起不来缺库 | 运行基座易漏 **libibverbs**（rdma-core 不含 ibverbs 库）、**jemalloc**（meta/storage 动态链）、libunwind、libatomic | oe-pack base 段 dnf 补齐四项；fdb 库落 /usr/lib（openEuler 默认搜索路径含它） |
| 22 | 新镜像 fuse FATAL `Init launcher config failed: ... invalid address: {}` | 上游 `net::Address::fromString` 只认数字 IPv4，DNS 名直接 FATAL（`{}` 是 fmt 占位符未填）；Aliyun fork 用 NamedAddress 支持 DNS | cherry-pick fork commit `b69e951`+`24711e6`（NamedAddress.h/.cc + MgmtdClient），见 §8.4 |

## 8. 源码编译与镜像流水线（供应链自主）

> 2026-11-17 起，3FS 六组件镜像由**我们源码编译**并经 Harbor 分发，替代 ACR 中转的 `:dev` 镜像。
> 脚本：`deploy/opic-k8s/scripts/3fs-builder.Dockerfile`、`build-3fs-images.sh`、`upgrade-3fs-images.sh`。

### 8.1 流水线五步（157 上执行，编译全程容器化）

| 步骤 | 内容 | 关键点 |
|---|---|---|
| ① 源码 | `git clone --recursive` fork `AliyunContainerService/alibabacloud-3FS`（deepseek-ai/3fs 的容器化 fork，含 16 个 third_party 子模块） | 基线 commit `ab363af`；GitHub 直连可用，arrow 子模块较大（整仓 ~1.1G） |
| ② builder 镜像 | ubuntu22.04 + clang-14/lld-14 + cmake/ninja/meson + boost 全家桶 + **rust 1.86.0**（rsproxy 镜像）+ fdb-clients **7.1.61** deb + libfuse 3.16.2 | 与 fork CI（build.yml）环境一致；GitHub release 资产预下载改 COPY（坑 15）；2.4GB |
| ③ 编译 | 容器内跑 `patches/apply.sh` + `super/build.sh`（superbuild 依次编 zstd/liburing/jemalloc/mimalloc/leveldb/fmt/folly/rocksdb/arrow/libfuse，再只打 `mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main` 五目标，不编测试） | RelWithDebInfo + `-msse4.2 -mavx2`（CPU 需支持）；4 核/15G 实测 **45 分钟**；产物在 `super/build/3fs-prefix/src/3fs-build/bin/` |
| ④ 打包+推送 | `TAG=src-<sha> PREFIX=registry.opic-dev.ccoe.vip:18700/opic/3fs docker buildx bake -f deploy/container/docker-bake.hcl prod` 出 6 镜像（strip 后 155~520MB），docker push 入 Harbor `opic`（public）项目 | 需对 runtime Dockerfile 做 fdb-deb 本地 COPY 适配；推送信任用 cfssl 平台 CA（`/opt/cfssl-platform/ca/ca.pem`）放 docker certs.d |
| ⑤ 升级集群 | `upgrade-3fs-images.sh <tag>`：Harbor manifest 核对 → 3 节点 crictl 预拉取（验证匿名拉取+CA 信任）→ sed chart values → helm upgrade → rollout 验收 | 回滚基线：`chart/values.yaml.orig`（旧 ACR `:dev`）；数据面不受影响（存储格式不变） |

### 8.2 源码版验收判据（2026-11-17 实测）

- list-nodes 的 **ReleaseVersion 尾缀 = 构建 commit**：`250228-dev-1-999999-ab363af4`（旧 ACR 版为 `f5fd8c05`）——这是"确系源码编译"的最硬证据；
- 6 个 Deployment/STS/DaemonSet pod 的 image 全部为 `registry.opic-dev.ccoe.vip:18700/opic/3fs-*:src-ab363af`；
- 升级后 96/96 target `SERVING/UPTODATE`，1GiB 写 + 读回 MD5 一致；
- Harbor：`registry.opic-dev.ccoe.vip:18700`（Harbor v2.15.2，数据 `/opt/opic/harbor`，admin 密码见 harbor-core 环境变量），`opic` 项目 public。

### 8.3 复现命令（新机部署）

```bash
cd /opt/3fs-build
bash build-3fs-images.sh all      # 编译(45min~) → bake → push，日志 logs/
bash /opt/opic/3fs/upgrade-3fs-images.sh src-<git短sha>   # 切镜像 + helm upgrade + 验收
# 回滚：cp /opt/opic/3fs/chart/values.yaml.orig /opt/opic/3fs/chart/values.yaml && helm upgrade 3fs /opt/opic/3fs/chart -n 3fs
```

### 8.4 第二轮：上游 deepseek-ai/3FS 最新源码 + openEuler 24.03-LTS-SP1 基座（2026-11-17）

Aliyun fork 落后上游较多，第二轮直接编译上游 main（`1aabc71`，2026-11-08），基座换 openEuler。
资产：`deploy/opic-k8s/scripts/3fs-builder-oe.Dockerfile`、`deploy/opic-k8s/scripts/oe-pack/`
（含 `docker-bake-oe.hcl`）、`deploy/opic-k8s/scripts/build-3fs-oe-images.sh`（compile|package|push）。157 工作目录：源码
`/opt/3fs-build/3fs-upstream`、构建上下文 `/opt/3fs-build/oe`。

- **上游原生编译**（无 superbuild/arrow/libfuse 子模块）：`patches/apply.sh` +
  `cmake -DSHUFFLE_METHOD=g++11`（上游必填）+ 五目标；cargo workspace 走 cmake AddCrate；
  4C/15G 全量 **~1.5h**；clang 17.0.6 适配见坑 18/19/20（脚本内置 sed 补丁）；
- **必须移植 fork 补丁**：cherry-pick `b69e951`（mgmtd address name resolve）与
  `24711e6`（mgmtd_client updating server IP）→ mgmtd 地址支持 headless Service DNS；
- **openEuler 包名差异**：`zstd-devel`、`pkgconf`、`lz4`（非 lz4-libs）、`libibverbs`、
  `clang-tools-extra`；libfuse meson `--libdir=lib64`；FDB deb 解包（坑 17）；
- **就地升级兼容**：fork `250228` 数据 + FDB 元数据可直接被上游 2026-11 版接管，96 target
  无损恢复；helm rev5，tag `oe-487d710`，ReleaseVersion=`250228-dev-1-999999-487d710d`；
- 验收同 §8.2，另实证 eRDMA 计数增长（512MiB 写 → master-01 `hw_rx_bytes_cnt` +362MB）。

```bash
# 157 上执行（源码已 clone 到 /opt/3fs-build/3fs-upstream 并 cherry-pick fork 补丁）
bash /opt/3fs-build/oe/build-3fs-oe-images.sh compile   # builder 镜像 + 编译
TAG=oe-<sha> bash /opt/3fs-build/oe/build-3fs-oe-images.sh package
bash /opt/3fs-build/oe/build-3fs-oe-images.sh push
# 升级：sed imageTag → helm upgrade 3fs /opt/opic/3fs/chart -n 3fs
```

## 9. 投产检查表（Production Readiness）

- [ ] 节点数 ≥3，数据盘独立 RAID/直通规划完成，监控磁盘健康（SMART）
- [ ] eRDMA 驱动 + compat_mode 在**全部节点**就绪并有基线快照（驱动版本/`modinfo`）
- [ ] 镜像全部入投产 registry，节点拉取无外网依赖
- [ ] FDB：`redundancy_mode` 与容灾目标匹配；规划 FoundationDBBackup
- [ ] root token 权限收敛：secret 访问最小化（RBAC），禁止入库
- [ ] 配置三份关键材料入库：chart（带版本 tag）、manifests、本指南
- [ ] 监控：至少接日志采集（Loki 等）覆盖 3fs ns；如需指标看板按 §1 补装 ClickHouse 栈
- [ ] 容量与水位告警：数据盘 >80% 告警（storage target 会因磁盘满拒绝写入）
- [ ] 故障演练：单节点重启 / 单节点宕机（RF2 语义验证）/ FDB 单 pod 故障
- [ ] 性能基线：记录 fio/3FS 读写基线（本 UAT：软 RDMA ~120 MB/s 单流；硬件 RDMA 环境需重测）

## 10. 附录

### 10.1 交付文件清单（`deploy/opic-k8s/`，157 `/opt/opic/3fs/` 同步）

```
deploy/opic-k8s/
├── README.md                # 部署速查
├── chart/
│   ├── Chart.yaml           # 0.1.0-ha.1
│   ├── values.yaml          # 集群ID/镜像/副本/数据放置参数
│   └── templates/           # fdb/mgmtd/meta/storage/fuse/admin-cli/init-job/pdb + _helpers
├── manifests/
│   ├── local-path-provisioner.yaml
│   ├── fdb-operator.yaml    # RBAC/Deployment（含补漏的 Role）
│   └── fdb-operator/apps.foundationdb.org_*.yaml   # 3 个 CRD
├── monitoring/
│   ├── README.md                        # 集群监控栈部署/访问/验证说明
│   └── kube-prometheus-stack-values.yaml # kube-prometheus-stack 66.0.0 裁剪 values
└── scripts/
    ├── 3fs-builder-oe.Dockerfile   # openEuler 编译镜像（当前）
    ├── oe-pack/                    # 运行镜像 Dockerfile + bake + config/mgmtd/fuse/init.sh/strip.sh
    ├── build-3fs-oe-images.sh      # compile|package|push（当前）
    ├── 3fs-builder.Dockerfile      # 第一轮 ubuntu/clang-14 编译镜像（历史）
    ├── build-3fs-images.sh         # 第一轮 fork/superbuild 流水线（历史）
    ├── upgrade-3fs-images.sh       # 换 tag + helm upgrade + 验收
    ├── acceptance.sh               # 投产/升级验收（--with-io / --with-rdma）
    ├── check-config-drift.py       # 升级前 chart↔上游 config key 比对
    ├── sync-upstream.sh            # 上游同步体检 / rebase 助手
    └── install-erdma-driver.sh
docs/opic-k8s/               # 手册 / 指南 / 决策记录 / 上游同步流程
```

### 10.2 关键参数表

| 参数 | 值 | 说明 |
|---|---|---|
| clusterID | containerized | 3FS 逻辑集群 ID |
| replicationFactor | 2 | 数据副本数 |
| storageNodes / disksPerNode | 3 / 2 | 必须与实际部署一致（init 生成链表依赖） |
| minTargetsPerDisk / stripeSize | 16 / 16 | target 密度与条带 |
| mgmtd 端口 | 8000(serde,RDMA) / 9000(core,TCP) | |
| meta 端口 | 8001 / 9001 | |
| storage 端口 | 8000 / 9000 | |
| FDB version / operator | 7.1.61 / v2.0.0 | `imageType: split` |
| FDB 冗余 / 故障域 | double / kubernetes.io/hostname | 3 coordinator 分布 3 节点 |
| PVC | 16Gi × 8（FDB），SC=local-path | 数据在 `/mnt/data0/local-path-provisioner` |
| namespace | 3fs / fdb / local-path-storage | |

### 10.3 环境信息

| 项 | 值 |
|---|---|
| 集群 | opic-uat-k8s，master-01/02/03 = 10.0.0.59/.60/.61 |
| K8s / CNI | v1.36.3 / Cilium 1.17.4（kubeasz 部署） |
| 中转机 | 10.26.8.157（本地 registry 127.0.0.1:5000，节点别名 easzlab.io.local:5000） |
| 镜像原源 | 源码编译（fork `AliyunContainerService/alibabacloud-3FS@ab363af`）→ Harbor `registry.opic-dev.ccoe.vip:18700/opic/`；历史：ACR 公网 huweiwen-test、docker.io 经 docker.1panel.live |
| Harbor | v2.15.2 @ 157/158/159（nginx :18700→8443，自签 OPIC Platform CA，cfssl CA=/opt/cfssl-platform/ca/ca.pem），`opic` 项目 public |
| UAT 验收日期 | 2026-11-16（部署）；2026-11-17（切换源码构建镜像，helm rev 3） |
