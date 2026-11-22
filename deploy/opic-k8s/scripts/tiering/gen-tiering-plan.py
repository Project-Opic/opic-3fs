#!/usr/bin/env python3
"""生成冷/热分层存储的变更计划（只生成文件，不执行任何变更）。

背景与决策依据见 docs/opic-k8s/rf1-assessment.md：
  整体把 RF 从 2 降到 1 不可逆且失去单节点故障保护，
  因此改为「分层」：热层保持 RF=2，冷层单独建 RF=1 的 chainTable。

本脚本产出（全部是**待执行的输入文件**，不碰集群）：
  plan/00-preflight.md          预检清单
  plan/01-create-targets.sh     建 target 脚本（需人工确认后执行）
  plan/02-upload-chains.csv     链定义 CSV（RF=1）
  plan/03-upload-chains.sh      上传链脚本
  plan/04-chain-table.csv       chainTable 定义 CSV
  plan/05-upload-chain-table.sh 上传 chainTable 脚本
  plan/06-set-layout.sh         按目录切 chainTable 脚本
  plan/07-verify.sh             验证脚本
  plan/08-rollback.md           回滚预案（含「哪些不可回滚」）
  plan/README.md                执行顺序与人审要点

关键约束（已在源码中核对，写死进脚本）：
  1. create-target 要求 chain 已存在 -> 必须先 upload-chains 再 create-target
     （upload-chains 只写路由，不建存储；create-target 会 insertNewTarget）
  2. 同一 diskIndex 可承载多个 target（StorageTargets.cc: create(CreateTargetReq)
     只校验 diskIndex < target_paths.size()），所以不需要新磁盘
  3. upload-chains CSV 表头必须是 ChainId,TargetId 重复列
     （UploadChains.cc: columnNames[i] 必须等于 "TargetId"）
  4. upload-chain-table CSV 表头必须只有 ChainId 一列
  5. set-layout 只能作用于目录，且必须同时给 --chunk-size；
     只影响新写入，旧数据仍在原链，要等淘汰才真正省空间
  6. 没有 remove-chain 命令 -> 旧链无法删除，只能 remove-target --force
"""
import argparse
import os
import sys

# ------------------------------------------------------------------ 默认参数
DEFAULT_NODE_IDS = {0: 10000, 1: 10001, 2: 10002}   # 盘序 -> nodeId
DEFAULT_NODE_NAMES = {10000: "master-03", 10001: "master-02", 10002: "master-01"}
TARGET_ID_PREFIX = "10100"


def target_id(node_idx, seq, disk_index):
    """沿用现有 ID 结构：10100 + 节点序号(2位) + 0 + 4 位序号。

    实测现有 ID 的规律（96 个 target 全部符合）：
      101000000101 -> 10100 | 00 | 0 | 0101
      101000000216 -> 10100 | 00 | 0 | 0216
    即：第 8 位**恒为 0**，真正的盘号编码在最后 4 位里：
      seq 0101-0116 = disk 0（16 个）
      seq 0201-0216 = disk 1（16 个）
    **早期版本把盘号放在第 9 位，导致 24 个新 ID 里 10 个与现有冲突**（已修）。

    冷层另开 3xx / 4xx 段：3xx=disk0, 4xx=disk1。
    """
    return int(f"{TARGET_ID_PREFIX}{node_idx:02d}0{seq:04d}")


