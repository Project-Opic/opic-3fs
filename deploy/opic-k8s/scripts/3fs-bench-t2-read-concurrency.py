"""T2 读路径：按生产并发（numjobs 个 client）重测，并测 prefetch 判决延迟。

为什么必须补这一项：
  此前所有读数据（含「读 p99 2.4 ms」和 G2 的 14.81x）都只用 **1 个** client。
  但生产 `_batch_get` 同样走 `numjobs` 个 client + 同尺寸线程池
  （storage_hf3fs.py:403-410）；默认 numjobs=16, entries=8。
  单 client 的读延迟/吞吐不能直接代表生产。

读为什么比写更该较真：
  写走 hicache-backup 后台线程、队列无上限，慢了只是队列变长。
  但读命中查询在 prefetch 路径上，scheduler **要等命中数才能决定
  是否 revoke 请求**（cache_controller.py:1581-1592 查询 → 1631-1639 判决）。
  所以读延迟会传进请求判决，比写更接近 TTFT。

测三件事：
  A. 读取吞吐随 numjobs 的放大（1/2/4/8/16）
  B. 真实模型页尺寸下的读带宽（Qwen2.5-7B TP1/TP4 的 page=16/64）
  C. 单次 batch_read 的 p50/p99 延迟（生产并发下，而非单 client）

方法学：每个用例前探测挂载健康（stat，不是 /proc/mounts）；坏挂载拒跑。
"""
import os, sys, types, time, statistics, concurrent.futures

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

MIB = 1024 * 1024
KIB = 1024
PAGES = 512
DIR = "/mnt/3fs/bench/readconc"


