---
title: ADR-001：上游基线 + 最小 K8s 补丁
linkTitle: ADR-001
weight: 1
description: >-
  只移植两个 DNS 补丁，不融合容器化 fork 的完整构建体系。
---

- 状态：已接受（2026-12）
- 决策者：OPIC Platform
- 相关模块：源码基线

## 上下文

容器化 fork（alibabacloud-3FS）提供了 `super/` 构建体系与 K8s 适配，但它的构建面、
依赖版本与上游差异较大。直接融合会让源码基线难以跟随上游，也会引入不必要的维护负担。
OPIC 真正需要的只是让 mgmtd 能用 headless Service 名并在 Pod IP 变化后自愈。

## 决策

- 基线固定 `deepseek-ai/3FS` `1aabc71`；
- 只 cherry-pick 两个 mgmtd DNS 补丁（`net::NamedAddress`、DNS 刷新）；
- 固定 openEuler 24.03-LTS-SP1 + clang 17.0.6 构建；
- 保留上游目录与构建方式，补丁集中在 `patches/`；
- 镜像 tag 与源码 commit 对应（`oe-487d710`）。

## 后果

- ✅ 上游同步成本低，冲突面小。
- ✅ 构建与运行行为可复现。
- ⚠ 需要自己维护 K8s 部署资产（chart/operator）。
- ⚠ 上游接口变化仍需逐次适配。

## 被否决的备选

| 方案 | 否决理由 |
|---|---|
| 直接使用 alibabacloud-3FS 全量 fork | 构建面翻倍，跟随上游困难 |
| 直接使用上游镜像 | headless Service 场景启动失败 |
| 自研存储系统 | 重复造轮子，复杂度不可接受 |
