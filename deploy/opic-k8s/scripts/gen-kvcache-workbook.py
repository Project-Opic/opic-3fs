#!/usr/bin/env python3
"""把 measurements.json 导出成 Excel 工作簿，供专家评审逐项核对与二次分析。

为什么需要：
  评审时最常见的动作是「把这个数按条件筛一下」。JSON 适合程序读、不适合人筛查；
  Markdown 表格不能排序/透视。Excel 是评审与投产验收的实际工作格式。

用法：
    python3 deploy/opic-k8s/scripts/gen-kvcache-workbook.py
输出：
    docs/opic-k8s/deliverable/kvcache-3fs-measurements.xlsx
"""
import json
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
DATA = os.path.join(ROOT, "docs/opic-k8s/deliverable/measurements.json")
OUT = os.path.join(ROOT, "docs/opic-k8s/deliverable/kvcache-3fs-measurements.xlsx")

HEAD_FILL = PatternFill("solid", fgColor="0B66C3")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=11)
NOTE_FONT = Font(color="5B6B7E", italic=True, size=10)
TITLE_FONT = Font(bold=True, size=13)
THIN = Side(style="thin", color="D7E0EA")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def add_table(ws, start_row, headers, rows, widths=None, note=None):
    r = start_row
    if note:
        ws.cell(row=r, column=1, value=note).font = NOTE_FONT
        r += 1
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=r, column=c, value=h)
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    hr = r
    r += 1
    for row in rows:
        for c, v in enumerate(row, 1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        r += 1
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)
    return r


def sheet_overview(wb, d):
    ws = wb.create_sheet("00-概览")
    ws["A1"] = "3FS 承载 KV-cache 端到端验证 · 实测数据集"
    ws["A1"].font = TITLE_FONT
    m = d["_meta"]
    rows = [
        ("集群", m["cluster"]),
        ("ReleaseVersion", m["release_version"]),
        ("Targets / Chains", f"{m['targets']} / {m['chains']}"),
        ("副本因子 RF", m["replication_factor"]),
        ("验证窗口", " ～ ".join(m["window"])),
        ("说明", m["note"]),
    ]
    r = 3
    for k, v in rows:
        ws.cell(row=r, column=1, value=k).font = Font(bold=True)
        ws.cell(row=r, column=2, value=v).alignment = Alignment(wrap_text=True, vertical="top")
        r += 1
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 92
    ws.cell(row=r + 1, column=1, value="工作表索引").font = Font(bold=True)
    idx = [
        ("01-环境", "节点、RDMA、磁盘拓扑"),
        ("02-T1-USRBIO对比", "4 KiB 随机读 USRBIO vs FUSE"),
        ("03-T1-写放大与GC", "RF=2 写放大、GC 回收、稳态 churn"),
        ("04-T2-参数矩阵", "页 × entries × 复用率（单 client，18 用例）"),
        ("05-T2-延迟分位", "单 client 的 p50/p99/p99.9"),
        ("06-T2-写机制", "iov 数、chunk 对齐"),
        ("07-T2-写并发", "生产口径写带宽"),
        ("08-T2-读并发", "生产口径读带宽与延迟"),
        ("09-T2-shm容量", "/dev/shm 契约与失败形态"),
        ("10-T2-多进程", "真实 TP 形态（8×16）"),
        ("11-T3与G2", "跨节点、FUSE 对照"),
        ("12-未验证边界", "明确标注未做的项"),
    ]
    r += 2
    for name, desc in idx:
        ws.cell(row=r, column=1, value=name).font = Font(bold=True)
        ws.cell(row=r, column=2, value=desc)
        r += 1
    ws.sheet_view.showGridLines = False