def build(args):
    n_nodes = len(args.node_ids)
    # 冷层：每条链 1 个 target（RF=1）。为保证单节点故障不放大，
    # 冷链也跨节点分布：链 i 的 target 落在节点 i % n_nodes。
    chains = []
    targets = []
    # 现有已用：disk0 = 0101..0116，disk1 = 0201..0216（见 target_id 注释）
    # 冷层另开 3xx(disk0) / 4xx(disk1)，每个 (node,disk) 支持 99 个。
    for i in range(args.chains):
        node_idx = i % n_nodes
        node_id = args.node_ids[node_idx]
        disk = i % 2
        # 同一 (node, disk) 上第几条
        nth = sum(1 for x in chains
                  if x["node_id"] == node_id and x["disk_index"] == disk)
        seq = (300 if disk == 0 else 400) + nth
        tid = target_id(node_idx, seq, disk)
        cid = args.chain_id_base + i
        chains.append({"chain_id": cid, "target_id": tid,
                       "node_id": node_id, "disk_index": disk})
        targets.append({"target_id": tid, "chain_id": cid,
                        "node_id": node_id, "disk_index": disk})
    return chains, targets


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    print(f"  wrote {path} ({len(text.splitlines())} lines)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="deploy/opic-k8s/scripts/tiering/plan")
    ap.add_argument("--chains", type=int, default=24,
                    help="冷层链数（默认 24，即每节点 8 条，可后续扩）")
    ap.add_argument("--chain-id-base", type=int, default=900300001)
    ap.add_argument("--table-id", type=int, default=3)
    ap.add_argument("--desc", default="cold-rf1")
    ap.add_argument("--chunk-size", default="512KB")
    ap.add_argument("--mount", default="/mnt/3fs")
    ap.add_argument("--cold-path", default="/mnt/3fs/kvcold")
    ap.add_argument("--hot-path", default="/mnt/3fs/kvhot")
    ap.add_argument("--node-ids", type=int, nargs="+", default=[10000, 10001, 10002])
    args = ap.parse_args()

    chains, targets = build(args)
    o = args.out
    print(f"生成计划：{len(chains)} 条冷链 / {len(targets)} 个 target")

    # ------------------------------------------------ 00 预检
    w(f"{o}/00-preflight.md", f"""# 冷/热分层 · 预检清单

> **执行任何变更前，逐项打勾。任一项不满足则停止。**

## 1. 集群状态

```bash
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{{.data.token}}' | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-chain-tables"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-targets" | tail -n +2 | wc -l
kubectl -n 3fs get tfsc
```

- [ ] `list-chain-tables` 里**没有** id={args.table_id}（否则说明已执行过，不要重复）
- [ ] `list-targets` 行数与预期一致（当前 96）
- [ ] `kubectl get tfsc` 显示 `Ready`
- [ ] 所有 target 是 `SERVING`，没有 `SYNCING` / `OFFLINE`

## 2. 目标 ID 未被占用（**最重要**）

```bash
# 把计划里的 target id 与现有比对，必须无交集
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC list-targets" | awk 'NR>1{{print $1}}' | sort > /tmp/existing.txt
# 生成计划里的 target id 列表：
grep -oP '^\\s*--target-id \\K[0-9]+' {o}/01-create-targets.sh | sort > /tmp/planned.txt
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
""" + "\n")

    # ------------------------------------------------ 01 create-targets
    lines = [
        "#!/usr/bin/env bash",
        "# 建冷层 target（RF=1 链的存储侧实体）。",
        "#",
        "# 【必须人工确认后执行】本脚本会修改生产集群。",
        "# 前置：02/03 的 upload-chains 必须先执行完（create-target 要求 chain 已存在）。",
        "#",
        "# 参数说明：",
        "#   --add-chunk-size 让新 target 具备与热层相同的 chunk 尺寸列表，",
        "#   否则新 target 可能缺少 512KB/1MB 等尺寸，写入会报错。",
        "set -euo pipefail",
        "",
        'TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{.data.token}" | base64 -d)',
        'AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"',
        "",
        "run() { kubectl -n 3fs exec admin-cli-3fs -- bash -lc \"$AC $*\"; }",
        "",
        "echo '=== 建冷层 target ==='",
    ]
    for t in targets:
        lines.append(
            f'echo "--- target {t["target_id"]} (node {t["node_id"]}, disk {t["disk_index"]}) ---"')
        lines.append(
            f'run create-target --node-id {t["node_id"]} --disk-index {t["disk_index"]} '
            f'--target-id {t["target_id"]} --chain-id {t["chain_id"]} --add-chunk-size')
    lines += [
        "",
        "echo '=== 完成。下一步：等待 target 进入 SERVING（可能需要分钟级）==='",
        "run list-targets | grep -E 'SYNCING|SERVING' | head -20",
    ]
    w(f"{o}/01-create-targets.sh", "\n".join(lines))

    # ------------------------------------------------ 02 CSV
    csv = ["ChainId,TargetId"]  # 单目标链只需一列 TargetId
    for c in chains:
        csv.append(f'{c["chain_id"]},{c["target_id"]}')
    w(f"{o}/02-upload-chains.csv", "\n".join(csv))

    # ------------------------------------------------ 03 upload-chains
    w(f"{o}/03-upload-chains.sh", f"""#!/usr/bin/env bash
# 上传冷层链（RF=1：每行只有 1 个 TargetId）。
#
# 【必须人工确认后执行】
# 这一步只写 mgmtd 路由，**不创建存储侧 target**；
# 存储侧由 01-create-targets.sh 创建。
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{{.data.token}}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

kubectl -n 3fs cp {o}/02-upload-chains.csv admin-cli-3fs:/tmp/02-upload-chains.csv
kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC upload-chains /tmp/02-upload-chains.csv"
""")

    # ------------------------------------------------ 04 chain-table CSV
    ct = ["ChainId"] + [str(c["chain_id"]) for c in chains]
    w(f"{o}/04-chain-table.csv", "\n".join(ct))

    # ------------------------------------------------ 05 upload-chain-table
    w(f"{o}/05-upload-chain-table.sh", f"""#!/usr/bin/env bash
# 建 chainTable {args.table_id}，把冷层链编成一张表。
# 【必须人工确认后执行】
#
# 注意：--desc 只是备注；tableId 一旦使用不可删除。
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{{.data.token}}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

kubectl -n 3fs cp {o}/04-chain-table.csv admin-cli-3fs:/tmp/04-chain-table.csv
kubectl -n 3fs exec admin-cli-3fs -- bash -lc \\
  "$AC upload-chain-table {args.table_id} /tmp/04-chain-table.csv --desc {args.desc}"
""")

    # ------------------------------------------------ 06 set-layout
    w(f"{o}/06-set-layout.sh", f"""#!/usr/bin/env bash
# 把冷层目录切到 chainTable {args.table_id}。
# 【必须人工确认后执行】
#
# 关键约束（源码 Layout.h）：
#   - set-layout 只能作用于**目录**
#   - 必须同时给 --chunk-size（否则 ENSURE_USAGE 失败）
#   - --stripe-size 必须与链数匹配，或改用 --chain-list
#   - **只影响新写入**：旧文件仍在原 chainTable，要等淘汰才释放空间
set -euo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{{.data.token}}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"

run() {{ kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC $*"; }}

echo '=== 切冷层目录 layout ==='
# 目录必须已存在且为空目录（新建）
run mkdir {args.cold_path}
run set-layout {args.cold_path} --chain-table-id {args.table_id} --chunk-size {args.chunk_size} --stripe-size {len(chains)}

echo '=== 切热层目录 layout（保持 RF=2 的 table 1）==='
run mkdir {args.hot_path}
run set-layout {args.hot_path} --chain-table-id 1 --chunk-size {args.chunk_size} --stripe-size 1

echo '=== 确认 ==='
run stat {args.cold_path}
run stat {args.hot_path}
""")

    # ------------------------------------------------ 07 verify
    w(f"{o}/07-verify.sh", f"""#!/usr/bin/env bash
# 验证分层是否生效（只读，安全）。
set -uo pipefail
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath="{{.data.token}}" | base64 -d)
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
run() {{ kubectl -n 3fs exec admin-cli-3fs -- bash -lc "$AC $*"; }}

echo '=== 1. chainTable ==='
run list-chain-tables

echo '=== 2. 冷层链与 target 状态 ==='
run list-chains --table-id {args.table_id}

echo '=== 3. 冷层 target 是否 SERVING ==='
run list-targets | grep -E '({"|".join(str(c["target_id"]) for c in chains[:5])})' || true

echo '=== 4. 目录 layout ==='
run stat {args.cold_path}
run stat {args.hot_path}

echo '=== 5. 写入后的实际落链（关键验收）==='
echo "写入测试文件后，用 dump-chains 或 query-chunk 确认它落在冷层链上："
echo "  run dump-chains /tmp/chains.csv"
echo "  grep <测试文件 inode> 或比对 chain id 是否在 {args.table_id} 的链集合内"
""")

    # ------------------------------------------------ 08 rollback
    w(f"{o}/08-rollback.md", f"""# 回滚预案

> **先看清楚：有些步骤不可回滚。** 这不是吓唬人，是 `admin_cli` 的实际能力。

## 可以回滚的

### set-layout（最容易回滚）
```bash
# 把目录切回默认（chainTable 1，RF=2）
AC="admin_cli --cfg /etc/3fs/admin_cli.toml --config.cluster_id=containerized --config.user_info.token=$TOKEN"
kubectl -n 3fs exec admin-cli-3fs -- bash -lc \\
  "$AC set-layout {args.cold_path} --chain-table-id 1 --chunk-size {args.chunk_size} --stripe-size 1"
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
| **upload-chain-table {args.table_id}** | tableId 一旦占用无法释放 |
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
""")

    # ------------------------------------------------ README
    w(f"{o}/README.md", f"""# 冷/热分层存储 · 执行计划

> 本目录由 `deploy/opic-k8s/scripts/tiering/gen-tiering-plan.py` 生成。
> **所有文件都是待执行输入，生成过程不碰集群。**

## 方案概要

| 层 | chainTable | 副本 | 链数 | 用途 |
|---|---|---|---|---|
| 热层 | `1`（现有） | **RF=2** | 48 | 高频命中、长上下文、重算代价高的 KV |
| 冷层 | `{args.table_id}`（新建） | **RF=1** | {len(chains)} | 可重建、低价值、短生命周期的 KV |

## 执行顺序（**严格按序**）

```
00-preflight.md         ← 先逐项打勾，不满足就停
02-upload-chains.csv
03-upload-chains.sh     ← 建路由（只写 mgmtd）
01-create-targets.sh    ← 建存储（要求 chain 已存在）
04-chain-table.csv
05-upload-chain-table.sh← 建 chainTable {args.table_id}
06-set-layout.sh        ← 切目录（只影响新写入）
07-verify.sh            ← 验证
```

> **为什么 03 必须在 01 之前**：`create-target` 会先查 `routingInfo->getChain(chainId)`，
> 链不存在时行为不同；且 `create-target` 内部会 `insertNewTarget` 到已存在的链。
> 反过来（先建 target 再建链）会让 target 变成 orphan。

## 本次生成的具体对象

- 冷层链 ID：`{chains[0]["chain_id"]}` ～ `{chains[-1]["chain_id"]}`
- 冷层 target ID：`{targets[0]["target_id"]}` ～ `{targets[-1]["target_id"]}`
- 节点分布：{", ".join(f"{n}→{DEFAULT_NODE_NAMES.get(n,'?')}" for n in args.node_ids)}
- 每节点链数：{len(chains)//len(args.node_ids)}，**跨节点分布**（单节点故障影响 {len(chains)//len(args.node_ids)}/{len(chains)} ≈ {100*(len(chains)//len(args.node_ids))//len(chains)}% 冷数据）

## 人类审核要点（执行前必看）

1. **ID 冲突**：跑 `00-preflight.md` 第 2 节，输出必须为空
2. **链数是估算**：{len(chains)} 条是起点，可按需扩（但**只能加不能减**）
3. **stripe-size 必须等于链数**（`Layout.h` 的 `ENSURE_USAGE`）
4. **chunk-size 必须给**（不给会失败）
5. **先小后大**：建议先只跑 1-2 条链验证通路，再铺开

## ⚠️ 分层到底省什么、不省什么（必读）

**省的是副本数，不是物理隔离。** 这一点必须说清楚，否则会误判收益与风险。

| 维度 | 分层是否改善 | 说明 |
|---|---|---|
| 容量利用率 | ✅ **是** | 冷层 1 份 vs 热层 2 份，同等物理盘可多存约 50% 数据 |
| SSD 磨损 | ✅ **是** | 冷层写入只落 1 份，磨损减半 |
| 写带宽占用 | ✅ 部分 | 冷层少一次 forward，后端网络与盘写入减半 |
| **故障域隔离** | ❌ **否** | 冷层 target 与热层**同盘同节点**，节点挂了两者一起不可用 |
| **容量隔离** | ❌ **否** | 同盘共享空间：冷数据写多会挤占热数据可用空间 |
| 读延迟 | ❌ 基本不变 | 单副本少了选副本开销，但链路瓶颈未变 |

**因此**：
1. 不能把「分层」当作「提高可靠性」的手段——它降低的是冷层的可靠性。
2. 不能把「分层」当作「容量隔离」——必须给冷层设**配额/容量告警**，
   否则冷数据可能吃光盘，反过来影响热层。
3. 真正的故障域隔离需要**独立磁盘/节点**，本集群没有（两块数据盘都用于生产 3FS）。

## 安全边界

- 本计划**不会**修改现有 RF=2 链
- 本计划**不会**删除任何数据
- 但**冷层链一旦建立无法删除**（无 remove-chain），见 `08-rollback.md`
- 冷层与热层**共享物理盘**，必须配容量配额（见上表）
""" + "\n")

    print("\n完成。请先阅读 plan/00-preflight.md 与 plan/README.md。")


if __name__ == "__main__":
    sys.exit(main())
