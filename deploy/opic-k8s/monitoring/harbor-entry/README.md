# 157 :80 入口（Harbor nginx）监控域名分派

## 为什么需要改 Harbor 的 nginx

`*.opic-dev.ccoe.vip` 统一解析到 **10.26.8.157**，浏览器默认用 **http(80)** 打开域名。
而 157 的 80 端口不是 traefik，是 **Harbor 自带的 nginx 容器**
（`docker: 0.0.0.0:80 -> 8080`，18700 -> 8443）。

Harbor 的 8080 server 块是无条件的：

```nginx
server {
    listen 8080;
    return 308 https://$host:18700$request_uri;
}
```

于是任何域名走 80 都会被丢到 **Harbor 的 18700**：`alertmanager/loki` 打开是 Harbor 页面，
`grafana/prometheus/3fs-exporter` 是 Harbor 的 404 —— 这就是"全部跳 Harbor / 报 404"的真正原因。
（443 侧 traefik 一直是好的，所以用 `curl https://host` 验证总是通过，掩盖了 80 端口的问题。）

## 做法（不改 Harbor 主配置、不改端口映射）

Harbor 的 `nginx.conf` 在 http 块第 42 行已有：

```nginx
include /etc/nginx/conf.d/*.server.conf;
```

该 include **位于** Harbor 自己 `listen 8080` 块（第 145 行）**之前**，所以新文件里的
server 块会成为 :8080 的**默认 server**。为了不改变 Harbor 对其它域名的既有行为，
本文件内用 `map` 复刻了 Harbor 原来的回退：

| Host | 80 端口行为 |
|---|---|
| 6 个监控域名 | `301 https://$host/` → traefik :443（通配证书）→ 集群 ingress-nginx |
| 其它（registry / 未知域名 / IP） | `308 https://$host:18700$request_uri`（**与改动前完全一致**） |

## 落地位置（bind mount，容器重建不丢）

- 宿主：`/opt/opic/ha-stack/harbor-installer/harbor/common/config/nginx/conf.d/opic-monitoring.server.conf`
- 容器内：`/etc/nginx/conf.d/opic-monitoring.server.conf`（宿主目录 → `/etc/nginx` 为 bind mount）
- 本目录为该文件的归档副本

## 应用 / 回滚

```bash
D=/opt/opic/ha-stack/harbor-installer/harbor/common/config/nginx/conf.d
# 应用
scp opic-monitoring.server.conf root@10.26.8.157:$D/
ssh root@10.26.8.157 'docker exec nginx nginx -t && docker exec nginx nginx -s reload'
# 回滚
ssh root@10.26.8.157 "rm $D/opic-monitoring.server.conf && docker exec nginx nginx -s reload"
```

`nginx -t` 会有 `conflicting server name "" on 0.0.0.0:8080, ignored` 的 warning：
Harbor 自己的 8080 块与我们的 default 块 server_name 都是空串，后者被忽略——**属预期**，
Harbor 的回退语义已由 `map` 的 `default` 分支保留。

## 验证（2026-11-20 实测）

```bash
# 80 端口分派
curl -sI -H 'Host: grafana.opic-dev.ccoe.vip'    http://10.26.8.157/   # 301 -> https://grafana.../
curl -sI -H 'Host: registry.opic-dev.ccoe.vip'   http://10.26.8.157/   # 308 -> https://registry...:18700/
curl -sI -H 'Host: 10.26.8.157'                  http://10.26.8.157/   # 308 -> https://10.26.8.157:18700/

# 完整浏览器链路（80 → 301 → 443 → traefik → ingress）
curl -sL --location-trusted -k -u opic:opic-monitoring \
  --resolve prometheus.opic-dev.ccoe.vip:80:127.0.0.1 \
  --resolve prometheus.opic-dev.ccoe.vip:443:127.0.0.1 \
  -o /dev/null -w '%{http_code} %{url_effective}\n' http://prometheus.opic-dev.ccoe.vip/
# 200 https://prometheus.opic-dev.ccoe.vip/graph
```

实测结果：grafana `200 /login`、prometheus `200 /graph`、alertmanager `200`、
clickhouse `200 Ok.`、3fs-exporter `/metrics` `200`（`opic_3fs_nodes_up 3`）、
loki `/ready` `ready`；Harbor `/v2/` 401 挑战、`systeminfo` 200，未受影响。

## 注意

- **Loki / 3fs-exporter 根路径是 404/空，属正常**：它们是 API 端点。
  Loki 看日志请走 Grafana（数据源 `Loki`），或访问 `/ready`、`/loki/api/v1/*`；
  exporter 请访问 `/metrics`。
- 不要用 `https://<域名>:18700` 访问监控服务——18700 是 Harbor 的 HTTPS 端口。
- 常规访问请用 `https://<域名>`（443，traefik，通配证书），或 `http://<域名>`（80，本条规则会 301 过去）。
