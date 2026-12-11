---
title: 运维手册
linkTitle: 运维手册
weight: 5
description: >-
  健康检查、日常操作、备份与故障速查。
---

## 健康检查

| 检查 | 命令 / 端点 | 期望 |
|---|---|---|
| `Pod 状态` | `kubectl -n 3fs get pods` | 全部 Ready；无 CrashLoopBackOff |
| `集群信息` | `kubectl -n 3fs exec admin-cli-3fs -- admin_cli cluster info` | mgmtd/meta/storage 均在线 |
| `FDB` | `kubectl -n fdb exec <pod> -- fdbcli --exec status` | Available，无 unreachable |
| `配置漂移` | `python3 deploy/opic-k8s/scripts/check-config-drift.py` | 无漂移 |
| `挂载` | `mount | grep 3fs; df -h` | 挂载点可读写 |

## 日常运维

### 日常巡检

1. Pod、FDB、mgmtd/meta/storage 健康；
2. SSD 寿命、容量水位、IO 错误与 SMART；
3. chain/target 状态与副本一致性；
4. 客户端挂载与读写延迟；
5. 配置漂移与镜像版本一致性。
### 升级

按 `upgrade-runbook.md`：

1. 跑 `upgrade-preflight.sh` 与 `check-config-drift.py`；
2. 记录基线（版本、镜像 digest、验收结果）；
3. 分批升级 mgmtd → meta → storage → fuse；
4. 每批后跑验收与读写冒烟；
5. 达到中止判据立即回滚。
### storage 节点替换

1. 标记节点 drain，停止新写入；
2. 等待 chain 副本重建完成；
3. 替换硬件/重装系统，加入集群；
4. 重新注册 storage，确认 target 健康；
5. 解除 drain，做读写验收。
### 监控

- `deploy/opic-k8s/monitoring/` 提供 Grafana 与 kube-prometheus-stack values；
- 采集 mgmtd/meta/storage/FDB/SSD 指标；
- 关注：chain 降级、target 离线、FDB 延迟、SSD 寿命、网络丢包。

## 故障速查

| 现象 | 可能原因 | 处置 |
|---|---|---|
| mgmtd 启动报 invalid address | 未应用 DNS 补丁或地址不是数字 IP | 应用 `patches/`，使用 `RDMA://<service>:port` |
| mgmtd Pod 换 IP 后客户端失联 | DNS 缓存未刷新 | 确认第二个 DNS 补丁生效，重启客户端 |
| meta 起不来 | FDB 不可用或 schema 未初始化 | 先验证 FDB status 与 init-job |
| storage 注册失败 | 节点 SSD/目录/权限或 RDMA 不通 | 检查挂载、权限与 `ibv_devinfo` |
| FUSE 挂载卡住 | 路由未就绪或客户端版本不匹配 | 查 admin_cli 路由；对齐客户端版本 |
| 性能远低于预期 | RDMA 未启用、大页/亲和未配置、SSD 瓶颈 | 按基线逐项核对；跑压测定位 |
| 升级后 chain 降级 | 副本未重建完成即继续 | 停止升级；等待重建或回滚 |
| 配置漂移 | 手工改过 ConfigMap/values | 用 chart/operator 恢复；记录变更 |

## 备份与恢复

- **元数据**：FDB 定期备份（`fdbbackup`），备份文件异地保存。
- **配置**：chart values、FDB CR、集群注册信息纳入 git/配置管理。
- **数据**：3FS 数据按副本策略提供冗余；重要数据集额外做快照/备份。
- **恢复演练**：每季度在隔离环境验证 FDB 恢复与集群重新注册。
