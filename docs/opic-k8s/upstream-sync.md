# 上游同步流程（deepseek-ai/3FS → opic-3fs）

本仓库的 `main` = **上游 main 的完整历史 + OPIC 的少量提交**（无 merge 提交，线性）。
同步 = 把 OPIC 提交 rebase 到新的上游 main 之上，重编、重打 tag。**不改写已发布 tag。**

## 1. 仓库关系

| remote | 地址 | 作用 |
|---|---|---|
| `origin` | `git@github.com:Project-Opic/opic-3fs.git` | 本仓库（私有） |
| `upstream` | `git@github.com:deepseek-ai/3FS.git` | 上游，只读 |
| `fork` | `git@github.com:AliyunContainerService/alibabacloud-3FS.git` | 参考实现，只在需要补丁时 fetch |

```bash
git remote -v          # 三者都应为 git@github.com:...（HTTPS 在部分网络下被墙）
```

当前基线与叠加的 OPIC 提交：

| 提交 | 内容 | 是否可能被上游"吸收" |
|---|---|---|
| `65b5d73` | clang 17 / openEuler 适配（去 `-fcoroutines-ts`、顶层去 `-Werror`） | 会——上游修掉后此提交可 drop |
| `6050004` | `OPIC-BUILD.md`（构建基线说明） | 否（本项目文档） |
| `b2821e6` | 文档 + 部署资产 | 否 |
| `fabf87b` / `487d710` | fork 的 NamedAddress（DNS 形式的 mgmtd 地址） | 可能——上游加了就要复核 |

## 2. 标准流程（8 步）

```bash
# 0) 在仓库根目录，确认工作区干净
git status -s            # 必须为空；有改动先 commit 或 stash

# 1) 体检：fetch 上游 + 差异报告 + clang 适配点检查（只读，不改分支）
bash deploy/opic-k8s/scripts/sync-upstream.sh

# 2) 建同步分支并 rebase（冲突时停住，不自动处理）
bash deploy/opic-k8s/scripts/sync-upstream.sh --apply

# 3) 子模块与补丁（每次同步都要重做，子模块工作区的改动不进版本库）
git submodule update --init --recursive
git submodule foreach --recursive 'git reset --hard -q && git clean -fdxq'   # 清掉上次的补丁
./patches/apply.sh

# 4) 编译（openEuler 基座，容器内）
bash deploy/opic-k8s/scripts/build-3fs-oe-images.sh compile
#    产物 build/bin/{mgmtd_main,meta_main,storage_main,admin_cli,hf3fs_fuse_main}

# 5) 打镜像并推送（tag 自动取 HEAD 短 SHA，前缀 oe-）
bash deploy/opic-k8s/scripts/build-3fs-oe-images.sh package
bash deploy/opic-k8s/scripts/build-3fs-oe-images.sh push

# 6) 部署前体检：chart 配置 key 与新版上游 configs 的飘移
python3 deploy/opic-k8s/scripts/check-config-drift.py \
  --upstream /opt/3fs-build/3fs-upstream

# 7) 升级并验收（157 上）
sed -i 's/^imageTag:.*/imageTag: oe-<sha7>/' /opt/opic/3fs/chart/values.yaml
helm upgrade 3fs /opt/opic/3fs/chart -n 3fs --timeout 20m
bash /opt/opic/3fs/scripts/acceptance.sh oe-<sha7> <sha8> --with-io --with-rdma

# 8) 固化：更新 OPIC-BUILD.md 的来源表、打 tag、推送
#    tag 名 = 镜像 tag = oe-<上游树短 SHA 或合并后 HEAD 短 SHA>
git tag -a oe-<sha7> -m "OPIC 3FS image build baseline: upstream <上游sha> + OPIC commits (<sha7>)"
git push origin main --tags
```

`sync-upstream.sh` 在 rebase 成功后会把这 5 步（submodule / patches / 编译 / 验收 / tag）再打印一遍，
避免漏项；它**不会** push，也不会自动打 tag。

