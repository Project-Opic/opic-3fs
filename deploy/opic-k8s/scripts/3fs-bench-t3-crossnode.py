"""T3 跨节点 vs 本地命中：证明 T1/T2 的数字在生产多副本下是否成立。

背景（方案 §7.3）：
  3FS 客户端「read-any」，会优先读本地 target。本集群客户端与 storage 混部，
  所以之前测得的 1.5-2.8 GiB/s 可能含本地命中，不能直接当作「跨节点」结论。

方法：
  1. 用 admin_cli list-targets 找出 HEAD/TAIL 都不在客户端节点的 chain（已确认 16 条）；
  2. 用 set-layout --chain-list 把测试目录钉到「远端 chain」，再钉到「含本地副本的 chain」；
  3. 同一份数据、同一客户端、同一参数，只改 layout，比较读吞吐；
  4. 差异 = 本地命中的收益（或跨节点的代价）。

注意 set-layout 的真实约束（读源码 Layout.h 得到，不是猜的）：
  - 只能作用于目录；
  - 给了 --chain-list 就**必须**给 --chunk-size；
  - --stripe-size 要么不给，要么必须等于 chain-list 的长度。
"""
import os, sys, time, json, statistics, subprocess, types

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod

base = load_path("_t3_base", BASE_MOD)
loader = load_path("_t3_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrBioClient", None) or cli.Hf3fsUsrBioClient

import torch

PAGE_KIB = int(os.environ.get("PAGE_KIB", "224"))
ENTRIES = int(os.environ.get("ENTRIES", "32"))
PAGES = int(os.environ.get("PAGES", "512"))
ROUNDS = 5
OUT = "/mnt/3fs/bench/t3"

def bench_read(path):
    """读整个文件，返回 MiB/s 与 IOPS（5 轮取中位数）。"""
    pb = PAGE_KIB * 1024
    total = pb * PAGES
    cl = Client(path, total, pb, ENTRIES, 10)
    try:
        n = pb // 2
        src = [torch.full((n,), 1.0, dtype=torch.bfloat16) for _ in range(PAGES)]
        offs = [i * pb for i in range(PAGES)]
        def batched(fn, o, t):
            r = []
            for i in range(0, len(o), ENTRIES):
                r.extend(fn(o[i:i+ENTRIES], t[i:i+ENTRIES]))
            return r
        batched(cl.batch_write, offs, src)     # 布局确定后先写入
        cl.flush()
        ts = []
        for _ in range(ROUNDS):
            dst = [torch.empty_like(p) for p in src]
            t0 = time.perf_counter()
            batched(cl.batch_read, offs, dst)
            ts.append((time.perf_counter() - t0) * 1000)
        ms = statistics.median(ts)
        per_round_mibs = [total / 2**20 / (t/1000) for t in ts]
        return (total / 2**20 / (ms/1000), PAGES / (ms/1000), ms,
                statistics.median(per_round_mibs))
    finally:
        try: cl.close()
        except OSError: pass

def main():
    os.makedirs(OUT, exist_ok=True)
    cases_path = os.environ.get("CASES_FILE", "/opt/t3-cases.json")
    cases = json.load(open(cases_path))  # [{"name":..}, ...]
    results = []
    for c in cases:
        d = f"{OUT}/{c['name']}"
        os.makedirs(d, exist_ok=True)
        f = f"{d}/data.bin"
        try: os.unlink(f)
        except FileNotFoundError: pass
        # 目录先设 layout，再创建文件（layout 按目录继承）
        if c.get("chain_list"):
            cmd = (f"admin_cli set-layout {d} --chain-list {c['chain_list']} "
                   f"--chunk-size {c.get('chunk_size','1MiB')}")
            rc = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            if rc.returncode != 0:
                results.append({**c, "error": f"set-layout failed: {rc.stderr.strip()[:200]}"})
                print(json.dumps(results[-1], ensure_ascii=False), flush=True)
                continue
        try:
            bw, iops, ms, med_bw = bench_read(f)
            results.append({**c, "read_MiBs": round(bw,1), "read_iops": round(iops),
                            "read_ms": round(ms,1), "median_of_rounds": round(med_bw,1)})
        except Exception as e:
            results.append({**c, "error": f"{type(e).__name__}: {e}"})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    json.dump(results, open(f"{OUT}/results.json","w"), indent=2)
    print("DONE")


if __name__ == "__main__":
    main()
