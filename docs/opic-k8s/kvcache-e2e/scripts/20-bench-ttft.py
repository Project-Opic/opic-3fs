#!/usr/bin/env python3
"""TTFT / TPOT / 吞吐测量（TC-P-03/04/05）。

区分「冷」与「热」两次调用：
  冷 = 该前缀在 3FS 上无 KV，需要真正 prefill；
  热 = 同一前缀已落在 3FS，HiCache 从 L3 预取。

只依赖标准库 + requests，便于在离线环境跑。

用法示例：
  python3 20-bench-ttft.py --base-url http://127.0.0.1:30000 \
      --prefix-tokens 4000 --repeat 5 --out results/tp03.json
"""
import argparse
import json
import statistics
import time
import uuid

import requests


def build_prompt(n_tokens: int, seed: str) -> str:
    """构造可复现的长前缀；同一 seed 必得同一 prompt（热命中的前提）。"""
    unit = f"[{seed}] The quick brown fox jumps over the lazy dog. kv-cache offload benchmark. "
    approx_tokens_per_unit = 16
    return unit * max(1, n_tokens // approx_tokens_per_unit)


def one_request(base_url: str, prompt: str, max_tokens: int, timeout: int):
    """流式请求，测首 token 到达时间与总时长。"""
    payload = {
        "text": prompt,
        "sampling_params": {"temperature": 0, "max_new_tokens": max_tokens},
        "stream": True,
    }
    t0 = time.perf_counter()
    ttft = None
    n_chunks = 0
    text = []
    with requests.post(f"{base_url}/generate", json=payload, stream=True, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            if line.startswith(b"data:"):
                body = line[5:].strip()
                if body == b"[DONE]":
                    break
                if ttft is None:
                    ttft = time.perf_counter() - t0
                n_chunks += 1
                try:
                    obj = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and "text" in obj:
                    text.append(obj["text"])
    total = time.perf_counter() - t0
    out_tokens = max(1, n_chunks)
    return {
        "ttft_s": ttft,
        "total_s": total,
        "output_chunks": n_chunks,
        "tpot_ms": (total - (ttft or 0)) * 1000.0 / out_tokens,
        "text": "".join(text)[:200],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:30000")
    ap.add_argument("--prefix-tokens", type=int, default=4000)
    ap.add_argument("--max-new-tokens", type=int, default=32)
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--seed", default=None, help="不指定则每次随机，用于冷启动")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    seed = args.seed or str(uuid.uuid4())
    prompt = build_prompt(args.prefix_tokens, seed)

    rows = []
    for i in range(args.repeat):
        try:
            r = one_request(args.base_url, prompt, args.max_new_tokens, timeout=600)
        except Exception as e:  # noqa: BLE001
            rows.append({"iter": i, "error": repr(e)})
            continue
        r["iter"] = i
        rows.append(r)
        print(f"[{i}] TTFT={r['ttft_s']:.3f}s total={r['total_s']:.3f}s "
              f"TPOT={r['tpot_ms']:.1f}ms")

    ok = [r for r in rows if "ttft_s" in r and r["ttft_s"]]
    summary = {}
    if ok:
        ttfts = [r["ttft_s"] for r in ok]
        summary = {
            "n": len(ok),
            "ttft_first_s": ttfts[0],
            "ttft_median_s": statistics.median(ttfts),
            "ttft_min_s": min(ttfts),
            "ttft_max_s": max(ttfts),
        }
        if len(ttfts) > 1:
            summary["ttft_warmup_drop_pct"] = (
                (ttfts[0] - statistics.median(ttfts[1:])) / ttfts[0] * 100.0
            )

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"seed": seed, "rows": rows, "summary": summary}, f,
                  ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
