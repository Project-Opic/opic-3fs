#!/usr/bin/env python3
"""为 GC 回收实验生成/删除定量的文件。

在 3FS 挂载点内运行（Pod 内，见 kvcache-bench-pod.yaml）：

    python3 3fs-bench-gc-write.py --dir /mnt/3fs/gctest --nfiles 1024 --mib 1 --mode write
    python3 3fs-bench-gc-write.py --dir /mnt/3fs/gctest --mode delete

为什么用 O_DIRECT：普通写会先进页缓存，UsedSize 不会立刻涨，测量就变成
「什么时候 flush」而不是「GC 什么时候回收」。O_DIRECT 让每次写直接落到
3FS，UsedSize 的变化才对应真实的数据落盘。

为什么单独控制 nfiles 与 mib：GC 是按 inode 顺序扫描推进的
（gc-list 输出的是 inode 游标），所以要区分「回收时间随字节数增长」
还是「随文件数增长」。这两个变量必须能独立变化。
"""

import argparse
import mmap
import os
import sys
import time

MIB = 1 << 20


def write_files(root: str, nfiles: int, mib: int) -> None:
    os.makedirs(root, exist_ok=True)
    size = mib * MIB
    buf = mmap.mmap(-1, size)  # 页对齐，满足 O_DIRECT
    started = time.time()
    written = 0
    for i in range(nfiles):
        path = os.path.join(root, f"f{i:06d}.bin")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_DIRECT, 0o644)
        done = 0
        while done < size:
            n = os.write(fd, buf)
            if n <= 0:
                raise OSError(f"short write on {path}: {done}/{size}")
            done += n
        # 必须 fsync：不落盘就不产生 chunk，UsedSize 不会变化
        os.fsync(fd)
        os.close(fd)
        written += size
        if (i + 1) % 1024 == 0 or i + 1 == nfiles:
            el = time.time() - started
            print(
                f"  wrote {i + 1}/{nfiles} files "
                f"({written / MIB:.0f} MiB) in {el:.1f}s = {written / MIB / el:.1f} MiB/s",
                flush=True,
            )
    buf.close()


def delete_files(root: str) -> None:
    started = time.time()
    n = 0
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            os.unlink(path)
            n += 1
        except FileNotFoundError:
            pass
        if n % 1024 == 0 and n:
            print(f"  deleted {n} files in {time.time() - started:.1f}s", flush=True)
    el = time.time() - started
    print(f"  deleted {n} files in {el:.1f}s = {n / el:.0f} files/s", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--nfiles", type=int)
    ap.add_argument("--mib", type=int)
    ap.add_argument("--mode", choices=["write", "delete"], default="write")
    a = ap.parse_args()

    if a.mode == "write":
        if not a.nfiles or not a.mib:
            ap.error("--nfiles and --mib are required for write")
        print(f"WRITE {a.nfiles} x {a.mib} MiB = {a.nfiles * a.mib} MiB -> {a.dir}", flush=True)
        write_files(a.dir, a.nfiles, a.mib)
    else:
        if not os.path.isdir(a.dir):
            print(f"  {a.dir} does not exist, nothing to delete", flush=True)
            return 0
        print(f"DELETE all under {a.dir}", flush=True)
        delete_files(a.dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
