# 3FS 运维新人培训（Onboarding）

> 目标读者：接手 OPIC 智算底座 3FS 存储运维的新人。
> 前置：会基本 `kubectl` / `helm` / `ssh`，已阅读《3FS 容器化部署指南》与《全生命周期手册》。
> 读完本文并按 §8 操作一遍，即可独立完成日常巡检、故障上报与在指导下参与升级窗口。

本培训把"到底发生了什么"整理成一张可操作的地图：
**架构是什么 → 机器在哪 → 怎么看出问题 → 出问题了怎么办 → 升级怎么做 → 安全红线**。
每一节都标注了对应的实测命令与结果，可作为查证依据。

---

## 1. 一句话认识这套 3FS

**这是一个跑在 Kubernetes 上的分布式文件系统（RDMA 存储），由 15 个 3FS 进程 + 一套 FDB 元数据数据库组成。**

| 组件 | 数量 | 角色 | 挂了会怎样 |
|---|---|---|---|
| `mgmtd` | 2 | 集群大脑：节点注册、路由、chain 元数据主控 | 主控丢失则集群失联（靠 FDB 选主恢复） |
| `meta` | 3 | 元数据服务（无状态，状态在 FDB） | 丢 2 个才不可用（RF2） |
| `storage` | 3 | 数据落地：每节点 2 盘 × 16 target | 丢 1 个节点数据仍可读（RF2） |
| `fuse` | 3 | 挂载点：把 3FS 以 `/mnt/3fs` 提供给业务 | 单点重启不影响数据 |
| `admin-cli` | 1 | 运维控制台（裸 Pod，**不含在滚动里**） | 重建即可，不影响数据面 |
| FDB | 8 | `fdb-meta-3fs-cluster-controller` + `log`×4 + `storage`×3 | 元数据数据库，**最重要** |
| operator | 1 | day-2 控制面（ns `opic-system`） | 缺失时集群照常跑，只是没有自动化 |

**关键句**：数据面在 storage 节点上走 **eRDMA（RDMA over 网卡）**，管理面走 K8s 网络。
如果用 TCP 替代 RDMA，storage 会报 `7016 StorageClient::NoRDMAInterface` 起不来。
验证数据面是否走 RDMA：`acceptance.sh --with-rdma` 看某节点 `hw_rx_bytes_cnt` 是否随写入增长。

---

## 2. 环境地图（都配好了，直接可连）

### 2.1 三台机器

| 角色 | 地址 | 说明 |
|---|---|---|
| K8s 节点 1 | `10.0.0.59`（master-01） | 也运行 fuse/storage/meta/mgmtd Pod |
| K8s 节点 2 | `10.0.0.60`（master-02） | 同上 |
| K8s 节点 3 | `10.0.0.61`（master-03） | 同上 |
| 编译/镜像枢纽 | `10.26.8.157` | 源码编译、构建镜像、push registry；**运维主战场** |
| registry | `registry.opic-dev.ccoe.vip:18700/opic` | 私有镜像仓库 |

> 登录 157：`ssh root@10.26.8.157`（管理员保管 root 密码，勿外泄）。

### 2.2 导航速查（157 上）

| 想看 | 在哪 |
|---|---|
| 集群当前状态 | `kubectl -n 3fs get tfsc 3fs -o wide` |
| 全部 Pod | `kubectl -n 3fs get pods -o wide` |
| 升级/替换进度 | `kubectl -n 3fs get tfsu,tfsr` |
| 镜像仓库 | `docker images registry.opic-dev.ccoe.vip:18700/opic/3fs-*` |
| chart 与 values | `/opt/opic/3fs/chart/values.yaml`（**线上权威**） |
| 运维脚本 | `/opt/opic/3fs/scripts/` |
| 文档（离线版） | `/opt/opic/3fs/docs/` |
| 源码 / 上游 | `/opt/3fs-build/3fs-upstream`（编译树） |

---

## 3. 日常巡检（每天做，10 分钟）

### 3.1 一键看总览

```bash
# 健康聚合（operator 提供）：Ready + 96 targets + 48 chains，Conditions 全 True
kubectl -n 3fs get tfsc 3fs -o wide
kubectl -n 3fs get tfsc 3fs -o jsonpath='{.status.phase}{" | targets="}{.status.targets}{"\n"}'
```

正常输出（2026-11-17 实测）：

```
NAME   PHASE   VERSION                        TARGETS   CHAINS
3fs    Ready   250228-dev-1-999999-487d710d   96        48
```

### 3.2 状态判读速查表

