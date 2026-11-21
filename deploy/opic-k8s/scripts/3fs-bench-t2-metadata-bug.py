"""复现 mini_3fs_metadata_server 的页面耗尽缺陷（HTTP 500）。

缺陷位置：mini_3fs_metadata_server.py::RankMetadata.reserve_and_allocate_page_indices
  for i, (key, prefix_key) in new_keys_to_process:
      if len(self.free_pages) > 0:
          page_index = self.free_pages.pop()
      else:
          page_index = self.key_to_index.popitem(last=False)[1]   # <-- 此处
      results[i] = (False, page_index)

当 free_pages 为空 **且** key_to_index 也为空时，popitem 抛 KeyError('dictionary is empty')，
FastAPI 转成 500。触发条件（很容易在真实场景出现）：
  1. num_pages 个页全部被预留/写入；
  2. 这些 key 之后被 delete_keys（页回到 free_pages，但 key_to_index 清空）；
  3. 再进行一次 reserve —— 若一次 reserve 的 key 数 > 剩余 free_pages，就会走到 popitem。

含义：**该元数据服务不能作为生产组件**（上游自己也标注了 Todo）。生产必须用
带持久化与真实淘汰策略的实现，或保证容量不会被打满。
"""
import json, os, sys, urllib.request, urllib.error

BASE = os.environ.get("META_URL", "http://127.0.0.1:18001")
RANK = int(__import__("os").environ.get("RANK", "7"))
NP = int(__import__("os").environ.get("NP", "8"))

def post(p, d):
    req = urllib.request.Request(BASE + p, data=json.dumps(d).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        b = r.read().decode()
        return json.loads(b) if b else None

print(f"1) initialize num_pages={NP}")
post(f"/{RANK}/initialize", {"num_pages": NP, "namespace": "kv"})

print("2) 占满全部页并 confirm")
keys = [(f"x{i}", "p") for i in range(NP)]
r = post(f"/{RANK}/reserve_and_allocate_page_indices", {"keys": keys, "namespace": "kv"})["indices"]
post(f"/{RANK}/confirm_write",
     {"written_keys_to_confirm": [[k, i] for (k, _), (_, i) in zip(keys, r)],
      "pages_to_release": [], "namespace": "kv"})
print(f"   占用的页: {[i for _, i in r]}")

print("3) 删除全部 key（页应回到 free_pages，key_to_index 变空）")
post(f"/{RANK}/delete_keys", {"keys": [k for k, _ in keys], "namespace": "kv"})

# 关键：delete 之后 free_pages 有 NP 个、key_to_index 为空。
# 此时一次 reserve 超过 NP 个新 key，第 NP+1 个必然走 popitem(空字典) -> KeyError。
print(f"4) delete 后 free_pages={NP}、key_to_index 为空；一次 reserve {NP*3} 个新 key —— 预期触发 500")
over = [(f"y{i}", "p") for i in range(NP * 3)]
try:
    rr = post(f"/{RANK}/reserve_and_allocate_page_indices", {"keys": over, "namespace": "kv"})
    print("   未报错，返回:", rr)
    print("RESULT: 缺陷未复现（该版本可能已修）")
    sys.exit(0)
except urllib.error.HTTPError as e:
    print(f"   HTTP {e.code} —— 缺陷已复现")
    body = e.read().decode()[:200]
    print("   body:", body)
    print("RESULT: BUG_REPRODUCED")
    sys.exit(2)
