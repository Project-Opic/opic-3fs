# llm-d 1.0.0 在本环境的验证方案

## 关键事实：llm-d 不是一个单体二进制

本仓库 `llm-d/llm-d` v1.0.0 是**元仓库**（guides / proposals / docker 构建脚本），
真正的路由组件在 **`llm-d/llm-d-router` v1.0.0**（2026-10-16 发布）。
路由本身由两部分构成：

| 组件 | 形态 | 是否需要 GPU |
|---|---|---|
| **Endpoint Picker (EPP)** | Go 二进制，通过 ext-proc 与代理通信 | **不需要** |
| **Envoy**（standalone 模式） | 代理，转发请求 | **不需要** |
| 模型后端（vLLM/SGLang） | 真正的推理 | 需要（本环境用 CPU 后端） |

结论：**llm-d 的路由层可以在纯 CPU 节点上完整运行**，这正是本测试要验证的
「完整安装 CPU 支持特性」。

## 为什么不按 `docker/Dockerfile.cpu` 构建

`llm-d/llm-d` v1.0.0 的 `docker/Dockerfile.cpu` 会：

1. 从源码 `git clone` vLLM（固定 commit `ced6857`，对应 v0.30.0）；
2. `uv pip install -r requirements/cpu.txt`；
3. `MAX_JOBS=6 python3 setup.py bdist_wheel` **在本机编译 vLLM**；
4. 再装 NIXL + UCX。

在 4 vCPU / 15.4 GiB 的节点上编译 vLLM 需要数小时且极易 OOM，
因此**不采用该路径**。本报告改为：

| 部分 | 获取方式 |
|---|---|
| EPP | 官方镜像 `ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0` |
| Envoy | `docker.io/envoyproxy/envoy:distroless-v1.33.2` |
| 后端 | 本报告自建的 `kvcache-e2e` 镜像（vLLM 0.34.0 CPU + LMCache） |

这样 llm-d 的**路由逻辑**被真实执行，且后端也用 CPU 引擎，版本满足任务要求。

## 部署方式（standalone，无需 Gateway API）

```bash
# 1) 取 chart
git clone --depth 1 --branch v1.0.0 https://github.com/llm-d/llm-d-router.git

# 2) 安装（EPP + Envoy sidecar）
helm upgrade --install llm-d-router ./llm-d-router/config/charts/llm-d-router-standalone \
  --namespace llm-d --create-namespace \
  --set router.epp.image.registry=ghcr.io \
  --set router.epp.image.tag=v1.0.0

# 3) 确认 EPP 起来了
kubectl -n llm-d get pods
kubectl -n llm-d logs deploy/llm-d-router-epp --tail=50
```

## 验收判据

| # | 判据 | 命令 |
|---|---|---|
| 1 | EPP Pod Ready | `kubectl -n llm-d get pods` 全 Running |
| 2 | EPP 能发现后端 | 日志出现 InferencePool 成员发现 |
| 3 | 请求经 EPP 到达后端 | `curl http://<gateway>/v1/completions` 返回非空 |
| 4 | 版本可读出 | 日志/镜像 tag 为 v1.0.0 |

## 诚实边界

EPP 的核心价值是 **KV-cache 感知路由**（按前缀命中分布选择后端）。
本环境只有**一个**推理后端，因此「路由选择」本身无法体现收益 —— 只能验证
**链路连通与可观测性**。多后端下的路由收益需要至少 2 个推理实例，
而本节点内存不足以同时运行两个 8B 引擎（见报告 §1.2②）。
