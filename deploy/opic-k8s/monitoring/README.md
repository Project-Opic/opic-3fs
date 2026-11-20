# OPIC 监控栈（kube-prometheus-stack + ClickHouse + Loki + 3fs-exporter）

> **状态**：全部组件已部署并验证（最后核对 2026-11-20）
> **命名空间**：`monitoring`（Prometheus/Grafana/Alertmanager/3fs-exporter）、`monitor`（ClickHouse/Loki/monitor-collector）
> **Helm release**：`kps`（`kube-prometheus-stack 66.0.0`，ns `monitoring`）
> **3FS release**：`3fs`（ns `3fs`，线上权威 chart `/opt/opic/3fs/chart`）

## 一、访问入口（`*.opic-dev.ccoe.vip`）

### 域名总表

| 域名 | 服务 | 认证 | 说明 |
|---|---|---|---|
| `grafana.opic-dev.ccoe.vip` | Grafana 11.3.0 | 自带登录页 `admin` / `opic-monitoring` | 看板/日志查询主入口 |
| `prometheus.opic-dev.ccoe.vip` | Prometheus | Basic Auth `opic` / `opic-monitoring` | 根路径 302 → `/graph` |
| `alertmanager.opic-dev.ccoe.vip` | Alertmanager 0.27 | Basic Auth | 告警静默/查看 |
| `clickhouse.opic-dev.ccoe.vip` | ClickHouse HTTP 8123 | Basic Auth | `/ping` → `Ok.` |
| `loki.opic-dev.ccoe.vip` | Loki 3.4.2 | Basic Auth | `/` → 302 `/ready`（无 Web UI） |
| `3fs-exporter.opic-dev.ccoe.vip` | 3fs-exporter `:9230` | Basic Auth | `/` 落地页（节点数/target 健康/采集状态）、`/healthz`、`/metrics` |

Basic Auth 账号：**`opic` / `opic-monitoring`**（secret `ingress-basic-auth`，ns `monitoring` 与 `monitor` 各一份）。

### 入口链路（三节点，缺一不可）

```
浏览器 http://<host>  (DNS 轮询 157/158/159, :80)
  → Harbor nginx（三台的 80 都是它，不是 traefik！）
     · 6 个监控域名 → 301 https://<host>/
     · 其它 host   → 308 https://<host>:18700（Harbor 原行为，未改）
  → https://<host> (:443)
  → traefik（三台各一份 file provider 路由）
  → 集群 ingress-nginx NodePort 10.0.0.61|.60|.59:30268（passHostHeader）
  → 集群 Ingress（按 Host 路由）→ Service
```

- 配置归档：`traefik/opic-monitoring.yml`（443 路由 + Loki 根 302）、`harbor-entry/opic-monitoring.server.conf`（80 分派）
- **必须三台都放**（157/158/159）。只配一台会出现"有时正常、有时跳 Harbor"——DNS 是轮询的
- TLS：traefik 通配证书由内部 CA「OPIC Platform CA」签发，SAN 含 `*.opic-dev.ccoe.vip` + 三台 IP；未信任该 CA 时浏览器告警，导入 `traefik/ca.crt` 可消除

## 二、组件

| 组件 | 镜像 | 说明 |
|---|---|---|
| Prometheus | `prometheus:v2.55.0` | 指标存储，retention 7d |
| Prometheus Operator | `prometheus-operator:v0.78.1` | 调谐 ServiceMonitor / PrometheusRule |
| Alertmanager | `alertmanager:v0.27.0` | 2 副本 STS；`null` receiver 吞 Watchdog 心跳 |
| Grafana | `grafana/grafana 11.3.0` | **STS `kps-grafana-0` + PVC 20Gi（local-path）**，插件 `grafana-clickhouse-datasource v4.23.5` |
| kube-state-metrics | `kube-state-metrics:v2.13.0` | 集群对象状态 |
| node-exporter | `node-exporter:v1.8.2` | **端口 19100**（master-01 已有 9100） |
| 3fs-exporter | `registry.opic-dev.ccoe.vip:18700/opic/3fs-exporter:v0.1.6` | 查 CH 转 Prometheus 指标，ns `monitoring` |
| ClickHouse | `clickhouse:24.8` | ns `monitor`，PVC 20Gi，`default` / `3fs-monitor` |
| monitor-collector | `3fs-monitor-collector:oe-487d710` | 3FS reporter 汇聚，固定 ClusterIP `10.96.228.96:10000` |
| Loki | `loki:3.4.2` | ns `monitor`，单副本 STS，fs/tsdb，14d，PVC 30Gi |
| promtail | `promtail:3.4.2` | DaemonSet 三节点，采集 `/var/log/pods` |

