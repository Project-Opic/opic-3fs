#!/usr/bin/env python3
"""给上游 mini_3fs_metadata_server.py 打最小补丁。

修两个缺陷（都在 RankMetadata.reserve_and_allocate_page_indices）：

  BUG-1 崩溃：free_pages 空且 key_to_index 空时 popitem() 抛 KeyError -> HTTP 500。
        触发：占满页 -> 删掉全部 key -> 再 reserve 超过剩余页。
  BUG-2 泄漏：reserve 成功但客户端没 confirm（进程崩溃/超时）时，页永远不会回到
        free_pages，只会在 key_to_index 里占着；反复发生最终打满并触发 BUG-1。
        触发：任何 reserve 后未 confirm 的路径。

修法（不改变对外 HTTP 接口，客户端无需改动）：
  - 分配失败时返回 (False, -1) 表示「无可用页」，由调用方决定重试/放弃，**不再抛异常**；
  - 记录 pending 页（key -> (page, 时间)），reserve 时优先回收超过 TTL 的未确认页；
  - 保留原有 LRU 驱逐语义（free 空但 dict 非空时仍驱逐最旧 key）。

用法：
  python3 mini-3fs-metadata-fix.py <上游文件路径> [-o 输出路径]
  默认原地打补丁前会生成 <文件>.orig 备份。

设计取舍：
  没有引入持久化改动 —— 上游已有 --persistence-path，但持久化的是 free_pages 与
  key_to_index，pending 状态不落盘（进程重启后 pending 页按「已泄漏」处理，
  由 TTL 逻辑在首批 reserve 时回收）。这是有意为之：少改一处，就少一处出错。
"""
import argparse
import ast
import shutil
import sys

PATCH_MARKER = "# === opic patch: safe allocation + pending reclaim ==="

NEW_METHODS = '''
    # --- allocation safety: reject instead of raising, reclaim stale reservations ---

    def _reclaim_expired_pending(self, now: float) -> None:
        """Reclaim pages reserved more than pending_ttl seconds ago without confirm."""
        expired = [k for k, (_, ts) in self.pending.items() if now - ts > self.pending_ttl]
        for k in expired:
            # pending 里存的是 (page_index, ts)，顺序不能弄反
            page_index, _ts = self.pending.pop(k)
            if page_index not in self.free_pages:
                self.free_pages.append(page_index)

    def reserve_and_allocate_page_indices(
        self, keys: List[Tuple[str, str]]
    ) -> List[Tuple[bool, int]]:
        """Reserve and allocate page indices for keys.

        Returns (False, -1) for entries that could not be allocated (backpressure)
        instead of raising when all pages are in use.
        """
        with self.lock:
            now = _time.time()
            self._reclaim_expired_pending(now)

            results = [None] * len(keys)
            new_keys_to_process = []

            for i, (key, prefix_key) in enumerate(keys):
                if key in self.key_to_index:
                    results[i] = (True, self.key_to_index[key])
                    self.key_to_index.move_to_end(key)
                else:
                    new_keys_to_process.append((i, key, prefix_key))

            for i, key, prefix_key in new_keys_to_process:
                page_index = -1
                if self.free_pages:
                    page_index = self.free_pages.pop()
                elif self.key_to_index:
                    # Preserve the existing LRU eviction behaviour.
                    evicted_key, page_index = self.key_to_index.popitem(last=False)
                    self.pending.pop(evicted_key, None)
                else:
                    # All pages are in use and there is nothing to evict.
                    # The original code called popitem() here, which raises
                    # KeyError on an empty OrderedDict. Report backpressure instead.
                    pass

                if page_index < 0:
                    results[i] = (False, -1)
                else:
                    self.pending[key] = (page_index, now)
                    results[i] = (False, page_index)

            return results

    def confirm_write(
        self,
        written_keys_to_confirm: List[Tuple[str, int]],
        pages_to_release: List[int],
    ) -> None:
        """Confirm write operations and release pages."""
        with self.lock:
            for key, page_index in written_keys_to_confirm:
                self.key_to_index[key] = page_index
                self.key_to_index.move_to_end(key)
                self.pending.pop(key, None)

            for page_index in pages_to_release:
                if page_index not in self.free_pages:
                    self.free_pages.append(page_index)
                # A released page must not stay attached to any pending key.
                for k in [k for k, (p, _) in self.pending.items() if p == page_index]:
                    self.pending.pop(k, None)

    def delete_keys(self, keys: List[str]) -> int:
        """Delete keys and return count of deleted keys."""
        with self.lock:
            count = 0
            for key in keys:
                if key in self.key_to_index:
                    page_index = self.key_to_index.pop(key)
                    if page_index not in self.free_pages:
                        self.free_pages.append(page_index)
                    self.pending.pop(key, None)
                    count += 1
                else:
                    # Also release pages held by a key that was reserved but never
                    # confirmed. pending stores (page_index, ts), so unpack both.
                    if key in self.pending:
                        page_index, _ts = self.pending.pop(key)
                        if page_index not in self.free_pages:
                            self.free_pages.append(page_index)
                        count += 1
            return count

    def clear_all(self) -> None:
        """Clear all metadata."""
        with self.lock:
            self.free_pages = list(range(self.num_pages))
            self.key_to_index.clear()
            self.pending.clear()

    def get_page_indices(self, keys: List[str]) -> List[Optional[int]]:
        """Get page indices for keys."""
        with self.lock:
            results = []
            for key in keys:
                if key in self.key_to_index:
                    results.append(self.key_to_index[key])
                    self.key_to_index.move_to_end(key)
                else:
                    results.append(None)
            return results
'''