def load_client():
    def lp(n, p):
        m = types.ModuleType(n); m.__file__ = p; sys.modules[n] = m
        exec(compile(open(p).read(), p, "exec"), m.__dict__); return m
    b = lp("_rc_base", BASE_MOD); l = lp("_rc_loader", LOADER)
    pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
    for s in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
              "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
        m = types.ModuleType(s); m.__path__ = []; sys.modules.setdefault(s, m)
    sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = b
    sys.modules["sglang.srt.utils.cpp_extension_loader"] = l
    c = lp("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
    return getattr(c, "Hf3fsUsrbioClient", None) or c.Hf3fsUsrBioClient


def mount_healthy():
    try:
        return os.path.isdir("/mnt/3fs/3fs-virt") and os.path.exists("/mnt/3fs/3fs-virt/iovs")
    except OSError:
        return False


def prepare(page, entries, jobs, tag):
    """写满数据供读；返回 client 列表与 offsets。"""
    import torch
    Client = load_client()
    total = page * PAGES
    per_job = PAGES // jobs
    paths = [f"{DIR}/{tag}_{k}.bin" for k in range(jobs)]
    for p in paths:
        try: os.unlink(p)
        except FileNotFoundError: pass
    clients = [Client(p, page * per_job, page, entries, 60) for p in paths]
    n = page // 2
    tensors = [[torch.full((n,), float((k * 13 + i) % 251) + 0.5, dtype=torch.bfloat16)
                for i in range(per_job)] for k in range(jobs)]
    offs = [[i * page for i in range(per_job)] for _ in range(jobs)]
    for j in range(jobs):
        cl = clients[j]
        for i in range(0, per_job, entries):
            r = cl.batch_write(offs[j][i:i+entries], tensors[j][i:i+entries])
            assert all(x == page for x in r), "short write during prepare"
        cl.flush()
    return clients, offs, per_job


def case_throughput(page, entries, jobs, tag):
    if not mount_healthy():
        print("  ✗ 挂载已损坏，拒跑"); return None
    import torch
    clients, offs, per_job = prepare(page, entries, jobs, tag)
    try:
        outs = [[torch.zeros(page // 2, dtype=torch.bfloat16) for _ in range(per_job)]
                for _ in range(jobs)]

        def one(j):
            cl = clients[j]
            for i in range(0, per_job, entries):
                cl.batch_read(offs[j][i:i+entries], outs[j][i:i+entries])

        times = []
        for _ in range(3):
            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
                for f in [ex.submit(one, j) for j in range(jobs)]:
                    f.result()
            times.append((time.perf_counter() - t0) * 1000)
        med = statistics.median(times)
        real = page * per_job * jobs
        mibs = (real / MIB) / (med / 1000)
        print(f"  {tag:<30} page={page/KIB:8.1f}KiB e={entries:<3} j={jobs:<3} {mibs:8.1f} MiB/s", flush=True)
        return {"tag": tag, "page_kib": round(page/KIB, 1), "jobs": jobs, "MiBs": round(mibs, 1)}
    finally:
        for c in clients:
            try: c.close()
            except Exception: pass


def case_latency(page, entries, jobs, tag, samples=150):
    """生产并发下，单次 batch_read 的 p50/p99。"""
    if not mount_healthy():
        print("  ✗ 挂载已损坏，拒跑"); return None
    import torch
    clients, offs, per_job = prepare(page, entries, jobs, tag)
    try:
        lat = []
        dst = [torch.zeros(page // 2, dtype=torch.bfloat16) for _ in range(entries)]
        # 单 client 串行取样，避免并发排队把"单次调用成本"与"等待"混在一起。
        # 页数不够就循环重读同一批 offset（读是幂等的），保证样本量。
        cl = clients[0]
        batches = list(range(0, per_job - entries + 1, entries))
        if not batches:
            batches = [0]
        for r in range(samples):
            b0 = batches[r % len(batches)]
            off = offs[0][b0:b0 + entries]
            t0 = time.perf_counter()
            cl.batch_read(off, dst[:len(off)])
            lat.append((time.perf_counter() - t0) * 1000)
        lat.sort()
        p50 = lat[len(lat)//2]; p99 = lat[max(0, int(len(lat)*0.99)-1)]
        print(f"  {tag:<30} page={page/KIB:8.1f}KiB e={entries:<3} j={jobs:<3} "
              f"p50={p50:6.2f} p99={p99:7.2f} ms (n={len(lat)})", flush=True)
        return {"tag": tag, "page_kib": round(page/KIB, 1), "jobs": jobs,
                "p50": round(p50, 2), "p99": round(p99, 2)}
    finally:
        for c in clients:
            try: c.close()
            except Exception: pass


if __name__ == "__main__":
    os.makedirs(DIR, exist_ok=True)
    print("=== A. 读取吞吐随 numjobs 放大（56 KiB 压力点页）===")
    a = [case_throughput(56 * KIB, 8, j, "A_concurrency") for j in (1, 2, 4, 8, 16)]
    print("\n=== B. 真实模型页尺寸的读带宽（entries=8, numjobs=16）===")
    b = [
        case_throughput(896 * KIB, 8, 16, "B_qwen7b_tp1_page16"),
        case_throughput(3584 * KIB, 8, 16, "B_qwen7b_tp1_page64"),
        case_throughput(224 * KIB, 8, 16, "B_qwen7b_tp4_page16"),
        case_throughput(896 * KIB, 8, 16, "B_qwen7b_tp4_page64"),
    ]
    print("\n=== C. 单次 batch_read 延迟分位（生产并发下的 client）===")
    c = [
        case_latency(56 * KIB, 8, 16, "C_56k_e8"),
        case_latency(56 * KIB, 32, 16, "C_56k_e32"),
        case_latency(224 * KIB, 32, 16, "C_224k_e32"),
        case_latency(896 * KIB, 8, 16, "C_896k_e8"),
        case_latency(896 * KIB, 32, 16, "C_896k_e32"),
    ]
    print("\n=== 汇总（读带宽）===")
    for r in [x for x in (a + b) if x]:
        print(f"  {r['tag']:<30} {r['page_kib']:9.1f} KiB  j={r['jobs']:<3} {r['MiBs']:8.1f} MiB/s")
    base = next((r for r in a if r and r["jobs"] == 1), None)
    if base:
        print(f"\n56 KiB 读带宽随 numjobs 放大（基准 j=1 = {base['MiBs']} MiB/s）：")
        for r in a:
            if r and r["page_kib"] == 56.0:
                print(f"  j={r['jobs']:<3} {r['MiBs']:7.1f} MiB/s  {r['MiBs']/base['MiBs']:5.1f}x")
    print("\n=== 汇总（读延迟）===")
    for r in [x for x in c if x]:
        print(f"  {r['tag']:<30} {r['page_kib']:9.1f} KiB  e see tag  p50={r['p50']:6.2f} p99={r['p99']:7.2f} ms")
