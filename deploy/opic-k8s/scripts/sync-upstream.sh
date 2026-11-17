#!/usr/bin/env bash
# =============================================================================
# sync-upstream.sh — 上游 deepseek-ai/3FS 同步助手
#
# 默认只做"体检"：fetch 上游、列出新增提交、检查 submodule / clang 适配点是否受影响。
# 加 --apply 才创建同步分支并 rebase（冲突时停住，不自动处理）。
#
# 用法:
#   ./sync-upstream.sh                    # 体检（只读）
#   ./sync-upstream.sh --apply            # 建 sync/upstream-<sha7> 并 rebase
#   UPSTREAM_REMOTE=upstream ./sync-upstream.sh
#
# 前置: 在仓库根目录执行；remote 名默认 upstream（SSH 或 HTTPS 皆可）
# =============================================================================
set -uo pipefail

REMOTE="${UPSTREAM_REMOTE:-upstream}"
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1

git rev-parse --git-dir >/dev/null 2>&1 || { echo "不在 git 仓库内" >&2; exit 2; }
git remote get-url "$REMOTE" >/dev/null 2>&1 || {
  echo "缺 remote $REMOTE，先执行:" >&2
  echo "  git remote add upstream git@github.com:deepseek-ai/3FS.git" >&2
  exit 2
}

echo "== fetch $REMOTE =="
git fetch --tags --prune "$REMOTE" || { echo "fetch 失败（网络/凭证）" >&2; exit 1; }

NEW=$(git rev-parse "$REMOTE/main")
BASE=$(git merge-base HEAD "$REMOTE/main")
echo "上游 main     : $NEW ($(git log -1 --format='%cs %s' "$NEW"))"
echo "当前 HEAD     : $(git rev-parse --short HEAD) ($(git log -1 --format='%cs %s' HEAD))"
echo "共同祖先      : $BASE"

if [[ "$NEW" == "$BASE" ]]; then
  echo
  echo "已是最新：上游没有新提交。"
  exit 0
fi

COUNT=$(git rev-list --count "$BASE".."$NEW")
echo
echo "== 上游新增 $COUNT 个提交（取前 30）=="
git log --oneline "$BASE".."$NEW" | head -30

echo
echo "== 本地 OPIC 提交（将 rebase 到新上游之上）=="
git log --oneline "$NEW"..HEAD

echo
echo "== 受影响的关键文件 =="
git diff --stat "$BASE" "$NEW" -- CMakeLists.txt cmake/ patches/ .gitmodules | sed 's/^/  /'

echo
echo "== submodule 指针变化 =="
if git diff --quiet "$BASE" "$NEW" -- .gitmodules; then
  echo "  .gitmodules 未变"
else
  echo "  .gitmodules 有变化，需重新 submodule update 并复核 patches/apply.sh"
  git diff "$BASE" "$NEW" -- .gitmodules | sed 's/^/  /'
fi

echo
echo "== clang 适配点检查 =="
if git show "$NEW:CMakeLists.txt" | grep -q -- '-fcoroutines-ts'; then
  echo "  上游仍是 -fcoroutines-ts → 保留 OPIC 的 clang17 提交"
else
  echo "  上游已移除 -fcoroutines-ts → OPIC 对应改动可能变成空，rebase 时可 drop"
fi
if git show "$NEW:CMakeLists.txt" | grep -q -- '-Werror'; then
  echo "  上游仍开 -Werror → 保留降级改动"
else
  echo "  上游已去掉顶层 -Werror → 复核是否还需要"
fi
if git show "$NEW:CMakeLists.txt" | grep -q 'ApacheArrow.cmake'; then
  echo "  arrow 仍由 cmake/ApacheArrow.cmake 固定 SHA 构建（不依赖 third_party/arrow 子模块）"
fi

if [[ "$APPLY" == "0" ]]; then
  echo
  echo "体检完成。确认后执行:  $0 --apply"
  echo "（--apply 只会建分支并 rebase，冲突时停住，不会 push）"
  exit 0
fi

BRANCH="sync/upstream-${NEW:0:7}"
echo
echo "== 创建分支 $BRANCH 并 rebase =="
git switch -c "$BRANCH" || exit 1
if git rebase "$NEW"; then
  echo
  echo "rebase 完成。接下来（不在本脚本内自动执行）:"
  echo "  1) git submodule update --init --recursive"
  echo "  2) ./patches/apply.sh"
  echo "  3) 编译 + 打镜像：bash deploy/opic-k8s/scripts/build-3fs-oe-images.sh all"
  echo "  4) 验收：bash deploy/opic-k8s/scripts/acceptance.sh <tag> <sha8> --with-io --with-rdma"
  echo "  5) 更新 OPIC-BUILD.md 的来源/版本表，打 tag oe-<sha7>，推送 main + tag"
else
  echo
  echo "rebase 冲突。逐个解决后 git add + git rebase --continue；" >&2
  echo "放弃：git rebase --abort" >&2
  exit 1
fi
