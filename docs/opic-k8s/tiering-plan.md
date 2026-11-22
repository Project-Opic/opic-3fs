# 冷/热分层存储 · 执行方案

> **状态：方案已就绪，未执行。** 所有变更脚本已生成并校验，等待人工确认后再执行。
>
> 生成器：`deploy/opic-k8s/scripts/tiering/gen-tiering-plan.py`
> 产物：`deploy/opic-k8s/scripts/tiering/plan/`（10 个文件）
> 依据：[`rf1-assessment.md`](rf1-assessment.md)

---

## 一、为什么用分层，而不是整体降 RF=1

`rf1-assessment.md` 已论证：整体把 ReplicaCount 从 2 降到 1 会失去单节点故障保护、
且**不可逆**（无 `remove-chain`）。分层保留了热层的 RF=2，只让「可丢弃」的数据用 RF=1：

| 层 | chainTable | 副本 | 链数 | 内容 |
|---|---|---|---|---|
| 热层 | `1`（现有，不改） | **RF=2** | 48 | 高频命中、长上下文、重算代价高的 KV |
| 冷层 | `3`（新建） | **RF=1** | 24 | 可重建、低价值、短生命周期的 KV |

---

## 二、⚠️ 先明确：分层省什么、不省什么

**省的是副本数，不是物理隔离。**

| 维度 | 是否改善 | 说明 |
|---|---|---|
| 容量利用率 | ✅ | 冷层 1 份 vs 热层 2 份，同物理盘可多存约 50% |
| SSD 磨损 | ✅ | 冷层只落 1 份 |
| 后端写带宽 | ✅ 部分 | 少一次 forward |
| **故障域隔离** | ❌ | 冷/热**同盘同节点**，节点挂了都不可用 |
| **容量隔离** | ❌ | 同盘共享空间，冷数据写多会挤占热层 |

**两条必须记住的结论**：

1. 分层**降低**冷层的可靠性——单节点故障时，约 **33%（8/24）** 的冷数据链条目不可读
   （`servingTargets` 为空 → `kNotAvailable`，无降级路径）。
2. 必须给冷层设**容量配额与告警**，否则冷数据可能吃光盘、反噬热层。

---

## 三、执行顺序（严格按序，不可颠倒）

```
00-preflight.md          逐项打勾，任一不满足则停止
  ↓
02-upload-chains.csv + 03-upload-chains.sh     建路由（只写 mgmtd）
  ↓
01-create-targets.sh                           建存储（要求 chain 已存在）
  ↓
04-chain-table.csv + 05-upload-chain-table.sh  建 chainTable 3
  ↓
06-set-layout.sh                               切目录（只影响新写入）
  ↓
07-verify.sh                                   验证
```

> **为什么 03 必须在 01 之前**：`create-target` 内部会查
> `routingInfo->getChain(chainId)`，并把新 target `insertNewTarget` 到**已存在的链**。
> 反过来（先建 target 再建链）会让 target 变成 orphan。
> `upload-chains` 只写路由表（`RoutingInfo::insertNewChain`），**不创建存储侧实体**。

---

## 四、本次生成的具体对象

| 项 | 值 |
|---|---|
| 冷层链 ID | `900300001` ～ `900300024` |
| 冷层 target ID | `101000000300` ～ `101000200403`（24 个，**0 冲突**） |
| 每节点 / 每盘 | 4 个 target，跨节点均匀分布（各 33%） |
| chainTable | `3`，desc=`cold-rf1` |
| 冷层目录 | `/mnt/3fs/kvcold` |
| 热层目录 | `/mnt/3fs/kvhot` |
| chunk-size | `512KB`（与现有一致） |
| stripe-size | 冷层 24（= 链数）、热层 1 |

**ID 编码规则**（实测现有 96 个 target 全部符合）：

```
10100 | 节点序号(2位) | 0 | 序号(4位)
                        ↑ 第 8 位恒为 0
序号段：01xx = disk0，02xx = disk1（现有）；03xx = disk0，04xx = disk1（冷层）
```

> 早期版本把盘号放在第 9 位，导致 24 个新 ID 里 10 个与现有冲突。
> 已修正，并在预检清单里加了「ID 冲突检查」这一条（输出必须为空）。

