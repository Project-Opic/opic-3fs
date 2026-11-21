"""验证补丁后的 RankMetadata（不起 HTTP，直接测类）。

对照上游缺陷的两个触发路径：
  A) 打满 -> 删全部 -> 再 reserve 超量      （上游：HTTP 500）
  B) reserve 不 confirm -> 再 reserve        （上游：HTTP 500）
并验证原有语义没被破坏（命中、删除、LRU 驱逐）。
"""
import ast, importlib.util, sys, types, os

PATCHED = os.environ.get("PATCHED", "/opt/meta-patch/patched.py")

# 只执行 RankMetadata 类（文件顶部的 import 里有 fastapi，避免额外依赖）
src = open(PATCHED).read()
tree = ast.parse(src)
node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RankMetadata")
ns = {
    "threading": __import__("threading"),
    "_time": __import__("time"),
    "OrderedDict": __import__("collections").OrderedDict,
    "List": __import__("typing").List,
    "Tuple": __import__("typing").Tuple,
    "Optional": __import__("typing").Optional,
    "Dict": __import__("typing").Dict,
}
exec(compile(ast.Module(body=[node], type_ignores=[]), PATCHED, "exec"), ns)
RankMetadata = ns["RankMetadata"]

fails = []
def check(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        fails.append(msg)

# ---- A) 打满 -> 删全部 -> 再超量 reserve ----
print("== A) 打满 -> 删除全部 -> 超量 reserve（上游会 500）")
m = RankMetadata(8)
r1 = m.reserve_and_allocate_page_indices([(f"x{i}", "p") for i in range(8)])
check(all(idx >= 0 for _, idx in r1), "首次占满成功")
m.confirm_write([[k, i] for (k, _), (_, i) in zip([(f"x{i}", "p") for i in range(8)], r1)], [])
check(all(m.exists_keys([f"x{i}" for i in range(8)])), "confirm 后全部存在")
m.delete_keys([f"x{i}" for i in range(8)])
check(not any(m.exists_keys([f"x{i}" for i in range(8)])), "删除后全部不存在")
try:
    r2 = m.reserve_and_allocate_page_indices([(f"y{i}", "p") for i in range(24)])
    check(len(r2) == 24, f"返回 24 项（不抛异常），实际 {len(r2)}")
    ok = [i for okk, i in r2 if okk is False and i >= 0]
    rej = [i for okk, i in r2 if i == -1]
    check(len(ok) + len(rej) == 24, f"全部有明确结果（分配 {len(ok)} / 拒绝 {len(rej)}）")
    check(all(i < 8 for i in ok), "分配的页索引都在 [0,8) 内")
    check(len(set(ok)) == len(ok), "同一次内分配的页不重复")
    # 8 页可用、请求 24 个 -> 恰好分配 8 个、拒绝 16 个
    check(len(ok) == 8, f"恰好分配 8 个（8 页可用），实际 {len(ok)}")
    check(len(rej) == 16, f"其余 16 个被明确拒绝，实际 {len(rej)}")
except Exception as e:
    check(False, f"抛异常: {type(e).__name__}: {e}")

# ---- B) reserve 不 confirm ----
print("\n== B) reserve 不 confirm -> 再 reserve（上游会 500）")
m2 = RankMetadata(4)
m2.reserve_and_allocate_page_indices([(f"a{i}", "p") for i in range(4)])
check(not any(m2.exists_keys([f"a{i}" for i in range(4)])), "未 confirm 时 exists 为 False")
try:
    r = m2.reserve_and_allocate_page_indices([(f"b{i}", "p") for i in range(4)])
    check(len(r) == 4, "第二次 reserve 不抛异常")
    got = [i for _, i in r]
    check(all(g == -1 for g in got), "4 页全被 pending 占用 -> 全部返回 -1（背压），且不崩溃")
except Exception as e:
    check(False, f"抛异常: {type(e).__name__}: {e}")

# ---- C) pending 超时回收 ----
print("\n== C) pending 超过 TTL 后自动回收")
m3 = RankMetadata(4)
r = m3.reserve_and_allocate_page_indices([("p0", "p")])
original_page = r[0][1]
check(original_page >= 0, "reserve 成功")
m3.pending_ttl = 0.01
page_idx, ts = m3.pending["p0"]
m3.pending["p0"] = (page_idx, ts - 10)   # 只把时间戳拨早，页索引保持不变
r2 = m3.reserve_and_allocate_page_indices([("p1", "p")])
check(r2[0][1] == original_page,
      f"超时页被回收并复用于新 key（期望 {original_page}，得到 {r2[0][1]}）")
check("p0" not in m3.pending, "过期条目已从 pending 移除")

# ---- D) 原有语义不被破坏 ----
print("\n== D) 原有语义")
m4 = RankMetadata(16)
ks = [(f"k{i}", "p") for i in range(4)]
r = m4.reserve_and_allocate_page_indices(ks)
idx = [i for _, i in r]
m4.confirm_write([[k, i] for (k, _), (_, i) in zip(ks, r)], [])
r2 = m4.reserve_and_allocate_page_indices(ks)
check(all(hit for hit, _ in r2), "重复 reserve 命中")
check([i for _, i in r2] == idx, "命中同一页")
gp = m4.get_page_indices([k for k, _ in ks])
check(gp == idx, "get_page_indices 一致")
check(not any(m4.exists_keys(["nope1", "nope2"])), "未写入 key 不命中")
check(all(v is None for v in m4.get_page_indices(["nope1"])), "未写入 key 索引为 None")
m4.clear_all()
check(len(m4.free_pages) == 16 and not m4.key_to_index and not m4.pending, "clear 复位完整")

# ---- F) 删除「只 reserve 未 confirm」的 key 必须归还页 ----
# 这是曾经漏测的路径：pending 存的是 (page_index, ts)，解包写错会把时间戳塞进 free_pages。
print("\n== F) 删除未 confirm 的 key 必须归还页")
m6 = RankMetadata(8)
r = m6.reserve_and_allocate_page_indices([("u0", "p"), ("u1", "p"), ("u2", "p")])
reserved_pages = sorted(i for _, i in r)
free_before = len(m6.free_pages)
check(len(m6.pending) == 3, "3 个页进入 pending")
m6.delete_keys(["u0"])
check(len(m6.pending) == 2, "pending 移除被删的 key")
check(len(m6.free_pages) == free_before + 1,
      f"页被归还（free {free_before} -> {len(m6.free_pages)}）")
check(all(0 <= p < 8 for p in m6.free_pages),
      f"free_pages 里都是合法页索引（实际 {sorted(m6.free_pages)}）")
# pending.values() 是 (page_index, ts)，第一个字段才是页
still_held = {p for p, _ts in m6.pending.values()}
returned = set(reserved_pages) - still_held
check(returned <= set(m6.free_pages), f"被删 key 的页确在 free_pages 中（{sorted(returned)}）")

# ---- E) LRU 驱逐仍有效 ----
print("\n== E) LRU 驱逐（free 空但 dict 非空）")
m5 = RankMetadata(4)
ks = [(f"e{i}", "p") for i in range(4)]
r = m5.reserve_and_allocate_page_indices(ks)
m5.confirm_write([[k, i] for (k, _), (_, i) in zip(ks, r)], [])
r2 = m5.reserve_and_allocate_page_indices([("new0", "p")])
check(r2[0][1] >= 0, "驱逐一个最旧 key 后成功分配")
check(not m5.exists_keys(["e0"])[0], "最旧的 e0 被驱逐")
check(m5.exists_keys(["e1"])[0], "较新的 e1 未被驱逐")

print("\n== 结果")
if fails:
    print(f"FAILED {len(fails)} 项")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
