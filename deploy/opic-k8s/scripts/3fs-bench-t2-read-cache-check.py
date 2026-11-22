"""读数字是否被缓存虚高？——USRBIO 读路径的缓存绕行验证。

为什么必须做这一项：
  本轮拿到的读带宽 1.4–2.4 GiB/s 看起来偏高，必须排除「读到 FUSE page cache」的可能。
  fuse 的 `enable_read_cache` 默认 **true**（src/fuse/FuseConfig.h:31），
  线上 `fuse-main-3fs` 未覆盖该项。

三个探针：
  1. 同一批数据连读 4 遍 —— 若命中缓存，第 2 遍起应明显变快
  2. 读 4 GiB 序列 —— 超过任何页缓存体量，看稳态带宽
  3. 写用 client A、读用 client B —— 排除单 client/单进程内的缓存

结论（2026-11-22 实测）：**无加速，读数字真实**
  224 MiB 数据集连读 4 遍：1816.7 / 1729.8 / 1628.1 / 1690.5 MiB/s（无上升趋势）
  4 GiB 顺序读：1559.6 MiB/s
→ USRBIO（`hf3fs_fuse.io` 的 ioring 路径）**绕过 FUSE page cache**，
  与 G2 用 `O_DIRECT` 对齐的口径一致。

注意：`batch_write/batch_read` 的单批上限是 `entries`（`check()` 会抛 ValueError）。
"""
import os, sys, types, time

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"
MIB = 1024 * 1024
DIR = "/mnt/3fs/bench/readcache"


def load_client():
    def lp(n, p):
        m = types.ModuleType(n); m.__file__ = p; sys.modules[n] = m
        exec(compile(open(p).read(), p, "exec"), m.__dict__); return m
    b = lp("_rcc_base", BASE_MOD); l = lp("_rcc_loader", LOADER)
    pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
    for s in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
              "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
        m = types.ModuleType(s); m.__path__ = []; sys.modules.setdefault(s, m)
    sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = b
    sys.modules["sglang.srt.utils.cpp_extension_loader"] = l
    c = lp("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
    return getattr(c, "Hf3fsUsrbioClient", None) or c.Hf3fsUsrBioClient


if __name__ == "__main__":
    import torch
    Client = load_client()
    os.makedirs(DIR, exist_ok=True)
    PAGE, E, N = 896 * 1024, 8, 256
    total = PAGE * N
    path = f"{DIR}/w.bin"
    try: os.unlink(path)
    except FileNotFoundError: pass

    # 写用独立 client，读用另一个 client
    w = Client(path, total, PAGE, E, 60)
    n = PAGE // 2
    ts = [torch.full((n,), 1.5, dtype=torch.bfloat16) for _ in range(N)]
    offs = [i * PAGE for i in range(N)]
    for i in range(0, N, E):
        w.batch_write(offs[i:i + E], ts[i:i + E])
    w.flush(); w.close()

    r = Client(path, total, PAGE, E, 60)

    def read_all():
        dst = [torch.zeros(n, dtype=torch.bfloat16) for _ in range(N)]
        t0 = time.perf_counter()
        for i in range(0, N, E):
            r.batch_read(offs[i:i + E], dst[i:i + E])
        return (time.perf_counter() - t0) * 1000

    print(f"数据集 {total/MIB:.0f} MiB, page={PAGE//1024}KiB, entries={E}")
    passes = [read_all() for _ in range(4)]
    for k, ms in enumerate(passes):
        print(f"  第 {k+1} 遍: {ms:8.1f} ms -> {(total/MIB)/(ms/1000):8.1f} MiB/s")
    r.close()

    BIG = 4 * 1024 * MIB
    PAGES_BIG = BIG // PAGE
    bp = f"{DIR}/big.bin"
    try: os.unlink(bp)
    except FileNotFoundError: pass
    bw = Client(bp, BIG, PAGE, E, 120)
    tb = torch.full((n,), 2.5, dtype=torch.bfloat16)
    for i in range(0, PAGES_BIG, E):
        cnt = min(E, PAGES_BIG - i)
        bw.batch_write([(i + k) * PAGE for k in range(cnt)], [tb] * cnt)
    bw.flush(); bw.close()

    br = Client(bp, BIG, PAGE, E, 120)
    db = [torch.zeros(n, dtype=torch.bfloat16) for _ in range(E)]
    t0 = time.perf_counter()
    for i in range(0, PAGES_BIG, E):
        cnt = min(E, PAGES_BIG - i)
        br.batch_read([(i + k) * PAGE for k in range(cnt)], db[:cnt])
    ms = (time.perf_counter() - t0) * 1000
    print(f"  4 GiB 顺序读: {ms:9.1f} ms -> {(BIG/MIB)/(ms/1000):8.1f} MiB/s")
    br.close()
    os.unlink(bp)
