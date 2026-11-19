# 3FS 升级窗口执行手册（Runbook）

面向容器化 3FS（chart `deploy/opic-k8s/chart`，namespace `3fs`）的一次组件升级。
目标是把升级做成**可重复、可中止、可回滚**的窗口作业，而不是临场发挥。

配套脚本（`deploy/opic-k8s/scripts/`）：

| 脚本 | 作用 | 何时跑 |
|---|---|---|
| `upgrade-preflight.sh` | 只读门禁：镜像入库、节点预热、drift、集群健康、FDB、回滚 tag | T-1d、T-30min 各一次 |
| `upgrade-refresh-admin-cli.sh` | 重建 admin-cli 裸 Pod 到新 tag | 升级结束后 |
| `acceptance.sh` | 静态 + 读写 + RDMA 验收 | 升级后、解冻前 |
| `check-config-drift.py` | chart 渲染 toml ↔ 目标上游 config key 比对 | 被 preflight 调用 |

## 1. 两条执行路径

| | 路径 A：operator 分批（推荐） | 路径 B：helm upgrade（传统） |
|---|---|---|
| 谁滚 | `ThreeFSUpgrade`，按 `mgmtd → meta → storage → fuse`，StatefulSet 用 `partition` 从高序号往下 | Helm 一次改 Pod 模板，StatefulSet 从高序号连续滚 |
| 批次控制 | `batchSize` + `pauseSeconds`，每批完成写 `status` | 只有 `--timeout`，中间不可控 |
| 健康门 | 开始前与结束后校验 target；`requireHealthyTargets` | 无 |
| 失败可见性 | `kubectl get tfsu -o wide` 有 Phase/Component/Batch | 只能看 rollout 与 Pod |
| 回滚 | 再提一个 `ThreeFSUpgrade` 指向旧 tag | 改 values 回旧 tag 再 `helm upgrade` |
| 改 chart / values | **不行**，operator 只改镜像与 partition | 只有这条路 |
| 适用范围 | 纯镜像升级 | 镜像 + 配置/模板变更 |

⚠️ 路径 A **不碰 values.yaml**。所以升级时 `values.yaml` 里的 `imageTag` 仍是旧值，
下次任何人跑 `helm upgrade` 都会把镜像打回旧 tag —— 见 §5.6 收尾。

## 2. 角色

| 角色 | 职责 |
|---|---|
| 变更负责人 | 宣布 GO / NO-GO、中止、回滚；唯一决策人 |
| 执行人 | 跑命令、贴时间戳、维护记录表（§10） |
| 观察人（业务侧） | 冻结写入、观察应用侧读写错误率 |
| 审批人 | 窗口审批、确认回滚方案与数据风险 |

## 3. 时间线

| 时点 | 事项 | 产出 |
|---|---|---|
| T-7d | 按 `OPIC-BUILD.md` 构建并推送新 tag；`sync-upstream.sh` 确认源码基线；在测试集群过一遍 `acceptance.sh --with-io --with-rdma` | 6 个镜像 + tag `oe-<sha7>` |
| T-3d | 跑 `upgrade-preflight.sh <tag> --rollback-tag <旧tag>`；确认回滚 tag 6 个镜像都在 registry | GO/NO-GO 初判 + 快照目录 |
| T-1d | 重复 preflight；备份 `values.yaml`、CR、`helm get values`；确认窗口、值班、业务冻结方式 | 备份包 + 窗口通知 |
| T-30min | 再次 preflight；冻结写入；记录基线（`list-targets`、IO 错误率） | 快照 + 基线 |
| T-0 | 执行升级（§5），逐批观察 | `tfsu` 状态 / rollout 日志 |
| T+0~30min | `acceptance.sh --with-io --with-rdma`；解冻写入；观察 | 验收输出 |
| T+1d | 复核 target/node 状态与业务指标；归档记录 | 记录表归档 |

## 4. 门禁清单

自动项（`upgrade-preflight.sh` 全部覆盖，任一 FAIL 即 NO-GO）：

| # | 检查 | 判据 |
|---|---|---|
| 1 | 目标 tag 6 个镜像在 registry | `docker manifest inspect` 全 200 |
| 2 | 目标 tag ≠ 当前 tag（空滚冒烟需显式 `--allow-same-tag`） | 不相等 |
| 3 | 集群健康 | `tfsc` Phase=Ready；`uptodate=96`、`offline=0`、Conditions 全 True |
| 4 | workload 就绪 | mgmtd 2/2、meta 3/3、storage 3/3、fuse 3/3 |
| 5 | 无进行中的 day-2 操作 | 没有 Pending/Rolling/… 的 `tfsu`/`tfsr` |
| 6 | FDB | `available=true`、`fullReplication=true` |
| 7 | 配置飘移 | `check-config-drift.py` 无 SUSPECT |
| 8 | 回滚 tag 可用（`--rollback-tag`） | 6 个镜像都在 |
| 9 | 节点预热 | 3 节点 6 个镜像已 `crictl images` 命中（WARN） |
| 10 | 数据盘水位 | `/mnt/data0|1` <90%（WARN） |

