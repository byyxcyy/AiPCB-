<#
.SYNOPSIS
Trace 安装器（Windows）—— v0.16 第 4 步（2026-12-11）；入口自检见第 5 步。

.DESCRIPTION
与 install.sh 同一套语义：预览 / 确认 / 幂等 / 不覆盖 / 可回滚，只写客户端技能目录。
做五件事：查 python → 校验仓库 → 把 skill 装进探测到的客户端目录（claude / codex / dsh，
也可 -SkillDir 指定）→ 自检短入口 `bin\trace.cmd` → 跑 doctor 并列出剩下的人工步骤。

边界（12 §2 第 4 步 + ADR-033）：
  - 只写 skill 目录；不碰仓库、不写 PATH、不改客户端配置；
  - 默认先打印计划，要确认才落盘；-DryRun 是纯预览（零写入）；
  - 幂等；不覆盖同名用户 skill；-Uninstall 只删自己装的（他人的东西不动）；
  - 导入两个 .eext、勾「允许外部交互」、起 daemon 是人工步骤：只打印，不代做。

**未在 Windows 实测**：开发机是 Linux，本脚本只做了审阅级验收（12 §2 第 5 步的尺子：
没有机器就不写"已验证"）。第一次在真机跑请先 -DryRun 看计划。

.PARAMETER DryRun
只预览，不写任何文件（也不提问）。

.PARAMETER Yes
不询问，直接落盘（CI / 脚本用）。

.PARAMETER Uninstall
回滚：只删本安装器装的 SKILL.md 与 .trace-origin。

.PARAMETER Copy
以复制方式安装（Windows 默认就是复制，此开关与 install.sh --copy 同名，显式声明用）。

.PARAMETER Link
以软链接方式安装（需要开发者模式或管理员权限；失败会退回复制并说明）。

.PARAMETER Python
指定解释器路径（默认 PATH 里的 python3，其次 python）。

.PARAMETER SkillDir
额外/显式指定技能目录（可重复）；用于没被探测到的客户端。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File install.ps1 -DryRun

.EXAMPLE
powershell -ExecutionPolicy Bypass -File install.ps1 -Yes
#>

[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$Uninstall,
    [switch]$Copy,
    [switch]$Link,
    [string]$Python = $env:TRACE_PYTHON,
    [string[]]$SkillDir = @()
)

$ErrorActionPreference = 'Stop'

$Repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillName = 'trace'
$RepoSkill = Join-Path $Repo 'SKILL.md'
$UseLink = ([bool]$Link) -and (-not [bool]$Copy)

