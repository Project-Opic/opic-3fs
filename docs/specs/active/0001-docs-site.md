---
spec: 0001
title: 文档站与 SDD 流程落地
status: done
owner: OPIC Platform
created: 2026-12-11
---

# SPEC-0001：文档站与 SDD 流程落地

## 背景

OPIC 3FS 的工程知识分散在 README、零散 Markdown 与提交记录中，
Agent 与新人需要反复重建上下文。需要一套可交付、可检索、可被 Agent 读取的文档站，
并把开发流程切换为文档驱动。

## 用户故事

- 作为新加入的工程师，我能在 10 分钟内找到项目定位、架构、启动方式与排障入口。
- 作为 Agent，我能在开工前通过 `AGENTS.md` 与 `llms.txt` 获得稳定上下文。
- 作为维护者，我能在验收时按文档逐条执行，并留下截图与命令证据。

## 目标

- 使用 OINK 主题与 Hugo Module 建立 `site/` 文档站。
- 配置 GitHub Pages 自动构建与部署。
- 建立 `AGENTS.md`、`docs/specs/`、`docs/sessions/` 三层工作记忆。
- README 与 GitHub About 增加文档站地址。

## 非目标

- 不重写业务代码；本 SPEC 只覆盖文档与流程。
- 不引入 npm / Node 构建链；保持 Hugo 单二进制构建。

## 验收标准

| # | 标准 | 证据 |
|---|---|---|
| A1 | 站点首页、文档、设计、贡献、博客均返回 200 | 浏览器回归报告 |
| A2 | 首页卡片可进入对应栏目 | 逐步截图 |
| A3 | 明暗/预设切换生效 | `<html>` 属性断言 + 截图 |
| A4 | `llms.txt` 与页面 Markdown 输出可访问 | HTTP 200 |
| A5 | GitHub Actions 构建部署成功 | CI run 链接 |
| A6 | README 与 GitHub About 含文档 URL | 仓库页面截图/API 结果 |

## 设计约束

- 内容遵循 OINK 约定：`content/<section>/_index.zh.md` 或页面文件。
- 首页由 `site/data/home/zh.yaml` 驱动。
- baseURL 只由 `configure-pages` 输出补尾部 `/`，禁止二次拼项目名。
- 本地构建使用 `HUGO_MODULE_REPLACEMENTS` 指向本地 OINK，CI 使用固定版本。

## 风险与回滚

- 风险：GitHub Pages 首次启用需要仓库设置。回滚：删除 workflow，站点不影响代码。
- 风险：主题升级破坏短代码。回滚：回退 `site/go.mod` 版本并重跑构建。

## 证据

- 浏览器回归：`docs/test-reports/2026-12-11-site/`
- CI：GitHub Actions `Deploy to GitHub Pages`
- 会话记录：`docs/sessions/2026-12-11-docs-bootstrap.md`