人工项（脚本判不了）：

- [ ] 业务侧确认可冻结/可接受短暂 EIO 重试；
- [ ] 备份完成：`values.yaml`、`helm get values`、CR、FDB 现状（见 §8 缺口）；
- [ ] 回滚决策已签字：回滚 tag、由谁执行、数据兼容性已确认；
- [ ] 值班与沟通渠道就位；
- [ ] 已确认本次不涉及 chart/values 变更（涉及就走路径 B）。

## 5. 执行

### 5.1 快照与冻结（T-30min）

```bash
cd /opt/opic
bash 3fs/scripts/upgrade-preflight.sh <新tag> --rollback-tag <旧tag> \
  --out /opt/opic/preflight-$(date -u +%Y%m%dT%H%MZ)
cp 3fs/chart/values.yaml /opt/opic/backup/values-$(date +%Y%m%d%H%M).yaml
helm -n 3fs get values 3fs > /opt/opic/backup/helm-values-$(date +%Y%m%d%H%M).yaml
kubectl -n 3fs get tfsc,tfsu,tfsr -o yaml > /opt/opic/backup/crs-$(date +%Y%m%d%H%M).yaml
```

业务侧停止写入（保留读），记录 `list-targets` 的 `UsedSize` 与错误率基线。

### 5.2 路径 A：operator 分批滚动

```bash
# 1) 起滚前确认没有未完成的升级
kubectl -n 3fs get tfsu,tfsr

# 2) 提交升级（batchSize=1、pauseSeconds=30 是 3 节点集群的安全值）
cat <<'YAML' | kubectl apply -f -
apiVersion: storage.opic.io/v1alpha1
kind: ThreeFSUpgrade
metadata:
  name: roll-<新tag后缀>      # 例 roll-oe-1aabc71
  namespace: 3fs
spec:
  clusterRef:
    name: 3fs
  imageTag: oe-<sha7>
  batchSize: 1
  pauseSeconds: 30
YAML

# 3) 盯进度
kubectl -n 3fs get tfsu -w
kubectl -n 3fs get tfsu roll-<sha7> -o jsonpath='{.status.phase}{" "}{.status.currentComponent}{" batch="}{.status.currentBatch}{"\n"}'

# 4) 每批结束后抽查
kubectl -n 3fs get pods -o wide | grep -E 'mgmtd|meta|storage|fuse'
kubectl -n 3fs get tfsc 3fs -o jsonpath='{.status.phase}{" "}{.status.targets}{"\n"}'
```

完成判据：`Phase=Succeeded`，`completedComponents` 含 4 个组件，`status.message` 为
`all components run <tag> and every target is healthy`。

回滚 tag 若需保留现场，**不要删除已 Succeeded 的 CR**（它是这次窗口的审计记录）。

### 5.3 路径 B：helm upgrade

```bash
cp 3fs/chart/values.yaml 3fs/chart/values.yaml.bak-$(date +%Y%m%d%H%M)
sed -i -E "s|^imageTag:.*|imageTag: <新tag>|" 3fs/chart/values.yaml
helm upgrade 3fs 3fs/chart -n 3fs --timeout 20m
kubectl -n 3fs rollout status sts/mgmtd-3fs --timeout=5m
kubectl -n 3fs rollout status sts/meta-3fs  --timeout=5m
kubectl -n 3fs rollout status sts/storage-3fs --timeout=10m
kubectl -n 3fs rollout status ds/fuse-3fs   --timeout=5m
```

等到 target 全部 `UPTODATE` 再做验收（`list-targets`，通常再等 10–60s）。

### 5.4 admin-cli 必须单独刷新（两条路径都要）

`admin-cli` 在 chart 里是**裸 Pod**（`templates/admin-cli.yaml`，`kind: Pod`），
不会随 helm 滚动，也没有控制器重建；而 operator 的所有命令都 exec 进它。
不刷新会导致 `acceptance.sh` 第 1 项失败、管控通道仍是旧二进制。

```bash
bash 3fs/scripts/upgrade-refresh-admin-cli.sh <新tag>
# 脚本做：helm template --show-only admin-cli → 删旧 Pod → apply → 等 Ready → list-nodes 自检
```

> 顺序很重要：**升级完成后再刷新**。滚动过程中删掉它，operator 的 exec 通道会中断。

