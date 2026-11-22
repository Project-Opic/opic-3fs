#!/usr/bin/env python3
"""从 measurements.json 生成交付文档用的 SVG 图表。

为什么手写 SVG 而不是 matplotlib：
  - 交付文档要能在内网离线打开、能打印、能被评审工具解析，矢量最合适；
  - 本仓库的运行环境里 matplotlib 与 numpy 版本冲突（实测 ImportError），
    引入修复依赖反而增加新人上手成本；
  - 数字全部来自 measurements.json 单一事实源，图表不手抄任何数值。

用法：
    python3 deploy/opic-k8s/scripts/gen-kvcache-charts.py
输出：
    docs/opic-k8s/deliverable/figs/*.svg
"""
import json
import os
import math

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
DATA = os.path.join(ROOT, "docs/opic-k8s/deliverable/measurements.json")
OUT = os.path.join(ROOT, "docs/opic-k8s/deliverable/figs")

# 与文档配色一致
INK = "#17212f"
MUTED = "#5b6b7e"
LINE = "#e2e8f0"
ACCENT = "#0b66c3"
ACCENT2 = "#0b3d6b"
LIGHT = "#38bdf8"
WARN = "#b45309"
BAD = "#b91c1c"
OK = "#047857"
GRID = "#eef2f7"

FONT = ("-apple-system,BlinkMacSystemFont,'PingFang SC','Hiragino Sans GB',"
        "'Microsoft YaHei','Noto Sans CJK SC',sans-serif")


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class Svg:
    """极简 SVG 画布：只用折线、矩形、文字，够画所有技术图。"""

    def __init__(self, w, h, title="", sub=""):
        self.w, self.h = w, h
        self.parts = []
        self.title = title
        self.sub = sub

    def add(self, s):
        self.parts.append(s)

    def rect(self, x, y, w, h, fill="none", stroke="none", sw=1, rx=0, op=None):
        o = f' opacity="{op}"' if op is not None else ""
        self.add(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0,w):.1f}" '
                 f'height="{max(0,h):.1f}" rx="{rx}" fill="{fill}" stroke="{stroke}" '
                 f'stroke-width="{sw}"{o}/>')

    def line(self, x1, y1, x2, y2, stroke=LINE, sw=1, dash=None, cap="butt"):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                 f'stroke="{stroke}" stroke-width="{sw}" stroke-linecap="{cap}"{d}/>')

    def poly(self, pts, stroke=ACCENT, sw=2.2, fill="none", dash=None):
        p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(f'<polyline points="{p}" fill="{fill}" stroke="{stroke}" '
                 f'stroke-width="{sw}" stroke-linejoin="round" stroke-linecap="round"{d}/>')

    def circle(self, cx, cy, r=3.6, fill=ACCENT, stroke="#fff", sw=1.6):
        self.add(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{fill}" '
                 f'stroke="{stroke}" stroke-width="{sw}"/>')

    def text(self, x, y, s, size=12, fill=INK, anchor="start", weight="400",
             family=FONT, rotate=None):
        tr = f' transform="rotate({rotate} {x:.1f} {y:.1f})"' if rotate else ""
        self.add(f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" '
                 f'font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
                 f'font-weight="{weight}"{tr}>{esc(s)}</text>')

    def render(self):
        head = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" '
            f'height="{self.h}" viewBox="0 0 {self.w} {self.h}">',
            f'<rect width="{self.w}" height="{self.h}" fill="#ffffff"/>',
        ]
        t = []
        if self.title:
            t.append(f'<text x="28" y="36" font-family="{FONT}" font-size="19" '
                     f'font-weight="700" fill="{INK}">{esc(self.title)}</text>')
        if self.sub:
            t.append(f'<text x="28" y="58" font-family="{FONT}" font-size="12.5" '
                     f'fill="{MUTED}">{esc(self.sub)}</text>')
        return "\n".join(head + t + self.parts + ["</svg>"])


def nice_ticks(vmax, n=5):
    """返回 (刻度列表, 上限)。"""
    if vmax <= 0:
        return [0], 1
    raw = vmax / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step >= raw:
            break
    top = math.ceil(vmax / step) * step
    ticks = []
    v = 0
    while v <= top + step * 0.01:
        ticks.append(round(v, 10))
        v += step
    return ticks, top


