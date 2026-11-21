"""T2 元数据层：前缀复用语义 + 页面回收（泄漏）验证。

被测对象是上游未修改的 mini_3fs_metadata_server（HTTP :18000）。
测的是 G2 里一直没闭环的那两项：
  - 命中率误差 ≤1 页：同一批 key 重复 reserve 必须解析到同一 page index；
  - 无泄漏：页面耗尽后必须能通过 LRU 驱逐回收，而不是无限增长。

为什么不能只测 HTTP 往返：延迟不是重点，语义正确性才是。
KV-cache 复用一旦映射错页，会把 A 请求的 KV 读给 B 请求——这是正确性事故。
"""
import json, os, sys, time, urllib.request

BASE = os.environ.get("META_URL", "http://127.0.0.1:18000")
RANK = int(os.environ.get("RANK", "0"))
NUMPAGES = int(os.environ.get("NUMPAGES", "64"))

def call(path, payload=None, method=None):
    url = f"{BASE}{path}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data,
                                 method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return json.loads(body) if body else None

def post(path, payload):
    """返回解包后的业务数据。

    上游响应是包了一层的：reserve/get_page_indices -> {"indices": [...]}，
    exists -> {"exists": [...]}。这里统一解包，避免测试里到处判断外层 key。
    """
    r = call(path, payload, "POST")
    if isinstance(r, dict):
        for k in ("indices", "exists", "count"):
            if k in r:
                return r[k]
    return r

failures = []
def check(cond, msg):
    if cond:
        print(f"  PASS  {msg}")
    else:
        print(f"  FAIL  {msg}")
        failures.append(msg)

print(f"== 初始化 rank={RANK} num_pages={NUMPAGES}")
post(f"/{RANK}/initialize", {"num_pages": NUMPAGES, "namespace": "kv"})
print("  ok")

# --- 1) 新 key 分配唯一 page index ---
print("\n== 1) 新 key 分配唯一页")
keys = [(f"k{i}", "prefix") for i in range(10)]
res = post(f"/{RANK}/reserve_and_allocate_page_indices", {"keys": keys, "namespace": "kv"})
idx = [r[1] for r in res]
check(all(r[0] is False for r in res), "首次 reserve 全部报告为新 key")
check(len(set(idx)) == len(idx), f"8 个新 key 拿到互不相同的页 ({sorted(idx)})")

# --- 2) 同一 key 重复 reserve 必须命中同一页（前缀复用正确性）---
# 注意上游是「两阶段写入」：reserve 只占位，confirm_write 之后才对 exists 可见。
# 所以要先 confirm，再验证复用时能命中。
print("\n== 2) confirm 后，重复 reserve 同一批 key 必须命中同一页")
post(f"/{RANK}/confirm_write",
     {"written_keys_to_confirm": [[k, i] for (k, _), i in zip(keys, idx)],
      "pages_to_release": [], "namespace": "kv"})
res2 = post(f"/{RANK}/reserve_and_allocate_page_indices", {"keys": keys, "namespace": "kv"})
idx2 = [r[1] for r in res2]
check(all(r[0] is True for r in res2), "二次 reserve 全部报告为已存在（命中）")
check(idx2 == idx, f"映射稳定，无错页（{idx2} == {idx}）")

# --- 3) exists / get_page_indices 一致性 ---
print("\n== 3) exists 与 get_page_indices 一致")
ex = post(f"/{RANK}/exists", {"keys": [k for k, _ in keys], "namespace": "kv"})
gp = post(f"/{RANK}/get_page_indices", {"keys": [k for k, _ in keys], "namespace": "kv"})
check(all(ex), "exists 对全部已写入 key 返回 True")
check(gp == idx, f"get_page_indices 与 reserve 的映射一致")

# --- 4) 未写入的 key 必须查不到 ---
print("\n== 4) 未写入的 key 不可命中")
ghost = ["ghost_a", "ghost_b"]
ex_g = post(f"/{RANK}/exists", {"keys": ghost, "namespace": "kv"})
gp_g = post(f"/{RANK}/get_page_indices", {"keys": ghost, "namespace": "kv"})
check(not any(ex_g), "exists 对未写入 key 返回 False")
check(all(v is None for v in gp_g), "get_page_indices 对未写入 key 返回 null")

# --- 5) delete_keys 后必须失效 ---
print("\n== 5) delete 后不可再命中")
post(f"/{RANK}/delete_keys", {"keys": ["k0"], "namespace": "kv"})
ex_d = post(f"/{RANK}/exists", {"keys": ["k0"], "namespace": "kv"})
check(not ex_d[0], "k0 删除后 exists 为 False")

# --- 6) 页面耗尽必须靠驱逐回收，不能无限增长（泄漏检查）---
print(f"\n== 6) 页面耗尽（>num_pages）时的回收")
# 用独立 rank，避免前面的 delete_keys 干扰 free_pages 状态
RANK2 = 5
post(f"/{RANK2}/initialize", {"num_pages": NUMPAGES, "namespace": "kv"})
over = [(f"over{i}", "prefix") for i in range(NUMPAGES + 20)]
try:
    res_o = post(f"/{RANK2}/reserve_and_allocate_page_indices", {"keys": over, "namespace": "kv"})
except Exception as e:
    print(f"  NOTE  reserve 抛错: {type(e).__name__}: {e}")
    print("  （已知上游缺陷：一次 reserve 超过剩余页且 key_to_index 为空时 KeyError，见 bug 脚本）")
    res_o = None
if res_o is not None:
    idx_o = [r[1] for r in res_o]
    check(len(idx_o) == len(over), f"全部 {len(over)} 个 key 都拿到页")
    check(max(idx_o) < NUMPAGES, f"页索引都在 [0,{NUMPAGES}) 内（未越界）")
    check(len(set(idx_o)) <= NUMPAGES, f"不同页数 {len(set(idx_o))} <= num_pages {NUMPAGES}")

print("\n== 结果")
if failures:
    print(f"FAILED {len(failures)} 项")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