### 5.5 验收

```bash
bash 3fs/scripts/acceptance.sh <新tag> <sha8> --with-io --with-rdma
kubectl -n 3fs get tfsc 3fs -o wide          # PHASE=Ready、VERSION 尾缀为新 sha
kubectl -n 3fs get tfsu -o wide              # Succeeded（路径 A）
kubectl -n 3fs get pods -o wide              # 全部 Running、restarts 不增长
```

- `--with-io`：1GiB `oflag=direct` 写入 + 双次 MD5 一致；
- `--with-rdma`：storage 节点 `hw_rx_bytes_cnt` 差分 > 0，证明数据面仍走 RDMA（不是 TCP 回退）。

再补一条人工检查：从业务侧实际挂载点读一个小文件，确认 `/mnt/3fs` 未失联。

### 5.6 解冻与收尾

1. 解除业务写入冻结，观察 30 分钟（错误率、延迟、`list-targets`）。
2. **路径 A 专用**：把 `chart/values.yaml` 的 `imageTag` 同步为新 tag（不改其他行），
   使下一次 `helm upgrade` 不会把镜像打回旧值：

   ```bash
   sed -i -E "s|^imageTag:.*|imageTag: <新tag>|" 3fs/chart/values.yaml
   helm -n 3fs get values 3fs | grep imageTag     # 确认线上 release 仍是旧值（符合预期）
   ```

3. 归档：`preflight-*` 快照、验收输出、`tfsu` YAML、记录表（§10）。
4. 更新 `docs/opic-k8s/README.md` 的版本对应表。

## 6. 中止判据

出现任一条，立即停止推进（路径 A：把 CR 置为不再推进前先评估；路径 B：停止后续操作）：

| 信号 | 阈值 | 动作 |
|---|---|---|
| offline target | >0 且 5min 未恢复 | 中止，按 §7 回滚 |
| `SERVING` 数 | <96 持续 2min | 中止 |
| `PRIMARY_MGMTD` | 缺失持续 2min | 中止（选主卡住） |
| 组件 Pod | CrashLoopBackOff / 反复重启 | 中止 |
| FDB | `available=false` 或 `fullReplication=false` | 立即中止 |
| 业务侧 | 持续 EIO / 挂载点失联 | 中止并通知业务 |

中止 ≠ 一定回滚：先判断是"单节点慢"还是"版本不兼容"（看 Pod 日志与 `list-nodes` 版本分布），
再由变更负责人决定继续等待还是回滚。

## 7. 回滚

**前提**：回滚 tag 的 6 个镜像仍在 registry 且数据格式兼容（见 §8）。

### 7.1 路径 A：operator 回滚

```bash
cat <<'YAML' | kubectl apply -f -
apiVersion: storage.opic.io/v1alpha1
kind: ThreeFSUpgrade
metadata:
  name: rollback-<旧tag后缀>
  namespace: 3fs
spec:
  clusterRef:
    name: 3fs
  imageTag: <旧tag>
  batchSize: 1
  pauseSeconds: 30
  requireHealthyTargets: false   # 回滚常常发生在集群不健康时，必须关掉健康门
YAML
kubectl -n 3fs get tfsu -w
```

`requireHealthyTargets: false` 是关键：集群已经 Degraded 时，默认健康门会直接把回滚卡成 `Blocked`。

### 7.2 路径 B：helm 回滚

```bash
helm -n 3fs history 3fs                      # 找到上一个 revision
helm -n 3fs rollback 3fs <revision> --timeout 20m
```

注意 `helm rollback` 会恢复上一版 **values + 模板**；如果本次只改了 tag，等价且更快。

### 7.3 回滚后

```bash
bash 3fs/scripts/upgrade-refresh-admin-cli.sh <旧tag> --force
bash 3fs/scripts/acceptance.sh <旧tag> <旧sha8> --with-io --with-rdma
```

然后按 §6 的指标复核，记录回滚原因与影响面。

## 8. 已知缺口（必须让决策人知道）

