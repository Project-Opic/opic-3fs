---
title: 工作记忆规范（Session Log）
linkTitle: 工作记忆规范（Session Log）
weight: 2
description: >-
  两层工作记忆：编年体原始记录 + AGENTS.md 索引。
---

## 目的

让下一位 Agent（或人类）在五分钟内知道：上次做了什么、为什么这样做、哪里踩过坑。

## 目录约定

```
docs/
  sessions/                  # 原始记录，编年体，只增不改
    2026-12-11-docs-bootstrap.md
  specs/                     # 需求与设计
    README.md                # 队列与模板使用说明
    templates/
      spec-template.md
      design-template.md
      adr-template.md
    active/
      0001-docs-site.md
```

## 一篇 Session Log 必须包含

1. **背景**：谁在什么场景下提出了什么需求。
2. **过程与根因**：按时间线记录关键尝试；失败尝试也要写，避免重蹈覆辙。
3. **决策**：引用了哪份 ADR/SPEC，为什么选它。
4. **证据**：命令、CI 链接、测试报告、截图路径。
5. **下一步**：未完成事项与风险。

## 索引更新

每次会话结束，在 `AGENTS.md` 的"会话索引"表追加一行：日期、主题、记录文件。
索引只写一句话摘要，细节留在 Session Log。

## 纪律

- Session Log 只增不改；纠错用新条目或"更正"小节。
- 不把秘密、令牌、口令写进日志。
- 不把工作记忆散落在 `PLAN.md` / `NOTES.md` / `TODO.md`；统一进 `docs/sessions/`。
