---
title: 文档
linkTitle: 文档
weight: 10
description: >-
  基于 deepseek-ai/3FS 的 OPIC 专有发行版：openEuler + clang 17 构建基线、K8s DNS 补丁、HA Helm chart、FDB 与全生命周期运维。
---

本章节是 OPIC 3FS 的使用者文档：从定位、架构到部署、运维与排障。

{{< cards >}}
{{< card link="/docs/overview/" title="项目定位">}}发行版是什么、组件、能力边界与上游差异{{< /card >}}
{{< card link="/docs/quickstart/" title="快速开始">}}子模块、补丁、编译、镜像与最小部署{{< /card >}}
{{< card link="/docs/architecture/" title="架构">}}分离式架构、CRAQ、FDB 元数据与 K8s 拓扑{{< /card >}}
{{< card link="/docs/deployment/" title="部署指南">}}FDB、Helm chart、镜像流水线与验收{{< /card >}}
{{< card link="/docs/operations/" title="运维手册">}}巡检、监控、升级、节点替换与故障速查{{< /card >}}
{{< card link="/docs/reference/" title="参考手册">}}二进制、chart values、脚本、镜像与端口{{< /card >}}
{{< card link="/docs/security/" title="安全基线">}}RDMA 网络、凭据、镜像供应链与数据边界{{< /card >}}
{{< card link="/docs/domain/" title="生命周期与 KV-Cache">}}部署/升级/替换 runbook 与 KV-Cache 验证结论{{< /card >}}
{{< card link="/docs/faq/" title="FAQ">}}编译、FDB、DNS、镜像与性能问题{{< /card >}}
{{< /cards >}}
