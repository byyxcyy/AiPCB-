#!/usr/bin/env bash
# Trace 安装器 —— v0.16 第 4 步（2026-12-11）
#
# 只做四件事：
#   1. 查 python3（版本门禁 + 实跑一次 `--version` 探针，不以版本号代替实测）；
#   2. 校验仓库（SKILL.md / service / data 三处，缺一处就停）；
#   3. 把 skill 装进探测到的客户端技能目录（claude / codex / dsh，也可 --skill-dir 指定）；
#   4. 跑一遍 doctor，再把剩下的人工步骤列出来。
#
# 边界（12 §2 第 4 步 + ADR-033）：
#   - **只写 skill 目录**：不碰仓库、不写 PATH、不改客户端配置；
#   - 默认先打印计划，要确认才落盘；`--dry-run` 是纯预览（零写入）；
#   - 幂等：重复运行只更新自己装的那份；**不覆盖同名用户 skill**；
#   - 可回滚：`--uninstall` 只删自己装的链接/副本（别人的东西不动）；
#   - 导入两个 `.eext`、勾「允许外部交互」、起 daemon 是人工步骤：只打印，不代做
#     （宿主没有稳定接口，代做等于绕过权限）。
#
# 用法：
#   ./install.sh                  # 打印计划 → 确认 → 装
#   ./install.sh --dry-run        # 只预览，不写任何文件
#   ./install.sh --yes            # 不询问（CI / 脚本）
#   ./install.sh --copy           # 复制而不是软链接（跨文件系统/无链接权限时用）
#   ./install.sh --skill-dir DIR  # 显式指定技能目录（可重复；用于未探测到的客户端）
#   ./install.sh --python PATH    # 指定解释器（默认 PATH 里的 python3）
#   ./install.sh --uninstall      # 回滚（只删自己装的）
#
# 退出码：0 完成（含"已是最新"）；1 用户取消；2 有目标没装成；
#         3 环境或用法不满足（缺 python3、版本 <3.9、仓库不完整、未知参数）。

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_NAME="trace"

DRY_RUN=0
ASSUME_YES=0
UNINSTALL=0
COPY=0
PYTHON="${TRACE_PYTHON:-}"
EXTRA_DIRS=()

usage() {
    awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "${BASH_SOURCE[0]}"
}

say()  { printf '%s\n' "$*"; }
row()  { printf '  %s\n' "$*"; }
die()  { local code="$1"; shift; printf '✗ %s\n' "$*" >&2; exit "$code"; }

# ---------------------------------------------------------------- 参数

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run)   DRY_RUN=1 ;;
        -y|--yes)    ASSUME_YES=1 ;;
        --uninstall) UNINSTALL=1 ;;
        --copy)      COPY=1 ;;
        --python)    PYTHON="${2:?--python 需要一个路径}"; shift ;;
        --python=*)  PYTHON="${1#--python=}" ;;
        --skill-dir) EXTRA_DIRS+=("${2:?--skill-dir 需要一个目录}"); shift ;;
        --skill-dir=*) EXTRA_DIRS+=("${1#--skill-dir=}") ;;
        -h|--help)   usage; exit 0 ;;
        *)           die 3 "未知参数：$1（--help 看用法）" ;;
    esac
    shift
done

# ---------------------------------------------------------------- HOME
# 只认 $HOME：不回退到 passwd。doctor 那边踩过一次——`env -i` 清掉 HOME 后
# `Path.home()` 仍从 passwd 拿到真 home，于是"没装 EDA"的验收跑成了本机环境。
# 安装器写的是客户端技能目录，猜错 home 等于往别人的目录里写字，宁可直接报错。
if [ -z "${HOME:-}" ]; then
    die 3 "HOME 未设置：安装器只写 \$HOME 下的客户端技能目录，不猜（不会去 passwd 里找）"
fi
HOME_DIR="$(CDPATH= cd -- "$HOME" && pwd)" || die 3 "HOME 不是可用的目录：$HOME"

# ---------------------------------------------------------------- python

if [ -z "$PYTHON" ]; then
    PYTHON="$(command -v python3 || true)"
fi
[ -n "$PYTHON" ] || die 3 "未找到 python3：先装 Python 3.9+（python3 --version 能跑再重试）"
[ -x "$PYTHON" ] || die 3 "python3 不可执行：$PYTHON（用 --python 指定正确的解释器）"

