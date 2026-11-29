# KV-Cache 卸载 3FS 统一验证 · 任务书（LLM-Service 栈）

> **目标**：在 opic-uat-k8s（master-01/02/03 = 10.26.8.159/160/161）上，用
> 单副本(RF=1)与双副本(RF=2)的 3FS 承载 KV-Cache 卸载，做端到端推理验证。
> 交付：完整测试报告（环境详情/案例清单/用例设计/脚本+截图/结论，可复现）。
>
> **日期**：2026-11-28　**状态**：进行中

## 软件版本（已核对 tag 存在）

| 组件 | 版本 | 来源 | 安装 |
|---|---|---|---|
| sglang | **0.5.23** | github sgl-project/sglang | `sglang-cpu`（pyproject_cpu.toml，官方 CPU server） |
| llm-d | **1.0.0** | github llm-d/llm-d | 源码/pip |
| vllm | **0.34.0** | github vllm-project/vllm | CPU backend（官方支持） |
| LMCache | **0.5.9rc1** | github LMCache/LMCache | 源码编译 + `BUILD_WITH_HF3FS=1` |
| 模型 | Qwen3-8B（-Instruct） | **ModelScope**(modelscope.cn) | 下载权重 |

> 说明：任务称「vlm 0.34.0」，用户澄清 vlm = vllm-project/vllm，版本 0.34.0。

## 3FS 拓扑（LDK 已在集群）

- 节点：master-01(159) / master-02(160) / master-03(161)，各 1×storage + 1×fuse DS
- 3FS mount：宿主机 `/mnt/3fs`（fuse DS，`3fs-virt` 可见）
- **单副本**：chainTable 3（RF=1，24 链）→ 目录 `/mnt/3fs/kvcold`
- **双副本**：chainTable 1（RF=2，48 链）→ 目录 `/mnt/3fs/kvhot`
- D4 Pod 形态：镜像自带 fuse 客户端 + `/dev/shm` 放大 + RDMA 挂入（复用 `kvcache-bench-pod.yaml`）

## LMCache ↔ 3FS 集成（源码核实）

- `hf3fs_l2_adapter.py`：原生 C++ 3FS connector（`mount_point` + `base_paths` 配置）
- 编译开关：`BUILD_WITH_HF3FS=1`（`HF3FS_INCLUDE_DIR`/`HF3FS_LIB_DIR` + system Abseil）
- 产物：`lmcache.lmcache_hf3fs` 扩展；配置字段 `ior_entries`/`io_depth`/`numa_id`（USRBIO 同族）

## 里程碑

- [ ] M1 环境：Pod 形态就绪（sglang-cpu + vllm CPU + llm-d + LMCache(hf3fs)）
- [ ] M2 模型：Qwen3-8B 从 ModelScope 拉取
- [ ] M3 端到端：单/双副本 KV 卸载推理（Prefill/Decode/卸载/回读）
- [ ] M4 报告：环境+案例+脚本+截图+结论（含单位）

## 复验要求

- 测试 Pod 与数据保持现状（不清理），供手工复验。
- 脚本/配置以「代码块」形式进报告，截图进报告。
