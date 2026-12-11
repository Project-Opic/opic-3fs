---
title: 生命周期与 KV-Cache
linkTitle: 生命周期
weight: 8
description: 部署、升级、节点替换、验收门禁，以及 3FS 承载 KV-Cache 的结论。
---

## 生命周期总览

```text
规划 → 节点前置 → FDB → 3FS chart → 验收 → 挂载灰度 → 稳态运维
                                                    ├─ 升级（分批）
                                                    ├─ 节点替换
                                                    └─ 扩容/缩容
```

每个阶段都有门禁：

| 阶段 | 门禁 | 资产 |
|---|---|---|
| 部署前 | OS/RDMA/SSD/FDB 检查 | `upgrade-preflight.sh`、节点检查表 |
| 部署后 | 集群/挂载/读写 | `acceptance.sh` |
| 升级前 | 配置漂移、基线记录 | `check-config-drift.py` |
| 升级中 | 每批验收、chain 健康 | `upgrade-3fs-images.sh`、operator |
| 升级后 | 回归、监控观察 | 验收报告、Grafana |

## 升级窗口

1. **T-7d**：冻结变更，跑基线，确认回滚包。
2. **T-1d**：通知业务，停止扩缩容与节点替换。
3. **T0**：按 mgmtd → meta → storage → fuse 分批升级；每批跑验收。
4. **T+1h**：观察 chain、FDB、SSD、客户端延迟。
5. **T+1d**：关闭窗口，更新版本台账。

中止判据：chain 降级未恢复、FDB 不可用、客户端挂载失败率上升、关键业务报错。
任一命中立即停止并回滚，不继续"再看看"。

## storage 节点替换

- 先 drain，等待副本重建；
- 更换硬件/重装系统，保持内核与驱动版本一致；
- 重新加入集群，确认 target 健康；
- 做局部读写验收，再解除 drain。

## KV-Cache 验证结论

3FS 可以作为 KVCache 的共享存储层，但有三个硬约束：

1. **USRBIO 是唯一高性能接入方式**：FUSE 路径不满足 KVCache 的延迟/吞吐要求；
2. **page 尺寸单位要修正**：验证中发现单位换算问题，接入方必须按字节语义配置；
3. **单副本只适合可重建数据**：RF=1 节省约 1.5 TiB，但故障域变大；
   推荐**冷热分层**（热层 RF=2、冷层 RF=1 新建 chainTable），而不是整体降级。

### 实测基线（摘要）

| 项 | 结果 |
|---|---|
| 读吞吐峰值 | 约 40 GiB/s（KVCache 客户端，1×400Gbps NIC/节点） |
| 验证案例 | 24 个，覆盖 T0~T4 分层矩阵 |
| 压测脚本 | `3fs-bench-*`、`kvcache-3fs-*` |
| 数据源 | `docs/opic-k8s/deliverable/measurements.json` |

> 数字来自特定环境，容量规划必须在目标环境复测。完整报告见
> `docs/opic-k8s/kvcache-3fs-validation-report.md`。

## 相关文档

- 全生命周期手册：`docs/opic-k8s/3fs-lifecycle-handbook.md`
- 部署指南：`docs/opic-k8s/3fs-deployment-guide.md`
- 升级 runbook：`docs/opic-k8s/upgrade-runbook.md`
- 上游同步：`docs/opic-k8s/upstream-sync.md`
- RF=1 评估：`docs/opic-k8s/rf1-assessment.md`
- 分层方案：`docs/opic-k8s/tiering-plan.md`
