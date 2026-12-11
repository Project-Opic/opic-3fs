---
title: 项目定位
linkTitle: 定位
weight: 1
description: OPIC 3FS 是什么、组件构成、核心能力、上游差异与边界。
---

## 一句话

**OPIC 3FS 是 OPIC 智算底座使用的 3FS 专有发行版**：源码基线为
`deepseek-ai/3FS` `1aabc71`，移植容器化 fork 的两个 K8s DNS 补丁，
固定 openEuler 24.03-LTS-SP1 + clang 17 构建环境，镜像 tag `oe-487d710`。

它不只交付源码，还交付一套可复现的部署与运维资产：

- 源码与编译基线：`OPIC-BUILD.md`、`patches/`；
- HA Helm chart 与 FDB operator manifests：`deploy/opic-k8s/`；
- 编译/打包/验收/升级脚本：`deploy/opic-k8s/scripts/`；
- 生命周期、升级、KV-Cache 验证文档：`docs/opic-k8s/`。

## 核心能力

| 能力 | 说明 |
|---|---|
| 分离式架构 | 数百块 SSD 的吞吐与数百节点网络带宽聚合，应用无需感知数据位置 |
| 强一致 | CRAQ（Chain Replication with Apportioned Queries），应用代码简单 |
| 文件接口 | 无状态元数据服务 + 事务型 KV（FoundationDB），使用标准文件 API |
| 多样负载 | 数据准备、Dataloader、Checkpoint、KVCache |
| K8s 部署 | HA Helm chart：FDB、mgmtd、meta、storage、fuse、admin-cli、init-job、PDB |
| day-2 控制面 | 独立 operator：分批升级、storage 节点替换、target 健康聚合 |
| 可验证交付 | 验收脚本、配置漂移检查、升级门禁、压测矩阵与报告 |

## 组件

| 组件 | 作用 |
|---|---|
| `mgmtd` | 集群管理、节点注册、配置分发 |
| `meta` | 无状态元数据服务，元数据落 FoundationDB |
| `storage` | 存储服务，管理本地 SSD 与 chain replication |
| `hf3fs_fuse` | FUSE 客户端，挂载文件系统 |
| `admin_cli` | 管理命令行：集群、节点、target、chain、配置 |
| FoundationDB | 事务型 KV，元数据与协调的基石 |

## 与上游的差异

| 差异 | 内容 | 必要性 |
|---|---|---|
| DNS 解析补丁 | `net::NamedAddress`，允许 `RDMA://<dns-name>:port` | chart 用 headless Service 名引导；上游只接受数字 IPv4 |
| DNS 刷新补丁 | mgmtd 客户端探测/路由刷新时重新解析 | mgmtd Pod 换 IP 后客户端自愈 |
| 构建基线 | openEuler 24.03-LTS-SP1 + clang 17.0.6 + FDB 7.1.61 | 与生产 OS/工具链一致，可复现 |
| 部署资产 | HA chart、FDB operator、升级/验收脚本 | 上游不提供生产级 K8s 交付 |

## 边界

- 本仓库是**源码与交付资产基线**，不承载 day-2 控制面（独立 operator）。
- 不提供跨集群全局命名空间或对象存储网关。
- 性能数字来自特定硬件与内核配置，不能直接外推到所有环境。
- KV-Cache 接入受 USRBIO 约束，详见[生命周期与 KV-Cache](../domain/)。