| 你看到的 | 含义 | 行动 |
|---|---|---|
| `PHASE=Ready`、Conditions 全 True | 一切正常 | 不用动 |
| `TargetsHealthy=False` | 有 target 不在 `SERVING+UPTODATE` | 看 `status.targets` 的 offline 数 |
| `NodesHealthy=False` | 有节点心跳断了 | 定位节点 |
| `ProbeSucceeded=False` | admin_cli 通道断了（admin-cli Pod 挂了/重建中） | 看 admin-cli Pod |
| `PHASE=Degraded` | 上面任一条件为假 | 按 §5 故障处置 |

### 3.3 数据盘水位（重点）

```bash
ssh root@10.0.0.59 'df -P /mnt/data0 /mnt/data1'
# 三台都看。>80% 就要关注，>90% 会开始影响写入（storage target 会因磁盘满拒绝写入）
```

### 3.4 每天必做清单

- [ ] `kubectl -n 3fs get tfsc 3fs -o wide` 是 `Ready`
- [ ] `kubectl -n 3fs get pods -o wide` 无 `CrashLoopBackOff` / `ImagePullBackOff`
- [ ] 三节点数据盘水位 <80%
- [ ] （可选）`kubectl -n 3fs get tfsu,tfsr` 确认没有残留的未完成任务
- [ ] 若做了升级，检查 `/opt/opic/preflight-*/SUMMARY.txt` 归档

---

## 4. 数据面与挂载（业务侧最关心）

### 4.1 业务怎么访问

业务 Pod 通过 fuse 节点级挂载访问 3FS，路径恒为 **`/mnt/3fs`**。
fuse 是 `DaemonSet`，每个节点一个，**不是** per-Pod sidecar（v1alpha1 未实现 sidecar 注入）。

```bash
# 在 fuse Pod 里看挂载
kubectl -n 3fs get pods -l app.kubernetes.io/component=fuse
kubectl -n 3fs exec fuse-3fs-<xxx> -- ls /mnt/3fs
```

### 4.2 读写一致性与 RDMA 验证

```bash
bash /opt/opic/3fs/scripts/acceptance.sh oe-487d710 487d710d --with-io --with-rdma
```

- `--with-io`：fuse Pod 内写 1GiB（`oflag=direct`）→ 两次 `md5sum` 必须一致；
- `--with-rdma`：写 512MiB 后，检查某 storage 节点 `hw_rx_bytes_cnt` 增量 > 0（证明走 eRDMA，而非 TCP 回退）。
  2026-11-17 实测：rx 增量约 **+3.6 亿字节（362,418,744 B）**，确认真·RDMA 走量。

---

## 5. 故障处置（从现象到命令）

### 5.1 决策树（简版，完整版见手册 §6.3）

```
发现异常
 ├─ 是 target 层面 → kubectl -n 3fs get tfsc 3fs 看 offline/serving
 │     先坐等 5 分钟（可能是单节点重启自愈）
 │     未恢复 → 看 storage Pod / 节点磁盘 / 网络
 ├─ 是节点层面 → 哪个节点脑裂（NodesHealthy=False）→ 看节点状态/网络
 ├─ 是 admin-cli 层面 → 重建 admin-cli Pod（见 §5.3）→ 通道自愈
 └─ 是 FDB 层面 → kubectl -n 3fs get fdb 看 health → 交给资深（FDB 是最后依赖）
```

### 5.2 通用第一反应

1. **先看健康聚合**：`kubectl -n 3fs get tfsc 3fs -o yaml`（一次拿全 conditions/targets/nodes）；不要一上来就翻日志。
2. **记录现场**：`kubectl -n 3fs logs <pod> --tail=200`、`kubectl describe <pod>`，**先截取再操作**。
3. **小故障先等**：3FS 组件有自愈（FDB operator 会重建、leader 会重选），10 分钟内先看状态变化。
4. 超过 10 分钟未恢复才按决策树介入；拿不准时把 `tfsc`/日志发给资深。

### 5.3 admin-cli 通道坏了怎么办

```bash
# admin-cli 是裸 Pod、无控制器，删除后不会自动重建：
kubectl -n 3fs delete pod admin-cli-3fs --wait=false
# 更稳妥：用脚本把 admin-cli 重新渲染并重建到指定 tag
bash /opt/opic/3fs/scripts/upgrade-refresh-admin-cli.sh <当前tag> --force
```

> 删除裸 Pod 后是否自愈取决于重启策略（当前常驻）；升级后**必须**用脚本刷新，否则管控通道停在旧二进制。

### 5.4 常见故障一页纸

