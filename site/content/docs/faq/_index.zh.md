---
title: FAQ
linkTitle: FAQ
weight: 9
description: >-
  常见问题与实战踩坑速查。
---

### 为什么必须用 openEuler + clang 17？

生产镜像与构建基线固定在该组合，保证 ABI、依赖与运行行为一致；换工具链需要重新验证全部二进制与补丁。

### 可以直接用上游 3FS 镜像吗？

不建议。OPIC 镜像包含 K8s DNS 补丁与 openEuler 构建适配；上游镜像在 headless Service 场景可能因地址解析失败而启动不了。

### FDB 可以和应用部署在同一批节点吗？

可以但不推荐。FDB 对延迟敏感，应与 storage 的高 IO 负载隔离故障域；至少保证资源与磁盘独立。

### 升级时可以先升 storage 吗？

按 runbook 顺序：mgmtd → meta → storage → fuse。每批验收通过后再继续；出现 chain 降级立即中止。

### KV-Cache 一定要单副本吗？

不是。RF=1 只适合可重建的缓存数据，且需评估故障域；整体降级会牺牲可靠性。推荐冷热分层，而不是全局 RF=1。

### 为什么 mgmtd 地址要用 Service 名？

Pod IP 会变化；headless Service 名提供稳定 DNS。上游只接受数字 IP，因此需要 `net::NamedAddress` 补丁。

### 压测数字可以直接用于容量规划吗？

不能直接外推。性能依赖 SSD、RDMA、内核、客户端并发与数据分布；必须在目标环境用同一套脚本复测。

### 如何同步上游？

按 `upstream-sync.md`：体检脚本 → rebase → 重放两个 DNS 补丁 → 重编 → 回归 → 打 tag；冲突重点在 mgmtd 网络与构建文件。