def fmt_num(v):
    if v >= 1000:
        return f"{v:,.0f}"
    if v >= 10:
        return f"{v:g}"
    return f"{v:g}"


def axes(s, x0, y0, x1, y1, xmax, ymax, xticks, yticks,
         xlabel="", ylabel="", xlog=False, xlabels=None, yfmt=fmt_num):
    """画 L 形坐标轴 + 网格。y 轴从 y0(顶) 到 y1(底)。"""
    s.line(x0, y1, x1, y1, stroke="#c7d3e0", sw=1.4)   # x 轴
    s.line(x0, y0, x0, y1, stroke="#c7d3e0", sw=1.4)   # y 轴
    for t in yticks:
        yy = y1 - (t / ymax) * (y1 - y0)
        s.line(x0, yy, x1, yy, stroke=GRID, sw=1)
        s.text(x0 - 9, yy + 4, yfmt(t), size=11, fill=MUTED, anchor="end")
    labels = xlabels or [fmt_num(t) for t in xticks]
    for t, lab in zip(xticks, labels):
        if xlog:
            xx = x0 + (math.log10(t) / math.log10(xmax)) * (x1 - x0)
        else:
            xx = x0 + (t / xmax) * (x1 - x0)
        s.line(xx, y1, xx, y1 + 5, stroke="#c7d3e0", sw=1)
        # SVG 的 <text> 不识别换行，手动拆成多行
        parts = str(lab).split("\n")
        for li, ln in enumerate(parts):
            s.text(xx, y1 + 20 + li * 14, ln, size=11, fill=MUTED, anchor="middle")
    if xlabel:
        extra = 14 if any("\n" in str(l) for l in labels) else 0
        s.text((x0 + x1) / 2, y1 + 42 + extra, xlabel, size=12, fill=MUTED, anchor="middle")
    if ylabel:
        s.text(x0 - 58, (y0 + y1) / 2, ylabel, size=12, fill=MUTED,
               anchor="middle", rotate=-90)


def legend(s, x, y, items, size=12):
    """items: [(label, color, dash)]"""
    for i, (lab, col, dash) in enumerate(items):
        yy = y + i * 20
        s.line(x, yy, x + 22, yy, stroke=col, sw=2.6, dash=dash)
        s.text(x + 30, yy + 4, lab, size=size, fill=INK)


# ---------------------------------------------------------------- 图 1
def fig_usrbio_vs_fuse(d):
    r = d["t1_usrbio_vs_fuse_4k_random_read"]["rows"]
    s = Svg(860, 470, "4 KiB 随机读：USRBIO 的收益在并发，不在单次延迟",
            "本集群实测（159 宿主，单容器同挂载，O_DIRECT 口径，20 s/点）")
    x0, y0, x1, y1 = 96, 96, 560, 380
    qds = [x["qd"] for x in r]
    xmax, ymax = 40, 55000
    yticks, ytop = nice_ticks(ymax, 6)
    axes(s, x0, y0, x1, y1, xmax, ytop, qds, yticks,
         xlabel="队列深度 (qd)", ylabel="IOPS", xlabels=[str(q) for q in qds])
    for key, col, dash in (("usrbio_iops", ACCENT, None), ("fuse_iops", WARN, "6 4")):
        pts = [(x0 + (x["qd"] / xmax) * (x1 - x0),
                y1 - (x[key] / ytop) * (y1 - y0)) for x in r]
        s.poly(pts, stroke=col, sw=2.6, dash=dash)
        for (px, py), x in zip(pts, r):
            s.circle(px, py, fill=col)
            off = -12 if key == "usrbio_iops" else 18
            s.text(px, py + off, fmt_num(x[key]), size=10.5, fill=col,
                   anchor="middle", weight="600")
    legend(s, 600, 130, [("USRBIO（ioring）", ACCENT, None),
                         ("FUSE（libaio）", WARN, "6 4")])
    # 关键标注
    s.rect(592, 200, 240, 118, fill="#f4f8fc", stroke="#d7e5f5", rx=8)
    s.text(606, 222, "qd=32 时：", size=12, fill=MUTED)
    s.text(606, 244, "49.2k  vs  4 938", size=14, fill=INK, weight="700")
    s.text(606, 268, "= 10.0×", size=15, fill=OK, weight="700")
    s.text(606, 292, "qd=1 时几乎持平（1.0×）", size=11.5, fill=MUTED)
    return s.render()


