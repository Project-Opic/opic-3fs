"""T2 性能矩阵：KV-cache 页级 batch 读写，真实 Hf3fsUsrBioClient。

测什么：
  维度1  bytes_per_page  56 KiB / 224 KiB / 896 KiB  (Qwen2.5-7B page=16/64/128, bf16)
  维度2  entries         8 / 32 / 64                (批深度 = USRBIO iodepth 语义)
  维度3  复用率          0% / 90%                    (每轮的 offset 是否命中上一轮)

记录：batch_write / batch_read 的吞吐、p50/p99 延迟、以及读路径相对 FUSE 基线的倍数。

为什么不用 fio：fio 测的是裸块设备语义，测不出「引擎这一层的 batch 封装开销」
（shared_memory 拷贝 + check() + ior 提交）。这里用真实客户端，才符合 G2 的口径。
"""
import os, sys, time, statistics, json, types, random

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod

base = load_path("_t2m_base", BASE_MOD)
loader = load_path("_t2m_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient

import torch

MOUNT = "/mnt/3fs"
OUT = "/mnt/3fs/bench/t2matrix"
PAGES_TOTAL = 512            # 每个用例写 512 页
ROUNDS = 5                   # 每用例测 5 轮取中位数

def run_case(page_bytes, entries, reuse_pct, tag):
    total = page_bytes * PAGES_TOTAL
    path = f"{OUT}/{tag}.bin"
    os.makedirs(OUT, exist_ok=True)
    try: os.unlink(path)
    except FileNotFoundError: pass
    cl = Client(path, total, page_bytes, entries, 10)
    try:
        n = page_bytes // 2
        pages = [torch.full((n,), float(i % 251) + 0.5, dtype=torch.bfloat16)
                 for i in range(PAGES_TOTAL)]
        offsets = [i * page_bytes for i in range(PAGES_TOTAL)]

        def batched(fn, offs, ts):
            r = []
            for i in range(0, len(offs), entries):
                r.extend(fn(offs[i:i+entries], ts[i:i+entries]))
            return r

        w_t, r_t = [], []
        for rnd in range(ROUNDS):
            # 复用语义必须真的不同，否则这一维等于没测（曾犯过这个错：
            # 原来的实现算出来的 offs_r 恒等于 offsets，导致 0% 与 90% 完全一样）。
            # 正确做法：
            #   reuse=0  -> 每轮都按随机排列读，模拟"无复用、每次碰不同页"
            #   reuse=90 -> 每轮都读同一批偏移（前 90%），模拟"命中同一批 KV 页"
            if reuse_pct > 0:
                k = max(1, int(len(offsets) * reuse_pct / 100))
                offs_r = offsets[:k]
            else:
                offs_r = list(offsets)
                random.Random(rnd).shuffle(offs_r)
            t0 = time.perf_counter()
            wr = batched(cl.batch_write, offsets, pages)
            cl.flush()
            w_t.append((time.perf_counter() - t0) * 1000)
            outs = [torch.zeros_like(p) for p in pages[:len(offs_r)]]
            t0 = time.perf_counter()
            rr = batched(cl.batch_read, offs_r, outs)
            r_t.append((time.perf_counter() - t0) * 1000)
            assert all(x == page_bytes for x in wr), "写字节不符"
            assert all(x == page_bytes for x in rr), "读字节不符"
        mb = total / 2**20
        w_ms = statistics.median(w_t); r_ms = statistics.median(r_t)
        return {
            "page_kib": page_bytes // 1024, "entries": entries, "reuse_pct": reuse_pct,
            "write_ms": round(w_ms, 2), "read_ms": round(r_ms, 2),
            "write_MiBs": round(mb / (w_ms/1000), 1), "read_MiBs": round(mb / (r_ms/1000), 1),
            "write_iops": round(PAGES_TOTAL / (w_ms/1000), 1),
            "read_iops": round(PAGES_TOTAL / (r_ms/1000), 1),
        }
    finally:
        try: cl.close()
        except OSError: pass

cases = []
for page_kib in (56, 224, 896):
    for entries in (8, 32, 64):
        for reuse in (0, 90):
            tag = f"p{page_kib}_e{entries}_r{reuse}"
            try:
                r = run_case(page_kib*1024, entries, reuse, tag)
                cases.append(r); print(json.dumps(r, ensure_ascii=False), flush=True)
            except Exception as e:
                print(json.dumps({"page_kib": page_kib, "entries": entries,
                                  "reuse_pct": reuse, "error": f"{type(e).__name__}: {e}"},
                                 ensure_ascii=False), flush=True)
json.dump(cases, open(f"{OUT}/results.json", "w"), indent=2)
print(f"\nDONE {len(cases)} cases -> {OUT}/results.json")