## 三、3FS 应用指标

链路：**3FS 组件(reporter) → monitor_collector(:10000) → ClickHouse(:9000) → 3fs-exporter(:9230) → Prometheus → 告警/看板**

### chart 开关（线上 `/opt/opic/3fs/chart`）

```yaml
monitor:
  enabled: true                             # 组件 reporter: log → monitor_collector
  collectorAddress: "10.96.228.96:10000"    # 必须 IP:port（3FS Address 不解析 DNS）
```

```bash
cd /opt/opic/3fs/chart && grep imageTag values.yaml   # 先确认不是模板值 src-ab363af
helm upgrade 3fs . -n 3fs --set monitor.enabled=true --server-side=false --timeout 10m
kubectl -n 3fs rollout restart sts/mgmtd-3fs meta-3fs storage-3fs
kubectl -n 3fs rollout restart ds/fuse-3fs
# 生效判据（mgmtd config 里必须是 monitor_collector）
kubectl -n 3fs exec mgmtd-3fs-1 -- grep -E "type =|remote_ip" /etc/mgmtd/mgmtd_main.toml
```

> ⚠️ 线上 chart 模板必须含 `monitor.enabled` 渲染。仓库改了模板要先 `scp` 同步到 `/opt/opic/3fs/chart/templates/`，否则 `--set` 静默无效、组件 reporter 停在 `log`、CH 断流（踩坑见 handbook 缺口 7/8）。

### 指标（`opic_3fs_*`）

| 指标 | 含义 |
|---|---|
| `opic_3fs_nodes_up` | 在线 storage 节点数（期望 3） |
| `opic_3fs_targets_healthy{node}` | 各节点 SERVING+UPTODATE target 数（期望 64） |
| `opic_3fs_disk_usage_ratio{node}` | 数据盘使用率 0..1 |
| `opic_3fs_exporter_last_error` | exporter 最近一次 CH 查询错误计数（期望 0） |

### 告警规则（`3fs-field.rules`，4 条）

| 告警 | 条件 | 级别 |
|---|---|---|
| `3FSStorageDown` | `opic_3fs_nodes_up < 3` 持续 2m | critical |
| `3FSDiskWatermark` | `opic_3fs_disk_usage_ratio > 0.85` 持续 10m | warning |
| `3FSDiskCritical` | `opic_3fs_disk_usage_ratio > 0.95` 持续 5m | critical |
| `3FSTargetsDegraded` | `opic_3fs_targets_healthy < 64` 持续 5m | warning |

## 四、Grafana

### 持久化

STS + local-path PVC：`kubectl -n monitoring get sts kps-grafana`、`get pvc storage-kps-grafana-0`（20Gi Bound）。
看板/数据源/用户都落在 PVC，helm reinstall 不丢。

### 数据源

| 名称 | 类型 | 备注 |
|---|---|---|
| `Prometheus` | prometheus（默认） | 集群内 svc |
| `ClickHouse-3FS` | grafana-clickhouse-datasource v4.23.5 | 经 `GF_INSTALL_PLUGINS` + 代理 env 安装；health=OK |
| `Loki` | loki | `http://loki.monitor.svc.cluster.local:3100` |

### 看板 `OPIC 3FS 集群总览`（uid `opic-3fs-overview`）

10 个面板：节点在线数、target 健康数/占比、数据盘使用率、MgmtdService op.total、meta_client p99（ClickHouse），
以及 Loki 日志行：**日志速率（按 pod）**、**3FS 错误日志**、**监控组件错误日志**。

仓库导出：`dashboards/opic-3fs-overview.json`（导入时按需改 uid）。

```bash
# 导入/更新
curl -sk -u admin:opic-monitoring -X POST https://grafana.opic-dev.ccoe.vip/api/dashboards/db \
  -H 'Content-Type: application/json' \
  -d "{\"dashboard\": $(cat dashboards/opic-3fs-overview.json), \"overwrite\": true}"
```

## 五、Loki 日志