| 现象 | 根因（实测） | 处理 |
|---|---|---|
| `PHASE=Degraded` | target 或节点健康条件为假 | 按 §5.1 决策树 |
| storage 起不来 | 数据盘 `hostPath` 未挂 / RDMA 接口缺失（`7016 NoRDMAInterface`） | 检查组网与 `/mnt/data*` |
| `ImagePullBackOff` | 节点拉不到 registry | 检查 `/etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700` 与镜像 tag |
| operator exec 无响应 | admin-cli Pod 被删/重建 | 重建 admin-cli，等待自愈 |
| 升级后 `list-nodes` 版本对不上 | admin-cli 还是旧镜像（裸 Pod 不滚动） | `upgrade-refresh-admin-cli.sh <tag> --force` |

---

## 6. 升级怎么做（必读，配合 runbook）

升级只在一处做决策：**新镜像 tag**。流程分三阶段，全部脚本化：

```bash
# ① 门禁（T-3d / T-1d / T-30min 各一次）——任一 FAIL 即 NO-GO
bash /opt/opic/3fs/scripts/upgrade-preflight.sh <新tag> --rollback-tag <旧tag> --with-io

# ② 执行（二选一）
#   路径 A（推荐，分批可控）：apply 一个 ThreeFSUpgrade CR
kubectl -n 3fs apply -f - <<'YAML'
apiVersion: storage.opic.io/v1alpha1
kind: ThreeFSUpgrade
metadata: {name: roll-<sha7>, namespace: 3fs}
spec: {clusterRef: {name: 3fs}, imageTag: oe-<sha7>, batchSize: 1, pauseSeconds: 30}
YAML
kubectl -n 3fs get tfsu -w
#   路径 B（传统）：改 values → helm upgrade（详见 runbook §5.3）

# ③ 收尾（两条路径都要）
bash /opt/opic/3fs/scripts/upgrade-refresh-admin-cli.sh <新tag>
bash /opt/opic/3fs/scripts/acceptance.sh <新tag> <sha8> --with-io --with-rdma
```

**三条铁律**：
1. **admin-cli 必须单独刷新**——它是裸 Pod，不是滚动的一部分；不刷则管控通道和验收镜像检查都不过。
2. **operator 路径不改 values.yaml**——升级后要把 `chart/values.yaml` 的 `imageTag` 手工同步，否则下次 `helm upgrade` 会把镜像打回旧 tag。
3. **回滚时 `requireHealthyTargets: false`**——集群已经 Degraded 时默认健康门会把回滚卡死。

详细的时间线、中止判据、回滚步骤见 `upgrade-runbook.md`（本仓库 docs）。

---

## 7. day-2 operator（自动化控制面）

### 7.1 是什么

独立仓库 `Project-Opic/opic-3fs-operator`（Apache-2.0，API 组 `storage.opic.io/v1alpha1`）部署在 ns `opic-system`。
它**不创建镜像、不规划 chain、不创建 workload**——只做三件事：

| CR | 干什么 | 特殊说明 |
|---|---|---|
| `ThreeFSCluster` (tfsc) | 健康聚合 + 版本上报 | 只读，60s 刷新 |
| `ThreeFSUpgrade` (tfsu) | 分批升级（partition 逐步下滚） | 不改 values |
| `ThreeFSStorageReplacement` (tfsr) | storage 节点替换（尚无备用节点，未实战） | 走 admin_cli，干 run 前可 dry-run |

### 7.2 怎么看它的状态

```bash
kubectl -n opic-system get pods            # operator Pod（1 个）
kubectl -n 3fs get tfsc,tfsu,tfsr -o wide  # 三个 CR 的一行总览
kubectl -n 3fs describe tfsc 3fs           # 展开 Conditions
kubectl -n opic-system logs deploy/opic-3fs-operator --tail=40
```

### 7.3 边界（新人最容易越界的地方）

- **它不创建 mgmtd/meta/storage/fuse**——这些永远归 Helm 管（`helm upgrade` 才改模板）。operator 只改镜像 + partition。
- **所有集群操作都走 admin_cli**：operator 不直连 FDB、不写 hostPath。
- **tfsu 完成 ≠ 升级完成**：还要刷新 admin-cli、验收、同步 values（见 §6）。

---

## 8. 实战练习（建议第一周完成）

