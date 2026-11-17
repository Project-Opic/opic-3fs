#!/usr/bin/env python3
# =============================================================================
# check-config-drift.py — 升级前配置飘移比对
#
# 目的：chart 渲染出的 toml 里有、而目标版本上游 configs/<comp>.toml 里没有的 key，
#       在新版本二进制的严格解析下会直接 FATAL（ConfigRedundantKey）。
#       升级前把这类 key 列出来人工确认，避免升级后 CrashLoop。
#
# 用法:
#   ./check-config-drift.py                       # 用默认路径/命名空间
#   ./check-config-drift.py --upstream /opt/3fs-build/3fs-upstream
#   ./check-config-drift.py --namespace 3fs --json
#
# 退出码: 0 无飘移；1 存在 SUSPECT key（需人工确认后再升级）
#
# 判定规则：chart 中的 [section] key 若
#   1) 在 上游 toml 中同 section 存在同名 key → OK
#   2) 上游任意 section 存在同名 key（section 改名/迁移）→ OK（宽松匹配，与手册一致）
#   3) 其余 → SUSPECT
# 说明：section 内新增的 key（上游没有但 chart 有）只能靠人工判断，脚本只做静态比对。
# =============================================================================
import argparse
import json
import re
import subprocess
import sys

DEFAULT_MAP = {
    "mgmtd-main": "mgmtd_main",
    "meta-main-3fs": "meta_main",
    "storage-main": "storage_main",
    "fuse-main-3fs": "hf3fs_fuse_main",
    "cli-3fs": "admin_cli",
}


def parse_toml_keys(text):
    """返回 {(section, key)}，忽略注释与纯 section 行。"""
    sec, out = "", set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[([^\]]+)\]", line)
        if m:
            sec = m.group(1).strip()
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*=", line)
        if m:
            out.add((sec, m.group(1)))
    return out


def configmap_text(namespace, name):
    proc = subprocess.run(
        ["kubectl", "-n", namespace, "get", "cm", name, "-o", "json"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"读取 ConfigMap {namespace}/{name} 失败: {proc.stderr.strip()}")
    data = json.loads(proc.stdout)["data"]
    # 跳过多行脚本，只留 toml
    return "\n".join(v for k, v in data.items() if not k.endswith(".sh"))


def main():
    ap = argparse.ArgumentParser(description="3FS chart 配置与目标上游版本比对")
    ap.add_argument("--namespace", default="3fs", help="3FS 命名空间（默认 3fs）")
    ap.add_argument("--upstream", default="/opt/3fs-build/3fs-upstream",
                    help="上游源码树（含 configs/*.toml，默认 /opt/3fs-build/3fs-upstream）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--map", default="", help="覆盖映射：cm1=comp1,cm2=comp2")
    args = ap.parse_args()

    mapping = dict(DEFAULT_MAP)
    if args.map:
        mapping = {}
        for pair in args.map.split(","):
            cm, comp = pair.split("=", 1)
            mapping[cm.strip()] = comp.strip()

    results, suspects_total = [], 0
    for cm, comp in mapping.items():
        upstream_path = f"{args.upstream}/configs/{comp}.toml"
        try:
            with open(upstream_path, encoding="utf-8") as fh:
                upstream = parse_toml_keys(fh.read())
        except OSError as exc:
            results.append({"configmap": cm, "component": comp,
                            "status": "ERROR", "detail": str(exc), "suspects": []})
            suspects_total += 1
            continue
        try:
            chart = parse_toml_keys(configmap_text(args.namespace, cm))
        except (RuntimeError, KeyError) as exc:
            results.append({"configmap": cm, "component": comp,
                            "status": "ERROR", "detail": str(exc), "suspects": []})
            suspects_total += 1
            continue

        upstream_keys = {k for _, k in upstream}
        bad = sorted({(s, k) for s, k in chart if (s, k) not in upstream and k not in upstream_keys})
        suspects_total += len(bad)
        results.append({
            "configmap": cm, "component": comp,
            "status": "OK" if not bad else "SUSPECT",
            "chart_keys": len(chart), "upstream_keys": len(upstream),
            "suspects": [f"[{s}] {k}" for s, k in bad],
        })

    if args.json:
        print(json.dumps({"results": results, "suspects": suspects_total},
                         ensure_ascii=False, indent=2))
    else:
        print(f"上游: {args.upstream}\n命名空间: {args.namespace}\n")
        for r in results:
            print(f"{r['configmap']:16s} {r['status']}")
            if r["status"] == "ERROR":
                print(f"    {r['detail']}")
                continue
            print(f"    chart keys={r['chart_keys']} / upstream keys={r['upstream_keys']}")
            for s in r["suspects"]:
                print(f"    SUSPECT {s}")
        print()
        if suspects_total:
            print(f"结论: {suspects_total} 个 SUSPECT，确认后再升级", file=sys.stderr)
        else:
            print("结论: 无飘移，可升级", file=sys.stderr)
    return 1 if suspects_total else 0


if __name__ == "__main__":
    sys.exit(main())
