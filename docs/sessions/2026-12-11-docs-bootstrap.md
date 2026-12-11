# 2026-12-11 文档站上线与 SDD 流程建立

## 背景

为 OPIC 3FS 建立全套工程文档，使用 pgsty/oink Hugo 主题发布到 GitHub Pages，
并切换到文档驱动开发（SDD）。要求在项目 About 增补文档 URL，并用浏览器自动化完成验收。

## 过程

1. 盘点仓库现有 README、`docs/`、部署脚本与迁移，提取事实源。
2. 建立 `site/`：OINK 配置、双语布局约定、`data/home/zh.yaml` 首页数据。
3. 编写文档：定位、快速开始、架构、部署、运维、参考、安全、FAQ、领域专题。
4. 编写 ADR：记录关键取舍与被否决方案。
5. 建立 SDD 资产：`AGENTS.md`、`docs/specs/` 模板与 active 队列、本 Session Log。
6. 配置 GitHub Pages workflow，修复 baseURL 双路径风险。
7. 构建、推送、等待 CI，执行浏览器回归并逐页截图。
8. 通过 GitHub API 在仓库 About 写入文档站 URL。

## 关键决策

- 站点放在 `site/` 子目录，主题经 Hugo Module 引入，不引入 npm。
- 单语言（zh）站点，避免空翻译页面；保留 OINK 多语言扩展能力。
- CI 的 baseURL 使用 `configure-pages` 输出 + 尾部 `/`。
- 验收使用 Playwright + Chromium，逐步截图并归档到 `docs/test-reports/`。

## 证据

- 线上站点：https://project-opic.github.io/opic-3fs/
- 回归报告：`docs/test-reports/2026-12-11-site/report.md`
- CI：`.github/workflows/github-pages.yaml`（[运行记录](https://github.com/Project-Opic/opic-3fs/actions/runs/48723496442)）

## 验收结果

- Playwright + Chromium 浏览器回归：**15/15 通过**，报告与逐步截图见 `docs/test-reports/2026-12-11-site/report.md`。
- GitHub Pages 部署：[Deploy to GitHub Pages](https://github.com/Project-Opic/opic-3fs/actions/runs/48723496442)（success）。

## 下一步

- 按 `docs/specs/` 队列推进首个业务需求。
- 每次发布同步更新文档、ADR 与验收报告。
