"""T2-写路径机制判定：瓶颈是「页大小」还是「iov 数量」？

背景：T2 矩阵写带宽随页大小近似上升
（56 KiB → 20.6、224 KiB → 139、512 KiB → 385、1 MiB → 650 MiB/s），
而 entries 从 8 提到 64 **完全不变**。后者是关键：若每 iov 成本能被批深度摊薄，
提 entries 就该变快；不变说明提交是串行生效的，指向「每个 iov 有固定提交成本」。

注意：T2 矩阵是**固定页数（512 页）**而不是固定总字节，所以页间的直接比较
本身就混入了总字节差异。本脚本改成**固定总字节（28 MiB）**，只改 iov 数，
才能把「页大小」和「iov 数」两个变量分开。

如果成立，那么降 iov 数还有第二条路：**把物理连续的页合并成一个 iov**。
这不需要改 page_size，也不需要改 KV-cache 语义。

本脚本固定 page=56 KiB、总 512 页（28 MiB）、entries=64，只改变：

  per_page   ：每页一个 iov（= 上游 Hf3fsUsrBioClient.batch_write 的现有行为）
  coalesce_K ：同一批内，每 K 个连续页合成一个 iov（K=2,4,8,16,32,64）
  scattered  ：页偏移打散，只能每页一个 iov（模拟碎片化，无法合并）

判据：
  若 coalesce_K 的带宽 ≈ per_page × K（直到链路上限），则瓶颈是 iov 数；
  若各 K 都一样，则瓶颈确实是页大小/字节。

注意：合并要求偏移在 K 页内严格连续，脚本会断言；不连续会直接失败而不是悄悄退化成逐页。
"""
import os, sys, time, statistics, types, random
from datetime import timedelta

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"


def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod


base = load_path("_t2c_base", BASE_MOD)
loader = load_path("_t2c_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient
hf3fs_utils = cli.hf3fs_utils

import torch

MOUNT = "/mnt/3fs"
OUT = "/mnt/3fs/bench/t2coalesce"
PAGE = 56 * 1024
ENTRIES = 64
PAGES = 512
ROUNDS = 5


def write_runs(cl, pages, offs, k):
    """按每 k 个连续页一个 iov 写入。返回实际 iov 数。"""
    n_iov = 0
    for i in range(0, len(pages), ENTRIES):
        bp = pages[i:i + ENTRIES]
        bo = offs[i:i + ENTRIES]
        hf3fs_utils.write_shm(bp, cl.shm_w_tensor)
        current = 0
        runs = []
        j = 0
        while j < len(bp):
            take = min(k, len(bp) - j)
            if take > 1:
                # 必须严格连续，否则合并是错的（会写坏相邻页）
                for m in range(j, j + take - 1):
                    assert bo[m + 1] - bo[m] == PAGE, "offsets not contiguous"
            size = take * PAGE
            cl.ior_w.prepare(cl.iov_w[current:current + size], False, cl.file, bo[j])
            current += size
            runs.append(size)
            n_iov += 1
            j += take
        resv = cl.ior_w.submit().wait(
            min_results=len(runs), timeout=timedelta(seconds=cl.client_timeout)
        )
        assert len(resv) == len(runs), f"expected {len(runs)} results, got {len(resv)}"
        assert all(r.result == sz for r, sz in zip(resv, runs)), "short write"
    return n_iov


def one_case(tag, k, scattered=False):
    path = f"{OUT}/{tag}.bin"
    total = PAGE * PAGES
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    cl = Client(path, total, PAGE, ENTRIES, 30)
    try:
        n = PAGE // 2
        pages = [torch.full((n,), float(i % 251) + 0.5, dtype=torch.bfloat16) for i in range(PAGES)]
        offs = [i * PAGE for i in range(PAGES)]
        if scattered:
            random.Random(7).shuffle(offs)
        times, iovs = [], 0
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            iovs = write_runs(cl, pages, offs, 1 if scattered else k)
            cl.flush()
            times.append((time.perf_counter() - t0) * 1000)
        med = statistics.median(times)
        mb = total / 2**20
        mibs = mb / (med / 1000)
        print(f"  {tag:<18} iovs={iovs:<4} {med:8.1f} ms   {mibs:8.1f} MiB/s")
        return {"case": tag, "k": k, "scattered": scattered, "iovs": iovs,
                "ms": round(med, 1), "MiBs": round(mibs, 1)}
    finally:
        try:
            cl.close()
        except OSError:
            pass


def verify():
    """合并写入后，逐页读回比对，确认没有写坏相邻页。"""
    tag = "verify"
    path = f"{OUT}/{tag}.bin"
    total = PAGE * PAGES
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    cl = Client(path, total, PAGE, ENTRIES, 30)
    try:
        n = PAGE // 2
        pages = [torch.full((n,), float(i % 251) + 0.5, dtype=torch.bfloat16) for i in range(PAGES)]
        offs = [i * PAGE for i in range(PAGES)]
        write_runs(cl, pages, offs, 8)
        cl.flush()
        bad = 0
        for i in range(PAGES):
            out = torch.zeros_like(pages[i])
            cl.batch_read([offs[i]], [out])
            if not torch.equal(out, pages[i]):
                bad += 1
        print(f"  verify(coalesce K=8): {PAGES - bad}/{PAGES} 页一致")
        return bad == 0
    finally:
        try:
            cl.close()
        except OSError:
            pass


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    print(f"page={PAGE // 1024} KiB, pages={PAGES}, total={PAGE * PAGES // 2**20} MiB, entries={ENTRIES}")
    ok = verify()
    rows = [one_case("per_page", 1)]
    for k in (2, 4, 8, 16, 32, 64):
        rows.append(one_case(f"coalesce_{k}", k))
    rows.append(one_case("scattered", 1, scattered=True))
    print("\n=== 汇总 ===")
    base_mibs = rows[0]["MiBs"]
    for r in rows:
        print(f"  {r['case']:<18} {r['MiBs']:8.1f} MiB/s   {r['MiBs'] / base_mibs:5.1f}x vs per_page")
    print("RESULT:", "PASS" if ok else "FAIL")
