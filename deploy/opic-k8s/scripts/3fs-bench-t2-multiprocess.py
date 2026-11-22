"""T2 多进程并发写：模拟真实 TP=N 的落盘形态。

为什么必须单独测：
  本文此前的并发数据都是「**同一进程内**多 client」（线程）。
  生产 TP=8 是 **8 个独立进程**，每进程 `numjobs` 个 client。
  多进程与多线程的差别在于：
    - 每个进程各自 `make_ioring` / `make_iovec`，iov/ior 注册数按进程累加；
    - `/dev/shm` 是 Pod 级共享，多进程同时映射会叠加占用；
    - 历史上出现过并发客户端返回 `EIO`，需要确认在**干净挂载**下是否复现。

重要方法学教训（本脚本因此写成这样子）：
  如果 Pod 内的 fuse 挂载已经损坏（`Transport endpoint is not connected`），
  后续所有测试都会失败，且失败现象与「并发过多」**无法区分**。
  本人曾因此在坏挂载上连测，误判「8 进程必失败」。
  所以本脚本每轮开始前**先探测挂载健康度**，不健康就拒跑并给出处置办法。

用法（Pod 内）：
    python3 3fs-bench-t2-multiprocess.py            # 默认 1/2/4/8 进程
    python3 3fs-bench-t2-multiprocess.py 8          # 只测 8 进程
"""
import os, sys, types, time, multiprocessing as mp

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

MIB = 1024 * 1024
PAGE = 896 * 1024        # Qwen2.5-7B TP=1 page=16
ENTRIES = 8              # 生产默认
JOBS = 16                # 生产默认 numjobs
PAGES = 512              # 每 client 512 页 = 448 MiB / client
DIR = "/mnt/3fs/bench/multiproc"


def load_client():
    def lp(n, p):
        m = types.ModuleType(n); m.__file__ = p; sys.modules[n] = m
        exec(compile(open(p).read(), p, "exec"), m.__dict__); return m
    b = lp("_mp_base", BASE_MOD); l = lp("_mp_loader", LOADER)
    pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
    for s in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
              "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
        m = types.ModuleType(s); m.__path__ = []; sys.modules.setdefault(s, m)
    sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = b
    sys.modules["sglang.srt.utils.cpp_extension_loader"] = l
    c = lp("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
    return getattr(c, "Hf3fsUsrbioClient", None) or c.Hf3fsUsrBioClient


def mount_healthy():
    """真正的健康判据：能 stat 到 3fs-virt，而不是只读 /proc/mounts。"""
    try:
        return os.path.isdir("/mnt/3fs/3fs-virt") and os.path.exists("/mnt/3fs/3fs-virt/iovs")
    except OSError:
        return False


def worker(rank, q):
    try:
        import torch
        Client = load_client()
        cl = [Client(f"{DIR}/r{rank}c{k}.bin", PAGE * PAGES, PAGE, ENTRIES, 120)
              for k in range(JOBS)]
        n = PAGE // 2
        ts = [torch.full((n,), float((rank + k) % 251) + 0.5, dtype=torch.bfloat16)
              for k in range(JOBS)]
        offs = [i * PAGE for i in range(PAGES)]
        t0 = time.perf_counter()
        for i in range(0, PAGES, ENTRIES):
            batch_offs = offs[i:i + ENTRIES]
            for k in range(JOBS):
                r = cl[k].batch_write(batch_offs, [ts[k]] * len(batch_offs))
                if any(x != PAGE for x in r):
                    q.put(("short", rank, f"client={k} off={i} ret={r[:3]}")); return
        for c in cl:
            c.flush()
        dt = time.perf_counter() - t0
        bad = 0
        for k in range(JOBS):
            out = torch.zeros_like(ts[k])
            cl[k].batch_read([offs[0]], [out])
            if not torch.equal(out, ts[k]):
                bad += 1
        q.put(("ok", rank, dt, bad))
        for c in cl:
            try: c.close()
            except Exception: pass
    except Exception as e:
        q.put(("err", rank, f"{type(e).__name__}: {str(e)[:70]}", 0))


def run(nproc):
    if not mount_healthy():
        print(f"  ✗ 挂载已损坏，拒跑。处置：kubectl -n 3fs-bench delete pod 3fs-bench-t2 后重建")
        return None
    st = os.statvfs("/dev/shm")
    cap = st.f_blocks * st.f_frsize
    need = 2 * PAGE * ENTRIES * JOBS * nproc
    print(f"\n=== {nproc} 进程 x {JOBS} client = {nproc * JOBS} 个活跃 ioring 对 ===")
    print(f"  shm 需求 {need/MIB:.0f} MiB / 容量 {cap/MIB:.0f} MiB "
          f"({'够' if need <= cap else '不够'})")
    q = mp.Queue()
    ps = [mp.Process(target=worker, args=(r, q)) for r in range(nproc)]
    t0 = time.perf_counter()
    for p in ps: p.start()
    res = [q.get() for _ in ps]
    for p in ps: p.join()
    wall = time.perf_counter() - t0
    ok = [r for r in res if r[0] == "ok"]
    bad = sum(r[3] for r in ok)
    print(f"  成功 {len(ok)}/{nproc}, 读回不一致 {bad} 个 client")
    for st_, rank, *rest in res:
        if st_ != "ok":
            print(f"    失败 rank={rank}: {rest[0][:70]}")
    if ok:
        total = PAGE * PAGES * JOBS * len(ok)
        print(f"  聚合写 {total/MIB:.0f} MiB, 墙钟 {wall:.2f}s -> {total/MIB/wall:.0f} MiB/s")
    print(f"  挂载健康: {mount_healthy()}")
    return len(ok) == nproc


if __name__ == "__main__":
    os.makedirs(DIR, exist_ok=True)
    cases = [int(sys.argv[1])] if len(sys.argv) > 1 else [1, 2, 4, 8]
    for n in cases:
        run(n)
        if not mount_healthy():
            print("\n挂载已损坏，停止后续用例（需重建 Pod）")
            break
