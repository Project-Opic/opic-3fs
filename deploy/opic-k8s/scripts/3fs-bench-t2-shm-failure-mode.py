"""`/dev/shm` 不够时到底怎么失败？两种形态必须分清，否则排查会走错方向。

本仓库原先只有一句「超了直接 SIGSEGV」，实测发现有两种形态，触发条件不同：

  A. **构造期**（client 的 shm 总量 > tmpfs 容量）
     -> 抛 Python 异常（实测 `ConnectionAbortedError: [Errno 103]`），
        同时 iovec 析构时 `os.unlink` 返回 `EIO`（[Errno 107]），刷一堆噪声。
        这类失败**看得见**，但容易被误判成 3FS 故障。

  B. **使用期**（shm 分得下，但 `write_shm` 要写的量超过 iov 大小）
     -> 越界写，**SIGSEGV，进程直接死**，没有任何 Python 异常。
        这就是当初把 /dev/shm 从 64 MiB 放大时才发现的形态。

两种形态都会让**本 Pod 内的 fuse 挂载变成 `Transport endpoint is not connected`**，
必须删 Pod 重建才能恢复（宿主机上的 fuse DS 不受影响，已实测 restartCount 仍为 0）。
所以本脚本把 A / B 放在**独立子进程**里跑，跑完立刻报告挂载健康度。

用法：
    python3 3fs-bench-t2-shm-failure-mode.py          # 跑 A 和 B
    python3 3fs-bench-t2-shm-failure-mode.py --stage-a
    python3 3fs-bench-t2-shm-failure-mode.py --stage-b
"""
import os, sys, types, subprocess

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

MIB = 1024 * 1024
DIR = "/mnt/3fs/bench/shmfm"


def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod


def load_client():
    base = load_path("_fm_base", BASE_MOD)
    loader = load_path("_fm_loader", LOADER)
    pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
    for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
                "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
        m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
    sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
    sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
    cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
    return cli, (getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient)


def shm_cap():
    st = os.statvfs("/dev/shm")
    return st.f_blocks * st.f_frsize


def mount_ok():
    try:
        with open("/proc/mounts") as f:
            return sum(1 for ln in f if "hf3fs" in ln) > 0
    except OSError:
        return False


def stage_a():
    """构造期耗尽：一直建 client 直到失败。page x entries 刻意取小，只让总量超。"""
    _, Client = load_client()
    page, entries = 896 * 1024, 8
    per = 2 * page * entries
    cap = shm_cap()
    print(f"  /dev/shm={cap/MIB:.0f} MiB, 每 client={per/MIB:.1f} MiB, 理论上限 {cap//per} 个")
    os.makedirs(DIR, exist_ok=True)
    made = []
    try:
        for i in range(cap // per + 20):
            made.append(Client(f"{DIR}/{i}.bin", page * 64, page, entries, 10))
    except Exception as e:
        print(f"  第 {len(made)+1} 个 client 失败: {type(e).__name__}: {str(e)[:80]}")
    print(f"  成功构造 {len(made)} 个，累计 {len(made)*per/MIB:.0f} MiB")
    print(f"  挂载仍可用: {mount_ok()}")
    return 0


def stage_b():
    """使用期越界：单个 client 的 shm 比 write_shm 要写的量小。"""
    cli, Client = load_client()
    import torch
    page, entries = 896 * 1024, 8
    cap = shm_cap()
    print(f"  单 client 需要 {2*page*entries/MIB:.0f} MiB, /dev/shm={cap/MIB:.0f} MiB")
    os.makedirs(DIR, exist_ok=True)
    cl = Client(f"{DIR}/b.bin", page * 64, page, entries, 10)
    n = page // 2
    pages = [torch.full((n,), 1.5, dtype=torch.bfloat16) for _ in range(entries)]
    print("  调 write_shm ...", flush=True)
    cli.hf3fs_utils.write_shm(pages, cl.shm_w_tensor)
    print("  write_shm 正常返回（未崩溃）")
    return 0


def run_child(arg):
    r = subprocess.run([sys.executable, __file__, arg], capture_output=True, text=True)
    sig = {-11: "SIGSEGV", -6: "SIGABRT"}.get(r.returncode, str(r.returncode))
    print(f"  returncode={sig}")
    for line in (r.stdout or "").splitlines():
        if line.strip():
            print(f"  | {line[:96]}")
    errs = [l for l in (r.stderr or "").splitlines() if "Error" in l or "error" in l]
    if errs:
        print(f"  | (stderr) {errs[0][:96]}")
    return r.returncode


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--stage-a":
        sys.exit(stage_a())
    if len(sys.argv) > 1 and sys.argv[1] == "--stage-b":
        sys.exit(stage_b())

    print("=== A. 构造期耗尽（子进程）===")
    run_child("--stage-a")
    print(f"  父进程看到的挂载: {'可用' if mount_ok() else '已断开'}")
    print("\n=== B. 使用期越界（子进程）===")
    if not mount_ok():
        print("  跳过：挂载已断开，需重启 Pod 后再跑 stage B")
    else:
        run_child("--stage-b")
        print(f"  父进程看到的挂载: {'可用' if mount_ok() else '已断开'}")
