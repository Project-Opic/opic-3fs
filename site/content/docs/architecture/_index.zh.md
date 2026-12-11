---
title: 架构
linkTitle: 架构
weight: 3
description: 分离式架构、CRAQ、FDB 元数据、客户端与 K8s 拓扑。
---

## 数据路径

```text
应用 (FUSE / USRBIO)
        │
        ▼
   hf3fs_fuse  ───────────────┐
        │                     │
        ▼                     ▼
   meta service  ◄──── FoundationDB (元数据/事务)
        │
        ▼
   storage chain  (CRAQ: 写头节点，读任意副本)
        │
        ▼
   本地 NVMe SSD
```

- **元数据无状态**：`meta` 不持久化本地状态，元数据写入 FDB；扩容只需加实例。
- **CRAQ 强一致**：写请求由 chain 头节点排序并复制，读可分摊到任意副本；
  副本确认后才提交，保证读到的数据已提交。
- **存储本地化**：每块 SSD 由本地 storage 服务管理，避免网络文件系统层。
- **客户端无状态**：FUSE 客户端按需拉取路由与配置，不持有持久状态。

## K8s 部署拓扑

```text
                 ┌───────────────┐
                 │  FoundationDB │  (operator 管理，3~5 副本)
                 └───────┬───────┘
                         │
   ┌──────────┬──────────┴─────────┬──────────┐
   ▼          ▼                    ▼          ▼
 mgmtd-0   meta-0 ...          storage-0   fuse/client
 (StatefulSet / Deployment)     (每节点一组)  (DaemonSet 或 Pod)
                         │
                         ▼
                 admin-cli (运维通道)
```

- `mgmtd` 使用 headless Service 名做 RDMA 地址（依赖 DNS 补丁）。
- `meta` 可水平扩展；`storage` 与节点 SSD 绑定，按节点规划。
- `fuse` 可以 DaemonSet 形式部署到计算节点，也可按需 Pod 挂载。
- `init-job` 负责首次初始化（FDB 配置、集群注册等），幂等。

## 源码结构

| 路径 | 内容 |
|---|---|
| `src/` | 核心 C++ 实现（mgmtd/meta/storage/client） |
| `hf3fs/` | 头文件与公共库 |
| `hf3fs_fuse/` | FUSE 客户端 |
| `hf3fs_utils/` | 工具与运维命令 |
| `deploy/opic-k8s/` | Helm chart、manifests、脚本 |
| `patches/` | 上游编译与 DNS 补丁 |
| `specs/` | P 规格与设计文档 |
| `docs/opic-k8s/` | 生命周期、升级、KV-Cache 文档 |
| `benchmarks/` | fio/USRBIO 与压测脚本 |

## 关键设计约束

1. **FDB 先行**：没有可用的 FDB，meta 无法启动；FDB 的故障域独立于 3FS。
2. **DNS 可解析**：mgmtd 地址使用 Service 名，必须应用 DNS 补丁并保证集群 DNS 稳定。
3. **RDMA 网络**：生产性能依赖 RDMA；容器需要 hostNetwork/设备插件与足够的大页/锁内存。
4. **版本锁定**：镜像 tag 与源码 commit 一一对应；升级必须走 runbook 与门禁。