| # | 缺口 | 影响 | 建议 |
|---|---|---|---|
| 1 | 真实换 tag 从未在活集群执行 | 分批、pause、健康门的实耗时未知；空滚只验证了状态机 | 首次真实升级按本文执行并在测试集群预演；记录每批耗时 |
| 2 | `ThreeFSStorageReplacement` 从未执行 | 无备用 storage 节点，替换路径未验证 | 先加一台备用节点（`threefs.opic.io/backup-storage-node` 标签）再演练 |
| 3 | FDB 没有备份 CR | 一旦元数据被新版本迁移，**镜像回滚可能不可行** | 投产前配 `FoundationDBBackup`；窗口前确认可恢复点 |
| 4 | admin-cli 是裸 Pod | 不刷新则管控通道/验收镜像检查不过 | 用 §5.4 脚本；后续可考虑改成 Deployment 由 operator 管 |
| 5 | operator 不做 drift 检查 | 配置飘移只在 preflight 阶段发现 | preflight 必须跑，不能跳 `--skip-drift` |
| 6 | 路径 A 不改 values | 下次 `helm upgrade` 会打回旧 tag | §5.6 第 2 步必须做 |
| 7 | **helm upgrade 用错 chart 目录**：仓库 `deploy/opic-k8s/chart` 的 values `imageTag` 是模板示例（`src-ab363af`） | 实测曾把整集群静默降级到第一轮 fork 镜像（ReleaseVersion `ab363af4`） | **只允许** `helm upgrade /opt/opic/3fs/chart`（线上权威 values）；升级前 `grep imageTag <chart>/values.yaml` 确认目标 tag |
| 8 | **线上 chart 模板/values 落后仓库**：仓库模板加了 `monitor.enabled` 等新特性，但线上 `/opt/opic/3fs/chart` 模板仍是旧的 → `--set monitor.enabled=true` 静默无效（组件 reporter 保持 log，指标断流） | 2026-11-19 实测：回滚后用仓库版模板 upgrade，`opic_3fs_nodes_up=0`、3FSStorageDown firing，CH 断流 2h | 仓库模板有 monitor 等特性改动时，**先 `scp` 同步 4 个组件模板 + `values.yaml` 的 monitor 段到线上 chart 再 upgrade**；升级后核 `list-nodes`/CH `max(TIMESTAMP)` 确认指标恢复 |

## 9. 实测基线（2026-11-17，`opic-uat-k8s`，3 节点）

| 动作 | 实测 | 备注 |
|---|---|---|
| `helm upgrade` 全量滚动 | 8 个 3FS Pod 在 **35s** 内全部 Started（10:46:45–10:47:18） | 镜像已预热；96 target / 48 chain 保持 |
| `ThreeFSUpgrade` 空滚（同 tag） | **1s** 内 `Succeeded` | 20 个 Pod UID、4 个工作负载 generation 均未变 |
| `upgrade-preflight.sh` | **~6s** | 含 3 节点 ssh 预热/磁盘检查；GO，WARN=1（同 tag） |
| `upgrade-refresh-admin-cli.sh --force` | 删→建→Ready→`list-nodes` 可用，**~10s** | 期间 operator exec 通道短暂不可用，随后自愈 |

按这批数据推算路径 A 一轮：9 个批次（mgmtd 2 + meta 3 + storage 3 + fuse 1）×
（滚动 20–40s + pause 30s）≈ **8–11 分钟**，加验收与观察。

## 10. 记录模板

| 项 | 内容 |
|---|---|
| 窗口 | 起 / 止（含时区） |
| 旧 tag → 新 tag | `oe-xxxxxxx` → `oe-yyyyyyy` |
| 执行路径 | A（operator）/ B（helm） |
| preflight 结果 | GO/NO-GO、WARN 项、快照目录 |
| 逐批耗时 | mgmtd: …；meta: …；storage: …；fuse: … |
| 异常与处置 | 现象 / 判断 / 动作 / 影响时长 |
| 验收结果 | `acceptance.sh` 通过项；`--with-io` MD5；`--with-rdma` delta |
| 回滚 | 是否回滚、原因、耗时 |
| 后续动作 | values 同步、文档更新、缺口跟进 |

## 附录 A：命令速查

```bash
# 门禁
bash /opt/opic/3fs/scripts/upgrade-preflight.sh oe-<sha7> --rollback-tag oe-<旧sha7>

# 进度
kubectl -n 3fs get tfsu -w
kubectl -n 3fs get tfsc 3fs -o jsonpath='{.status.phase} {.status.targets}{"\n"}'

# 逐 Pod 版本分布
kubectl -n 3fs get pods -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.containers[0].image}{"\n"}{end}' | sort

# 验收
bash /opt/opic/3fs/scripts/acceptance.sh oe-<sha7> <sha8> --with-io --with-rdma

# admin-cli 刷新
bash /opt/opic/3fs/scripts/upgrade-refresh-admin-cli.sh oe-<sha7>
```

## 附录 B：与其它文档的关系

- 验收判据与故障决策树：`3fs-deployment-guide.md` §5、§6.3；
- 投产前全量检查：`3fs-lifecycle-handbook.md` §7.1 / §11；
- 新 tag 怎么来：`OPIC-BUILD.md` + `upstream-sync.md`；
- operator 契约与边界：`decisions.md` D3、operator 仓库 `docs/design.md`。
