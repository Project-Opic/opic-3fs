# SGLang 侧补丁（不属于 3FS 本体）

本目录修的是 **SGLang** 的 `mini_3fs_metadata_server.py`，不是 3FS 源码，
所以没有放进仓库根的 `patches/`（那里是编译 3FS 用的 folly/rocksdb 补丁）。

## 为什么要修

上游 `mini_3fs_metadata_server.py` 的 `RankMetadata` 有两个缺陷，都会让
KV-cache 场景（高频创建/淘汰）直接失败。两者都已在 opic-3fs 集群实测复现：

| 缺陷 | 触发 | 上游表现 |
|---|---|---|
| **崩溃** | 页打满 → 删除这批 key → 再 reserve 超过剩余页数 | `KeyError: 'dictionary is empty'` → HTTP 500 |
| **泄漏** | `reserve` 成功但客户端未 `confirm`（进程崩溃/超时） | 页永久占用，反复发生最终打满并触发上一条 |

根因是同一行：

```python
else:
    page_index = self.key_to_index.popitem(last=False)[1]   # 空 OrderedDict 直接抛 KeyError
```

以及「reserve 过的页只记在 key_to_index、没有 pending 概念，因此未 confirm 就永不释放」。

## 修了什么

只改 `RankMetadata` 内部，**对外 HTTP 接口与客户端调用方式完全不变**：

1. 分配不到页时返回 `(False, -1)` 表示「请退避重试」，**不再抛异常**；
2. 新增 `pending`（key → (page, 时间)）+ TTL（默认 30 s），reserve 时先回收超时未确认的页；
3. `delete_keys` 也会释放「只 reserve 未 confirm」的页；
4. 保留上游原有的 LRU 驱逐语义（free 空但 dict 非空时仍驱逐最旧 key）。

## 怎么用

两种用法，任选其一。

**A. 直接应用标准补丁（推荐提交上游时用）**

```bash
cd /path/to/sglang
git apply --check /path/to/mini-3fs-metadata.patch   # 先检查
git apply /path/to/mini-3fs-metadata.patch
```

补丁路径已带完整仓库相对路径（`python/sglang/srt/mem_cache/storage/hf3fs/...`），
在 sglang 仓库根目录执行即可。已在本地用 `git apply --check` 验证通过，
应用后的产物与已通过全部测试的版本**逐字节一致**。

**B. 用生成脚本（上游结构变化时用）**

```bash
# 生成补丁后的文件（默认就地打补丁并备份 .orig）
python3 mini-3fs-metadata-fix.py /path/to/sglang/.../mini_3fs_metadata_server.py

# 只产出到另一个文件（推荐，便于审阅）
python3 mini-3fs-metadata-fix.py <orig> -o <patched>
```

脚本基于 AST 定位、幂等（已打过会拒绝重复打），上游结构变化导致改不安全时**会中止**。

## 给上游的 PR

`PR-DRAFT.md` 是可直接粘贴到 GitHub 的 PR 描述（问题、修改、验证方法、回归风险、未包含项）。

脚本会做 AST 校验：如果上游结构变化导致「目标方法区间内混入其他方法」，
**会中止而不是盲改**。

## 验证

单元测试：`deploy/opic-k8s/scripts/3fs-bench-t2-metadata-fix-test.py`
（29 项，含 6 个场景：崩溃、泄漏、TTL 回收、删除未确认 key、原语义、LRU 驱逐）

- 补丁版：**29/29 PASS**
- 原版对照：场景 A/B 均 `KeyError: 'dictionary is empty'`

端到端（真实 HTTP 服务）：

- 场景 A：8 个分配成功 + 16 个返回 `-1`，不再 500
- 场景 B：全部返回 `-1`（背压），不再 500
- 持久化：`--persistence-path` 下重启后 key→page 映射完整恢复

## 仍未做

- **没有给上游提 PR**：建议先与上游确认 `(False, -1)` 这个「拒绝」语义是否可接受
  （现有客户端只检查 `idx >= 0`，因此兼容），再提交。
- pending 状态**不落盘**：进程重启后 pending 页按「已泄漏」处理，由 TTL 在首批 reserve 时回收。
  这是刻意的取舍——少改一处持久化格式，就少一处出错。