def sheet_env(wb, d):
    ws = wb.create_sheet("01-环境")
    e = d["environment"]
    rows = [[n["name"], n["ip"], n["role"], n["vcpu"], n["mem_gib"], n["os"], n["kernel"]]
            for n in e["nodes"]]
    r = add_table(ws, 1, ["节点", "IP", "角色", "vCPU", "内存 GiB", "OS", "内核"],
                  rows, [12, 14, 16, 8, 10, 38, 34])
    r += 2
    ws.cell(row=r, column=1, value="GPU").font = Font(bold=True)
    ws.cell(row=r, column=2, value=e["gpu"])
    r += 1
    ws.cell(row=r, column=1, value="RDMA").font = Font(bold=True)
    ws.cell(row=r, column=2, value=json.dumps(e["rdma"], ensure_ascii=False))
    r += 1
    ws.cell(row=r, column=1, value="RDMA 差异").font = Font(bold=True)
    ws.cell(row=r, column=2, value=e["rdma_note"])
    r += 2
    ws.cell(row=r, column=1, value="磁盘拓扑").font = Font(bold=True)
    r += 1
    for dev, use in e["disks"].items():
        ws.cell(row=r, column=1, value=dev)
        ws.cell(row=r, column=2, value=use)
        r += 1


def sheet_usrbio(wb, d):
    ws = wb.create_sheet("02-T1-USRBIO对比")
    t = d["t1_usrbio_vs_fuse_4k_random_read"]
    rows = [[x["qd"], x["usrbio_iops"], x["fuse_iops"],
             round(x["usrbio_iops"] / x["fuse_iops"], 2),
             x["usrbio_p99_ms"], x["fuse_p99_ms"],
             round(x["usrbio_p99_ms"] / x["fuse_p99_ms"], 2)]
            for x in t["rows"]]
    r = add_table(ws, 1,
                  ["qd", "USRBIO IOPS", "FUSE IOPS", "IOPS 倍数",
                   "USRBIO p99 ms", "FUSE p99 ms", "p99 倍数"],
                  rows, [6, 14, 12, 11, 14, 13, 11], note=t["conditions"])
    r += 2
    ws.cell(row=r, column=1, value="结论").font = Font(bold=True)
    dv = t["derived"]
    ws.cell(row=r, column=2,
            value=(f"USRBIO 扩展 {dv['usrbio_scale_qd1_to_32']}×；"
                   f"FUSE 仅 {dv['fuse_scale_qd1_to_32']}×；"
                   f"qd=32 时 {dv['ratio_at_qd32']}×"))


def sheet_wa_gc(wb, d):
    ws = wb.create_sheet("03-T1-写放大与GC")
    wa = d["t1_write_amplification"]
    r = add_table(ws, 1, ["指标", "值"],
                  [["客户端写入 GiB", wa["client_written_gib"]],
                   ["磁盘写入 GiB", wa["disk_written_gib"]],
                   ["写放大实测", wa["amplification"]],
                   ["RF=2 期望值", wa["expected_rf2"]]],
                  [22, 16])
    r += 2
    g = d["t1_gc_reclaim"]
    rows = [[c["client_gib"], c["files"], c["reclaim_s"], c.get("note", "")]
            for c in g["cases"]]
    r = add_table(ws, r, ["客户端写入 GiB", "文件数", "回收耗时 s", "备注"],
                  rows, [16, 10, 12, 20],
                  note=f"固定宽限期 {g['grace_minutes']} 分钟；数据量变化不影响回收时间")
    r += 2
    ch = g["churn"]
    r = add_table(ws, r, ["稳态 churn", "值"],
                  [["写+删轮次", ch["write_delete_rounds"]],
                   ["速率 GiB/min", ch["rate_gib_per_min"]],
                   ["平台起点 GiB", ch["plateau_gib"][0]],
                   ["平台终点 GiB", ch["plateau_gib"][1]],
                   ["预测 GiB", ch["predicted_gib"]],
                   ["误差 %", ch["error_pct"]],
                   ["停止后排空 s", ch["drain_after_stop_s"]]],
                  [18, 14])
    r += 2
    rows = [[s["t_min"], s["used_size_gib"], s.get("event", "")]
            for s in g["staircase_sample"]]
    add_table(ws, r, ["时间 min", "UsedSize GiB", "事件"], rows, [10, 14, 28],
              note="台阶式回收：写入 2 GiB 后从 5.00 跳变到 0.00")