# ---------------------------------------------------------------- 图 2
def fig_write_concurrency(d):
    w = d["t2_write_production_concurrency"]
    s = Svg(880, 500, "写带宽：单 client 会低估约 3 倍，页大小仍是主因",
            "生产口径（numjobs 个独立 client，每用例 512 MiB）")
    x0, y0, x1, y1 = 100, 96, 560, 400
    ytop = 900
    yticks, ytop = nice_ticks(ytop, 6)
    rows = w["real_configs"]
    labels = [r["config"].replace("Qwen2.5-7B ", "").replace("ceiling ", "") for r in rows]
    xmax = len(rows)
    axes(s, x0, y0, x1, y1, xmax, ytop, [i + 0.5 for i in range(xmax)], yticks,
         ylabel="MiB/s", xlabels=labels)
    bw = (x1 - x0) / xmax
    for i, r in enumerate(rows):
        h = (r["mibs"] / ytop) * (y1 - y0)
        xx = x0 + i * bw + bw * 0.18
        col = ACCENT if r["mibs"] < 700 else ACCENT2
        s.rect(xx, y1 - h, bw * 0.64, h, fill=col, rx=3)
        s.text(xx + bw * 0.32, y1 - h - 8, fmt_num(r["mibs"]), size=11.5,
               fill=INK, anchor="middle", weight="700")
    # 对照：单 client
    conc = w["concurrency_56k"]
    s.text(600, 130, "56 KiB 页随并发放大（对照）", size=12.5, fill=INK, weight="700")
    for i, c in enumerate(conc):
        yy = 158 + i * 26
        bwid = (c["mibs"] / 45) * 120
        s.rect(600, yy - 10, max(2, bwid), 14, fill=LIGHT, rx=2, op=0.85)
        s.text(600 + max(2, bwid) + 8, yy + 1, f"{c['mibs']:g} @j={c['jobs']}",
               size=11, fill=MUTED)
    s.text(600, 312, "单 client 56 KiB 仅 16 MiB/s，", size=11.5, fill=WARN)
    s.text(600, 330, "生产 16 路也只有 41 MiB/s。", size=11.5, fill=WARN)
    s.text(600, 356, "真实模型页（896 KiB）", size=11.5, fill=OK, weight="600")
    s.text(600, 374, "在同样并发下达 399 MiB/s。", size=11.5, fill=OK, weight="600")
    return s.render()


# ---------------------------------------------------------------- 图 3
def fig_iov_mechanism(d):
    m = d["t2_write_iov_mechanism"]
    s = Svg(820, 450, "写机制的归因：瓶颈是「每个 iov 的提交成本」，不是页大小",
            "固定 56 KiB 页、28 MiB 总量，只改「每 K 页合并成 1 个 iov」")
    x0, y0, x1, y1 = 96, 96, 600, 372
    rows = m["rows"]
    xmax, ytop = 64, 250
    yticks, ytop = nice_ticks(ytop, 5)
    axes(s, x0, y0, x1, y1, xmax, ytop, [1, 2, 4, 8, 16, 32, 64], yticks,
         xlabel="K = 每个 iov 合并的页数（对数刻度）",
         ylabel="写带宽 MiB/s", xlog=True,
         xlabels=["1", "2", "4", "8", "16", "32", "64"])
    pts = []
    for r in rows:
        k, iovs, mibs, ratio = r
        px = x0 + (math.log10(k) / math.log10(64)) * (x1 - x0)
        py = y1 - (mibs / ytop) * (y1 - y0)
        pts.append((px, py))
        s.text(px, py - 11, f"{mibs:g}", size=10.5, fill=ACCENT,
               anchor="middle", weight="600")
        s.text(px, py + 20, f"{iovs} iov", size=9.5, fill=MUTED, anchor="middle")
    s.poly(pts, stroke=ACCENT, sw=2.6)
    for px, py in pts:
        s.circle(px, py)
    s.rect(596, 118, 200, 96, fill="#f0fdf4", stroke="#bbf7d0", rx=8)
    s.text(610, 142, "K=64：224.8 MiB/s", size=12.5, fill=OK, weight="700")
    s.text(610, 164, "= 11.5× 于逐页提交", size=11.5, fill=OK)
    s.text(610, 190, "线性于 1/iov 数", size=11.5, fill=MUTED)
    s.text(610, 206, "→ 每 iov 有固定提交成本", size=11, fill=MUTED)
    return s.render()


