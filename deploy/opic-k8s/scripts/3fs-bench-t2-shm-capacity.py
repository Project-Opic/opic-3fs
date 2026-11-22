"""验证 `/dev/shm` 容量契约：每个 client 都要自己那一份，不是共享一份。

背景（源码）：
  hf3fs_usrbio_client.py:88-93  每个 client 构造时都 create 两块 shm：
      shm_r = SharedMemory(size=bytes_per_page * entries, create=True)
      shm_w = SharedMemory(size=bytes_per_page * entries, create=True)
  storage_hf3fs.py:240-242      生产创建 numjobs 个 client（默认 16）

所以真实常驻 shm = 2 x bytes_per_page x entries x numjobs。
decisions.md 里写的 `page x entries x 2` **漏了 numjobs**，按它配 /dev/shm 会差 16 倍。

实测方式：在给定 /dev/shm 上限下，逐步增加 client 数，记录：
  - 何时开始失败（预期：总需求超过 tmpfs 容量时）
  - 失败形态（是 Python 异常还是进程直接死掉）
不写入任何 3FS 数据，只构造 client（构造函数里就会分配 shm）。
"""
import os, sys, types, subprocess

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"


def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod


base = load_path("_shm_base", BASE_MOD)
loader = load_path("_shm_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient

MIB = 1024 * 1024
PAGE = 896 * 1024           # Qwen2.5-7B TP=1 page=16
ENTRIES = 8


def shm_used():
    """从 /proc/meminfo 的 Shmem 读不到 tmpfs 挂载用量，直接 statvfs。"""
    st = os.statvfs("/dev/shm")
    return (st.f_blocks - st.f_bfree) * st.f_frsize, st.f_blocks * st.f_frsize


def try_clients(n):
    """构造 n 个 client，返回 (成功数, 异常)。"""
    made = []
    try:
        for i in range(n):
            made.append(Client(f"/mnt/3fs/bench/shmcap/{i}.bin", PAGE * 64, PAGE, ENTRIES, 10))
        return n, None
    except Exception as e:
        return len(made), f"{type(e).__name__}: {e}"
    finally:
        for c in made:
            try: c.close()
            except Exception: pass


if __name__ == "__main__":
    os.makedirs("/mnt/3fs/bench/shmcap", exist_ok=True)
    used, total = shm_used()
    per_client = 2 * PAGE * ENTRIES
    print(f"/dev/shm 总容量 {total/MIB:.0f} MiB, 初始已用 {used/MIB:.1f} MiB")
    print(f"page={PAGE//1024} KiB, entries={ENTRIES} -> 每 client {per_client/MIB:.1f} MiB")
    print(f"按 decisions.md 旧公式（漏 numjobs）推出的需求 {per_client/MIB:.1f} MiB\n")
    print(f"{'client 数':>9}{'理论需求':>11}{'成功':>7}  结果")
    for n in (1, 2, 8, 16, 32, 64, 128):
        need = per_client * n
        ok, err = try_clients(n)
        print(f"{n:>9}{need/MIB:>9.1f} MiB{ok:>7}  {'OK' if err is None else err[:60]}")
        if err is not None and ok < n:
            print(f"\n  >>> 失败点在 n={n}（理论 {need/MIB:.1f} MiB vs 容量 {total/MIB:.0f} MiB）")
            print(f"  >>> 真实公式 2 x page x entries x numjobs = {ok+1} 个即需 {(per_client*(ok+1))/MIB:.1f} MiB")
            break