---

## 五、关键源码约束（写死进脚本，避免执行时踩坑）

| 约束 | 源码依据 |
|---|---|
| 同 `diskIndex` 可承载多个 target（不需要新盘） | `StorageTargets.cc` `create(CreateTargetReq)` 只校验 `diskIndex < target_paths.size()` |
| `upload-chains` CSV 表头必须 `ChainId,TargetId`（重复列） | `UploadChains.cc`：`columnNames[i]` 必须等于 `"TargetId"` |
| `upload-chain-table` CSV 表头只能有 `ChainId` | `UploadChainTable.cc`：`columnNames.size() != 1` 直接报错 |
| `set-layout` 只能作用于目录 | `SetLayout.cc`：`inode.isDirectory()` 否则 `kNotDirectory` |
| `set-layout` 必须给 `--chunk-size` | `Layout.h`：`ENSURE_USAGE(chunkSize.has_value() && ...)` |
| `--stripe-size` 必须等于链数 | `Layout.h`：`stripe-size not match` |
| `set-layout` 只影响新写入 | 只改目录 inode 的 layout 字段 |
| 无 `remove-chain` | `admin_cli help` 实机输出 |

---

## 六、回滚能力（诚实评估）

| 操作 | 可回滚 | 方式 |
|---|---|---|
| `set-layout` | ✅ **可以** | 切回 `--chain-table-id 1`，立刻生效 |
| 冷层 target | ⚠️ 理论可以 | 需先 `offline-target` 再 `remove-target --force`，**但要求不在任何 chain 里** |
| **冷层链** | ❌ **不可以** | 无 `remove-chain`；`ensureChainNotChanged` 禁止改已存在链 |
| **chainTable 3** | ❌ 不可以 | tableId 一旦占用无法释放 |
| **已写入冷层的数据** | ❌ 不自动迁移 | 只能删除后重写 |

**因此「回滚」的实际含义** = 把冷层目录 layout 切回链号 1（RF=2），
让**新数据**恢复双副本；冷层链与 target 作为残留长期存在（不写入就不占空间，
`target.toml` 实测仅 4 KiB）。

---

## 七、执行前的三个建议

1. **先只跑 1-2 条链**验证通路，再铺开全部 24 条。
   （脚本是整批的，建议手工挑前 2 行执行，确认 `SERVING` 后再跑全量）
2. **在业务低峰执行**：元数据操作与 target 上线会有短暂延迟抖动。
3. **提前设好冷层容量告警**：因为同盘共享，冷层失控会伤到热层。

---

## 八、产物清单

```
deploy/opic-k8s/scripts/tiering/
├── gen-tiering-plan.py          生成器（参数可调：链数/ID 段/路径/节点）
└── plan/
    ├── README.md                执行总览与人审要点
    ├── 00-preflight.md          预检清单（含 ID 冲突检查）
    ├── 01-create-targets.sh     建 24 个冷层 target
    ├── 02-upload-chains.csv     链定义（RF=1）
    ├── 03-upload-chains.sh      上传链
    ├── 04-chain-table.csv       chainTable 定义
    ├── 05-upload-chain-table.sh 上传 chainTable 3
    ├── 06-set-layout.sh         切冷/热目录
    ├── 07-verify.sh             验证（只读）
    └── 08-rollback.md           回滚预案
```

调整参数重生成：

```bash
python3 deploy/opic-k8s/scripts/tiering/gen-tiering-plan.py --chains 48 --table-id 4
```

---

## 九、校验记录（生成时已完成）

| 检查 | 结果 |
|---|---|
| 新 target ID 与现有 96 个冲突 | **0** |
| ID 唯一性 | 24/24 |
| ID 格式（12 位、前缀 `10100`、第 8 位为 0） | ✅ 与集群一致 |
| 节点分布均匀性 | 各 33%（8/8/8） |
| shell 脚本语法（`bash -n`） | 5/5 通过 |
| CSV 表头符合源码要求 | ✅ |

> **执行前请重跑预检清单第 2 节**（ID 冲突检查），因为集群状态可能已变化。
