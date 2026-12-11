# SPEC / DESIGN 队列

本目录是文档驱动开发的输入层：**先写清楚要什么、怎么设计，再写代码。**

## 目录

```
docs/specs/
  README.md
  templates/
    spec-template.md
    design-template.md
    adr-template.md
  active/
    0001-docs-site.md
```

## 状态流转

`draft` → `review` → `accepted` → `implementing` → `done` → `archived`

- `active/` 只放未完成的 SPEC；完成后移入 `archive/YYYY/`。
- 一个 SPEC 一个文件，编号四位递增。
- 架构取舍写到 `site/content/design/adr-00N/`，SPEC 只链接 ADR。

## SPEC 必须包含

1. 背景与问题（用户故事）
2. 目标与非目标
3. 验收标准（可执行、可验证）
4. 设计与约束（或链接 DESIGN）
5. 风险与回滚
6. 证据（测试报告/命令/截图路径）

## 纪律

- 没有 SPEC 不开工；紧急修复允许先修后补，但必须在同一个 PR 内补齐。
- 验收标准不写"正常""可用"，必须写可观察的结果。
- 文档与代码同批提交；文档站构建失败视为交付失败。
