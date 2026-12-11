---
title: 参考手册
linkTitle: 参考手册
weight: 6
description: >-
  API、配置、命令与错误码速查。
---

## API 概览

3FS 对外提供 FUSE 文件接口与 `admin_cli` 管理命令；K8s 侧通过 Helm values 与 CR 配置。

| 分组 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| 文件接口 | `FUSE mount` | POSIX | 标准文件读写、目录、权限 |
| USRBIO | `用户态 IO API` | 应用内 | 零拷贝/批量 IO，KVCache 接入约束 |
| 管理 | `admin_cli` | 集群内 | cluster/node/target/chain/config |
| K8s | `Helm values` | Helm | 副本、镜像、资源、调度 |
| FDB | `FDBCluster CR` | operator | 副本数、存储、故障域 |

## 配置项

| 键 | 默认值 | 说明 |
|---|---|---|
| `image.tag` | `oe-487d710` | 3FS 镜像 tag |
| `mgmtd.replicas` | `3` | mgmtd 副本 |
| `meta.replicas` | `3` | meta 副本 |
| `storage.replicas` | `按节点` | storage 实例 |
| `fuse.enabled` | `true` | 是否部署 FUSE 客户端 |
| `fdb.cluster` | `按环境` | FDB cluster 文件 |
| `resources.*` | `按基线` | CPU/内存/大页 |
| `nodeSelector` | `按环境` | SSD/RDMA 节点选择 |

## 常用命令

| 命令 | 说明 |
|---|---|
| `./patches/apply.sh` | 应用上游 folly/rocksdb 补丁 |
| `cmake --build build --target ...` | 编译核心二进制 |
| `build-3fs-oe-images.sh` | 构建运行镜像 |
| `acceptance.sh` | 部署后验收 |
| `check-config-drift.py` | 配置漂移检查 |
| `upgrade-preflight.sh` | 升级前置门禁 |
| `upgrade-3fs-images.sh` | 分批升级镜像 |

## 错误码

| 码 | 含义 | 处置 |
|---|---|---|
| `invalid address` | mgmtd 地址无法解析 | 应用 DNS 补丁，使用 Service 名 |
| `FDB not available` | FDB 未就绪 | 先修 FDB，再启动 meta |
| `target offline` | storage/target 异常 | 检查 SSD、网络与进程 |
| `chain degraded` | 副本不足 | 等待重建；避免继续升级 |
| `mount timeout` | 路由/网络/客户端异常 | 查 mgmtd 路由与 RDMA |

## 目录结构

```text
src/                核心 C++ 实现
hf3fs/              公共头文件与库
hf3fs_fuse/         FUSE 客户端
hf3fs_utils/        运维工具
deploy/opic-k8s/
  chart/            HA Helm chart（9 模板）
  manifests/        FDB operator / local-path / 压测 Pod
  scripts/          构建、验收、升级、漂移检查
  monitoring/       Grafana / Prometheus values
patches/            上游补丁
specs/              P 规格
docs/opic-k8s/      生命周期/升级/KV-Cache 文档
site/               OINK 文档站
```
