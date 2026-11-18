# 集群整体监控（kube-prometheus-stack）

> **状态**：已部署（2026-11-18，ns `monitoring`，release `kps`，chart `kube-prometheus-stack 66.0.0`）
> **范围**：本轮只做 **K8s 集群整体监控**（API server / kubelet / controller-manager / scheduler / etcd / coredns / 节点 / kube-state-metrics / operator）。
> 3FS 应用层采集与日志（Loki）下一轮做。

## 组件

| 组件 | 镜像 | 说明 |
|---|---|---|
| Prometheus | `quay.io/prometheus/prometheus:v2.55.0` | 指标存储，retention 7d |
| Prometheus Operator | `quay.io/prometheus-operator/prometheus-operator:v0.78.1` | 调谐 ServiceMonitor/PrometheusRule |
| Alertmanager | `alertmanager:v0.27.0` | 告警（当前只有 default receiver，未接通知） |
| Grafana | `grafana/grafana`（7.85.0） | 看板，admin/opic-monitoring |
| kube-state-metrics | `registry.k8s.io/kube-state-metrics:v2.13.0` | 集群对象状态指标 |
| node-exporter | `quay.io/prometheus/node-exporter:v1.8.2` | 节点指标（**端口 19100**，避开宿主机已有 9100） |

## 关键决策（踩过的坑）

1. **镜像源**：
   - `registry.k8s.io` 在 157/节点不可达 → kube-state-metrics 用原镜像即可（节点 containerd 直连 quay 通，registry.k8s.io 偶发抖断后重试成功 9.5s）；
   - `quay.io` 直连可达（operator/node-exporter 用它）；
   - `docker.io` 的镜像走节点 containerd hosts.toml 的 5 个镜像站。
   - 157 的 docker CLI **不能**直拉外部大镜像（超时），所以 chart 由**本机（有网）下载打包后 scp** 到 157，离线 helm install。
2. **admission webhook**：`admissionWebhooks.enabled: true`（默认）。**不能**关，否则 operator deployment 挂载 `tls-secret` 卷失败 → certgen job 会生成该 secret。`tlsProxy.enabled: false`。
3. **node-exporter 端口**：master-01 宿主机已有一个 `node_exporter`（infra），占 9100。chart 默认 `hostNetwork: true` 会撞 9100 → 设 `service.port: 19100` + `service.targetPort: 19100`，Pod 与 Service 全线 19100。
4. **helm install 用 `--timeout 8m` 可能中途超时取消**（--wait 卡）——不加 `--wait`，helm 会后台继续，轮询 pods 即可。

## 部署

```bash
# 前提：monitoring ns、本地有 chart tarball（见下）
kubectl create ns monitoring
helm upgrade --install kps ./kube-prometheus-stack-66.0.0.tgz -n monitoring \
  -f kube-prometheus-stack-values.yaml
```

chart tarball 从有网机器获取：
```bash
helm pull kube-prometheus-stack --version 66.0.0 --repo https://prometheus-community.github.io/helm-charts
# 或 curl 直链 613KB(含依赖) → scp 到 157
```

## 访问

- Prometheus：`kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-prometheus 9090`
- Grafana：`kubectl -n monitoring port-forward svc/kps-grafana 3000` → admin / `opic-monitoring`
- Alertmanager：`kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-alertmanager 9093`

## 验证（2026-11-18 实测）

```bash
kubectl -n monitoring get pods        # 全 Running
kubectl -n monitoring get prometheus  # READY=1 RECONCILED=True
# targets：20 active / 20 up
kubectl -n monitoring exec prometheus-kps-...-0 -c prometheus -- \
  wget -qO- 'http://127.0.0.1:9090/api/v1/targets'
# 指标实测：
#   apiserver_request_total → 258 series
#   node_cpu_seconds_total → 96 series（3 节点）
#   etcd_server_has_leader / kubelet_running_pods 均正常
```

## 已知限制 / 下一轮

- [x] **3FS 应用指标（ClickHouse 栈，2026-11-18 已部署+验证）**：见下文；
- [ ] 告警通知：Alertmanager 只有 default receiver，未接 Slack/钉钉/邮件；
- [ ] Grafana 未持久化（reinstall 会丢看板）；
- [ ] Loki 日志采集未装（§8.4 手册提到）；
- [ ] 上游 3FS 官方监控栈的 Grafana 看板导入（ClickHouse datasource + counters/distributions 图表）。

## 3FS 应用指标（ClickHouse 栈）

3FS 官方监控链路：**组件(reporter) → monitor_collector(TCP:10000) → ClickHouse(9000)**。

### 组件（assets: `manifests/monitor/`）

| 组件 | 说明 |
|---|---|
| `clickhouse` StatefulSet | ClickHouse 24.8，ns `monitor`，local-path PVC 20Gi，密码 `3fs-monitor`（env `CLICKHOUSE_PASSWORD`） |
| `clickhouse-init-schema` Job | 幂等建 `3fs.counters` / `3fs.distributions` 表（ConfigMap `3fs-monitor-sql`） |
| `monitor-collector` Deployment | 3FS 自带 `monitor_collector_main` 镜像 `3fs-monitor-collector:oe-487d710`，reporter 指向 CH 9000 |
| `monitor-collector` Service | **固定 ClusterIP `10.96.228.96:10000`**（组件用 IP 而非 DNS，因 3FS Address 只解析 IP） |

### chart 开关

```yaml
# values.yaml
monitor:
  enabled: true                # 组件 reporter: log → monitor_collector
  collectorAddress: "10.96.228.96:10000"   # 必须 IP:port（3FS Address 不支持域名）
```

```bash
helm upgrade 3fs deploy/opic-k8s/chart -n 3fs \
  --set monitor.enabled=true \
  --set monitor.collectorAddress=10.96.228.96:10000 \
  --server-side=false          # 绕开 admin-cli 裸 Pod 的 SSA 冲突
kubectl -n 3fs rollout restart sts/mgmtd-3fs meta-3fs storage-3fs
kubectl -n 3fs rollout restart ds/fuse-3fs
```

### 验证（2026-11-18 实测）

```bash
CH="kubectl -n monitor exec clickhouse-0 -- clickhouse-client --host 127.0.0.1 --user default --password 3fs-monitor"
$CH --query "SELECT count() FROM 3fs.counters"        # 664 行（~90s 内）
$CH --query "SELECT count() FROM 3fs.distributions"   # 232 行
$CH --query "SELECT DISTINCT host FROM 3fs.counters"  # mgmtd×2/meta×3/storage×3/fuse×3 全上报
$CH --query "SELECT metricName,host,val FROM 3fs.counters ORDER BY TIMESTAMP DESC LIMIT 5"
```

### 踩坑（记录）

1. **reporter 是数组语义但单数写法**：config 段用 `[[common.monitor.reporters]] type='monitor_collector'` + `[common.monitor.reporters.monitor_collector] remote_ip=...`；
2. **3FS Address 只认 IPv4:port**：不能用 DNS 名，必须 `10.96.228.96:10000`（→ Service 固定 clusterIP）；
3. **ClickHouse 默认用户网络限制**：entrypoint 未设 `CLICKHOUSE_PASSWORD` 时 `default` 只允许 localhost → 必须设密码 env；
4. **helm SSA 冲突**：裸 Pod（admin-cli）被 kubectl 改过 → `--server-side=false`；
5. **改 config 不触发滚动**：helm upgrade 后需手动 `rollout restart` 让组件重读 reporter。
