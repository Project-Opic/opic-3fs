# AGENTS.md — OPIC 3FS 工作记忆索引（Agent 开工先读本文件）

> 本文件是工作记忆的**索引层**（第二层）。原始记录见 `docs/sessions/`（编年体，只增不改）。
> 维护规则见站点 [工作记忆规范](https://project-opic.github.io/opic-3fs/contribute/session-log/)。

## 项目一句话

OPIC 3FS 是面向智算底座的 3FS 专有发行版：上游 `deepseek-ai/3FS` + K8s DNS 补丁 + openEuler/clang 17 构建基线，配套 HA Helm chart、FDB operator 与可复现的验收/升级资产。

## 必读顺序（新会话开工前）

1. 本文件（索引）
2. 相关 ADR：`site/content/design/adr-00*/`
3. 相关 SPEC/DESIGN：`docs/specs/`
4. 手册：`site/content/docs/`（架构、快速开始、部署、运维、参考）

## 当前状态（2026-12-11 更新）

- ✅ 文档站上线（OINK 主题，GitHub Pages）：https://project-opic.github.io/opic-3fs/
- ✅ 浏览器回归 17/17 通过（含卡片点击与全站链接巡检）：`docs/test-reports/2026-12-11-site/report.md`
- ✅ SDD 流程生效：SPEC 模板、active 队列、Session Log、AGENTS.md 索引
- ✅ 源码基线、镜像流水线、HA Helm chart、FDB operator、升级 runbook 与 KV-Cache 验证报告可用

## 关键取舍速查

| 主题 | 结论 | 出处 |
|---|---|---|
| 源码基线 | 上游 3FS + 两个 K8s DNS 补丁，不融合 fork 的 `super/` 构建 | ADR-001 |
| day-2 控制面 | 分批升级/节点替换/target 健康聚合独立为 opic-3fs-operator | ADR-002 |
| KV-Cache 准入 | 不做整体 RF=2→1；按冷热分层评估 | ADR-003 |

## 已否决方案（勿重复提议）

- 融合 alibabacloud-3FS 的 `super/` 构建体系（构建面翻倍，收益不足）
- 引入 Aliyun 3FS operator CRD（与上游演进耦合，控制面不可控）
- 直接把 day-2 逻辑塞进 Helm chart（升级/替换需要状态机，chart 不适合）
- 无条件把 ReplicaCount 从 2 降到 1（省 1.5 TiB 但牺牲故障域）
- 跟随上游 main 不锁版本（编译与行为漂移不可复现）

## 下一步方向（按优先级）

1. 冷/热分层存储方案执行与回滚演练（`tiering-plan.md`）
2. 上游同步节奏固化：体检脚本 → rebase → 补丁 → 重编 → tag
3. 更多 KVCache 接入场景的 USRBIO 适配验证

## 会话索引

| 日期 | 主题 | 记录 |
|---|---|---|
| 2026-12-11 | 文档站上线 + SDD 流程建立 | `docs/sessions/2026-12-11-docs-bootstrap.md` |
| 2026-12-11 | 栏目卡片链接 404 排查与修复（OINK v1.7.0 尾斜杠根路径） | `docs/sessions/2026-12-11-card-links-fix.md` |
