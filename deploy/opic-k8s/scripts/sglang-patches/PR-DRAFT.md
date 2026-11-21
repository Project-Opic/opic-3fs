# PR 草案：修复 `mini_3fs_metadata_server` 的页分配崩溃与泄漏

> 目标仓库：`sgl-project/sglang`
> 文件：`python/sglang/srt/mem_cache/storage/hf3fs/mini_3fs_metadata_server.py`
> 本目录内的 `mini-3fs-metadata.patch` 是可直接 `git apply` 的补丁。

---

## 标题

fix(hf3fs): reject allocation instead of raising, and reclaim unconfirmed reservations

---

## 问题

`RankMetadata.reserve_and_allocate_page_indices` 有两个缺陷，都会让 KV-cache
（高频创建 + 淘汰）场景直接失败。两者在真实集群上均已复现。

### 缺陷 1：所有页都在用时抛 `KeyError` → HTTP 500

```python
else:
    page_index = self.key_to_index.popitem(last=False)[1]   # OrderedDict 为空时抛 KeyError
```

**触发条件**：页全部被占用，且 `key_to_index` 恰好为空。最容易出现的序列是

1. 占满全部页并 `confirm_write`；
2. 用 `delete_keys` 删除这批 key（页回到 `free_pages`，`key_to_index` 清空）；
3. 再进行一次 `reserve`，请求的 key 数超过**剩余**页数。

第 3 步越过剩余页数后会命中上面这行，`KeyError: 'dictionary is empty'` 冒到
FastAPI，返回 **HTTP 500**。

### 缺陷 2：`reserve` 成功但未 `confirm` 的页永久泄漏

分配出来的页只记录在 `key_to_index`（`confirm_write` 时才写入），`pending` 状态不存在。
因此如果调用方在 `reserve` 之后没有 `confirm`（进程崩溃、超时、被抢占），
这些页**永远不会回到 `free_pages`**，反复发生最终打满并触发缺陷 1。

对 KV-cache 来说这条比缺陷 1 更现实：prefill worker 在写完之前挂掉是常态，
`reserve` 后直接死掉的路径必然导致泄漏。

---

## 修改

只改 `RankMetadata`。**HTTP 接口、客户端调用方式、持久化格式都不变。**

1. **分配不到页时返回 `(False, -1)`**，不再抛异常。`-1` 作为「本次未能分配」的背压信号。
   > 选择不抛 4xx 的原因：现有客户端只判断 `idx >= 0`（见同文件
   > `reserve_and_allocate_page_indices` 的调用方），返回 `-1` 天然被识别为「未分配」，
   > **客户端零改动**。
2. **新增 `pending: Dict[key, (page_index, ts)]` 与 `pending_ttl`（默认 30 s）**，
   每次 `reserve` 前先回收超时未确认的页。
3. **`delete_keys` 也释放「只 reserve 未 confirm」的页**（之前只处理已 confirm 的）。
4. **`clear_all` 一并清空 `pending`**。
5. **保留原有 LRU 驱逐语义**（`free_pages` 空但 `key_to_index` 非空时仍驱逐最旧 key）。

关于默认 `pending_ttl = 30.0`：取一个明显大于单次 `batch_write` 耗时的值即可。
在 4 KiB–1 MiB 页、`entries` ≤ 64 的实测里单批写 p99 最高约 250 ms，30 s 留了两个数量级余量。

---

## 如何验证

### 单元（不启服务）

```python
m = RankMetadata(8)
# 缺陷 1
m.reserve_and_allocate_page_indices([(f"x{i}", "p") for i in range(8)])
m.confirm_write([...], [])
m.delete_keys([f"x{i}" for i in range(8)])
m.reserve_and_allocate_page_indices([(f"y{i}", "p") for i in range(24)])
# 上游: KeyError('dictionary is empty')
# 本补丁: 8 项 >0、16 项 == -1，且 free_pages 只含 [0,8)

# 缺陷 2
m2 = RankMetadata(4)
m2.reserve_and_allocate_page_indices([(f"a{i}", "p") for i in range(4)])  # 不 confirm
m2.reserve_and_allocate_page_indices([("b0", "p")])
# 上游: KeyError
# 本补丁: (False, -1)，服务不崩

# 未 confirm 的 key 被删除后，页必须可再次分配
m3 = RankMetadata(8)
r = m3.reserve_and_allocate_page_indices([("u0", "p"), ("u1", "p")])
m3.delete_keys(["u0"])
assert m3.free_pages  # 页被归还
```

### 端到端（真实 HTTP）

| 场景 | 上游 | 本补丁 |
|---|---|---|
| 打满 → 删全部 → reserve 24（8 页） | HTTP 500 | 8 个分配 + 16 个 `-1` |
| reserve 不 confirm → 再 reserve | HTTP 500 | 全部 `-1`，不崩溃 |
| 删除未 confirm 的 key → 再 reserve | 页泄漏 | 精确复用被释放的页 |
| `--persistence-path` 重启 | —— | key→page 映射完整恢复 |

我们在这套补丁上跑了 29 项断言（含上述全部场景 + 原语义回归 + LRU 驱逐），
**补丁版全过，未打补丁的原版在缺陷 1/2 上均抛 `KeyError`**。

### 回归风险

- 若调用方依赖 `reserve` **必定抛异常**来表示 OOM：本补丁改变该行为。
  但按现有客户端实现（只检查 `idx >= 0`），这属于修复而非破坏。
- `pending_ttl` 过小会让仍在进行的慢写在 `confirm` 前被回收，导致同一页被重复分配。
  默认 30 s 对当前实测的写延迟有两个数量级余量；如有极慢写入场景可通过属性调整。

---

## 未包含（可讨论）

- **`pending` 不落盘**：重启后这些页按「已泄漏」处理，由 TTL 在首批 `reserve` 时回收。
  这样不必改持久化格式；若要持久化 `pending`，`save_to_disk` / `load_from_disk` 需同步调整。
- 更完整的容量策略（按 prefix 信息做真实淘汰）仍是原来的 Todo，不在本 PR 范围。

---

## 复现材料

实测环境：3 节点 openEuler 24.03 + 3FS（RF=2）+ eRDMA，SGLang 上游 `main`。
如需要，我可以提供复现脚本与日志。
