# OPIC 3FS 文档索引

本目录是 OPIC 智算底座 3FS 专有发行版的文档入口，配套可执行资产在
[`deploy/opic-k8s/`](../../deploy/opic-k8s/)。源码与构建基线见
[`OPIC-BUILD.md`](../../OPIC-BUILD.md)。

## 文档

| 文档 | 用途 |
|---|---|
| [`onboarding.md`](onboarding.md) / [`.html`](onboarding.html) | **运维新人培训**：架构认知、环境地图、日常巡检、故障处置、升级演练、day-2 operator、安全红线 + 实战练习 |
| [`3fs-lifecycle-handbook.md`](3fs-lifecycle-handbook.md) / [`.html`](3fs-lifecycle-handbook.html) | **全生命周期手册**（培训 + 投产）：软硬件环境、技术方案、编译、镜像、部署、验收、运维、踩坑、投产检查表 |
| [`3fs-deployment-guide.md`](3fs-deployment-guide.md) / [`.html`](3fs-deployment-guide.html) | 容器化部署指南：节点前置、FDB、chart 改造点、验收、源码流水线 |
| [`decisions.md`](decisions.md) | 架构决策记录：为何不融合 fork 的 `super/` 构建、为何不引入 Aliyun 3FS operator CRD、day-2 自动化为何独立成仓 |
| [`upgrade-runbook.md`](upgrade-runbook.md) / [`.html`](upgrade-runbook.html) | 升级窗口执行手册：时间线、门禁、operator/helm 两条路径、中止判据、回滚、实测基线、记录模板 |
| [`upstream-sync.md`](upstream-sync.md) | 上游 `deepseek-ai/3FS` 同步流程：体检脚本、rebase、补丁、重编、tag 策略、冲突预期 |
| [`kvcache-3fs-conclusion.md`](kvcache-3fs-conclusion.md) | **3FS 承载 KV-cache 的结论与建议**（面向决策）：能不能用、USRBIO 接入这个唯一硬约束、page 尺寸的单位修正、三个反直觉的运维事实、未验证边界 |
| [`kvcache-3fs-e2e-test-plan.md`](kvcache-3fs-e2e-test-plan.md) | 上述结论的**技术方案与全部实测数据**：分层矩阵 T0–T4、决策门、归因框架、风险表、复现脚本 |
| [`kvcache-3fs-validation-report.md`](kvcache-3fs-validation-report.md) | **本次验证的完整交付报告**（**专家评审 / 新人培训 / 投产交付**）：软硬件环境、方案要点、24 个案例设计、执行脚本与步骤、8 张实测图、缺陷与方法学教训、投产检查表、新人复现指南 |
| [`rf1-assessment.md`](rf1-assessment.md) | **ReplicaCount 2→1 可行性与成本评估**：能省 ~1.5 TiB；三个专家理由说明为何不建议整体降级，并给出可灰度的「分层存储」替代方案（含源码依据与真实故障复盘） |
| [`tiering-plan.md`](tiering-plan.md) | **冷/热分层存储执行方案**（方案就绪、未执行）：热层 RF=2 不动，冷层新建 RF=1 chainTable。含 10 个已校验的变更产物、严格执行顺序、源码约束、回滚边界。**明确说明分层省的是副本数、不是物理隔离** |
| [`white-paper/kv-cache-3fs-whitepaper.md`](white-paper/kv-cache-3fs-whitepaper.md) / [`.html`](white-paper/kv-cache-3fs-whitepaper.html) | **《基于单副本 3FS 的 KV-Cache 卸载加速技术白皮书》**（md + html 单文件版）：3FS 与 KV-Cache 技术要点、源码逆向（含文件:行依据）、编译、部署、完整测试验证过程（软硬件/案例/脚本/图表）、性能压测与结果分析、技术准入总结与风险措施、二开工作计划 |
| [`deliverable/`](deliverable/) | 交付数据资产：`measurements.json`（**所有数字的唯一来源**）、`figs/*.svg`（8 张矢量图）、`kvcache-3fs-measurements.xlsx`（13 个工作表，评审用） |

`.md` 是事实源，`.html` 是同内容的单文件离线版（固定侧栏目录 + scrollspy + 打印样式），
适合培训投屏与内网分发。

## 可执行资产（`deploy/opic-k8s/`）

| 路径 | 内容 |
|---|---|
| [`README.md`](../../deploy/opic-k8s/README.md) | 部署速查：拓扑、RDMA 前置、存储、部署顺序、镜像、踩坑、当前状态 |
| [`chart/`](../../deploy/opic-k8s/chart) | HA Helm chart（`values.yaml` + 9 个模板：fdb/mgmtd/meta/storage/fuse/admin-cli/init-job/pdb） |
| [`manifests/`](../../deploy/opic-k8s/manifests) | local-path-provisioner、FDB operator（含补漏 Role）、3 个 FDB CRD |
| [`scripts/`](../../deploy/opic-k8s/scripts) | openEuler 编译镜像 `3fs-builder-oe.Dockerfile`、`oe-pack/` 运行镜像与 bake、`build-3fs-oe-images.sh` 三段流水线、`upgrade-3fs-images.sh`、`upgrade-preflight.sh` 升级门禁、`upgrade-refresh-admin-cli.sh` 管控通道刷新、`acceptance.sh` 验收、`check-config-drift.py` 升级前体检、`sync-upstream.sh` 上游同步、`sync-mirror.sh` 镜像机同步、`install-erdma-driver.sh` |

## 版本对应

| 项 | 值 |
|---|---|
| 源码树 | `487d710`（tag [`oe-487d710`](../../OPIC-BUILD.md)） |
| 镜像 | `registry.opic-dev.ccoe.vip:18700/opic/3fs-{mgmtd,meta,storage,fuse,admin-cli,init}:oe-487d710` |
| chart | `0.1.0-ha.1`（集群 `opic-uat-k8s`，helm revision 5） |
| `list-nodes` ReleaseVersion | `250228-dev-1-999999-487d710d` |

## 相关仓库

| 仓库 | 职责 |
|---|---|
| `Project-Opic/opic-3fs`（本仓） | 源码基线、构建流水线、chart/manifests、文档、验收脚本 |
| `Project-Opic/opic-3fs-operator` | day-2 控制面（Apache-2.0，API 组 `storage.opic.io`）：storage 节点替换、分批升级、target 健康聚合；fuse sidecar 注入仅列入路线图，v1alpha1 未实现。不接管 workload 部署 |

## 目标环境

`opic-uat-k8s`：3 节点（10.0.0.59/.60/.61），K8s v1.36.3 + Cilium 1.17.4（kubeasz 部署），
eRDMA 网卡 + 每节点 2 块 NVMe。数据面与存储管理面**强制 RDMA**，TCP 不可替代
（`7016 StorageClient::NoRDMAInterface`）。
