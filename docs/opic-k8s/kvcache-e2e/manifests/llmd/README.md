# llm-d 1.0.0 部署说明（已在本集群实测通过）

## 结论先行

llm-d v1.0.0 在本集群**已成功部署并完成端到端验证**：

- Endpoint Picker + Envoy 双容器 `2/2 Running`
- 三条 controller（inferencepool / inferenceobjective / pod）全部工作
- 端点发现成功（`Pod added`）
- 请求经 `Envoy(:8081) → EPP(:9002) → vLLM(:8000)` 返回 HTTP 200 与真实推理结果
- 全程纯 CPU，无需 GPU

实测记录：`../../results/TC-F-10-llmd-deployed.txt`

## 关键认知：不需要编译 vLLM

`llm-d/llm-d` 元仓库里的 `docker/Dockerfile.cpu` 会 `git clone` vLLM 并从源码
`setup.py bdist_wheel`。那是为「自建全栈镜像」准备的路径，**实际部署不需要**。

本环境实际只用了三个现成镜像：

| 组件 | 镜像 | 大小 |
|---|---|---|
| Endpoint Picker | `ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0` | 78.7 MB |
| Envoy | `docker.io/envoyproxy/envoy:distroless-v1.33.2` | — |
| 后端 | 自建 `kvcache-e2e:v0.7`（vLLM 0.34.0 CPU） | — |

## ghcr.io 的 401 不是「拉不下来」

早期误判的根源：裸请求 `https://ghcr.io/v2/` 返回 401，就以为网络不通。
实际 401 是标准认证挑战，正确流程是：

```bash
# 1) 换 token
TOKEN=$(curl -s "https://ghcr.io/token?scope=repository:llm-d/llm-d-router-endpoint-picker:pull&service=ghcr.io" \
        | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
# 2) 带 token 取 manifest / 直接用 docker pull
docker pull ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0
```

`docker pull` 会自动走这套流程，无需手工拿 token。

## 五个必须处理的坑

| # | 现象 | 原因与解决 |
|---|---|---|
| 1 | `no matches for kind "InferencePool"` | CRD 不在 chart 内。装 GIE **v1.6.2**（版本依据 llm-d-router 的 `go.mod`）的 InferencePool + llm-d 的 InferenceObjective |
| 2 | `missing in charts/ directory: router` | `helm dependency build`（standalone 依赖本地 routerlib）|
| 3 | `Insufficient cpu / memory` | chart 默认 EPP 8CPU+8GiB、Envoy 4CPU+8GiB。本节点仅 4 vCPU，下调到 200m/256Mi |
| 4 | Envoy `InvalidImageName` | standalone 的 envoy 镜像是**完整字符串**，不要用 `image.registry/repository/tag` 三段式去覆盖，否则被渲染成 `map[...]` |
| 5 | `failed to find endpoint candidates` | **后端必须与 InferencePool 同命名空间**。EPP 的 Pod 监听只覆盖该命名空间，跨命名空间即使 label 匹配也发现不到，且不报原因 |

## 目录内容

| 文件 | 用途 |
|---|---|
| `values.yaml` | 部署用的 values（含资源下调、EPP 镜像 tag）|
| `backend.yaml` | vLLM 后端 Deployment（须在 llm-d 命名空间）|
| `../scripts/40-deploy-llmd.sh` | 一键部署 + 端到端验证 |

## 验证方法

```bash
kubectl -n llm-d get pod -o wide
helm list -n llm-d

EPP=$(kubectl -n llm-d get svc llm-d-router-epp -o jsonpath='{.spec.clusterIP}')
curl -s -X POST "http://$EPP:8081/v1/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"/models-small","prompt":"hi","max_tokens":8}'
```

## 未验证的部分（真实边界）

**多后端下的负载均衡与 KV-cache 感知路由收益未验证**。
EPP 的核心价值是按前缀缓存命中择优路由，这需要 ≥2 个推理实例才能体现。
本节点可用内存不足以同时运行两个 8B 引擎，0.6B 也仅勉强容纳一个。
要验证需独立推理节点或 GPU。
