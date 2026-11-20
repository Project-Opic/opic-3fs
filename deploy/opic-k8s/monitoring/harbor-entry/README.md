# 157 :80 入口（Harbor nginx）监控域名分派

## 为什么需要改 Harbor 的 nginx

`*.opic-dev.ccoe.vip` 由 DNS **轮询解析到 157 / 158 / 159 三台**（Harbor HA 三节点），
浏览器默认用 **http(80)** 打开域名。而这三台的 80 端口都不是 traefik，是
**Harbor 自带的 nginx 容器**（`docker: 0.0.0.0:80 -> 8080`，18700 -> 8443）。

> ⚠️ **三台都要配**。只改 157 时，命中 158/159 的请求会照旧跳 Harbor，
> 表现为"有时正常、有时跳 Harbor"（DNS 轮询）。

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

## 18700（Harbor HTTPS）上的兜底：为什么"修好了还跳 Harbor"

浏览器会**长期缓存 308 永久重定向**。修复前 Harbor 对 80 的回答是
`308 https://$host:18700`，一旦被缓存，之后无论服务端 80 怎么改，
浏览器都直接去 `https://<host>:18700`（Harbor 8443，用的也是通配证书，所以**没有任何告警**）——
表现就是"这几个域名怎么还是跳 Harbor"。

兜底做法：在 Harbor 8443 上同样把这 6 个域名 301 回 `https://$host`（443），
这样即使客户端缓存的是旧 308，落到 18700 也会被纠正。

实现要点（⚠️ 必须配合，否则会改坏 Harbor 默认行为）：

- `conf.d/*.server.conf` 被 include 在 Harbor 自己的 `listen 8443 ssl` **之前**，
  所以新增的 8443 块会成为 8443 的默认 server；
- 因此要把 Harbor 自己的块改成 `listen 8443 ssl default_server;`（**一个词**），
  才能让 registry 域名 / 用 IP 访问 Harbor 仍走 Harbor。
  该改动由 `apply.sh` 自动完成（幂等，已存在则跳过）；
- 新块复用 Harbor 通配证书 `/etc/cert/server.crt|key`，并下发 HSTS。

> Harbor 升级/重装可能重写 `nginx.conf`（丢掉 `default_server`）。升级后重跑
> `./apply.sh` 即可恢复；`conf.d/` 下的文件本身不会丢。

验证：

```bash
for n in 157 158 159; do
  curl -sk -o /dev/null -w "$n loki:18700 -> %{http_code} %{redirect_url}\n" \
    --resolve loki.opic-dev.ccoe.vip:18700:10.26.8.$n https://loki.opic-dev.ccoe.vip:18700/
  curl -sk -o /dev/null -w "$n registry:18700 -> %{http_code}\n" \
    --resolve registry.opic-dev.ccoe.vip:18700:10.26.8.$n https://registry.opic-dev.ccoe.vip:18700/
done
```

## 落地位置（bind mount，容器重建不丢）

三台节点路径相同：

- 宿主：`/opt/opic/ha-stack/harbor-installer/harbor/common/config/nginx/conf.d/opic-monitoring.server.conf`
- 容器内：`/etc/nginx/conf.d/opic-monitoring.server.conf`（宿主目录 → `/etc/nginx` 为 bind mount）
- 本目录为该文件的归档副本（**157 / 158 / 159 都要放**）

## 应用 / 回滚

推荐用脚本（自动备份 nginx.conf、打 `default_server`、热加载、逐台验证）：

```bash
./apply.sh            # 157 158 159 全量
./apply.sh 157        # 单台（不建议）
```

手工等价操作：

```bash
D=/opt/opic/ha-stack/harbor-installer/harbor/common/config/nginx/conf.d
for n in 157 158 159; do
  scp opic-monitoring.server.conf root@10.26.8.$n:$D/
  ssh root@10.26.8.$n 'docker exec nginx nginx -t && docker exec nginx nginx -s reload'
done
# 回滚（三台）：删文件 + 还原 nginx.conf（备份在 /opt/opic/backup/nginx.conf.*）
for n in 157 158 159; do
  ssh root@10.26.8.$n "rm $D/opic-monitoring.server.conf && docker exec nginx nginx -s reload"
done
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

实测结果（2026-11-20，三节点逐一 + 真实 DNS 轮询多轮）：
grafana `200 /login`、prometheus `200 /graph`、alertmanager `200`、clickhouse `200 Ok.`、
3fs-exporter `/metrics` `200`（`opic_3fs_nodes_up 3`）、loki `/` → `302 /ready` → `ready`；
Harbor `/v2/` 401 挑战、`systeminfo` 200，未受影响。

## 注意

- **3fs-exporter 根路径是 404，属正常**：它只有 `/metrics`（Prometheus 抓取端点）。
  Loki 根路径已在 traefik 层 302 到 `/ready`（见 `../traefik/`），
  看日志请走 Grafana（数据源 `Loki`），或访问 `/loki/api/v1/*`。
- 不要用 `https://<域名>:18700` 访问监控服务——18700 是 Harbor 的 HTTPS 端口。
- 常规访问请用 `https://<域名>`（443，traefik，通配证书），或 `http://<域名>`（80，本条规则会 301 过去）。
