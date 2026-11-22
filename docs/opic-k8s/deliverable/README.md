# 交付数据资产

本目录是 [`kvcache-3fs-validation-report.md`](../kvcache-3fs-validation-report.md) 的数据层。

## 结构

| 文件 | 用途 | 谁维护 |
|---|---|---|
| `measurements.json` | **所有实测数字的唯一来源** | 手工维护（新增实验时） |
| `figs/*.svg` | 8 张矢量图 | **由脚本生成，勿手改** |
| `kvcache-3fs-measurements.xlsx` | 13 个工作表，评审/验收用 | **由脚本生成，勿手改** |

## 再生成

```bash
python3 deploy/opic-k8s/scripts/gen-kvcache-charts.py    # JSON -> SVG
python3 deploy/opic-k8s/scripts/gen-kvcache-workbook.py  # JSON -> XLSX
```

## 为什么用 JSON 做单一事实源

本次验证中，同一个数字在结论报告、技术方案、交付报告里各写一遍，
**极易出现「改了 A 忘了 B」**。实测已经因此出过一次问题
（`56 KiB` 是 bytes/token 还是页大小，两个文档一度不一致）。

所以现在：**数字只写在 `measurements.json`，图表与 Excel 全部从它生成。**
文档正文仍会写数字，但可用脚本核对：

```bash
# 抽查正文提到的数字是否都在数据源里
python3 - <<'PY'
import json
d = json.load(open("docs/opic-k8s/deliverable/measurements.json"))
flat = json.dumps(d)
for v in ["398.8", "779.3", "2363", "37.57", "2.026", "14.81"]:
    print(v, "OK" if v in flat else "MISSING")
PY
```

## 图目录

| 图 | 内容 |
|---|---|
| `fig01-usrbio-vs-fuse.svg` | 4 KiB 随机读：USRBIO 收益在并发 |
| `fig02-write-concurrency.svg` | 写带宽：单 client 低估 3 倍 |
| `fig03-iov-mechanism.svg` | 写机制归因：每 iov 提交成本 |
| `fig04-read-concurrency.svg` | 读带宽：j=8 触顶 |
| `fig05-read-latency.svg` | 读尾延迟由 entries 决定 |
| `fig06-gc-reclaim.svg` | 容量回收：固定 5 分钟 |
| `fig07-shm-capacity.svg` | /dev/shm 容量契约 |
| `fig08-multiprocess.svg` | 多进程并发（128 ioring） |

## 新增实验时的流程

1. 在 `measurements.json` 加一节（带 `conditions` 字段说明口径）；
2. 若是新图，在 `gen-kvcache-charts.py` 加一个 `fig_*` 函数并注册；
3. 重跑两个生成脚本；
4. 在交付报告第 5 节（案例清单）与第 7 节（结果）登记；
5. 提交时把 SVG / XLSX 一并提交（它们是交付物，不是构建产物）。