function Write-Say([string]$Text) { Write-Host $Text }
function Write-Row([string]$Text) { Write-Host "  $Text" }
function Stop-With([int]$Code, [string]$Message) {
    [Console]::Error.WriteLine("x $Message")
    exit $Code
}
function Resolve-FullPath([string]$Path) {
    if ($Path -eq '~') { return $HomeDir }
    if ($Path.StartsWith('~/') -or $Path.StartsWith('~\')) {
        $Path = Join-Path $HomeDir $Path.Substring(2)
    }
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}
function Test-SameContent([string]$A, [string]$B) {
    return (Get-FileHash -LiteralPath $A -Algorithm SHA256).Hash -eq `
           (Get-FileHash -LiteralPath $B -Algorithm SHA256).Hash
}

# ---------------------------------------------------------------- HOME
# 只认用户目录环境变量：写的是客户端技能目录，猜错 home 等于往别人的目录里写字。
$HomeDir = $env:USERPROFILE
if ([string]::IsNullOrWhiteSpace($HomeDir)) { $HomeDir = $HOME }
if ([string]::IsNullOrWhiteSpace($HomeDir)) {
    Stop-With 3 'HOME 未设置：安装器只写用户目录下的客户端技能目录，不猜'
}

# ---------------------------------------------------------------- python
if ([string]::IsNullOrWhiteSpace($Python)) {
    $cmd = Get-Command python3 -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python -ErrorAction SilentlyContinue }
    if ($cmd) { $Python = $cmd.Source }
}
if ([string]::IsNullOrWhiteSpace($Python)) {
    Stop-With 3 '未找到 python3：先装 Python 3.9+（python --version 能跑再重试）'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Stop-With 3 "python 不可执行：$Python（用 -Python 指定正确的解释器）"
}
$PyVersion = ((& $Python -B -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>&1) -join '').Trim()
if (-not $PyVersion) { Stop-With 3 "python 跑不起来：$Python" }
& $Python -B -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Stop-With 3 "Python $PyVersion 太旧：Trace 要 3.9+（3.8 已 EOL；本机只在 3.14.8 实测）"
}

# ---------------------------------------------------------------- 仓库
foreach ($rel in @('SKILL.md', 'bin/trace.cmd', 'service/tracelab/cli.py',
                   'data/params/params.json')) {
    $p = Join-Path $Repo $rel
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
        Stop-With 3 "仓库不完整：缺 $p（在 Trace 仓库根目录运行本脚本）"
    }
}

$OldPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = Join-Path $Repo 'service'
$env:PYTHONDONTWRITEBYTECODE = '1'
$Probe = ((& $Python -B -m tracelab.cli --version 2>&1) -join "`n").Trim()
if ($LASTEXITCODE -ne 0) { Stop-With 3 "Trace 起不来（python -m tracelab.cli --version 失败）：$Probe" }
$Version = ($Probe -split '\s+')[-1]

# ---------------------------------------------------------------- 入口（第 5 步）
# 短入口 `bin\trace.cmd` 就是 `python -m tracelab.cli` 的一层包装：能跑通说明
# PATH/引号/退出码都没问题。失败只警告——skill 已经装好了，但要指出兜底入口。
$TraceCmd = Join-Path $Repo 'bin\trace.cmd'
$env:TRACE_PYTHON = $Python       # 自检与安装用同一个解释器，不各猜一个
$EntryOk = $false
$EntryProbe = ''
try {
    $EntryProbe = ((& $TraceCmd --version 2>&1) -join ' ').Trim()
    if ($LASTEXITCODE -eq 0 -and $EntryProbe -match '^trace ') { $EntryOk = $true }
} catch {
    $EntryProbe = $_.Exception.Message
}
$EntryNote = '自检 OK'
if (-not $EntryOk) {
    $EntryNote = "自检失败：$EntryProbe"
    if ($EntryNote.Length -gt 120) { $EntryNote = $EntryNote.Substring(0, 120) + '...' }
}

# ---------------------------------------------------------------- 目标
$Targets = New-Object System.Collections.Generic.List[object]
function Add-Target([string]$Path) {
    $full = Resolve-FullPath $Path
    foreach ($t in $Targets) {
        if ($t.Path -eq $full) { return }
    }
    [void]$Targets.Add([pscustomobject]@{ Path = $full })
}

foreach ($pair in @(@('claude', '.claude'), @('codex', '.codex'), @('dsh', '.dsh'))) {
    $root = Join-Path $HomeDir $pair[1]
    if (Test-Path -LiteralPath $root -PathType Container) {
        Add-Target (Join-Path $root 'skills')
    }
}
foreach ($d in $SkillDir) { Add-Target $d }

# ---------------------------------------------------------------- 判定
# 状态：new / current（本安装器装的且已是最新）/ update（本安装器装的，要换版本或形态）/
#       foreign（别人的，不碰）。只认两件事：SKILL.md 是软链接且指向本仓库，
#       或 .trace-origin 第一行是本仓库路径。
function Get-SkillState([string]$Skills) {
    $dir = Join-Path $Skills $SkillName
    $link = Join-Path $dir 'SKILL.md'
    $marker = Join-Path $dir '.trace-origin'
    $dirItem = Get-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue
    if (-not $dirItem) { return 'new' }
    if ($dirItem.LinkType) { return 'foreign' }
    if (-not $dirItem.PSIsContainer) { return 'foreign' }
    $linkItem = Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue
    if ($linkItem) {
        if ($linkItem.LinkType -eq 'SymbolicLink') {
            $target = $linkItem.Target
            if ($target -is [array]) { $target = $target[0] }
            if ($target) {
                if ([System.IO.Path]::GetFullPath($target) -eq [System.IO.Path]::GetFullPath($RepoSkill)) {
                    if ($UseLink) { return 'current' }
                    return 'update'
                }
            }
            return 'foreign'
        }
        if (Test-Path -LiteralPath $marker -PathType Leaf) {
            $first = [System.IO.File]::ReadAllLines($marker, [System.Text.Encoding]::UTF8)[0]
            if ($first -eq $Repo) {
                if ((-not $UseLink) -and (Test-SameContent $link $RepoSkill)) { return 'current' }
                return 'update'
            }
        }
        return 'foreign'
    }
    $children = @(Get-ChildItem -LiteralPath $dir -Force -ErrorAction SilentlyContinue)
    if ($children.Count -eq 0) { return 'new' }
    return 'foreign'
}

function Install-Skill([string]$Skills, [string]$State) {
    $dir = Join-Path $Skills $SkillName
    $link = Join-Path $dir 'SKILL.md'
    $marker = Join-Path $dir '.trace-origin'
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    if ($UseLink) {
        try {
            if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link -Force }
            if (Test-Path -LiteralPath $marker) { Remove-Item -LiteralPath $marker -Force }
            New-Item -ItemType SymbolicLink -Path $link -Value $RepoSkill -ErrorAction Stop | Out-Null
        } catch {
            Write-Row ("! 软链接失败（需要开发者模式/管理员），改用复制：{0}" -f $_.Exception.Message)
            Copy-SkillFile $link $marker
        }
    } else {
        Remove-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue
        Copy-SkillFile $link $marker
    }
    return $dir
}

function Copy-SkillFile([string]$Link, [string]$Marker) {
    $tmp = "$Link.trace-tmp"
    Copy-Item -LiteralPath $RepoSkill -Destination $tmp -Force
    Move-Item -LiteralPath $tmp -Destination $Link -Force
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    Set-Content -LiteralPath $Marker -Encoding UTF8 `
        -Value @($Repo, "version $Version", "installed_at $stamp")
}

# ---------------------------------------------------------------- 表头
$Mode = '安装（复制）'
if ($UseLink) { $Mode = '安装（软链接）' }
if ($Uninstall) { $Mode = '回滚' }
if ($DryRun) { $Mode = '预览（-DryRun，不写任何文件）' }

Write-Say "Trace 安装器（开发步 v0.16 第 4 步；产品版本 $Version）"
Write-Row "仓库    : $Repo"
Write-Row "Python  : $Python ($PyVersion)"
Write-Row ("入口    : bin\trace.cmd（{0}）" -f $EntryNote)
Write-Row "模式    : $Mode"
if ($Targets.Count -eq 0) {
    Write-Say ""
    Write-Say '没有探测到可安装的客户端（用户目录下没有 .claude / .codex / .dsh）：'
    Write-Row '装好客户端后重跑，或用 -SkillDir <该客户端的 skills 目录> 指定'
}

function Write-ManualSteps {
    Write-Say ""
    Write-Say '装完还需人工（3 件，安装器不代做）：'
    Write-Row '1. 导入 EDA Agent Connector .eext（easyeda-agent 提供）—— 缺了落图/对账不可用'
    Write-Row ("2. 导入本仓库 releases/trace-panel-{0}.eext —— 只是浮窗面板，缺了数值与落图仍可用" -f $Version)
    Write-Row '3. EasyEDA 里勾「允许外部交互」，再启动 daemon（easyeda daemon start）'
    Write-Say ""
    Write-Say '两个 .eext 不是一回事：前者是画布桥（easyeda-agent），后者是只读面板（Trace）。'
    Write-Say '体检：bin\trace.cmd doctor（本脚本最后跑的是同一份检查）；想重看就再跑一次 -DryRun（不写文件）'
    Write-Say '回滚：install.ps1 -Uninstall（只删本安装器装的东西）'
    Write-Say '更新：git pull 后重跑本脚本（幂等；-DryRun 先看计划）'
}

# ---------------------------------------------------------------- 回滚
if ($Uninstall) {
    $Removed = 0
    $Kept = 0
    $Failed = 0
    foreach ($t in $Targets) {
        $dir = Join-Path $t.Path $SkillName
        $state = Get-SkillState $t.Path
        if ($state -eq 'current' -or $state -eq 'update') {
            Write-Say ""
            Write-Row "- $dir（删除本安装器装的 SKILL.md 与标记）"
            if ($DryRun) { $Removed++; continue }
            try {
                Remove-Item -LiteralPath (Join-Path $dir 'SKILL.md') -Force -ErrorAction SilentlyContinue
                Remove-Item -LiteralPath (Join-Path $dir '.trace-origin') -Force -ErrorAction SilentlyContinue
                if (-not (Get-ChildItem -LiteralPath $dir -Force)) { Remove-Item -LiteralPath $dir -Force }
                $Removed++
            } catch {
                Write-Row "  x 删除失败：$dir"
                $Failed++
            }
        } elseif (Test-Path -LiteralPath $dir) {
            Write-Row "! $dir 不是本安装器装的：保留（不删别人的东西）"
            $Kept++
        }
    }
    Write-Say ""
    if ($DryRun) {
        Write-Say "预览：将移除 $Removed 处，保留 $Kept 处（零写入）"
    } else {
        Write-Say "已移除 $Removed 处，保留 $Kept 处。仓库、数据、客户端配置都没动。"
    }
    if ($OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    if ($Failed -gt 0) { exit 2 }
    exit 0
}

# ---------------------------------------------------------------- 计划
$States = @{}
$PlanNew = 0
$PlanUpdate = 0
$PlanCurrent = 0
$PlanSkip = 0
foreach ($t in $Targets) {
    $state = Get-SkillState $t.Path
    $States[$t.Path] = $state
    if ($state -eq 'new') { $PlanNew++ }
    elseif ($state -eq 'update') { $PlanUpdate++ }
    elseif ($state -eq 'current') { $PlanCurrent++ }
    else { $PlanSkip++ }
}

Write-Say ""
if (($PlanNew + $PlanUpdate) -gt 0) {
    Write-Say "将写入（$($PlanNew + $PlanUpdate) 处）："
    foreach ($t in $Targets) {
        if ($States[$t.Path] -eq 'new') { Write-Row "+ $($t.Path)\$SkillName\SKILL.md（新建）" }
        if ($States[$t.Path] -eq 'update') { Write-Row "~ $($t.Path)\$SkillName\SKILL.md（更新）" }
    }
}
if ($PlanCurrent -gt 0) {
    Write-Say "已是最新（$PlanCurrent 处）："
    foreach ($t in $Targets) {
        if ($States[$t.Path] -eq 'current') { Write-Row "= $($t.Path)\$SkillName" }
    }
}
if ($PlanSkip -gt 0) {
    Write-Say "跳过（$PlanSkip 处）："
    foreach ($t in $Targets) {
        if ($States[$t.Path] -eq 'foreign') {
            Write-Row "! $($t.Path)\$SkillName 已存在且不是本安装器装的：不覆盖（确认可以删掉后重跑；本安装器不会替你删）"
        }
    }
}

if ($Targets.Count -eq 0) {
    Write-ManualSteps
    if ($OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    exit 2
}

if ($DryRun) {
    Write-Say ""
    Write-Say '预览模式：上面就是将要做的全部；没有写任何文件（-Yes 也无效）。'
    Write-ManualSteps
    if ($OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    if ($PlanSkip -gt 0) {
        Write-Say ""
        Write-Say "注意：有 $PlanSkip 处冲突，真实执行会跳过它们并按失败（退出码 2）收尾。"
        exit 2
    }
    exit 0
}

# ---------------------------------------------------------------- 确认
if (-not $Yes) {
    if ([Console]::IsInputRedirected) {
        Write-Say ""
        Write-Say '非交互环境（stdin 不是终端）：不猜你的意思。加 -Yes 才落盘，-DryRun 只看计划。'
        exit 1
    }
    $answer = Read-Host "确认写入以上 $($PlanNew + $PlanUpdate) 处？[y/N]"
    if ($answer -notmatch '^(y|yes)$') {
        Write-Say '已取消：没有写任何文件。'
        exit 1
    }
}

# ---------------------------------------------------------------- 落盘
$Wrote = 0
$FailedCount = 0
foreach ($t in $Targets) {
    $state = $States[$t.Path]
    if ($state -eq 'current') { continue }
    if ($state -eq 'foreign') { $FailedCount++; continue }
    try {
        $dir = Install-Skill $t.Path $state
        $Wrote++
        Write-Row "OK $dir"
    } catch {
        $FailedCount++
        Write-Row "x $($t.Path)\$SkillName 写入失败：$($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------- 体检
Write-Say ""
Write-Say '== 体检（与 bin\trace.cmd doctor 同一份检查；只读）=='
$DoctorCode = 0
& $Python -B -m tracelab.cli doctor
if ($LASTEXITCODE -ne 0) { $DoctorCode = $LASTEXITCODE }
Write-Say ""
Write-Say "doctor 退出码：$DoctorCode（1 = 有关键项不过，见上；skill 已装好，不影响本步结果）"

Write-ManualSteps

if ($OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
if ($FailedCount -gt 0) {
    Write-Say ""
    Write-Say "有 $FailedCount 处没装成：看上面的 ! 与 x 行；没有删除或覆盖任何别人的文件。"
    exit 2
}
Write-Say ""
Write-Say "完成：写入 $Wrote 处。"
exit 0