## 3. 冲突预期与处理

| 位置 | 冲突原因 | 处理 |
|---|---|---|
| `CMakeLists.txt` | 上游调整了 `-fcoroutines*` / `-Werror` 段 | 以上游为底，重新只做"clang17 不支持 `-fcoroutines-ts`"这一处改动；若上游已修，`git rebase --skip` 丢掉 OPIC 提交 |
| `third_party/*` 子模块指针 | 上游升级依赖 | 直接接受上游指针；**不要**把补丁提交进子模块 |
| `patches/folly.patch` / `rocksdb.patch*` | 子模块版本变了，补丁可能打不上 | `apply.sh` 会报 `patch does not apply`；按新版本重做补丁（只改必要的 include/flags），保持 `apply.sh` 幂等 |
| Rust crate（`chunk_engine` / `trash_cleaner`） | 上游提 MSRV | 更新 `deploy/opic-k8s/scripts/3fs-builder-oe.Dockerfile` 的 rust 版本，重编 |
| `cmake/ApacheArrow.cmake` | 上游换 arrow SHA | 无需处理；但若上游改为 `third_party/arrow` 子模块，需要同步 submodule 与 builder 依赖 |
| `deploy/opic-k8s/` / `docs/opic-k8s/` | 上游新增同名目录（概率低） | 保留两侧内容，冲突时优先上游，OPIC 资产改名或移到 `deploy/opic-k8s/` 下 |

原则：**上游优先**。OPIC 的改动只保留"平台必需"部分（DNS 寻址、clang 17、openEuler 运行库），
能上游化就上游化（PR），下游补丁越少越省事。

## 4. 版本与 tag 策略

- 镜像 tag / 仓库 tag 同名：`oe-<sha7>`，`sha7` = 合并后 HEAD 的短 SHA（保证 `list-nodes` 的
  ReleaseVersion 尾缀与之对应）。
- **已发布 tag 不移动**（如需重编，打新 tag `oe-<sha7>-r2` 并记入变更记录）。
- `OPIC-BUILD.md` §1 的来源表与 §5 的版本对应表必须同步更新；手册 §11.D 变更记录追加一行。
- 上游打 release tag 时，额外在 `OPIC-BUILD.md` 里记上游 tag 名，便于审计。

## 5. 回滚

同步失败或新版有回归：

```bash
# 只回滚应用（不动源码与 tag）
sed -i 's/^imageTag:.*/imageTag: oe-<旧sha7>/' /opt/opic/3fs/chart/values.yaml
helm upgrade 3fs /opt/opic/3fs/chart -n 3fs --timeout 20m
bash /opt/opic/3fs/scripts/acceptance.sh oe-<旧sha7> <旧sha8>
```

源码侧：`git switch main && git reset --hard <旧 tag>`（仅本地，**不要**强推 origin）。

## 6. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `sync-upstream.sh` fetch 超时 | `git@github.com` 22 端口可用而 443 不可用（本机实测 443 被拦）；确保 remote 是 SSH |
| rebase 后 `build/` 里还是旧产物 | `build/` 已 gitignore，rebase 不动它；对比 `git rev-parse HEAD` 与镜像 tag，必要时 `rm -rf build` 重编 |
| `apply.sh` 报 `already applied` | 幂等设计，正常跳过 |
| 编译卡在 arrow 下载 | `cmake/ApacheArrow.cmake` 会在构建时 clone arrow；builder 需能访问 GitHub，或在 builder 里预热缓存 |
| 升级后 mgmtd crash `ConfigRedundantKey` | chart 里有新版不认的 key，跑 `check-config-drift.py` 定位后改 chart |
| `acceptance.sh` 报 ReleaseVersion 不匹配 | 镜像 tag 与源码 HEAD 不对应（tag 打错/混用），先 `kubectl get pods -o jsonpath` 核对镜像 |
