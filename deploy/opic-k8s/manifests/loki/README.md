# Loki 日志采集（3FS/全集群容器日志）

> **状态**：已部署（2026-11-19，ns `monitor`）
> 链路：容器日志 `/var/log/pods` → promtail(DaemonSet) → Loki(fs+tsdb, 14d 保留) → Grafana 数据源 `Loki`

## 组件

| 组件 | 镜像 | 说明 |
|---|---|---|
| Loki | `opic/loki:3.4.2`（1panel.live 中转） | 单实例 StatefulSet，local-path PVC 30Gi，schema v13/tsdb |
| Promtail | `opic/promtail:3.4.2` | DaemonSet 三节点，`runAsUser: 0`（读 /var/log/pods） |

## 验证（2026-11-19 实测）

```bash
# Loki 端
kubectl -n monitor exec loki-0 -- wget -qO- 'http://127.0.0.1:3100/loki/api/v1/labels'
# 3FS 日志（namespace 标签由 filename regex 提取）
kubectl -n monitor exec loki-0 -- wget -qO- \
  'http://127.0.0.1:3100/loki/api/v1/query_range?query=%7Bnamespace%3D%223fs%22%7D&limit=3'
# Grafana 数据源 Loki health=OK
```

## 踩坑

1. **DaemonSet pod `env` 必须在 container 级**（`spec.template.spec.env` 非法）；
2. **glob `*/*/*/*.log` 匹配不到**（file target watcher 限制）→ 用 `**/*/*.log`；
3. **宿主机已有 9100 node_exporter** 不影响 promtail（端口 9080）；
4. `/var/log/pods` 目录 `750 root:root` → promtail 需 `runAsUser: 0`；
5. **pipeline `match.selector` 的引号会被 YAML 多层转义吃掉** → ConfigMap 里必须保留 `'{job="varlogs"}'`；
6. 日志行非 CRI 前缀 → namespace/pod 用 `regex(source=filename)` 从路径提取；
7. ConfigMap 更新不触发 DS 滚动 → 需 `kubectl -n monitor rollout restart ds promtail`。

## Grafana

数据源 `Loki`（http://loki.monitor.svc.cluster.local:3100）已建，health=OK。
常用查询：`{namespace="3fs"} |= "ERROR"`、`{namespace="3fs", pod=~"storage-3fs-.*"}`
