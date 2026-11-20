# 157 入口 traefik 路由（*.opic-dev.ccoe.vip → 集群 ingress-nginx）

## 拓扑

浏览器默认先用 **http(80)** 打开域名，因此有两条入口，缺一不可：

```
① 浏览器 http://<svc>.opic-dev.ccoe.vip (DNS → 10.26.8.157, :80)
  → 157:80 = Harbor nginx 容器（不是 traefik！）
  → 见 ../harbor-entry/：6 个监控域名 301 → https://<host>/
  → 回到下面的 ②

② 浏览器 https://<svc>.opic-dev.ccoe.vip (:443)
  → 157 traefik（通配证书 *.opic-dev.ccoe.vip）
  → file provider 动态路由（本目录 opic-monitoring.yml）
  → 集群 ingress-nginx NodePort (10.0.0.61|.60|.59:30268)
  → 集群 Ingress（按 Host 路由）→ svc
```

> ⚠️ 只配 ② 不够：157 的 80 端口是 Harbor nginx，未加 ① 时浏览器
> （默认 http）会 308 到 `https://<host>:18700`，表现为"全部跳 Harbor / 404"。
> 详见 `../harbor-entry/README.md`。

## 为什么整域名入口在 157

`*.opic-dev.ccoe.vip` 由 DNS **轮询解析到 10.26.8.157 / .158 / .159**（Harbor HA 三节点，
每台都跑着 traefik:443 + Harbor nginx:80）。

> ⚠️ **三台都要放本路由文件**。只配一台时，DNS 轮询会让一部分请求落到没配的节点，
> 表现为"有时正常、有时跳 Harbor"。
集群节点 IP（10.0.0.x）仅内网可达，301/30268 是 ingress-nginx NodePort（80 映射 30268）。
域名 → 157:443 → traefik → node:30268 才是浏览器可达路径。

## 路由文件

- 位置：`/etc/traefik/dynamic/opic-monitoring.yml`（traefik file provider watch 热加载）
- 本目录为归档副本（改后同步 **157 / 158 / 159**）
- 另含 `m-loki-root` 路由 + `loki-root-to-ready` 中间件：Loki 无 Web UI，
  把 `https://loki.../` 302 到 `/ready`，避免根路径 404 被误判为故障
- 后端 6 域名 → 同一 `mn-ingress` 服务（3 节点轮询）+ healthCheck /healthz（ingress-nginx 探活）
- **passHostHeader: true** 关键：集群 ingress 按 Host 路由，必须保留原始 Host

## TLS 证书

`/etc/traefik/tls/tls.pem` 的签发者是**内部 CA**「OPIC Platform CA (opic-dev.ccoe.vip)」，
SAN 覆盖 `*.opic-dev.ccoe.vip` + 157/158/159 三个 IP，有效期到 2036-11-12。
浏览器只有在信任该 CA 时才不告警（Harbor 用的是同一套 CA）。
未信任时提示 `unable to get local issuer certificate`，点"继续访问"即可；
或导入本目录的 `ca.crt`（从 157 `/etc/traefik/tls/ca.crt` 取回）：

- macOS：`sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`
- Windows：双击 → 安装证书 → 受信任的根证书颁发机构

## 认证（集群 ingress 层）

- prometheus/alertmanager/clickhouse/loki/3fs-exporter：Basic Auth `opic`/`opic-monitoring`
- grafana：自带登录页（admin/opic-monitoring）
- 无认证访问 prometheus → 401（已验）

## 验证（实测 2026-11-19）

```bash
curl -k -u opic:opic-monitoring --resolve prometheus.opic-dev.ccoe.vip:443:127.0.0.1 \
  https://prometheus.opic-dev.ccoe.vip/-/ready          # HTTP 200
curl -k --resolve grafana.opic-dev.ccoe.vip:443:127.0.0.1 \
  https://grafana.opic-dev.ccoe.vip/api/health           # grafana json
# 6 域名 + registry(Harbor) 全部验证通过；prometheus 无认证 401
```
