"""T2-写路径：「把连续页合并成一个 iov」这条优化路线能不能用？

背景（见 3fs-bench-t2-write-coalesce.py）：
  写吞吐近似线性于 **iov 个数**，所以除了加大页，还可以把物理连续的页
  合并成一个 iov。但这条路只有在元数据分配器给出的 page_index 恰好连续时才会触发。

本脚本只抽取 `RankMetadata` 单个类体执行（不导入整个模块，避开 fastapi/aiohttp 依赖链），
算法与线上 mini_3fs_metadata_server.py 完全一致，模拟三种负载：

  A 冷启动        ：free_pages.pop() 从尾部取 → 倒序连续，可合并
  B 稳态 churn    ：分配/确认/删 30% 交错 → 页号碎片化
  C 变长批次+驱逐 ：不同 entries 交错分配，制造空洞

判据：
  平均段长 -> 1.0 表示每个 iov 只能放 1 页，合并路线无效。
"""
import ast, sys, threading, random
from collections import OrderedDict
from typing import List, Tuple, Optional, Dict

PATH = "/src/python/sglang/srt/mem_cache/storage/hf3fs/mini_3fs_metadata_server.py"
src = open(PATH).read()
tree = ast.parse(src)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RankMetadata")
ns = dict(threading=threading, OrderedDict=OrderedDict, List=List, Tuple=Tuple,
          Optional=Optional, Dict=Dict)
exec(compile(ast.Module(body=[cls], type_ignores=[]), PATH, "exec"), ns)
RankMetadata = ns["RankMetadata"]

NUM_PAGES = 65536
BLOCK = 64


def runs_of(idxs):
    """切成连续段（升序或降序都算连续），返回段长列表。"""
    out, cur = [], 1
    for a, b in zip(idxs, idxs[1:]):
        if b - a == 1 or a - b == 1:
            cur += 1
        else:
            out.append(cur); cur = 1
    out.append(cur)
    return out


def report(name, batches):
    allruns = [r for b in batches for r in runs_of(b)]
    iovs = len(allruns)
    pages = sum(len(b) for b in batches)
    desc = sum(1 for b in batches if len(b) > 1 and b[0] - b[1] == 1)
    print(f"{name:<26} 批次={len(batches):<5} 页={pages:<6} iov={iovs:<6} "
          f"平均段长={pages/iovs:5.2f} 最长段={max(allruns):<4} 倒序批次={desc}/{len(batches)}")


md = RankMetadata(NUM_PAGES); batches = []
for blk in range(200):
    keys = [(f"k{blk}-{i}", "") for i in range(BLOCK)]
    res = md.reserve_and_allocate_page_indices(keys)
    md.confirm_write([(keys[i][0], res[i][1]) for i in range(len(keys))], [])
    batches.append([r[1] for r in res])
report("A 冷启动顺序分配", batches)

md2 = RankMetadata(NUM_PAGES); live = []; batches2 = []
for epoch in range(400):
    keys = [(f"e{epoch}-{i}", "") for i in range(BLOCK)]
    res = md2.reserve_and_allocate_page_indices(keys)
    md2.confirm_write([(keys[i][0], res[i][1]) for i in range(len(keys))], [])
    live.extend(k for k, _ in keys)
    batches2.append([r[1] for r in res])
    if len(live) > 2000:
        for j in sorted(random.Random(epoch).sample(range(len(live)), len(live) // 3), reverse=True):
            md2.delete_keys([live[j]]); live.pop(j)
report("B 稳态churn(删30%)", batches2[200:])

md3 = RankMetadata(NUM_PAGES); live3 = []; batches3 = []
rnd = random.Random(11)
for epoch in range(600):
    nb = rnd.choice([1, 4, 16, 64])
    keys = [(f"f{epoch}-{i}", "") for i in range(nb)]
    res = md3.reserve_and_allocate_page_indices(keys)
    md3.confirm_write([(keys[i][0], res[i][1]) for i in range(len(keys))], [])
    live3.extend(k for k, _ in keys)
    batches3.append([r[1] for r in res])
    if len(live3) > 1500:
        for j in sorted(rnd.sample(range(len(live3)), 400), reverse=True):
            md3.delete_keys([live3[j]]); live3.pop(j)
report("C 变长批次+驱逐", batches3[200:])
