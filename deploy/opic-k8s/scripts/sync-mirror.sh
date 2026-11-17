#!/usr/bin/env bash
# =============================================================================
# sync-mirror.sh — 把本仓库当前分支同步到内网镜像机（默认 root@10.26.8.157）
#
# 背景：镜像机（157）不持有 GitHub 凭据（org 策略禁用了 deploy key），
#       也不应把个人 PAT 写进 root 的 git config。所以用 git bundle 传输：
#       在能访问 GitHub 的机器上执行本脚本，157 只接收一个只读的 pack 文件。
#
# 用法:
#   ./sync-mirror.sh                          # 同步 main 到 157:/opt/opic/3fs-repo
#   ./sync-mirror.sh --ref release/2026-11    # 同步其它分支
#   ./sync-mirror.sh --dry-run                # 只打印将要做什么
#   ./sync-mirror.sh --docs-dir /opt/opic/3fs/docs
#                                             # 顺带把 docs/opic-k8s/ 铺到线上文档目录
#   ./sync-mirror.sh --dest /opt/opic/3fs-repo --remote root@10.0.0.9
#
# 行为:
#   1. 本地 git bundle create <ref>
#   2. scp 到远端 /tmp，git fetch 到 refs/mirror/<ref>，再 --ff-only 合并
#   3. 远端工作区有未提交改动时拒绝执行（除非 --force）
#   4. 只快进，不做 reset / rebase / 强推
#
# 退出码: 0 成功（含"已是最新"）；1 前置检查失败或合并冲突
# 依赖: 本地 git + ssh + scp；远端 git
# =============================================================================
set -euo pipefail

REMOTE="root@10.26.8.157"
DEST="/opt/opic/3fs-repo"
REF="main"
DOCS_DIR=""
DRY_RUN=0
FORCE=0

usage() { sed -n '2,28p' "$0"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --remote)   REMOTE="$2"; shift 2 ;;
    --dest)     DEST="$2"; shift 2 ;;
    --ref)      REF="$2"; shift 2 ;;
    --docs-dir) DOCS_DIR="$2"; shift 2 ;;
    --dry-run)  DRY_RUN=1; shift ;;
    --force)    FORCE=1; shift ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
  esac
done

step() { printf '\n== %s ==\n' "$*"; }
run()  { if [[ $DRY_RUN -eq 1 ]]; then printf '  [dry-run] %s\n' "$*"; else "$@"; fi; }

step "1. 本地前置检查"
LOCAL_SHA=$(git rev-parse --verify "$REF" 2>/dev/null) || {
  echo "FAIL: 本地不存在 ref $REF" >&2; exit 1
}
LOCAL_SHA=$(git rev-parse "$LOCAL_SHA")
echo "  本地 $REF = ${LOCAL_SHA:0:7}"
if [[ -n "$(git status --porcelain)" ]]; then
  echo "  WARN 本地工作区有未提交改动；只同步到已提交的 $LOCAL_SHA，未提交内容不会上传"
fi

BUNDLE="/tmp/$(basename "$0" .sh)-${LOCAL_SHA:0:7}.bundle"
cleanup() { rm -f "$BUNDLE" 2>/dev/null || true; }
trap cleanup EXIT

step "2. 打包 $REF"
run git bundle create "$BUNDLE" "$REF"
if [[ $DRY_RUN -eq 1 ]]; then
  echo "  远端: $REMOTE:$DEST（跳过连接）"
  exit 0
fi
ls -lh "$BUNDLE" | awk '{print "  " $9 " " $5}'

step "3. 远端前置检查"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE" bash -s -- "$DEST" "$FORCE" <<'EOS'
set -euo pipefail
DEST="$1"; FORCE="$2"
if [[ ! -d "$DEST/.git" ]]; then
  echo "FAIL: $DEST 不是 git 仓库（首次请 git clone 或手工初始化）" >&2; exit 1
fi
cd "$DEST"
if [[ -n "$(git status --porcelain)" ]]; then
  if [[ "$FORCE" == "1" ]]; then
    echo "  WARN 远端工作区有未提交改动，--force 继续（不覆盖本地改动）"
  else
    echo "FAIL: 远端 $DEST 有未提交改动，拒绝快进；确认后可加 --force" >&2
    git status --short | head -10 >&2
    exit 1
  fi
fi
echo "  远端当前 = $(git rev-parse --short HEAD) ($(git rev-parse --abbrev-ref HEAD))"
EOS

step "4. 传输并快进"
REMOTE_BUNDLE="/tmp/$(basename "$BUNDLE")"
scp -o BatchMode=yes -q "$BUNDLE" "$REMOTE:$REMOTE_BUNDLE"
ssh -o BatchMode=yes "$REMOTE" bash -s -- "$DEST" "$REF" "$REMOTE_BUNDLE" <<'EOS'
set -euo pipefail
DEST="$1"; REF="$2"; BUNDLE="$3"
cd "$DEST"
git fetch --quiet "$BUNDLE" "$REF:refs/mirror/$REF"
BEFORE=$(git rev-parse HEAD)
git merge --ff-only "refs/mirror/$REF" >/dev/null
AFTER=$(git rev-parse HEAD)
rm -f "$BUNDLE"
if [[ "$BEFORE" == "$AFTER" ]]; then
  echo "  已是最新：${AFTER:0:7}"
else
  echo "  ${BEFORE:0:7} -> ${AFTER:0:7}"
  git log --oneline "$BEFORE..$AFTER" | sed 's/^/    /'
fi
EOS

if [[ -n "$DOCS_DIR" ]]; then
  step "5. 同步文档到 $DOCS_DIR"
  ssh -o BatchMode=yes "$REMOTE" bash -s -- "$DEST" "$DOCS_DIR" <<'EOS'
set -euo pipefail
DEST="$1"; DOCS_DIR="$2"
[[ -d "$DOCS_DIR" ]] || { echo "FAIL: $DOCS_DIR 不存在" >&2; exit 1; }
cp -a "$DEST/docs/opic-k8s/." "$DOCS_DIR/"
find "$DOCS_DIR" -name '._*' -delete
echo "  $(find "$DOCS_DIR" -type f | wc -l) 个文件已更新（values.yaml 未触碰）"
EOS
fi

step "完成"
echo "  远端 $DEST = $(ssh -o BatchMode=yes "$REMOTE" "git -C '$DEST' rev-parse --short HEAD")"