| # | 练习 | 验证标准 | 用时 |
|---|---|---|---|
| 1 | `kubectl -n 3fs get tfsc 3fs -o wide` + 解释每个字段 | 能说出 Ready/96/48 的含义 | 10min |
| 2 | 看 `tfsc` yaml 的三个 Conditions | 能解释为什么全 True | 15min |
| 3 | 跑 `acceptance.sh oe-487d710 487d710d` | 输出全 PASS | 20min |
| 4 | 跑 `upgrade-preflight.sh oe-487d710 --allow-same-tag --rollback-tag oe-1aabc71 --with-io` | GO（WARN=1 属正常） | 30min |
| 5 | 模拟一次**空滚升级**（tfsu 指到当前 tag，观察 Succeeded 且 Pod UID 不变） | 状态机跑通、不误动 | 40min |
| 6 | 用 `upgrade-refresh-admin-cli.sh <tag> --dry-run` 看会做什么 | 理解裸 Pod 刷新原理 | 15min |
| 7 | 在测试 namespace 演练一个故障：删 admin-cli Pod → 观察 tfsc 短暂 Degraded → 刷新自愈 | 掌握"重建通道"动作 | 20min |

> ⚠️ 练习 5、6、7 会触碰真实集群（namespace `3fs`）。**请在资深在场或业务冻结时段做**；
> 空滚即使面向当前 tag，也是一次真实的 `ThreeFSUpgrade` 运行，会写 `status`。

---

## 9. 安全红线（每条都重要）

1. **root token 泄露 = root 权限**：`secret/root-token-3fs` 是 admin_cli 的令牌，任何人拿它都可改集群。保管好，不进日志、不进截图。
2. **不随手删 CR/资源**：`tfsu` 是审计记录；`helm uninstall` 会连带清掉集群数据声明（虽然真正数据在盘上/FDB，但不要尝试）。
3. **不手工改线上 values.yaml 之外的东西**：chart 模板、FDB CR、`partition` 都有正确入口（operator/helm），别用 `edit` 绕过。
4. **回滚必须知道数据兼容性**：FDB 被新版本迁移后，**可能无法镜像回滚**。升级前确认 `FoundationDBBackup` 是否有配置。
5. **157 的 git 凭据是 org 级写权限**：`/root/.git-credentials` 只允许 root 读（已 `chmod 600`）。不要在 157 上跑别人给的脚本。
6. **报告用 `tfsc` 数据说话**：所有"出问题了"的第一句应该是 `kubectl -n 3fs get tfsc 3fs -o wide` 的输出，而不是"好像挂了"。

---

## 10. 常用命令速查

```bash
# 健康
kubectl -n 3fs get tfsc 3fs -o wide
kubectl -n 3fs get pods -o wide
kubectl -n opic-system get pods

# 状态细看
kubectl -n 3fs get tfsc 3fs -o yaml | grep -A 20 status
kubectl -n 3fs get tfsu,tfsr -o wide

# admin_cli 直连（要有 token）
TOKEN=$(kubectl -n 3fs get secret root-token-3fs -o jsonpath='{.data.token}' | base64 -d)
kubectl -n 3fs exec admin-cli-3fs -- admin_cli --cfg /etc/3fs/admin_cli.toml \
  --config.cluster_id=containerized --config.user_info.token="$TOKEN" list-nodes

# 验收 / 门禁 / 刷新（全套运维三件套）
bash /opt/opic/3fs/scripts/acceptance.sh oe-487d710 487d710d --with-io --with-rdma
bash /opt/opic/3fs/scripts/upgrade-preflight.sh oe-487d710 --rollback-tag oe-1aabc71 --with-io
bash /opt/opic/3fs/scripts/upgrade-refresh-admin-cli.sh oe-487d710 --dry-run

# 数据盘
ssh root@10.0.0.59 'df -P /mnt/data0 /mnt/data1'
```

---

## 11. 相关文档索引（按阅读顺序）

| 文档 | 内容 | 何时读 |
|---|---|---|
| 本文 | 新人地图：架构/巡检/故障/升级/safety | 入职第一天 |
| `3fs-deployment-guide.md` | 装机和部署全流程、chart 改造点、源码流水线 | 第一次装机/排障深入时 |
| `3fs-lifecycle-handbook.md` | 全生命周期 + 投产检查表 + 22 条踩坑 | 每周翻一遍踩坑表 |
| `upgrade-runbook.md` | 升级窗口全流程（门禁/中止/回滚） | 参与升级前必读 |
| `upstream-sync.md` | 上游同步 8 步 + tag 策略 | 涉及源码基线时 |
| `decisions.md` | D1/D2/D3 架构决策 | 想理解"为什么"时 |
| opic-3fs-operator 仓库 | operator 设计/roadmap/samples | 想深入 day-2 时 |

---

> 本文内容截至 2026-11-17（集群版本、镜像 tag、实测数据）。
> 发现与线上不符时，以 `kubectl` /「版本对应表」为准，并向文档维护者反馈更新。
