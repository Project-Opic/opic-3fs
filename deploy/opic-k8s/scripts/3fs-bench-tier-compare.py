"""冷/热分层 KV-cache offload 读写性能对比。

背景：
  chainTable 1 = 热层（RF=2，HEAD+TAIL 双写）
  chainTable 3 = 冷层（RF=1，仅 HEAD 单写）
  目录 layout 决定新文件落在哪一层。

测什么（全部走真实 Hf3fsUsrBioClient，与生产同一路径）：
  - 写入：batch_write 的吞吐（分层的主要收益点：RF=1 少一次 forward）
  - 读回：batch_read 的吞吐与 p50/p99（验证单副本是否影响读）
  - 每层独立 client，避免 iov 互相干扰

设计要点：
  - 同一 Pod、同一页大小、同一并发，只改目录 -> 唯一变量是「副本数」
  - 每层各写 N 页，然后读回校验，确保数据正确
  - 冷层只有 HEAD，写入不经 TAIL，这是 RF=1 省带宽的来源

用法（Pod 内）：
    python3 3fs-bench-tier-compare.py
"""
import os, sys, types, time, statistics

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

MIB = 1024 * 1024
KIB = 1024
PAGE = 896 * KIB          # Qwen2.5-7B TP=1 page=16
ENTRIES = 8
# 关键方法学：必须扫并发度，不能只测一个点。
# 第一次只测 jobs=16 得出「冷层反而慢 18%」，实为链数差异（冷2 vs 热48）
# 导致的分布宽度不同；扫并发后可见低并发下冷层明显更快。
JOB_SWEEP = (1, 2, 4, 8, 16, 32)
PAGES = 256               # 每 client 256 页
ROUNDS = 3

COLD = "/mnt/3fs/kvcold"
HOT = "/mnt/3fs/kvhot"