def sheet_matrix(wb, d):
    ws = wb.create_sheet("04-T2-参数矩阵")
    t = d["t2_matrix_single_client"]
    add_table(ws, 1, [c.replace("_kib", " KiB").replace("_", " ") for c in t["columns"]],
              t["rows"], [10, 9, 10, 12, 12, 12],
              note=t["conditions"] + "（单 client，仅可作同一实验内横向比较）")


def sheet_latency(wb, d):
    ws = wb.create_sheet("05-T2-延迟分位")
    t = d["t2_latency_single_client"]
    add_table(ws, 1,
              ["页 KiB", "entries", "写 p50", "写 p99", "写 p99.9",
               "读 p50", "读 p99", "读 p99.9"],
              t["rows"], [9, 9, 9, 9, 9, 9, 9, 9], note=t["conditions"])


def sheet_write_mech(wb, d):
    ws = wb.create_sheet("06-T2-写机制")
    iov = d["t2_write_iov_mechanism"]
    r = add_table(ws, 1, ["K 页/iov", "iov 数", "写 MiB/s", "相对逐页"],
                  iov["rows"], [11, 9, 11, 11], note=iov["conditions"])
    r += 2
    ca = d["t2_chunk_alignment"]
    r = add_table(ws, r, ["用例", "大小 KiB", "chunk/iov", "ms/iov", "MiB/s"],
                  ca["rows"], [18, 11, 12, 10, 10], note=ca["conditions"])
    r += 2
    ws.cell(row=r, column=1, value="结论").font = Font(bold=True)
    ws.cell(row=r, column=2, value=ca["conclusion"])


def sheet_write_conc(wb, d):
    ws = wb.create_sheet("07-T2-写并发")
    t = d["t2_write_production_concurrency"]
    r = add_table(ws, 1, ["numjobs", "写 MiB/s"],
                  [[c["jobs"], c["mibs"]] for c in t["concurrency_56k"]],
                  [9, 12], note="56 KiB 压力点页随并发放大（" + t["conditions"] + "）")
    r += 2
    add_table(ws, r, ["配置", "页 KiB", "jobs", "写 MiB/s"],
              [[x["config"], x["page_kib"], x["jobs"], x["mibs"]]
               for x in t["real_configs"]],
              [30, 10, 7, 12], note="真实模型页尺寸")


def sheet_read_conc(wb, d):
    ws = wb.create_sheet("08-T2-读并发")
    t = d["t2_read_production_concurrency"]
    r = add_table(ws, 1, ["numjobs", "读 MiB/s", "相对 j=1"],
                  [[c["jobs"], c["mibs"], c["ratio"]] for c in t["concurrency_56k"]],
                  [9, 12, 11], note=t["conditions"])
    r += 2
    r = add_table(ws, r, ["配置", "页 KiB", "jobs", "读 MiB/s"],
                  [[x["config"], x["page_kib"], x["jobs"], x["mibs"]]
                   for x in t["real_configs"]],
                  [30, 10, 7, 12], note="真实模型页尺寸（与页大小几乎无关）")
    r += 2
    rows = []
    for x in t["latency"]:
        reps = x.get("p99_repeats")
        rows.append([x["page_kib"], x["entries"], x["p50"], x["p99"],
                     (" / ".join(str(v) for v in reps) if reps else ""),
                     x.get("p99_outlier", "")])
    add_table(ws, r, ["页 KiB", "entries", "p50 ms", "p99 ms",
                      "p99 重复值", "p99 异常值"],
              rows, [9, 9, 9, 9, 26, 11],
              note="生产并发下的单次 batch_read，150 次采样")