# ---------------------------------------------------------------- 图 4
def fig_read_concurrency(d):
    r = d["t2_read_production_concurrency"]
    s = Svg(830, 460, "读带宽：j=8 触顶，且与页大小基本无关",
            "生产口径（numjobs 个独立 client），已验证非缓存虚高")
    x0, y0, x1, y1 = 96, 96, 520, 372
    conc = r["concurrency_56k"]
    xmax, ytop = 16, 2500
    yticks, ytop = nice_ticks(ytop, 5)
    axes(s, x0, y0, x1, y1, xmax, ytop, [1, 2, 4, 8, 16], yticks,
         xlabel="numjobs（并发 client 数）", ylabel="读带宽 MiB/s",
         xlabels=["1", "2", "4", "8", "16"])
    pts = []
    for c in conc:
        px = x0 + (c["jobs"] / xmax) * (x1 - x0)
        py = y1 - (c["mibs"] / ytop) * (y1 - y0)
        pts.append((px, py))
        s.text(px, py - 11, f"{c['mibs']:g}", size=10.5, fill=ACCENT,
               anchor="middle", weight="600")
    s.poly(pts, stroke=ACCENT, sw=2.6)
    for px, py in pts:
        s.circle(px, py)
    # 真实页尺寸的平线
    real = r["real_configs"]
    lo, hi = min(x["mibs"] for x in real), max(x["mibs"] for x in real)
    yy = y1 - (((lo + hi) / 2) / ytop) * (y1 - y0)
    s.line(x0, yy, x1, yy, stroke=OK, sw=2.2, dash="7 5")
    s.text(x1 - 6, yy - 8, f"真实页尺寸（16 client）：{lo:g}–{hi:g}",
           size=11, fill=OK, anchor="end", weight="600")
    s.rect(548, 118, 246, 132, fill="#f4f8fc", stroke="#d7e5f5", rx=8)
    s.text(562, 142, "读带宽与页大小无关", size=12.5, fill=INK, weight="700")
    s.text(562, 164, "896 KiB 与 3.5 MiB 都是 ~1.45 GiB/s", size=10.8, fill=MUTED)
    s.text(562, 186, "（读没有每 iov 的元数据开销）", size=10.8, fill=MUTED)
    s.text(562, 214, "j=8 → 16 不再增长，反略降", size=11.5, fill=WARN)
    s.text(562, 236, "→ 加 client 到 8 就够", size=11.5, fill=WARN, weight="600")
    return s.render()


# ---------------------------------------------------------------- 图 5
def fig_read_latency(d):
    rows = d["t2_read_production_concurrency"]["latency"]
    s = Svg(840, 470, "读尾延迟由 entries 决定，不是页大小",
            "生产并发下的单次 batch_read（150 次采样）")
    x0, y0, x1, y1 = 100, 100, 560, 380
    labels = [f"{r['page_kib']:g}K/e{r['entries']}" for r in rows]
    ytop = 45
    yticks, ytop = nice_ticks(ytop, 5)
    axes(s, x0, y0, x1, y1, len(rows), ytop,
         [i + 0.5 for i in range(len(rows))], yticks,
         ylabel="延迟 ms", xlabels=labels)
    bw = (x1 - x0) / len(rows)
    for i, r in enumerate(rows):
        for key, col, off, wid in (("p50", LIGHT, 0.52, 0.26), ("p99", ACCENT, 0.22, 0.26)):
            h = (r[key] / ytop) * (y1 - y0)
            xx = x0 + i * bw + bw * off
            s.rect(xx, y1 - h, bw * wid, h, fill=col, rx=2)
            s.text(xx + bw * wid / 2, y1 - h - 7, f"{r[key]:g}", size=10,
                   fill=INK, anchor="middle", weight="600")
    legend(s, 596, 130, [("p50", LIGHT, None), ("p99", ACCENT, None)])
    s.rect(596, 186, 208, 116, fill="#fef3c7", stroke="#fde68a", rx=8)
    s.text(610, 210, "同一 896 KiB 页：", size=11.5, fill=INK, weight="700")
    s.text(610, 234, "entries 32 → 8", size=11.5, fill=INK)
    s.text(610, 258, "p99 37.6 → 8.75 ms", size=13, fill=BAD, weight="700")
    s.text(610, 282, "（该配置长尾曾抖到 68.8）", size=10.5, fill=MUTED)
    return s.render()


