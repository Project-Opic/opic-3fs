# 3FS HA 部署（opic UAT k8s 集群）

在 `opic-uat-k8s`（3 master：10.0.0.59/.60/.61，K8s v1.36.3 + Cilium，kubeasz 部署）
上按阿里云文档容器化部署 3FS（AliyunContainerService/alibabacloud-3FS），
**RDMA 强制模式**，全组件 HA。

## 文档索引

- [`../../docs/opic-k8s/README.md`](../../docs/opic-k8s/README.md) —— 文档总入口（版本对应、资产清单）
- [`3fs-lifecycle-handbook.md`](../../docs/opic-k8s/3fs-lifecycle-handbook.md) / [`.html`](../../docs/opic-k8s/3fs-lifecycle-handbook.html)
  —— **全生命周期手册**（培训 + 投产）：环境、技术方案、编译、镜像、部署、验收、运维、22 条踩坑、投产检查表。
- [`3fs-deployment-guide.md`](../../docs/opic-k8s/3fs-deployment-guide.md) / [`.html`](../../docs/opic-k8s/3fs-deployment-guide.html)
  —— 容器化部署指南（部署流程与验收细节）。
- [`monitoring/README.md`](monitoring/README.md) —— **集群整体监控**（kube-prometheus-stack）：部署/访问/验证/下一轮规划。

## 组件拓扑（HA）

| 组件 | 副本 | HA 机制 | 反亲和 |
|---|---|---|---|
| FDB（元数据底座） | 8 pod（1 cc + 4 log + 3 storage） | fdb-kubernetes-operator v2.0.0 双副本 + leader election；`redundancy_mode: double`；`faultDomain=kubernetes.io/hostname`（3 coordinator 分散 3 节点） | 软（pod 数>节点数） |
| FDB operator | 2 | leader election（leases） | 软 |
| MGMTD | 2（main/backup） | FDB lease 选主，PRIMARY 自动漂移 | 硬 + PDB minAvailable=1 |
| META | 3 | 无状态（元数据在 FDB），mgmtd 客户端自动发现 | 硬 + PDB minAvailable=2 |
| STORAGE | 3 | 数据 RF=2（replicationFactor=2），单节点故障不丢数据 | 硬 + PDB minAvailable=2 |
| FUSE 客户端 | DaemonSet ×3 | 每节点一个 /mnt/3fs 挂载，节点故障自愈 | - |

## RDMA 前置条件（硬性）

3FS 的 CreateTarget 等存储管理 RPC 与数据面**强制 RDMA**（TCP 模式会报
`7016 StorageClient::NoRDMAInterface`）。节点必须满足：

1. 官方 eRDMA 驱动已安装（`scripts/install-erdma-driver.sh`，等效 ACK
   ack-erdma-controller `preferDriver=compat`）；
2. **`compat_mode=Y`** 必须开启（`/etc/modprobe.d/erdma-compat.conf`）——否则
   GID 表只有 MAC 基 `IB/RoCE v1` 单条目，3FS 的 `queryRoCEv2GID`
   找不到 `RoCE v2` 类型 GID 会直接启动失败；
3. 验证：`/sys/class/infiniband/erdma_0/ports/1/gid_attrs/types/1` 应为
   `RoCE v2`，`gids/1` 应为 `::ffff:<eth1 IP>`（IPv4 映射可路由 GID）。

镜像内无需 aliyun/erdma device plugin：3FS 不使用 rdma_cm，走自研 TCP 控制
通道（IBConnectService）+ RoCE v2 GID 数据面；privileged pod 显式挂载宿主机
`/dev/infiniband`（chart 内置）即可。

## 存储

- 3 节点各 2 块裸盘：`nvme2n1`→`/mnt/data0`、`nvme3n1`→`/mnt/data1`
  （xfs，`/etc/fstab` by UUID，noatime）；`fs.aio-max-nr=67108864`
  （`/etc/sysctl.d/99-3fs.conf`）。
- storage target 用 hostPath 直挂数据盘（替代 ACK 云盘 SC）。
- FDB PVC（16Gi×8）由 local-path-provisioner 动态供给（数据在
  `/mnt/data0/local-path-provisioner`）。

## 部署顺序

```bash
# 1. local-path-provisioner + FDB CRD + FDB operator（fdb ns）
kubectl apply -f manifests/local-path-provisioner.yaml
kubectl apply -f manifests/fdb-operator/apps.foundationdb.org_*.yaml
kubectl apply -f manifests/fdb-operator.yaml

# 2. 3FS 全家桶（helm hook 会在 install 时自动跑 init Job）
helm install 3fs chart -n 3fs --create-namespace --timeout 30m

# 3. 验证
kubectl exec -n 3fs admin-cli-3fs -- admin_cli --cfg /etc/3fs/admin_cli.toml \
    --config.cluster_id=containerized "list-nodes"
ls /mnt/3fs   # 每个节点上应看到 3fs-virt
```

