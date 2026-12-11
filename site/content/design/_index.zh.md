---
title: 设计
linkTitle: 设计
weight: 20
description: >-
  架构决策记录（ADR）：关键取舍、边界与被否决方案。
---

架构决策记录（Architecture Decision Record）记录"为什么这样做"，与代码同等重要。

{{< cards >}}
{{< card link="/design/adr-001/" title="ADR-001">}}只移植两个 DNS 补丁，不融合容器化 fork 的完整构建体系。{{< /card >}}
{{< card link="/design/adr-002/" title="ADR-002">}}分批升级、节点替换、target 健康聚合不塞进 Helm chart。{{< /card >}}
{{< card link="/design/adr-003/" title="ADR-003">}}以冷热分层替代全局降副本，兼顾容量与可靠性。{{< /card >}}
{{< /cards >}}