- Loki：fs/tsdb 单副本 STS，retention 14d，PVC 30Gi（local-path），`loki.yaml`
- promtail：DaemonSet 三节点，`runAsUser: 0`，glob `**/*/*.log`，从路径 `regex(source=filename)` 提 namespace/pod
- 已验证可查 namespace：`3fs`、`monitor`、`monitoring`、`kube-system`、`ingress-nginx`

```logql
{namespace="3fs"} |~ "(?i)error|fail|panic|fatal"
sum by (pod) (count_over_time({namespace="3fs"}[1m]))
```

> 改 promtail ConfigMap 不会自动滚动 DS，需 `kubectl -n monitor rollout restart ds promtail`。

## 六、告警通知（待凭据）

Alertmanager 路由结构已就绪：`group_by: [namespace, alertname]`，`null` receiver 吞 Watchdog 心跳，
`config.receivers` 里预留了钉钉/邮件模板。**只差凭据**：

| 渠道 | 需要提供 |
|---|---|
| 钉钉 | 群机器人 webhook + 加签 secret |
| Slack | Incoming webhook URL + channel |
| 邮件 | SMTP 地址/端口/账号授权码 + 收件人 |

拿到后写入 `/tmp/kps/kube-prometheus-stack/cluster-mon-values.yaml` 的 `alertmanager.config`，
`helm upgrade kps ... --server-side=false`，并用 `amtool` 或临时把 `group_wait` 调小触发测试告警验证送达。

## 七、部署 / 排障要点

1. **镜像源**：`quay.io` 直连可达；`registry.k8s.io` 偶发抖断重试即可；`docker.io` 走节点 containerd `hosts.toml` 的镜像站。157 的 docker 不能直拉大镜像 → chart 在有网机器 `helm pull` 后 scp。
2. **admission webhook** 不能关（operator deployment 挂 `tls-secret`）。
3. **node-exporter 端口 19100**（避开宿主机已有 9100）。
4. **helm 不加 `--wait`**（8m 超时会取消，后台仍在继续）。
5. **SSA 冲突**：对 `kps` 和 `3fs` 都要 `--server-side=false`（admin-cli 裸 Pod）。
6. **ClickHouse 默认用户**：不设 `CLICKHOUSE_PASSWORD` 时只允许 localhost → 必须设。
7. **3FS Address 只认 IPv4:port**：monitor-collector 用固定 ClusterIP。
8. **ServiceMonitor 必须在 `monitoring` ns** 才能被 k8s SD 发现（3fs-exporter 部署在 monitoring）。
9. **Prometheus 指标名不能数字开头** → 统一 `opic_3fs_*`；不要输出裸秒级 timestamp（会被当 ms 丢弃）。
10. **Alertmanager 必须有 `null` receiver** 吞 Watchdog，否则 STS 永不创建。
11. 域名排障先分清 **80（Harbor nginx）** 与 **443（traefik）**，见 `harbor-entry/README.md`。

## 八、验证命令（全量）

```bash
A="opic:opic-monitoring"
# 域名（真实 DNS）
curl -skL --location-trusted -u $A -o /dev/null -w '%{http_code} %{url_effective}\n' \
  http://prometheus.opic-dev.ccoe.vip/            # 200 .../graph
# 指标
curl -sk -u $A https://3fs-exporter.opic-dev.ccoe.vip/ | head -20          # 落地页（200 text/html）
curl -sk -u $A https://3fs-exporter.opic-dev.ccoe.vip/healthz             # ok / degraded
curl -sk -u $A https://3fs-exporter.opic-dev.ccoe.vip/metrics | grep -E '^opic_3fs_(nodes_up|exporter_last_error)'
# 告警状态
curl -sk -u $A https://prometheus.opic-dev.ccoe.vip/api/v1/rules \
  | python3 -c 'import json,sys;[print(r["name"],r["state"]) for g in json.load(sys.stdin)["data"]["groups"] if "3fs" in g["name"] for r in g["rules"]]'
# ClickHouse 流入
kubectl -n monitor exec clickhouse-0 -- clickhouse-client -h 127.0.0.1 -u default --password 3fs-monitor \
  --query "SELECT max(TIMESTAMP), count() FROM 3fs.counters WHERE TIMESTAMP > now()-120"
# 3FS 本体
kubectl -n 3fs get tfsc 3fs -o wide     # Ready 96/48
```