PY_VERSION="$("$PYTHON" -B -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null || true)"
[ -n "$PY_VERSION" ] || die 3 "python3 跑不起来：$PYTHON"
if ! "$PYTHON" -B -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    die 3 "Python $PY_VERSION 太旧：Trace 要 3.9+（3.8 已 EOL；本机只在 3.14.8 实测）"
fi

# ---------------------------------------------------------------- 仓库

for f in "SKILL.md" "service/tracelab/cli.py" "data/params/params.json"; do
    [ -f "$REPO/$f" ] || die 3 "仓库不完整：缺 $REPO/$f（在 Trace 仓库根目录运行本脚本）"
done

if ! PROBE="$(PYTHONPATH="$REPO/service" PYTHONDONTWRITEBYTECODE=1 \
              "$PYTHON" -B -m tracelab.cli --version 2>&1)"; then
    die 3 "Trace 起不来（$PYTHON -m tracelab.cli --version 失败）：$(printf '%s' "$PROBE" | tail -n 3)"
fi
VERSION="${PROBE##* }"

# ---------------------------------------------------------------- 目标

abspath() {
    case "$1" in
        "~/"*)  printf '%s/%s\n' "$HOME_DIR" "${1#\~/}" ;;
        "~")    printf '%s\n' "$HOME_DIR" ;;
        /*)     printf '%s\n' "$1" ;;
        *)      printf '%s/%s\n' "$PWD" "$1" ;;
    esac
}

TARGETS=()
add_target() {
    local cand; cand="$(abspath "$1")"
    local i
    for ((i = 0; i < ${#TARGETS[@]}; i++)); do
        if [ "${TARGETS[$i]}" = "$cand" ]; then return 0; fi
    done
    TARGETS+=("$cand")
}

# 探测三个客户端：存在用户目录才装（不替没装的客户端建 home 目录）。
# 技能目录约定：claude/codex 是 <home>/<client>/skills，DSH 是 <home>/.dsh/skills
# （DSH 的本地 provider 扫描 <dshHome>/skills，见其 subsystems/skills 文档）。
for pair in "claude:.claude" "codex:.codex" "dsh:.dsh"; do
    root="$HOME_DIR/${pair#*:}"
    if [ -d "$root" ]; then add_target "$root/skills"; fi
done
for d in ${EXTRA_DIRS[@]+"${EXTRA_DIRS[@]}"}; do
    add_target "$d"
done

# ---------------------------------------------------------------- 判定
# 状态：new（目录里还没有 trace）/ current（本安装器装的，已是最新）/
#       update（本安装器装的，需要换版本或换形态）/ foreign（别人的，不碰）
# "是不是本安装器装的"只认两件事：SKILL.md 是软链接且指向本仓库，
# 或者 .trace-origin 第一行是本仓库路径。别的一律算别人的。

classify() {
    local skills="$1" dir="$1/$SKILL_NAME" link="$1/$SKILL_NAME/SKILL.md" marker="$1/$SKILL_NAME/.trace-origin"
    if [ -L "$dir" ]; then printf 'foreign\n'; return; fi
    if [ ! -e "$dir" ]; then printf 'new\n'; return; fi
    if [ -L "$link" ]; then
        if [ "$(readlink -- "$link" 2>/dev/null || true)" = "$REPO/SKILL.md" ]; then
            if [ "$COPY" -eq 1 ]; then printf 'update\n'; else printf 'current\n'; fi
        else
            printf 'foreign\n'
        fi
        return
    fi
    if [ -f "$marker" ] && [ "$(head -n 1 "$marker" 2>/dev/null || true)" = "$REPO" ]; then
        if [ "$COPY" -eq 1 ] && cmp -s -- "$link" "$REPO/SKILL.md" 2>/dev/null; then
            printf 'current\n'
        else
            printf 'update\n'
        fi
        return
    fi
    if [ -f "$link" ]; then printf 'foreign\n'; return; fi
    if [ -z "$(ls -A -- "$dir" 2>/dev/null || true)" ]; then printf 'new\n'; else printf 'foreign\n'; fi
}

# ---------------------------------------------------------------- 表头

MODE="安装（软链接）"
if [ "$COPY" -eq 1 ]; then MODE="安装（复制）"; fi
if [ "$UNINSTALL" -eq 1 ]; then MODE="回滚"; fi
if [ "$DRY_RUN" -eq 1 ]; then MODE="预览（--dry-run，不写任何文件）"; fi

say "Trace 安装器（开发步 v0.16 第 4 步；产品版本 $VERSION）"
row "仓库    : $REPO"
row "Python  : $PYTHON ($PY_VERSION)"
row "模式    : $MODE"
if [ ${#TARGETS[@]} -eq 0 ]; then
    say ""
    say "没有探测到可安装的客户端（\$HOME 下没有 .claude / .codex / .dsh）："
    row "装好客户端后重跑，或用 --skill-dir <该客户端的 skills 目录> 指定"
fi

# ---------------------------------------------------------------- 回滚

if [ "$UNINSTALL" -eq 1 ]; then
    REMOVED=0
    KEPT=0
    FAILED=0
    for ((i = 0; i < ${#TARGETS[@]}; i++)); do
        skills="${TARGETS[$i]}"
        dir="$skills/$SKILL_NAME"
        state="$(classify "$skills")"
        case "$state" in
            current|update)
                say ""
                row "- $dir（删除本安装器装的 SKILL.md 与标记）"
                if [ "$DRY_RUN" -eq 1 ]; then
                    REMOVED=$((REMOVED + 1))
                    continue
                fi
                if rm -f -- "$dir/SKILL.md" "$dir/.trace-origin" 2>/dev/null; then
                    rmdir -- "$dir" 2>/dev/null || true
                    REMOVED=$((REMOVED + 1))
                else
                    row "  ✗ 删除失败：$dir"
                    FAILED=$((FAILED + 1))
                fi
                ;;
            *)
                if [ -e "$dir" ] || [ -L "$dir" ]; then
                    row "! $dir 不是本安装器装的：保留（不删别人的东西）"
                    KEPT=$((KEPT + 1))
                fi
                ;;
        esac
    done
    say ""
    if [ "$DRY_RUN" -eq 1 ]; then
        say "预览：将移除 $REMOVED 处，保留 $KEPT 处（零写入）"
    else
        say "已移除 $REMOVED 处，保留 $KEPT 处。仓库、数据、客户端配置都没动。"
    fi
    if [ "$FAILED" -gt 0 ]; then
        exit 2
    fi
    exit 0
fi

# ---------------------------------------------------------------- 计划

PLAN_NEW=0
PLAN_UPDATE=0
PLAN_CURRENT=0
PLAN_SKIP=0
STATES=()
for ((i = 0; i < ${#TARGETS[@]}; i++)); do
    STATES[$i]="$(classify "${TARGETS[$i]}")"
    case "${STATES[$i]}" in
        new)     PLAN_NEW=$((PLAN_NEW + 1)) ;;
        update)  PLAN_UPDATE=$((PLAN_UPDATE + 1)) ;;
        current) PLAN_CURRENT=$((PLAN_CURRENT + 1)) ;;
        *)       PLAN_SKIP=$((PLAN_SKIP + 1)) ;;
    esac
done

say ""
if [ $((PLAN_NEW + PLAN_UPDATE)) -gt 0 ]; then
    say "将写入（$((PLAN_NEW + PLAN_UPDATE)) 处）："
    for ((i = 0; i < ${#TARGETS[@]}; i++)); do
        case "${STATES[$i]}" in
            new)    row "+ ${TARGETS[$i]}/$SKILL_NAME/SKILL.md（新建）" ;;
            update) row "~ ${TARGETS[$i]}/$SKILL_NAME/SKILL.md（更新）" ;;
        esac
    done
fi
if [ "$PLAN_CURRENT" -gt 0 ]; then
    say "已是最新（$PLAN_CURRENT 处）："
    for ((i = 0; i < ${#TARGETS[@]}; i++)); do
        if [ "${STATES[$i]}" = "current" ]; then row "= ${TARGETS[$i]}/$SKILL_NAME"; fi
    done
fi
if [ "$PLAN_SKIP" -gt 0 ]; then
    say "跳过（$PLAN_SKIP 处）："
    for ((i = 0; i < ${#TARGETS[@]}; i++)); do
        if [ "${STATES[$i]}" = "foreign" ]; then
            row "! ${TARGETS[$i]}/$SKILL_NAME 已存在且不是本安装器装的：不覆盖（确认可以删掉后重跑；本安装器不会替你删）"
        fi
    done
fi
if [ "$COPY" -eq 0 ] && [ $((PLAN_NEW + PLAN_UPDATE)) -gt 0 ]; then
    row "（软链接指向仓库 SKILL.md：仓库更新即生效；换仓库路径请重跑本脚本或 --uninstall）"
fi

print_manual() {
    say ""
    say "装完还需人工（3 件，安装器不代做）："
    row "1. 导入 EDA Agent Connector .eext（easyeda-agent 提供）—— 缺了落图/对账不可用"
    row "2. 导入本仓库 releases/trace-panel-$VERSION.eext —— 只是浮窗面板，缺了数值与落图仍可用"
    row "3. EasyEDA 里勾「允许外部交互」，再启动 daemon（easyeda daemon start）"
    say ""
    say "两个 .eext 不是一回事：前者是画布桥（easyeda-agent），后者是只读面板（Trace）。"
    say "体检：./bin/trace doctor（缺哪一层、怎么补，它逐条说）"
    say "回滚：./install.sh --uninstall（只删本安装器装的东西）"
    say "更新：git pull 后重跑本脚本（幂等；--dry-run 先看计划）"
}

if [ ${#TARGETS[@]} -eq 0 ]; then
    print_manual
    exit 2
fi

if [ "$DRY_RUN" -eq 1 ]; then
    say ""
    say "预览模式：上面就是将要做的全部；没有写任何文件（--yes 也无效）。"
    print_manual
    if [ "$PLAN_SKIP" -gt 0 ]; then
        say ""
        say "注意：有 $PLAN_SKIP 处冲突，真实执行会跳过它们并按失败（退出码 2）收尾。"
        exit 2
    fi
    exit 0
fi

# ---------------------------------------------------------------- 确认

if [ "$ASSUME_YES" -eq 0 ]; then
    if [ ! -t 0 ]; then
        say ""
        say "非交互环境（stdin 不是终端）：不猜你的意思。加 --yes 才落盘，--dry-run 只看计划。"
        exit 1
    fi
    printf '\n确认写入以上 %d 处？[y/N] ' "$((PLAN_NEW + PLAN_UPDATE))"
    read -r answer || answer=""
    case "$answer" in
        y|Y|yes|YES) ;;
        *) say "已取消：没有写任何文件。"; exit 1 ;;
    esac
fi

# ---------------------------------------------------------------- 落盘

WROTE=0
FAILED=0
for ((i = 0; i < ${#TARGETS[@]}; i++)); do
    skills="${TARGETS[$i]}"
    state="${STATES[$i]}"
    dir="$skills/$SKILL_NAME"
    if [ "$state" = "current" ]; then continue; fi
    if [ "$state" = "foreign" ]; then
        FAILED=$((FAILED + 1))
        continue
    fi
    ok=1
    mkdir -p -- "$dir" 2>/dev/null || ok=0
    if [ "$ok" -eq 1 ]; then
        if [ "$COPY" -eq 1 ]; then
            tmp="$dir/SKILL.md.trace-tmp.$$"
            if cp -- "$REPO/SKILL.md" "$tmp" 2>/dev/null && mv -f -- "$tmp" "$dir/SKILL.md" 2>/dev/null; then
                {
                    printf '%s\n' "$REPO"
                    printf 'version %s\n' "$VERSION"
                    printf 'installed_at %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo unknown)"
                } > "$dir/.trace-origin" 2>/dev/null || ok=0
            else
                rm -f -- "$tmp" 2>/dev/null || true
                ok=0
            fi
        else
            if rm -f -- "$dir/SKILL.md" "$dir/.trace-origin" 2>/dev/null && \
               ln -s -- "$REPO/SKILL.md" "$dir/SKILL.md" 2>/dev/null; then
                :
            else
                ok=0
            fi
        fi
    fi
    if [ "$ok" -eq 1 ]; then
        WROTE=$((WROTE + 1))
        row "✓ $dir"
    else
        FAILED=$((FAILED + 1))
        row "✗ $dir 写入失败（原因见上；已装的其它目录保持原样，没有删除任何东西）"
    fi
done

# ---------------------------------------------------------------- 体检

say ""
say "== 体检（与 ./bin/trace doctor 同一份检查；只读）=="
DOCTOR_CODE=0
PYTHONPATH="$REPO/service" PYTHONDONTWRITEBYTECODE=1 \
    "$PYTHON" -B -m tracelab.cli doctor || DOCTOR_CODE=$?
say ""
say "doctor 退出码：$DOCTOR_CODE（1 = 有关键项不过，见上；skill 已装好，不影响本步结果）"

print_manual

if [ "$FAILED" -gt 0 ]; then
    say ""
    say "有 $FAILED 处没装成：看上面的 ! 与 ✗ 行；没有删除或覆盖任何别人的文件。"
    exit 2
fi
say ""
say "完成：写入 $WROTE 处。"
exit 0