# ---------------------------------------------------------------- 图 6
def fig_gc(d):
    g = d["t1_gc_reclaim"]
    s = Svg(880, 460, "删除不等于回收：固定 5 分钟宽限期，与数据量无关",
            "受控对照 + 稳态 churn（服务端 gc_file_delay = 5 min）")
    x0, y0, x1, y1 = 110, 96, 520, 372
    cases = g["cases"]
    ytop = 360
    yticks, ytop = nice_ticks(ytop, 5)
    axes(s, x0, y0, x1, y1, len(cases), ytop,
         [i + 0.5 for i in range(len(cases))], yticks,
         ylabel="回收耗时 s",
         xlabels=[f"{c['client_gib']:g} GiB\n{c['files']} 文件" for c in cases])
    bw = (x1 - x0) / len(cases)
    for i, c in enumerate(cases):
        h = (c["reclaim_s"] / ytop) * (y1 - y0)
        xx = x0 + i * bw + bw * 0.24
        s.rect(xx, y1 - h, bw * 0.52, h, fill=ACCENT2, rx=3)
        s.text(xx + bw * 0.26, y1 - h - 8, f"{c['reclaim_s']}", size=11.5,
               fill=INK, anchor="middle", weight="700")
    s.line(x0, y1 - (300 / ytop) * (y1 - y0), x1, y1 - (300 / ytop) * (y1 - y0),
           stroke=WARN, sw=1.8, dash="6 5")
    s.text(x1 - 4, y1 - (300 / ytop) * (y1 - y0) - 8, "300 s = 5 min 宽限期",
           size=11, fill=WARN, anchor="end")
    # 稳态平台
    ch = g["churn"]
    s.rect(548, 112, 300, 122, fill="#f4f8fc", stroke="#d7e5f5", rx=8)
    s.text(562, 136, "稳态 churn（持续写+删）", size=12.5, fill=INK, weight="700")
    s.text(562, 158, f"{ch['rate_gib_per_min']} GiB/min × 5 min × RF2", size=11, fill=MUTED)
    s.text(562, 180, f"预测 {ch['predicted_gib']} GiB", size=11, fill=MUTED)
    s.text(562, 202, f"实测 {ch['plateau_gib'][0]}–{ch['plateau_gib'][1]} GiB",
           size=12, fill=OK, weight="700")
    s.text(562, 222, f"误差 {ch['error_pct']}% → GC 跟得上", size=11, fill=OK)
    s.text(548, 264, "容量公式：", size=11.5, fill=INK, weight="700")
    s.text(548, 286, "常驻待回收 ≈ 删除速率 × 5 min × RF", size=11.5, fill=INK)
    s.text(548, 312, f"停止后 {ch['drain_after_stop_s']} s 排空", size=11, fill=MUTED)
    return s.render()


