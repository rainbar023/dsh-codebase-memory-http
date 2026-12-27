[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$Python = 'python.exe',
    [string]$WorkingDirectory = (Split-Path -Parent $PSScriptRoot),
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [string]$TaskName = 'Codebase Memory MCP HTTP Bridge',
    [string[]]$WatchProjects = @(),
    [string]$WatchTaskName = 'Codebase Memory MCP Watch Holder',
    [ValidateSet('full', 'moderate', 'fast')]
    [string]$WatchMode = 'full'
)

$ErrorActionPreference = 'Stop'

function Resolve-WatchProjects {
    param([string[]]$Items)
    $resolved = New-Object System.Collections.Generic.List[string]
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $candidates = @()
    foreach ($item in $Items) {
        if (-not $item) { continue }
        if (Test-Path -LiteralPath $item) { $candidates += $item; continue }
        # -File passes an array as one comma-separated string; accept both forms.
        $candidates += @($item -split '[,;]' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    foreach ($candidate in $candidates) {
        $path = (Resolve-Path -LiteralPath $candidate).Path
        if (-not (Test-Path -LiteralPath $path -PathType Container)) {
            throw "WatchProjects 里的路径不是目录：$candidate"
        }
        if ($path -match '^[A-Za-z]:\\?$') { $path = $path.Substring(0, 2) + '/' }
        if ($seen.Add($path)) { $resolved.Add($path) }
    }
    return $resolved.ToArray()
}

function Quote-Argument {
    param([string]$Value)
    return '"' + ($Value -replace '"', '\"') + '"'
}

$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$pythonPath = (Get-Command $Python -ErrorAction Stop).Source
$pythonWindowless = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonWindowless -PathType Leaf)) {
    throw "未找到 pythonw.exe，请使用 -Python 指定完整 Python 安装中的 python.exe。"
}
$resolvedWorkingDirectory = (Resolve-Path -LiteralPath $WorkingDirectory).Path
if (-not (Test-Path -LiteralPath $resolvedWorkingDirectory -PathType Container)) {
    throw "WorkingDirectory 必须是存在的工作区目录。"
}
$userName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

# 1. Multi-project auto-watch holder (optional): one long-lived MCP session per project root.
$watchProjectPaths = @(Resolve-WatchProjects -Items $WatchProjects)
if ($watchProjectPaths.Count -gt 0) {
    $holderPath = Join-Path $PSScriptRoot 'cbm_watch_holder.py'
    $watchArguments = '-u {0} --executable {1} --mode {2}' -f (Quote-Argument $holderPath), (Quote-Argument $resolvedExecutable), $WatchMode
    foreach ($project in $watchProjectPaths) {
        $watchArguments += ' --project ' + (Quote-Argument $project)
    }
    $watchAction = New-ScheduledTaskAction -Execute $pythonWindowless -Argument $watchArguments -WorkingDirectory $PSScriptRoot
    $watchSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $existingWatchTask = Get-ScheduledTask | Where-Object { $_.TaskName -eq $WatchTaskName -and $_.TaskPath -eq '\' }
    if ($existingWatchTask) {
        if ($existingWatchTask.State -eq 'Running') { Stop-ScheduledTask -TaskName $WatchTaskName -ErrorAction SilentlyContinue }
        Set-ScheduledTask -TaskName $WatchTaskName -Action $watchAction -Settings $watchSettings | Out-Null
    } else {
        $watchTrigger = New-ScheduledTaskTrigger -AtLogOn -User $userName
        $watchPrincipal = New-ScheduledTaskPrincipal -UserId $userName -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $WatchTaskName -Action $watchAction -Trigger $watchTrigger -Principal $watchPrincipal -Settings $watchSettings | Out-Null
    }
    Start-ScheduledTask -TaskName $WatchTaskName
    Write-Output ("已启动多仓库监听任务 {0}（{1} 个项目）：{2}" -f $WatchTaskName, $watchProjectPaths.Count, ($watchProjectPaths -join '; '))
} else {
    Write-Output "未传入 -WatchProjects，本次只安装 HTTP 转接服务；需要多仓库自动更新时带上仓库根目录重新执行。"
}

# 2. HTTP bridge: a single MCP stdio child bound to one working directory.
$bridgePath = Join-Path $PSScriptRoot 'cbm_http_bridge.py'
$arguments = '-u "{0}" --executable "{1}" --host 127.0.0.1 --port {2} --working-directory "{3}"' -f $bridgePath, $resolvedExecutable, $Port, $resolvedWorkingDirectory
$action = New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory $resolvedWorkingDirectory
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
$existingTask = Get-ScheduledTask | Where-Object { $_.TaskName -eq $TaskName -and $_.TaskPath -eq '\' }
if ($existingTask) {
    if ($existingTask.State -eq 'Running') { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }
    Set-ScheduledTask -TaskName $TaskName -Action $action -Settings $settings | Out-Null
} else {
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userName
    $principal = New-ScheduledTaskPrincipal -UserId $userName -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
}
Start-ScheduledTask -TaskName $TaskName
Write-Output "已启动无窗口转接服务，地址 http://127.0.0.1:$Port/mcp。请检查 /health 并在 DSH 中调用 cbm_projects。"
