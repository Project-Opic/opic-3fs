# 回滚预案

> **先看清楚：有些步骤不可回滚。** 这不是吓唬人，是 `admin_cli` 的实际能力。

## 可以回滚的

### set-layout（最容易回滚）
```bash
# 把目录切回默认（chainTable 1，RF=2）
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc \
  "$AC set-layout /mnt/3fs/kvcold --chain-table-id 1 --chunk-size 512KB --stripe-size 1"
```
- ✅ 立刻生效（只影响新写入）
- ⚠️ 已经写到冷层的旧数据**不会自动迁移**，会一直留在冷层直到被删除

### 冷层 target
```bash
# 先 offline，再 remove（如果链已不存在）
run offline-target --node-id <NODE> --target-id <TID>
run remove-target  --node-id <NODE> --target-id <TID> --force
```
- ⚠️ `remove-target` 要求 target 是 `OFFLINE`，且**不在任何 chain 里**
- ⚠️ 冷层链**无法删除**（没有 remove-chain），所以 target 也删不掉
  → **实际上：一旦冷层链建立，其 target 永久存在**

## 不可回滚的

| 操作 | 为什么不可回滚 |
|---|---|
| **upload-chains（冷层链）** | 没有 `remove-chain` 命令；`ensureChainNotChanged` 禁止改已存在链 |
| **upload-chain-table 3** | tableId 一旦占用无法释放 |
| **已写入冷层的数据** | 不会自动迁移；只能删除后重写 |

## 因此，回滚的真正含义

> **回滚 = 把目录 layout 切回热层（RF=2）**，
> 让**新数据**重新获得双副本保护；
> 冷层链与 target 会作为「残留」长期存在，占用少量元数据但不再接收新数据。

**这是可接受的**：残留 target 的容量影响取决于是否写入数据；不写入就不占空间
（target 目录本身只有 `target.toml`，实测 4 KiB）。

## 出事时的处置顺序

1. **立即** `set-layout` 切回 chainTable 1（停止向冷层写新数据）
2. 评估已写入冷层的数据量：
   ```bash
   run list-targets | grep -E '<冷层 target id>'
   ```
   看 `UsedSize` 列。
3. 如果冷层数据重要 → 在 GPU 侧触发重算，或手动读出后重写
4. 如果冷层数据可丢 → 直接删除（KV 是缓存，源数据在显存）
5. **不要**尝试删除冷层链（没有命令，会浪费时间）