## 镜像

3FS 六组件镜像已切换为**源码构建版**，推送到 Harbor
`registry.opic-dev.ccoe.vip:18700/opic/3fs-{mgmtd,meta,storage,fuse,admin-cli,init}:src-ab363af`
（`opic` 项目=public，匿名可拉；自签证书见下方踩坑 12/13）。
回滚基线：旧 ACR 中转镜像仍在 `easzlab.io.local:5000/huweiwen-test/3fs-*:dev`。

其余依赖仍走本地 registry `easzlab.io.local:5000`（节点 /etc/hosts → 10.0.0.57）：

- `foundationdb/fdb-kubernetes-operator:v2.0.0`、
  `foundationdb/foundationdb:7.1.61`、
  `foundationdb/foundationdb-kubernetes-sidecar:7.1.61-1`（docker.1panel.live 中转）
- `rancher/local-path-provisioner:v0.0.28`、`library/busybox:1.36`

## 源码构建镜像流水线（供应链自主化）

`scripts/build-3fs-images.sh` + `scripts/3fs-builder.Dockerfile`，在 157 执行，全程容器化编译：

1. **builder 镜像**：ubuntu22.04 + clang-14/lld + rust 1.86（rsproxy）+ fdb-clients 7.1.61 + libfuse 3.16.2
   （GitHub release 的 deb/tar 预下载进 `ctx/`，Dockerfile 用 COPY，见踩坑 15）；
2. **编译**：容器内 `patches/apply.sh` + `super/build.sh`（superbuild：zstd/liburing/jemalloc/mimalloc/
   leveldb/fmt/folly/rocksdb/arrow/libfuse → 只打 5 个主二进制，RelWithDebInfo + `-msse4.2 -mavx2`）。
   4 核/15G 机器实测 **45 分钟**；
3. **打包**：`docker buildx bake -f deploy/container/docker-bake.hcl prod`（fork 官方多阶段，
   strip 后单镜像 155~520MB）。需对 `deploy/container/Dockerfile` 做国内网络适配（fdb deb 本地 COPY）；
4. **推送**：Harbor admin + `/etc/docker/certs.d/<host:port>/ca.crt`（cfssl 平台 CA，无需改 insecure）；
5. **升级**：`scripts/upgrade-3fs-images.sh <tag>`——Harbor manifest 核对 → 3 节点 crictl 预拉取 →
   sed values.yaml → helm upgrade → rollout 等待 → list-nodes/list-targets 验收。

源码基线：`AliyunContainerService/alibabacloud-3FS` master `ab363af`（deepseek-ai/3fs 的容器化适配 fork）。
验收判据：list-nodes 的 ReleaseVersion 尾缀 = 构建 commit（`250228-dev-1-999999-ab363af4`）。

## 上游源码 + openEuler 24.03-LTS-SP1 基座流水线（第二轮）

目标：不等 fork，直接编译 **deepseek-ai/3FS main `1aabc71`（2026-11-08）**，编译/运行基座换
**openEuler 24.03-LTS-SP1**。资产：`scripts/3fs-builder-oe.Dockerfile`、
`scripts/oe-pack/`（Dockerfile + docker-bake-oe.hcl + config/mgmtd/fuse/init.sh/strip.sh/pip.conf）、
`scripts/build-3fs-oe-images.sh`（compile|package|push 三段；157 上工作目录 `/opt/3fs-build/oe/`）。

1. **builder**：`openeuler:24.03-lts-sp1` + dnf 工具链（clang **17.0.6**/lld/cmake/rust 1.86 rsproxy）；
   FDB 客户端仍用官方 **deb 解包**（`ar x` + `tar -xf $(ls data.tar.*)`，该 deb 的 data 是 .gz
   不是 .xz，见踩坑 17）；libfuse 3.16.2 meson 源码安装（`--libdir=lib64`）；
2. **编译**：上游原生 CI 方式（无 superbuild/无 arrow/libfuse 子模块）：`patches/apply.sh` +
   `cmake -S . -B build -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang
   -DCMAKE_BUILD_TYPE=RelWithDebInfo -DSHUFFLE_METHOD=g++11`（SHUFFLE_METHOD 上游必填）+
   `cmake --build build --target mgmtd_main meta_main storage_main admin_cli hf3fs_fuse_main`
   （cargo workspace 由 cmake AddCrate 集成）。4C/15G 全量约 **1.5h**；
   脚本内对上游 CMakeLists 有两处 sed 补丁（见踩坑 18/19）+ rocksdb CMakeLists 去 `-Werror`（踩坑 20）；