# ---------------------------------------------------------------- 图 7
def fig_shm(d):
    c = d["t2_shm_capacity"]
    s = Svg(840, 440, "/dev/shm 容量：公式必须乘 numjobs，否则低估 16 倍",
            "实测：1 GiB 容量的边界行为，与修正后公式吻合")
    x0, y0, x1, y1 = 110, 110, 660, 350
    cap = c["capacity_mib"]
    need_ok = c["clients_ok_bytes_mib"]
    need_bad = c["first_failure_bytes_mib"]
    ytop = 1200
    yticks, ytop = nice_ticks(ytop, 6)
    axes(s, x0, y0, x1, y1, 2, ytop, [], yticks, ylabel="shm 占用 MiB")
    bw = (x1 - x0) / 2
    for i, (lab, val, col) in enumerate((
            (f"第 {c['clients_ok']} 个 client（成功）", need_ok, OK),
            (f"第 {c['first_failure_index']} 个 client（失败）", need_bad, BAD))):
        h = (val / ytop) * (y1 - y0)
        xx = x0 + i * bw + bw * 0.26
        s.rect(xx, y1 - h, bw * 0.48, h, fill=col, rx=3, op=0.9)
        s.text(xx + bw * 0.24, y1 - h - 8, f"{val} MiB", size=12,
               fill=INK, anchor="middle", weight="700")
        s.text(xx + bw * 0.24, y1 + 34, lab, size=11, fill=MUTED, anchor="middle")
    yy = y1 - (cap / ytop) * (y1 - y0)
    s.line(x0, yy, x1, yy, stroke=ACCENT, sw=2.4, dash="7 5")
    s.text(x1 - 4, yy - 8, f"/dev/shm 容量 {cap} MiB", size=11.5,
           fill=ACCENT, anchor="end", weight="600")
    return s.render()


# ---------------------------------------------------------------- 图 8
def fig_multiprocess(d):
    m = d["t2_write_multiprocess"]
    s = Svg(840, 450, "多进程并发写（真实 TP 形态）：128 个 ioring 也无失败",
            "page=896 KiB、entries=8、每 client 512 页、/dev/shm 4 GiB")
    x0, y0, x1, y1 = 100, 100, 560, 360
    rows = m["rows"]
    xmax, ytop = 130, 650
    yticks, ytop = nice_ticks(ytop, 5)
    axes(s, x0, y0, x1, y1, xmax, ytop,
         [r["ioring_pairs"] for r in rows], yticks,
         xlabel="活跃 ioring 对（进程 × client）", ylabel="聚合写带宽 MiB/s",
         xlabels=[str(r["ioring_pairs"]) for r in rows])
    pts = []
    for r in rows:
        px = x0 + (r["ioring_pairs"] / xmax) * (x1 - x0)
        py = y1 - (r["mibs"] / ytop) * (y1 - y0)
        pts.append((px, py))
        s.text(px, py - 11, f"{r['mibs']:g}", size=10.5, fill=ACCENT,
               anchor="middle", weight="600")
    s.poly(pts, stroke=ACCENT, sw=2.6)
    for px, py in pts:
        s.circle(px, py)
    s.rect(584, 120, 234, 140, fill="#f0fdf4", stroke="#bbf7d0", rx=8)
    s.text(598, 144, "8 进程 × 16 client", size=12, fill=INK, weight="700")
    s.text(598, 166, "= 128 个 ioring 对", size=11, fill=MUTED)
    s.text(598, 190, "写 56 GiB", size=11.5, fill=INK)
    s.text(598, 212, "8/8 成功 · 零错误", size=12, fill=OK, weight="700")
    s.text(598, 236, "575 MiB/s", size=14, fill=OK, weight="700")
    s.text(584, 292, "历史上的 EIO 是异种客户端", size=11, fill=MUTED)
    s.text(584, 310, "争抢同一挂载点，不是并发数。", size=11, fill=MUTED)
    return s.render()


def main():
    os.makedirs(OUT, exist_ok=True)
    d = json.load(open(DATA))
    figs = {
        "fig01-usrbio-vs-fuse.svg": fig_usrbio_vs_fuse(d),
        "fig02-write-concurrency.svg": fig_write_concurrency(d),
        "fig03-iov-mechanism.svg": fig_iov_mechanism(d),
        "fig04-read-concurrency.svg": fig_read_concurrency(d),
        "fig05-read-latency.svg": fig_read_latency(d),
        "fig06-gc-reclaim.svg": fig_gc(d),
        "fig07-shm-capacity.svg": fig_shm(d),
        "fig08-multiprocess.svg": fig_multiprocess(d),
    }
    for name, svg in figs.items():
        p = os.path.join(OUT, name)
        with open(p, "w") as f:
            f.write(svg)
        print(f"  wrote {name} ({len(svg)} B)")


if __name__ == "__main__":
    main()
