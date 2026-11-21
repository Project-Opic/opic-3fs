"""T2 延迟分位：batch_write / batch_read 的 p50 / p99 / p99.9。

为什么单独做：T2 矩阵只给了中位数与吞吐。KV-cache 的写发生在 prefill 之后、
下一轮请求复用显存之前，**属于延迟敏感路径**，必须看尾延迟而不是平均。

口径说明（避免同名不同义）：
  - 采样单位是「一次 batch_write/batch_read 调用」，不是单页。
    引擎的真实调用就是这样（一次最多 entries 页），所以这是最贴近实际的口径。
  - per_page_ms = batch_ms / 本批页数，用于和 T2 矩阵的「每页固定开销」对照。
  - 每个用例固定采样 N 次，记录 min/p50/p99/p99.9/max 与失败次数。
"""
import os, sys, time, json, types, statistics

SRC = "/src/python"
BASE_MOD = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"

def load_path(name, path):
    mod = types.ModuleType(name); mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(open(path).read(), path, "exec"), mod.__dict__)
    return mod

base = load_path("_tl_base", BASE_MOD)
loader = load_path("_tl_loader", LOADER)
pkg = types.ModuleType("sglang"); pkg.__path__ = [f"{SRC}/sglang"]; sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader
cli = load_path("sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Client = getattr(cli, "Hf3fsUsrbioClient", None) or cli.Hf3fsUsrBioClient

import torch

OUT = "/mnt/3fs/bench/t2lat"
SAMPLES = int(os.environ.get("SAMPLES", "200"))

def pct(xs, p):
    if not xs: return float("nan")
    s = sorted(xs)
    k = max(0, min(len(s)-1, int(round((p/100.0)*(len(s)-1)))))
    return s[k]

def run_case(page_kib, entries, samples):
    pb = page_kib * 1024
    # 文件要能容纳 samples 轮 × entries 页的偏移轮转
    total = pb * entries * min(samples, 64)
    path = f"{OUT}/p{page_kib}_e{entries}.bin"
    os.makedirs(OUT, exist_ok=True)
    try: os.unlink(path)
    except FileNotFoundError: pass
    cl = Client(path, total, pb, entries, 10)
    try:
        n = pb // 2
        # 每批 entries 页；偏移在文件内轮转，避免总写同一处
        batch_src = [torch.full((n,), float(i % 251)+0.5, dtype=torch.bfloat16) for i in range(entries)]
        max_off = total - pb*entries
        w_ms, r_ms, fails = [], [], 0
        for i in range(samples):
            off0 = 0 if max_off <= 0 else (i * pb * entries) % max_off
            offs = [off0 + j*pb for j in range(entries)]
            try:
                t0 = time.perf_counter()
                res = cl.batch_write(offs, batch_src)
                dt = (time.perf_counter() - t0) * 1000
                if all(r == pb for r in res): w_ms.append(dt)
                else: fails += 1
            except Exception:
                fails += 1
            try:
                dst = [torch.empty_like(p) for p in batch_src]
                t0 = time.perf_counter()
                res = cl.batch_read(offs, dst)
                dt = (time.perf_counter() - t0) * 1000
                if all(r == pb for r in res): r_ms.append(dt)
                else: fails += 1
            except Exception:
                fails += 1
        def summarize(xs):
            if not xs: return None
            return {
                "n": len(xs),
                "min": round(min(xs), 3),
                "p50": round(pct(xs, 50), 3),
                "p99": round(pct(xs, 99), 3),
                "p999": round(pct(xs, 99.9), 3),
                "max": round(max(xs), 3),
                "per_page_p50": round(pct(xs, 50)/entries, 3),
                "per_page_p99": round(pct(xs, 99)/entries, 3),
            }
        return {
            "page_kib": page_kib, "entries": entries, "samples": samples,
            "write": summarize(w_ms), "read": summarize(r_ms), "failures": fails,
        }
    finally:
        try: cl.close()
        except OSError: pass

def main():
    os.makedirs(OUT, exist_ok=True)
    results = []
    # 56 KiB 是 Qwen2.5-7B page=16 的真实尺寸，重点看它
    for page_kib in (56, 224, 896):
        for entries in (8, 32, 64):
            r = run_case(page_kib, entries, SAMPLES)
            results.append(r)
            w, rd = r["write"] or {}, r["read"] or {}
            print(json.dumps({
                "page_kib": page_kib, "entries": entries,
                "w_p50_ms": w.get("p50"), "w_p99_ms": w.get("p99"), "w_p999_ms": w.get("p999"),
                "w_per_page_p99": w.get("per_page_p99"),
                "r_p50_ms": rd.get("p50"), "r_p99_ms": rd.get("p99"), "r_p999_ms": rd.get("p999"),
                "r_per_page_p99": rd.get("per_page_p99"),
                "fails": r["failures"],
            }, ensure_ascii=False), flush=True)
    json.dump(results, open(f"{OUT}/results.json", "w"), indent=2)
    print("DONE")

if __name__ == "__main__":
    main()