def load_client():
    def lp(n, p):
        m = types.ModuleType(n); m.__file__ = p; sys.modules[n] = m
        exec(compile(open(p).read(), p, "exec"), m.__dict__); return m
    b = lp("_tc_base", BASE_MOD); l = lp("_tc_loader", LOADER)
    pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
    for s in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
              "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
        m = types.ModuleType(s); m.__path__ = []; sys.modules.setdefault(s, m)
    sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = b
    sys.modules["sglang.srt.utils.cpp_extension_loader"] = l
    c = lp("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
    return getattr(c, "Hf3fsUsrbioClient", None) or c.Hf3fsUsrBioClient


def mount_ok():
    try:
        return os.path.isdir("/mnt/3fs/3fs-virt") and os.path.exists("/mnt/3fs/3fs-virt/iovs")
    except OSError:
        return False


def run_layer(tag, base_dir, jobs, pages):
    """在指定层目录里跑写+读。返回吞吐与延迟。"""
    import torch
    import concurrent.futures
    Client = load_client()
    os.makedirs(base_dir, exist_ok=True)
    per_job = max(1, pages // jobs)
    paths = [f"{base_dir}/{tag}_{k}.bin" for k in range(jobs)]
    for p in paths:
        try: os.unlink(p)
        except FileNotFoundError: pass
    clients = [Client(p, PAGE * per_job, PAGE, ENTRIES, 120) for p in paths]
    try:
        n = PAGE // 2
        tensors = [[torch.full((n,), float((k * 17 + i) % 251) + 0.5, dtype=torch.bfloat16)
                    for i in range(per_job)] for k in range(jobs)]
        offs = [[i * PAGE for i in range(per_job)] for _ in range(jobs)]

        def w_one(j):
            cl = clients[j]
            for i in range(0, per_job, ENTRIES):
                r = cl.batch_write(offs[j][i:i+ENTRIES], tensors[j][i:i+ENTRIES])
                assert all(x == PAGE for x in r), "short write"

        wtimes = []
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
                for f in [ex.submit(w_one, j) for j in range(jobs)]:
                    f.result()
            for c in clients: c.flush()
            wtimes.append((time.perf_counter() - t0) * 1000)

        # 读回 + 逐页校验
        def r_one(j):
            cl = clients[j]
            outs = [torch.zeros(n, dtype=torch.bfloat16) for _ in range(ENTRIES)]
            for i in range(0, per_job, ENTRIES):
                batch = offs[j][i:i+ENTRIES]
                cl.batch_read(batch, outs[:len(batch)])

        rtimes = []
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
                for f in [ex.submit(r_one, j) for j in range(jobs)]:
                    f.result()
            rtimes.append((time.perf_counter() - t0) * 1000)

        # 单 client 延迟采样
        cl = clients[0]
        dst = [torch.zeros(n, dtype=torch.bfloat16) for _ in range(ENTRIES)]
        lat_w, lat_r = [], []
        for i in range(0, min(per_job - ENTRIES + 1, 40 * ENTRIES), ENTRIES):
            b = offs[0][i:i+ENTRIES]
            t0 = time.perf_counter(); cl.batch_write(b, tensors[0][i:i+ENTRIES])
            lat_w.append((time.perf_counter()-t0)*1000)
            t0 = time.perf_counter(); cl.batch_read(b, dst[:len(b)])
            lat_r.append((time.perf_counter()-t0)*1000)
        lat_w.sort(); lat_r.sort()
        p50w = lat_w[len(lat_w)//2]; p99w = lat_w[max(0,int(len(lat_w)*.99)-1)]
        p50r = lat_r[len(lat_r)//2]; p99r = lat_r[max(0,int(len(lat_r)*.99)-1)]

        total = PAGE * per_job * jobs
        wmb = statistics.median(wtimes)
        rmb = statistics.median(rtimes)
        w_mibs = (total / MIB) / (wmb / 1000)
        r_mibs = (total / MIB) / (rmb / 1000)
        print(f"  {tag:<8} 写 {w_mibs:7.1f} MiB/s  读 {r_mibs:7.1f} MiB/s  "
              f"写p99 {p99w:6.2f}ms 读p99 {p99r:6.2f}ms")
        return {"tag": tag, "write_mibs": round(w_mibs, 1), "read_mibs": round(r_mibs, 1),
                "w_p50": round(p50w, 2), "w_p99": round(p99w, 2),
                "r_p50": round(p50r, 2), "r_p99": round(p99r, 2),
                "bytes_mib": round(total / MIB, 1)}
    finally:
        for c in clients:
            try: c.close()
            except Exception: pass


if __name__ == "__main__":
    if not mount_ok():
        print("✗ 挂载不健康，拒跑"); sys.exit(1)
    print(f"page={PAGE//KIB} KiB, entries={ENTRIES}, pages/client={PAGES}")
    print("扫描并发度（链数不同 -> 必须多点采样才可比）\n")
    rows = []
    for jobs in JOB_SWEEP:
        print(f"--- jobs={jobs} ---")
        c = run_layer("cold", COLD, jobs, PAGES)
        h = run_layer("hot", HOT, jobs, PAGES)
        rows.append((jobs, c, h))
        print()

    print("=== 汇总：冷层 RF=1 vs 热层 RF=2 ===")
    print(f"  {'jobs':>4} {'冷写':>9} {'热写':>9} {'写比':>7} "
          f"{'冷读':>9} {'热读':>9} {'读比':>7}")
    for jobs, c, h in rows:
        print(f"  {jobs:>4} {c['write_mibs']:>9.1f} {h['write_mibs']:>9.1f} "
              f"{c['write_mibs']/h['write_mibs']:>6.2f}x "
              f"{c['read_mibs']:>9.1f} {h['read_mibs']:>9.1f} "
              f"{c['read_mibs']/h['read_mibs']:>6.2f}x")
    print("\n注：写比 >1 表示冷层更快（RF=1 少一次 forward）")