3. **fork 兼容补丁（必须）**：Aliyun fork 的 mgmtd DNS 解析是 chart 配置能写
   `RDMA://mgmtd-3fs:8000`（headless Service 名）的前提；上游 `net::Address::fromString`
   只认数字 IPv4，遇 DNS 直接 FATAL（fork 会宽容忽略再自行解析）。在上游树 cherry-pick
   fork 的两个 commit（`git remote add fork /opt/3fs-build/3fs-src && git fetch fork`）：
   `b69e951 mgmtd address name resolve`、`24711e6 mgmtd_client: updating server IP`
   （NamedAddress.h/.cc + MgmtdClient，对 2026-11 上游零冲突）。编译树 HEAD=`487d710`，tag `oe-487d710`；
4. **打包**：`oe-pack/Dockerfile` 六组件多阶段 openEuler 运行基座（boost/glog/gflags/... +
   **libibverbs、jemalloc、libunwind、libatomic**——storage/meta 动态链 libjemalloc.so.2，见踩坑 21），
   strip.sh 分离 debuginfo，`ldd not-found` 断言；单镜像 343~662MB（比 ubuntu 版小 30%+）；
5. **升级**：values `imageTag: oe-487d710` → `helm upgrade`（rev 4 失败=踩坑 22 未打补丁，
   rev 5 成功）。**250228(fork) → 2026-11(上游) 就地升级数据/FDB schema 完全兼容**：
   96 target 无损恢复 UPTODATE，无需重建。回滚：imageTag 改回 `src-ab363af` 再 upgrade。

## 踩坑记录（重要）

1. **operator v2.0.0 默认 unified 镜像模式**（需要 `fdb-kubernetes-monitor`
   镜像）；我们用传统镜像组合，CR 必须显式 `imageType: split`。
2. operator 的 RBAC 缺 `Role/fdb-kubernetes-operator-manager-role`（上游
   manifest 只写了 RoleBinding），leader election 拿不到锁 → 不调谐。
   manifests/fdb-operator.yaml 已补。
3. `redundancyMode` 在 v2 CRD 里是 `databaseConfiguration.redundancy_mode`
   （snake_case）。
4. **meta 的 mgmtd 地址 key 是 `server.mgmtd_client`**（storage 是
   `server.mgmtd`），写错会报 `ConfigRedundantKey` 或 `Empty mgmtdServers`。
5. FDB ConfigMap（`fdb-meta-3fs-config`）由 operator 先建空表后填
   `cluster-file`，pod 挂载竞态会自愈（kubelet 重试）。
6. helm 升级不会重跑 post-install hook；init Job 需要手动重建时用
   `helm template -s templates/init-job.yaml -n 3fs | kubectl apply -n 3fs -f -`
   （注意必须带 `-n 3fs`，helm template 不会注入 namespace）。
   另外 `helm install --wait` 若在主资源上超时失败，post-install hook 不会执行。
7. **eRDMA 驱动必须 `compat_mode=Y`**：老驱动（无该参数）GID 表只有 MAC 基
   `IB/RoCE v1` 单条目；3FS `queryRoCEv2GID` 要求 `RoCE v2` 类型 GID，
   找不到就 FATAL。`erdma_installer-latest` + `compat_mode=Y` 后 GID 1 =
   `::ffff:<eth1 IP>`（IPv4 映射、可路由、类型 RoCE v2）。
8. **eRDMA 设备 `max_sge=1`**：所有 RDMA client 的 `*.io_worker.ibsocket`
   必须显式 `max_sge = 1`（默认 16），否则建连报
   `invalid config, connectConfig_.max_sge 16 > device max_sge 1`。
   已覆盖：mgmtd/meta/storage 的 base groups 与 client 组、meta 的
   background_client + storage_client（net_client/net_client_for_updates）、
   fuse 的 client + storage.net_client*、admin_cli 全部 client。
9. 旧的 fuse 挂载残留会让新 fuse pod 报
   `stat /mnt/3fs: transport endpoint is not connected`（hostPath 复用死挂载），
   需先在节点上 `fusermount -uz /mnt/3fs`。
10. `3fs-virt` 是虚拟管理目录（get-conf/iovs/rm-rf），数据写在挂载根，
    往 `3fs-virt` 里写文件会 EPERM。
11. 管理面（CreateTarget/querySpaceInfo 等）强制 RDMA：TCP 模式下报
    `7016 StorageClient::NoRDMAInterface`，无法用 TCP 替代。
12. **containerd 证书信任按 config_path（certs.d）目录名匹配** `host:port`：
    自建 CA registry 需在节点放
    `/etc/containerd/certs.d/registry.opic-dev.ccoe.vip:18700/hosts.toml`（含
    `ca=` 指向同目录 ca.crt）+ CA 文件。kubelet/CRI 自动生效；
