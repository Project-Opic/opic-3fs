# 冷/热分层 · 预检清单

> **执行任何变更前，逐项打勾。任一项不满足则停止。**

## 1. 集群状态

```bash
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-chain-tables"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-targets" | tail -n +2 | wc -l
kubectl -n 3fs get tfsc
```

- [ ] `list-chain-tables` 里**没有** id=3（否则说明已执行过，不要重复）
- [ ] `list-targets` 行数与预期一致（当前 96）
- [ ] `kubectl get tfsc` 显示 `Ready`
- [ ] 所有 target 是 `SERVING`，没有 `SYNCING` / `OFFLINE`

## 2. 目标 ID 未被占用（**最重要**）

```bash
# 把计划里的 target id 与现有比对，必须无交集
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-targets" | awk 'NR>1{print $1}' | sort > /tmp/existing.txt
# 生成计划里的 target id 列表：
grep -oP '^\s*--target-id \K[0-9]+' deploy/opic-k8s/scripts/tiering/plan/01-create-targets.sh | sort > /tmp/planned.txt
comm -12 /tmp/existing.txt /tmp/planned.txt    # 输出必须为空
```

- [ ] 上一条输出为空（无 ID 冲突）

## 3. 磁盘空间

```bash
for ip in 10.0.0.59 10.0.0.60 10.0.0.61; do
  ssh root@$ip "df -h /mnt/data0 /mnt/data1 | tail -2"
done
```

- [ ] 每块盘剩余 > 100 GiB（当前实测每盘约 487 GiB 可用）
- [ ] 确认新增 target **与现有 target 共用同一块盘**（这是设计如此，不是错误）

## 4. 变更影响面

- [ ] 已确认：**会占用生产集群资源**，冷层 target 与热层共享物理 NVMe
- [ ] 已确认：**没有 remove-chain 命令**，冷层链一旦建立无法删除，只能 `remove-target --force`
- [ ] 已确认：`set-layout` 只影响**新写入**，旧数据仍在原链
- [ ] 已通知业务方：变更期间可能出现短暂元数据操作延迟

## 5. 备份

- [ ] 已 `kubectl -n 3fs get cm storage-main -o yaml > storage-main.backup.yaml`
- [ ] 已记录当前 `list-chains` 输出（用于事后比对）
- [ ] 已记录当前 `list-targets` 输出