def patch_source(src: str) -> str:
    if PATCH_MARKER in src:
        raise SystemExit("该文件已打过本补丁，未做改动。")

    tree = ast.parse(src)

    # 1) 找 RankMetadata 类，确定要替换的方法区间
    cls = next((n for n in tree.body
                if isinstance(n, ast.ClassDef) and n.name == "RankMetadata"), None)
    if cls is None:
        raise SystemExit("未找到 RankMetadata 类，上游结构可能已变化，请人工核对。")

    lines = src.splitlines(keepends=True)

    def span(node):
        return node.lineno - 1, node.end_lineno  # 0-based start, exclusive end

    # 需要整段替换的方法（顺序无关）
    targets = ["reserve_and_allocate_page_indices", "confirm_write",
               "delete_keys", "clear_all", "get_page_indices"]
    found = {}
    for n in cls.body:
        if isinstance(n, ast.FunctionDef) and n.name in targets:
            found[n.name] = span(n)

    missing = [t for t in targets if t not in found]
    if missing:
        raise SystemExit(f"未找到方法: {missing}；上游结构可能已变化。")

    # 用新方法块整体替换「从最早的方法开头到最晚的方法结尾」这段
    start = min(s for s, _ in found.values())
    end = max(e for _, e in found.values())

    # 校验这段区间内只包含目标方法（避免误删别的定义）
    kept_names = set()
    for n in cls.body:
        if isinstance(n, ast.FunctionDef) and n.name not in targets:
            s, e = span(n)
            if not (e <= start or s >= end):
                kept_names.add(n.name)
    if kept_names:
        raise SystemExit(f"替换区间内还有其他方法 {kept_names}，补丁不安全，已中止。")

    new_src = "".join(lines[:start]) + NEW_METHODS.lstrip("\n") + "".join(lines[end:])

    # 2) 在 __init__ 里补 pending 状态与 TTL
    new_src = new_src.replace(
        "        self.key_to_index: OrderedDict[str, int] = OrderedDict()",
        "        self.key_to_index: OrderedDict[str, int] = OrderedDict()\n"
        "        # opic patch: reserve 后未 confirm 的页（key -> (page_index, ts)），用于超时回收\n"
        "        self.pending: Dict[str, Tuple[int, float]] = {}\n"
        "        self.pending_ttl: float = 30.0",
        1,
    )
    if "self.pending_ttl" not in new_src:
        raise SystemExit("未能在 __init__ 中插入 pending 状态，请人工核对。")

    # 3) 补 import time（NEW_METHODS 里用 _time.time()）
    if "\nimport time\n" not in new_src:
        new_src = new_src.replace("import threading\n", "import threading\nimport time as _time\n", 1)

    return new_src


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("-o", "--output")
    ap.add_argument("--no-backup", action="store_true")
    a = ap.parse_args()

    src = open(a.path).read()
    out = patch_source(src)

    # 语法自检：补丁产物必须能被 AST 解析
    ast.parse(out)

    if a.output:
        open(a.output, "w").write(out)
        print(f"已写入 {a.output}")
    else:
        if not a.no_backup:
            shutil.copyfile(a.path, a.path + ".orig")
            print(f"已备份原文件到 {a.path}.orig")
        open(a.path, "w").write(out)
        print(f"已就地打补丁 {a.path}")


if __name__ == "__main__":
    main()