13. **`ctr images pull` 默认不读 certs.d**（报 x509 unknown authority），要加
    `--hosts-dir /etc/containerd/certs.d`；验证真实链路用 `crictl pull`。
    docker 侧同理：`/etc/docker/certs.d/<host:port>/ca.crt`（目录名必须带端口），
    无需 restart daemon、无需 insecure-registries。
14. **157 非交互 ssh 没有 helm**（helm 在 59 的 `/opt/kube/bin/helm`）：把单文件
    二进制 scp 到 157 `/usr/local/bin/` 即可（kubeconfig 在 157 `~/.kube/config`）。
15. **GitHub release 资产（fdb-clients deb 等）国内直连超慢/挂死**：builder 与
    runtime Dockerfile 均改为预下载文件 + COPY（`ghfast.top` 等代理可加速）；
    bake 的 `# syntax=docker/dockerfile:1.14` 前端镜像也建议预拉（1panel 站）。
16. 镜像站 docker.1ms.run 拉 ubuntu 基础层会假死（0B 不动），换
    docker.1panel.live/daocloud 手动 pull + retag 即可。
17. openEuler 无 dpkg：FDB deb 用 `ar x`（需先 dnf binutils/tar）+
    `tar -xf "$(ls data.tar.*)"`——7.1.61 的 deb data 段是 **data.tar.gz** 不是 .xz。
18. openEuler clang **17** 与上游 CMake 三处不兼容：`-fcoroutines-ts` 已移除（configure
    的 atomic try_compile 直接全挂）；换成 `-fcoroutines` 又会触发
    `-Werror,-Wunused-command-line-argument`；正解=删掉该 flag（clang17 C++20 协程默认开）。
19. openEuler 的 libatomic 包只给 `libatomic.so.1` 不给 `.so` 链接（folly 需要 `-latomic`）；
    上游 `cmake/CLangFormat.cmake` 硬编码 `/usr/bin/clang-format-14`——builder 里各 `ln -sf` 一下。
20. rocksdb 自己的 CMakeLists 还会再挂一层 `-Werror`（顶层删了不生效），clang17 对
    `lru_cache.cc` 有新增 unused-but-set 告警 → 也要 sed 掉。
21. 运行镜像 dnf 列表易漏 4 个：**libibverbs**（`rdma-core` 包不含 ibverbs 库）、
    **jemalloc**（meta/storage 动态链 libjemalloc.so.2）、libunwind、libatomic；
    fdb deb 的 libfdb_c.so 落在 `/usr/lib`（openEuler loader 默认搜索路径含 /usr/lib，OK）。
22. 上游 `net::Address` 只接受数字 IPv4，遇 DNS 名 FATAL：
    `Init launcher config failed: ... invalid address: {}`（`{}` 是上游 fmt 占位符没填，
    不是空对象）→ 必须 cherry-pick fork 的 NamedAddress 两个 commit（见上节第 3 步）。

## 当前状态（2026-11-16 验收，2026-11-17 源码镜像 / openEuler+上游源码两轮切换）

- **镜像供应链**：六组件当前运行 **上游 deepseek-ai/3FS `1aabc71` + fork NamedAddress 补丁
  （树 HEAD `487d710`）编译、openEuler 24.03-LTS-SP1 基座** 镜像，tag `oe-487d710`，
  helm REVISION 5；list-nodes ReleaseVersion=`250228-dev-1-999999-487d710d`；
  上一基线 `src-ab363af`（fork ab363af，rev 3）与旧 ACR `:dev`（values.yaml.orig）均可回滚；
- 就地升级（fork 250228 → 上游 2026-11）验证通过：无需清数据，96/96 target 恢复 SERVING/UPTODATE；
- 8 pod：2 MGMTD（1 PRIMARY）/ 3 META / 3 STORAGE 全部 HEARTBEAT_CONNECTED，地址全 `RDMA://`；
- 三节点 `/mnt/3fs` fuse 挂载正常；1GiB 读写 MD5 一致（写 123 MB/s、direct 读 980 MB/s）；
- **RDMA 数据面实证**：fuse pod 内 512MiB direct 写期间，master-01
  `erdma_0 hw_rx_bytes_cnt` +362MB（eRDMA 走量，非 TCP）；
- root token 在 secret `3fs/root-token-3fs`（admin_cli 用
  `--config.user_info.token=<token>`）。

## 卸载

```bash
helm uninstall 3fs -n 3fs && kubectl delete ns 3fs
kubectl delete -f manifests/local-path-provisioner.yaml
kubectl delete -f manifests/fdb-operator.yaml
kubectl delete -f manifests/fdb-operator/apps.foundationdb.org_*.yaml
# 节点上清理：rm -rf /mnt/data{0,1}/engine /mnt/data0/local-path-provisioner
```
