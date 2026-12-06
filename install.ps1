<#
.SYNOPSIS
  可选：注册 agent_tide 命令。之后打开新的 PowerShell，在任何目录输入 agent_tide 就能启动 agent_in。

.DESCRIPTION
  只改当前用户的设置，不需要管理员，不改执行策略：
    1. 用户环境变量 AGENT_IN_HOME（程序目录）、AGENT_IN_PYTHON（用哪个 Python）
    2. 生成 bin\agent_tide.cmd，并把 bin\ 加进用户 PATH
    3. 如果本机执行策略允许运行脚本，再往 PowerShell 配置文件里加一个同名函数
       （.cmd 被 Ctrl+C 打断过，退出时 cmd 会问「终止批处理操作吗」；函数没有这个问题）
  -Uninstall 全部撤销。重复执行会覆盖上一次的安装。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -Python "D:\Python314\python.exe"
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -Name tide
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
#>
param(
    [string]$Name = "agent_tide",
    [string]$Python = "",
    [switch]$Uninstall,
    [switch]$NoProfile,
    # 下面两个给测试用：Process 只改当前进程；ProfilePath 指定写哪个配置文件
    [ValidateSet("User", "Process")][string]$Scope = "User",
    [string]$ProfilePath = ""
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin"
$Shim = Join-Path $Bin "$Name.cmd"
$BeginMark = "# >>> $Name (agent_in install.ps1) >>>"
$EndMark = "# <<< $Name <<<"

function Say([string]$msg, [string]$color = "Gray") { Write-Host "  $msg" -ForegroundColor $color }

function Get-PathItems {
    $p = [Environment]::GetEnvironmentVariable("Path", $Scope)
    if (-not $p) { return @() }
    return @($p -split ";" | Where-Object { $_ -and $_.Trim() })
}

function Test-SamePath([string]$a, [string]$b) {
    return ($a.TrimEnd("\") -ieq $b.TrimEnd("\"))
}

function Get-ProfileTargets {
    if ($ProfilePath) { return @($ProfilePath) }
    $docs = [Environment]::GetFolderPath("MyDocuments")
    # Windows PowerShell 5.1 与 PowerShell 7 各有一份，全用户共享的 profile.ps1
    return @((Join-Path $docs "WindowsPowerShell\profile.ps1"), (Join-Path $docs "PowerShell\profile.ps1"))
}

function Remove-ProfileBlock([string]$file) {
    if (-not (Test-Path $file)) { return $false }
    $text = [IO.File]::ReadAllText($file)
    $pattern = "(?s)\r?\n?" + [regex]::Escape($BeginMark) + ".*?" + [regex]::Escape($EndMark) + "\r?\n?"
    $new = [regex]::Replace($text, $pattern, "`r`n")
    if ($new -eq $text) { return $false }
    [IO.File]::WriteAllText($file, $new.TrimEnd() + "`r`n", (New-Object Text.UTF8Encoding($true)))
    return $true
}

function Test-ScriptsAllowed {
    try {
        $policy = (Get-ExecutionPolicy).ToString()
    } catch {
        return $false
    }
    return $policy -in @("RemoteSigned", "Unrestricted", "Bypass")
}

# ---------------------------------------------------------------------------
# 撤销
# ---------------------------------------------------------------------------
if ($Uninstall) {
    if (Test-Path $Shim) { Remove-Item $Shim -Force; Say "已删除 $Shim" }
    $items = Get-PathItems
    $kept = @($items | Where-Object { -not (Test-SamePath $_ $Bin) })
    if ($kept.Count -ne $items.Count) {
        [Environment]::SetEnvironmentVariable("Path", ($kept -join ";"), $Scope)
        Say "已从 PATH 移除 $Bin"
    }
    if (Test-Path $Bin) {
        if (-not (Get-ChildItem $Bin -Force | Select-Object -First 1)) { Remove-Item $Bin -Force }
    }
    [Environment]::SetEnvironmentVariable("AGENT_IN_HOME", $null, $Scope)
    [Environment]::SetEnvironmentVariable("AGENT_IN_PYTHON", $null, $Scope)
    foreach ($f in Get-ProfileTargets) {
        if (Remove-ProfileBlock $f) { Say "已从 $f 移除 $Name 函数" }
    }
    Say "已撤销 $Name。新开的 PowerShell 里不再有这个命令。" "Green"
    exit 0
}

# ---------------------------------------------------------------------------
# 1. 找 Python
# ---------------------------------------------------------------------------
function Resolve-Python([string]$exe, [string[]]$pre) {
    try {
        $out = & $exe @pre -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $path = ($out | Select-Object -Last 1).Trim()
            if (Test-Path $path) { return $path }
        }
    } catch { }
    return $null
}

$PyExe = $null
if ($Python) {
    $PyExe = Resolve-Python $Python @()
    if (-not $PyExe) { Say "指定的 Python 不能运行：$Python" "Red"; exit 1 }
} else {
    if (Get-Command py -ErrorAction SilentlyContinue) { $PyExe = Resolve-Python "py" @("-3.14") }
    if (-not $PyExe -and (Get-Command python -ErrorAction SilentlyContinue)) { $PyExe = Resolve-Python "python" @() }
}
if (-not $PyExe) {
    Say "找不到可用的 Python。装好 Python 3.14 后重试，或用 -Python 指定 python.exe 的完整路径。" "Red"
    exit 1
}
$PyVer = (& $PyExe -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
if ($PyVer -ne "3.14") {
    Say "提示：用的是 Python $PyVer。对话、写代码正常；读写 Office 文档需要 3.14（vendor 原生扩展按 3.14 编译）。" "Yellow"
}

# ---------------------------------------------------------------------------
# 2. 环境变量 + bin\agent_tide.cmd + PATH
# ---------------------------------------------------------------------------
[Environment]::SetEnvironmentVariable("AGENT_IN_HOME", $Root, $Scope)
[Environment]::SetEnvironmentVariable("AGENT_IN_PYTHON", $PyExe, $Scope)

New-Item -ItemType Directory -Force -Path $Bin | Out-Null
# 批处理只写 ASCII：路径从注册表 / 环境变量和 %~dp0 取，中文路径不受控制台代码页影响。
# 先读注册表里的用户变量：重跑 install.ps1 换了 Python 后，已经开着的终端不用重开也能用上新值
# （窗口里的 %AGENT_IN_PYTHON% 是启动时继承的旧值）。读不到再用窗口里的值，最后才用 python。
$cmd = @(
    "@echo off",
    "rem $Name - generated by agent_in install.ps1. Re-run install.ps1 to regenerate.",
    "setlocal",
    "set ""AGENT_PY=""",
    "for /f ""skip=2 tokens=2,*"" %%A in ('reg query ""HKCU\Environment"" /v AGENT_IN_PYTHON 2^>nul') do set ""AGENT_PY=%%B""",
    "if not defined AGENT_PY set ""AGENT_PY=%AGENT_IN_PYTHON%""",
    "if not defined AGENT_PY set ""AGENT_PY=python""",
    """%AGENT_PY%"" ""%~dp0..\agent.py"" %*"
) -join "`r`n"
[IO.File]::WriteAllText($Shim, $cmd + "`r`n", (New-Object Text.ASCIIEncoding))

$items = Get-PathItems
if (-not ($items | Where-Object { Test-SamePath $_ $Bin })) {
    [Environment]::SetEnvironmentVariable("Path", (@($items) + $Bin) -join ";", $Scope)
    Say "已把 $Bin 加进用户 PATH"
} else {
    Say "$Bin 已在用户 PATH 里"
}

# ---------------------------------------------------------------------------
# 3. PowerShell 配置文件里的同名函数（执行策略允许时）
# ---------------------------------------------------------------------------
$profileNote = ""
if ($NoProfile) {
    $profileNote = "（按 -NoProfile 跳过了配置文件）"
} elseif (-not $ProfilePath -and -not (Test-ScriptsAllowed)) {
    $profileNote = "（执行策略不允许运行脚本，只用 $Name.cmd；按过 Ctrl+C 后退出时 cmd 可能问「终止批处理操作吗」，按 Y 或 N 都可以）"
} else {
    $block = @(
        $BeginMark,
        # 先读注册表里的用户变量（重跑 install.ps1 后不用重开终端），读不到再用窗口里继承的值
        "function $Name { `$py = [Environment]::GetEnvironmentVariable('AGENT_IN_PYTHON', 'User'); if (-not `$py) { `$py = `$env:AGENT_IN_PYTHON }; `$root = [Environment]::GetEnvironmentVariable('AGENT_IN_HOME', 'User'); if (-not `$root) { `$root = `$env:AGENT_IN_HOME }; & `$py (Join-Path `$root 'agent.py') @args }",
        $EndMark
    ) -join "`r`n"
    foreach ($f in Get-ProfileTargets) {
        $dir = Split-Path -Parent $f
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        [void](Remove-ProfileBlock $f)
        $old = ""
        if (Test-Path $f) { $old = [IO.File]::ReadAllText($f).TrimEnd() }
        $new = if ($old) { $old + "`r`n`r`n" + $block + "`r`n" } else { $block + "`r`n" }
        [IO.File]::WriteAllText($f, $new, (New-Object Text.UTF8Encoding($true)))
        Say "已在 $f 加入 $Name 函数"
    }
}

Write-Host ""
Say "完成。打开一个新的 PowerShell 窗口，在任意目录输入：" "Green"
Say "    $Name" "Cyan"
Say "    $Name -w D:\work\月报" "Cyan"
Say "Python：$PyExe" "DarkGray"
Say "程序目录：$Root" "DarkGray"
if ($profileNote) { Say $profileNote "DarkGray" }
Say "撤销：powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall" "DarkGray"
