"""T2-写路径：并发客户端（numjobs）与真实模型页尺寸。

为什么要单独一个脚本：
  T2 矩阵和 coalesce 实验都只用了 **1 个** Hf3fsUsrBioClient，而生产路径
  （storage_hf3fs.py:240-253 / 476-486）是 **numjobs 个独立 client + 同尺寸线程池**，
  每 entries 页提交一次 batch_write。默认 numjobs=16、entries=8。
  只测单 client 会把写带宽低估约 3 倍，并得出「56 KiB 必须加大 page」这种过度结论。

另一个必须纠正的事实（单位错误）：
  `56 KiB` 是 **bytes/token**，不是页大小。
    bytes/token = 2(K,V) x layers x kv_heads x head_dim x dtype_bytes
  Qwen2.5-7B(28/4/128/bf16) = 57 344 B = 56 KiB/token
  页大小 = bytes/token x page_size( tokens )  ->  kv/layout/mha.py:142 `page_size * entry_bytes()`
     page=16  -> 896 KiB    （不是 56 KiB）
     page=64  -> 3.5 MiB    （上游官方推荐，docs/README.md:63）
     page=128 -> 7 MiB

三个测量：
  A. 并发放大：56 KiB 页，numjobs=1/2/4/8/16
  B. 真实配置：Qwen2.5-7B TP1/TP4 的 page=16 与 page=64
  C. 写天花板：对齐大页 + 16 client，确认饱和点是共享资源而非页大小

用法（Pod 内）：
    python3 3fs-bench-t2-write-concurrency.py
"""
import os, sys, time, statistics, types, concurrent.futures

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"


def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod


base = load_path("_wc_base", BASE_MOD)
loader = load_path("_wc_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient

import torch

OUT = "/mnt/3fs/bench/writeconc"
KIB, MIB = 1024, 1024 * 1024
PAGES = 512
ROUNDS = 5


def run(page, entries, jobs, tag, rounds=ROUNDS):
    total = page * PAGES
    per_job = max(1, PAGES // jobs)
    paths = [f"{OUT}/{tag}_{k}.bin" for k in range(jobs)]
    for p in paths:
        try: os.unlink(p)
        except FileNotFoundError: pass
    clients = [Client(p, page * per_job, page, entries, 60) for p in paths]
    try:
        n = page // 2
        tensors = [[torch.full((n,), 1.5, dtype=torch.bfloat16) for _ in range(per_job)]
                   for _ in range(jobs)]
        offs = [[i * page for i in range(per_job)] for _ in range(jobs)]

        def one(j):
            cl = clients[j]
            for i in range(0, per_job, entries):
                r = cl.batch_write(offs[j][i:i + entries], tensors[j][i:i + entries])
                assert all(x == page for x in r), "short write"

        times = []
        for _ in range(rounds):
            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
                for f in [ex.submit(one, j) for j in range(jobs)]:
                    f.result()
            for cl in clients:
                cl.flush()
            times.append((time.perf_counter() - t0) * 1000)
        med = statistics.median(times)
        real = page * per_job * jobs
        mibs = (real / MIB) / (med / 1000)
        print(f"  {tag:<30} page={page/KIB:8.1f}KiB e={entries:<3} j={jobs:<3} "
              f"{mibs:8.1f} MiB/s", flush=True)
        return {"tag": tag, "page_kib": round(page / KIB, 1), "entries": entries,
                "jobs": jobs, "MiBs": round(mibs, 1)}
    finally:
        for cl in clients:
            try: cl.close()
            except Exception: pass


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    rows = []
    print("=== A. 并发放大（56 KiB 页, entries=8） ===")
    for j in (1, 2, 4, 8, 16):
        rows.append(run(56 * KIB, 8, j, "A_concurrency"))
    print("\n=== B. 真实模型配置（entries=8, numjobs=16） ===")
    rows += [
        run(896 * KIB, 8, 16, "B_qwen7b_tp1_page16"),
        run(3584 * KIB, 8, 16, "B_qwen7b_tp1_page64"),
        run(224 * KIB, 8, 16, "B_qwen7b_tp4_page16"),
        run(896 * KIB, 8, 16, "B_qwen7b_tp4_page64"),
    ]
    print("\n=== C. 写天花板（对齐大页） ===")
    rows += [
        run(1024 * KIB, 8, 16, "C_aligned_1m"),
        run(4096 * KIB, 1, 16, "C_aligned_4m"),
    ]
    print("\n=== 汇总 ===")
    for r in rows:
        print(f"  {r['tag']:<30} {r['page_kib']:9.1f} KiB  j={r['jobs']:<3} {r['MiBs']:8.1f} MiB/s")
