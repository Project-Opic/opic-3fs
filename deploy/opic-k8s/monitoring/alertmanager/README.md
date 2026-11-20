# Alertmanager 告警通知（批 2）

状态：**配置骨架就绪，等凭据**。当前线上 `default` receiver 不发送（告警可在
`alertmanager.opic-dev.ccoe.vip` 查看，不会丢），Watchdog 心跳由 `null` receiver 吞掉。

## 三个渠道怎么选

| 渠道 | 需要什么 | 是否需要额外组件 | 原生支持 |
|---|---|---|---|
| **钉钉** | 群机器人 webhook 的 `access_token` + 加签 `secret` | ✅ 需 `prometheus-webhook-dingtalk` 桥（`dingtalk-bridge.yaml`） | ❌ |
| **Slack** | Incoming webhook URL + channel | ❌ | ✅ `slack_configs` |
| **邮件** | SMTP 地址/端口 + 账号授权码 + 收件人 | ❌ | ✅ `email_configs` |

> 钉钉为什么必须加桥：Alertmanager 发的是自己的 JSON 结构，钉钉要 `{msgtype,text}`；
> 且"加签"模式要在 URL 上带 `timestamp` + `HMAC-SHA256(secret, timestamp+"\n"+secret)`，
> Alertmanager 的 `webhook_configs` 做不到。

## 启用步骤（最省事的路径：Slack 或邮件）

### A. Slack（2 分钟）

1. 编辑 `notify-values.snippet.yaml`：取消 `slack_configs` 注释，填 `api_url` / `channel`，
   把 `route.receiver` 与两条子路由的 receiver 改成 `slack`。
2. 下发：
   ```bash
   scp notify-values.snippet.yaml root@10.26.8.157:/tmp/kps/kube-prometheus-stack/
   # 把 snippet 内容替换到 cluster-mon-values.yaml 的 alertmanager.config
   ssh root@10.26.8.157 'cd /tmp/kps/kube-prometheus-stack && \
     helm upgrade kps ./kube-prometheus-stack-66.0.0.tgz -n monitoring \
       -f cluster-mon-values.yaml --server-side=false --timeout 10m'
   ```

### B. 邮件（2 分钟）

同上，取消 `email_configs` 与 `global.smtp_*` 注释，填 SMTP 信息，receiver 改成 `mail`。
465 端口用 `smtp_require_tls: true`；25 端口内网中继可设 `false`。

### C. 钉钉（约 10 分钟，含镜像）

1. 拉镜像并预热三节点（157 走代理）：
   ```bash
   export https_proxy=http://10.26.8.196:13228 http_proxy=http://10.26.8.196:13228
   docker pull docker.1panel.live/timonwong/prometheus-webhook-dingtalk:v2.1.0
   docker tag docker.1panel.live/timonwong/prometheus-webhook-dingtalk:v2.1.0 \
     registry.opic-dev.ccoe.vip:18700/opic/prometheus-webhook-dingtalk:v2.1.0
   docker push registry.opic-dev.ccoe.vip:18700/opic/prometheus-webhook-dingtalk:v2.1.0
   ```
2. 编辑 `dingtalk-bridge.yaml` 填 `<TOKEN>` / `<SEC...>`，`kubectl apply -f`。
3. 用 `notify-values.snippet.yaml` 的钉钉版本（receiver 已是 `dingtalk-critical` / `dingtalk-warning`），
   `helm upgrade kps` 下发。
4. 自测：`kubectl -n monitoring port-forward svc/dingtalk-webhook 8060:8060`，
   然后 `curl -XPOST localhost:8060/dingtalk/ops/send -d '{"alerts":[{"status":"firing","labels":{"alertname":"Test"},"annotations":{"summary":"hello"}}]}'`。

## 验证送达的可靠办法（不需要真故障）

临时造一条测试告警（PrometheusRule 里加 `vector(1)` 表达式，`for: 10s`），
把 `group_wait` 临时调成 `10s`，看渠道收到后删掉规则、恢复 `group_wait`。
或者用 `amtool alert add` 直接向 Alertmanager 注入：

```bash
kubectl -n monitoring exec -it deploy/kps-kube-prometheus-stack-alertmanager -- \
  amtool alert add alertname=Test severity=critical namespace=3fs \
    --alertmanager.url=http://localhost:9093
```

## 当前线上配置（只保留 Watchdog 吞掉）

```yaml
receivers:
- name: default
- name: "null"
route:
  group_by: [namespace, alertname]
  receiver: default
  routes:
  - matchers: [alertname = "Watchdog"]
    receiver: "null"
```

改完务必确认 STS 滚动成功：`kubectl -n monitoring get sts kps-kube-prometheus-stack-alertmanager`（2/2），
`kubectl -n monitoring get pods -l alertmanager=kps-kube-prometheus-stack-alertmanager`。
receiver 配置写错（引用不存在的 receiver）会导致 **Alertmanager Pod 直接起不来**，回滚用 `helm rollback kps`。
