---
title: ADR-002：day-2 控制面独立为 operator
linkTitle: ADR-002
weight: 2
description: >-
  分批升级、节点替换、target 健康聚合不塞进 Helm chart。
---

- 状态：已接受（2026-12）
- 决策者：OPIC Platform
- 相关模块：运维控制面

## 上下文

Helm chart 适合声明式部署，但不适合承载有状态的分批升级与节点替换：这些操作需要
状态机、批次进度、失败回滚与目标健康聚合。把这些逻辑塞进 chart 会导致模板爆炸、
升级不可观测，且与 chart 的幂等语义冲突。

## 决策

将 day-2 控制面独立为 `Project-Opic/opic-3fs-operator`：

- 独立 API 组 `storage.opic.io`；
- 负责分批升级、storage 节点替换、target 健康聚合；
- chart 只负责初始部署与声明式配置；
- operator 与 chart 通过 CR/标签协作，不互相嵌入。

## 后果

- ✅ 升级/替换有明确状态机与可观测进度。
- ✅ chart 保持简单，回滚边界清晰。
- ⚠ 多一个组件需要部署与运维。
- ⚠ operator 与 3FS 版本需要兼容矩阵。

## 被否决的备选

| 方案 | 否决理由 |
|---|---|
| 把逻辑写进 Helm hooks | 状态不可观测，失败难回滚 |
| 用脚本编排 | 并发/重试/状态持久化都要自己实现 |
| 交给通用 operator | 不理解 3FS 的 chain/target 语义 |
