#!/usr/bin/env bash
# 把 80 / 18700 的监控域名分派配置下发到 Harbor HA 三节点并热加载。
#
# 用法：./apply.sh            # 默认 157 158 159（全量，推荐）
#       ./apply.sh 157        # 只改一台（不建议：DNS 轮询会漏掉 2/3 流量）
#
# 幂等：可重复执行；已是目标状态则不会再改。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NODES=("$@")
[ ${#NODES[@]} -eq 0 ] && NODES=(157 158 159)
CONF_DIR=/opt/opic/ha-stack/harbor-installer/harbor/common/config/nginx

for n in "${NODES[@]}"; do
  echo "===== 10.26.8.$n ====="
  ssh -o BatchMode=yes root@10.26.8.$n "
    set -e
    mkdir -p /opt/opic/backup
    cp -a $CONF_DIR/nginx.conf /opt/opic/backup/nginx.conf.\$(date +%Y%m%d%H%M%S)
    # Harbor 自己的 8443 块必须显式 default_server，否则 conf.d 里更早被 include 的
    # 监控块会抢走默认 server，导致用 IP/未知域名访问 Harbor 时被 301 到 :443。
    if grep -q 'listen 8443 ssl default_server;' $CONF_DIR/nginx.conf; then
      echo '  nginx.conf: 8443 已是 default_server，跳过'
    else
      sed -i '0,/listen 8443 ssl;/s//listen 8443 ssl default_server;/' $CONF_DIR/nginx.conf
      echo '  nginx.conf: 8443 已标为 default_server'
    fi
  "
  scp -q -o BatchMode=yes "$HERE/opic-monitoring.server.conf" \
    root@10.26.8.$n:$CONF_DIR/conf.d/opic-monitoring.server.conf
  ssh -o BatchMode=yes root@10.26.8.$n '
    docker exec nginx nginx -t 2>&1 | tail -2
    docker exec nginx nginx -s reload 2>&1 | tail -1
    sleep 1
    for h in loki alertmanager git auth casdoor kv vibe registry; do
      printf "  %-34s " "$h:18700"
      curl -sk -m 8 -o /dev/null -w "HTTP %{http_code} -> %{redirect_url}\n" "https://$h.opic-dev.ccoe.vip:18700/"
    done
  '
done

echo
echo "完成。全量验证（真实 DNS）："
echo '  curl -skI -H "Host: loki.opic-dev.ccoe.vip" https://10.26.8.157:18700/ | head -3   # 期望 308 -> https://loki.../'
