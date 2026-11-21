"""T2b: 用 SGLang 真实 Hf3fsUsrbioClient 跑 KV-cache 数据通路（CPU 张量）。

为什么需要 shim：
  hf3fs_usrbio_client.py 只依赖两个 sglang 内部模块：
    - Hf3fsClient（抽象基类）
    - load_extension_with_recovery（torch cpp_extension 的加锁包装）
  但 import 它要经过 sglang/__init__.py，后者拉进整个高层 API（aiohttp/tqdm/…）。
  这里用 sys.modules 预置两个轻量替身，让真实客户端代码原样执行。
  被替身的只有：基类声明、扩展加载锁（单进程测试不需要）。
  真正的被测逻辑（batch_read/batch_write/check/ior 用法）完全来自上游源码。
"""
import os, sys, types, tempfile

SRC = "/src/python"
CLIENT = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_usrbio_client.py"
BASE = f"{SRC}/sglang/srt/mem_cache/storage/hf3fs/hf3fs_client.py"
LOADER = f"{SRC}/sglang/srt/utils/cpp_extension_loader.py"
assert os.path.exists(CLIENT), CLIENT

# ---- shim 1: Hf3fsClient 基类（直接用上游文件，不经过 sglang 包）----
def load_module_from_path(name, path):
    mod = types.ModuleType(name)
    mod.__file__ = path
    sys.modules[name] = mod
    with open(path) as f:
        code = compile(f.read(), path, "exec")
    exec(code, mod.__dict__)
    return mod

# 基类文件自身只 import torch/abc/typing，可直接加载
base_mod = load_module_from_path("_t2b_hf3fs_client", BASE)

# ---- shim 2: cpp_extension_loader（单进程无需跨进程锁）----
loader_mod = load_module_from_path("_t2b_cpp_loader", LOADER)

pkg = types.ModuleType("sglang")
pkg.__path__ = [f"{SRC}/sglang"]
sys.modules.setdefault("sglang", pkg)
for sub in ("sglang.srt", "sglang.srt.mem_cache", "sglang.srt.mem_cache.storage",
            "sglang.srt.mem_cache.storage.hf3fs", "sglang.srt.utils"):
    m = types.ModuleType(sub); m.__path__ = []; sys.modules.setdefault(sub, m)
sys.modules["sglang.srt.mem_cache.storage.hf3fs.hf3fs_client"] = base_mod
sys.modules["sglang.srt.utils.cpp_extension_loader"] = loader_mod

# ---- 现在加载真实客户端 ----
client_mod = load_module_from_path(
    "sglang.srt.mem_cache.storage.hf3fs.hf3fs_usrbio_client", CLIENT)
Hf3fsUsrbioClient = getattr(client_mod, "Hf3fsUsrbioClient", None) or client_mod.Hf3fsUsrBioClient
print("SHIM_OK: 已加载真实 hf3fs_usrbio_client.py")
print("  HF3FS_AVAILABLE =", client_mod.HF3FS_AVAILABLE)

# ---- 真实测试：KV-cache 页级读写 ----
import torch

MOUNT = "/mnt/3fs"
PAGE_BYTES = 56 * 1024          # Qwen2.5-7B, page=16 的 bytes/token × 16 ≈ 56 KiB
PAGES = 64
STORAGE = f"{MOUNT}/bench/t2b/kv_store.bin"
os.makedirs(os.path.dirname(STORAGE), exist_ok=True)
TOTAL = PAGE_BYTES * PAGES

ENTRIES = 16
print(f"\n初始化客户端: size={TOTAL} page={PAGE_BYTES} entries={ENTRIES}")
cl = Hf3fsUsrbioClient(STORAGE, TOTAL, PAGE_BYTES, ENTRIES, 10)
print("  get_size =", cl.get_size())
assert cl.get_size() >= TOTAL

# 造 64 个可区分的 bf16 张量
torch.manual_seed(0)
pages = []
for i in range(PAGES):
    n = PAGE_BYTES // 2                       # bf16
    t = torch.full((n,), float(i % 251) + 0.5, dtype=torch.bfloat16)
    pages.append(t)
print(f"  已构造 {len(pages)} 个 bf16 页，共 {sum(p.numel()*p.element_size() for p in pages)} 字节")

# check() 限制每次批量最多 entries 页，因此按批调用（这也是引擎的真实用法）
offsets = [i * PAGE_BYTES for i in range(PAGES)]

def batched(fn, offs, ts):
    out = []
    for i in range(0, len(offs), ENTRIES):
        out.extend(fn(offs[i:i+ENTRIES], ts[i:i+ENTRIES]))
    return out

res = batched(cl.batch_write, offsets, pages)
print(f"  batch_write: {len(res)} 页，全部成功 = {all(r == PAGE_BYTES for r in res)}")
assert all(r == PAGE_BYTES for r in res), f"写入字节不符: {res[:5]}"
cl.flush()

# 批量读回并逐页比对
outs = [torch.zeros_like(p) for p in pages]
res = batched(cl.batch_read, offsets, outs)
assert all(r == PAGE_BYTES for r in res), f"读取字节不符: {res[:5]}"
bad = [i for i, (a, b) in enumerate(zip(pages, outs)) if not torch.equal(a, b)]
print(f"  batch_read 校验: {PAGES - len(bad)}/{PAGES} 页一致" + (f"，不一致页 {bad[:8]}" if bad else ""))
assert not bad, f"数据不一致的页: {bad[:8]}"

# check() 参数校验应能抓出越界。
# 注意：check() 在失败时会调用 self.close()，这是上游的真实设计（拒绝非法请求后
# 强制客户端失效）。因此这一步必须放在最后，且之后不能再 close()。
try:
    cl.check([TOTAL + 1], [pages[0]])
    print("  check(越界): 未报错 ⚠️")
except ValueError as e:
    print(f"  check(越界): 正确拒绝（并已自动 close，符合上游设计）")

print("\nT2B_PASS")
