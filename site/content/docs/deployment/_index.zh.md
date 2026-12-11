---
title: 部署指南
linkTitle: 部署指南
weight: 4
description: >-
  构建、部署、迁移与回滚的完整路径。
---

## 构建矩阵

| 产物 | 命令 | 说明 |
|---|---|---|
| 源码二进制 | `cmake --build ...` | 5 个核心 target |
| builder 镜像 | `3fs-builder-oe.Dockerfile` | openEuler + clang 17 构建环境 |
| 运行镜像 | `build-3fs-oe-images.sh` | mgmtd/meta/storage/fuse/admin-cli |
| FDB | `fdb-operator.yaml + CRD` | 3~5 副本，独立故障域 |
| 3FS chart | `helm upgrade --install` | 9 个模板，含 PDB/init-job |
| 验收 | `acceptance.sh` | 集群、挂载与读写 |

## 部署步骤

### 1. 节点前置

- 操作系统与内核版本一致，RDMA 驱动可用（`ibv_devinfo`）；
- 每节点 SSD 已挂载到约定目录，XFS/ext4 格式化；
- 大页、ulimit、锁内存、IRQ 亲和按基线配置；
- 集群 DNS 可解析 headless Service 名。
### 2. 部署 FoundationDB

```bash
kubectl apply -f deploy/opic-k8s/manifests/fdb-operator.yaml
# 等待 operator Ready 后创建 FDBCluster CR（3~5 副本）
kubectl -n fdb get fdbcluster
```

FDB 就绪判据：`fdbcli --exec status` 显示 `Available`，且无 `unreachable`。
### 3. 部署 3FS chart

```bash
helm upgrade --install 3fs deploy/opic-k8s/chart -n 3fs --create-namespace \
  -f deploy/opic-k8s/chart/values.yaml
```

chart 包含 mgmtd/meta/storage/fuse/admin-cli/init-job/PDB；按 values 调整副本、
镜像 tag、资源与节点选择器。
### 4. 部署后验收

```bash
bash deploy/opic-k8s/scripts/acceptance.sh
python3 deploy/opic-k8s/scripts/check-config-drift.py
```

验收通过后再开放计算节点挂载；首次挂载建议只读或小流量灰度。

## 升级与回滚

- **chart 回滚**：`helm rollback 3fs <revision>`；镜像 tag 回退到上一版。
- **升级回滚**：按 `upgrade-runbook.md` 的中止判据执行；operator 路径按批次回退。
- **数据面**：3FS 升级不改变 on-disk 格式时可直接回退；涉及 FDB schema 的变更必须先备份。
- **节点替换**：先 drain target，确认副本重建完成，再替换节点；禁止同时替换多个故障域。

## 注意事项

- 不要在同一批节点同时运行 FDB 与 storage 的高 IO 负载。
- 升级窗口内禁止扩缩容与节点替换，避免状态机交叉。
- 所有镜像必须来自受控仓库并校验 digest。