def sheet_shm(wb, d):
    ws = wb.create_sheet("09-T2-shm容量")
    c = d["t2_shm_capacity"]
    rows = [
        ["正确公式", c["formula_correct"]],
        ["旧公式（错，漏 numjobs）", c["formula_wrong_old"]],
        ["每 client 需求 MiB", 14.0],
        ["/dev/shm 容量 MiB", c["capacity_mib"]],
        ["成功 client 数", c["clients_ok"]],
        ["成功时占用 MiB", c["clients_ok_bytes_mib"]],
        ["首次失败序号", c["first_failure_index"]],
        ["失败时占用 MiB", c["first_failure_bytes_mib"]],
    ]
    r = add_table(ws, 1, ["项", "值"], rows, [26, 44], note=c["conditions"])
    r += 2
    ws.cell(row=r, column=1, value="失败形态").font = Font(bold=True)
    r += 1
    for k, v in c["failure_modes"].items():
        ws.cell(row=r, column=1, value=k)
        ws.cell(row=r, column=2, value=v)
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="共同后果").font = Font(bold=True)
    ws.cell(row=r, column=2, value=c["both_break_pod_mount"])


def sheet_mp(wb, d):
    ws = wb.create_sheet("10-T2-多进程")
    t = d["t2_write_multiprocess"]
    add_table(ws, 1,
              ["进程数", "每进程 client", "ioring 对", "写入 GiB", "MiB/s", "结果"],
              [[x["procs"], x["clients_per_proc"], x["ioring_pairs"],
                x["data_gib"], x["mibs"], x["ok"]] for x in t["rows"]],
              [9, 13, 12, 11, 10, 10], note=t["conditions"])


def sheet_t3(wb, d):
    ws = wb.create_sheet("11-T3与G2")
    t = d["t3_crossnode"]
    r = add_table(ws, 1, ["项", "值"],
                  [["远端 MiB/s", t["remote_mibs"]],
                   ["本地命中 MiB/s", t["local_mibs"]],
                   ["读吞吐波动下限", t["instability_range_mibs"][0]],
                   ["读吞吐波动上限", t["instability_range_mibs"][1]],
                   ["结论", t["note"]]],
                  [20, 46], note=t["conditions"])
    r += 2
    g = d["g2_fuse_comparison"]
    r = add_table(ws, r, ["项", "值"],
                  [["USRBIO MiB/s", g["usrbio_mibs"]],
                   ["FUSE MiB/s", g["fuse_mibs"]],
                   ["比值", g["ratio"]],
                   ["口径说明", g["caveat"]]],
                  [20, 46], note=g["conditions"])


def sheet_unverified(wb, d):
    ws = wb.create_sheet("12-未验证边界")
    ws["A1"] = "以下项未实测，不得当成已验证"
    ws["A1"].font = TITLE_FONT
    ws.column_dimensions["A"].width = 100
    r = 3
    for i, item in enumerate(d["not_verified"], 1):
        ws.cell(row=r, column=1, value=f"{i}. {item}")
        r += 1
    r += 2
    rf = d["rf1_assessment"]
    ws.cell(row=r, column=1, value="RF=1 评估").font = Font(bold=True)
    r += 1
    for k, v in rf.items():
        ws.cell(row=r, column=1, value=f"{k}: {v}")
        r += 1


def main():
    d = json.load(open(DATA))
    wb = Workbook()
    wb.remove(wb.active)
    sheet_overview(wb, d)
    sheet_env(wb, d)
    sheet_usrbio(wb, d)
    sheet_wa_gc(wb, d)
    sheet_matrix(wb, d)
    sheet_latency(wb, d)
    sheet_write_mech(wb, d)
    sheet_write_conc(wb, d)
    sheet_read_conc(wb, d)
    sheet_shm(wb, d)
    sheet_mp(wb, d)
    sheet_t3(wb, d)
    sheet_unverified(wb, d)
    wb.properties.title = "3FS 承载 KV-cache 端到端验证 · 实测数据集"
    wb.properties.creator = "opic-3fs validation"
    wb.save(OUT)
    print(f"wrote {OUT}")
    print(f"  sheets: {len(wb.sheetnames)} -> {', '.join(wb.sheetnames)}")


if __name__ == "__main__":
    main()
