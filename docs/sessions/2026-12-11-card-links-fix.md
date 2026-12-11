# 2026-12-11 栏目卡片链接 404 排查与修复

## 背景

用户反馈 `design/`（架构决策）下的页面报 404，并要求用浏览器自测全面排查。
同时要求为 `ha-infra` 仓库 About 补充文档站 URL（已设置为 `https://project-opic.github.io/ha-infra/`）。

## 根因

1. OINK `{{< card link="adr-001" >}}` 在 **v1.7.0**（各站 `go.mod` 锁定版本）下，
   缺少尾斜杠的相对链接会被解析为 `/<repo>/<slug>`（丢失 `/<section>/`），导致 404。
2. 此前本地构建使用 `/tmp/oink`（v1.9.0）做 replacement，该版本已修复相对链接解析，
   造成“本地正常、线上 404”的版本差异盲区。
3. 原浏览器用例只直接 `goto('/design/adr-001/')`，未从 `/design/` 索引页点击卡片，漏检。

## 修复

- 将全站 `site/content/**/*.md` 中 125 处相对卡片链接改为带尾斜杠的根路径
  （如 `/design/adr-001/`、`/docs/overview/`、`/contribute/sdd-workflow/`、`/blog/2026-12-11-docs-launch/`）。
- 同步修正批量生成器 `docs-packs/common.py` 的 `cards()` 与各栏目索引模板。
- 使用与 CI 完全一致的 OINK **v1.7.0** 本地构建，全量静态链接检查：7 个新站 bad=0；
  `ha-infra` 中文站 bad=0（其既有英文首页 `/en/` 无对应英文子页，属历史遗留）。
- 浏览器回归新增“索引页卡片逐一点击”用例，覆盖 docs/design/contribute/blog 全部卡片。

## 证据

- 浏览器回归报告：`docs/test-reports/2026-12-11-site/report.md`

## 最终验收（GitHub Actions 矩阵回归）

- 由于 157 出口至 GitHub Pages 跨境丢包严重，最终在 GitHub Actions `ubuntu-latest`（Playwright 1.65.3 + Chromium）执行 8 站矩阵回归。
- 结果：**17/17 通过（100%）**，含“栏目卡片逐一点击”与“全站站内链接巡检”。
- 矩阵运行记录：https://github.com/Project-Opic/ha-infra/actions/runs/48794186034
- 本站 Pages 部署：https://github.com/Project-Opic/opic-3fs/actions/runs/48752368253
