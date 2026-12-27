# Re-register the Codebase Memory scheduled tasks with the bridge scripts that
# live next to this file, reusing the executable, port, working directory,
# watched projects and watch mode recorded in the existing tasks.
#
# Run this after the DSH plugin (or a git clone) has been updated to a newer
# version: it points the tasks at the new scripts and restarts them.
[CmdletBinding()]
param(
    [string]$TaskName = 'Codebase Memory MCP HTTP Bridge',
    [string]$WatchTaskName = 'Codebase Memory MCP Watch Holder',
    [string]$Python = '',
    [ValidateRange(0, 65535)]
    [int]$Port = 0,
    [string[]]$WatchProjects = @(),
    [ValidateSet('full', 'moderate', 'fast')]
    [string]$WatchMode = ''
)

$ErrorActionPreference = 'Stop'

function Get-TaskArguments {
    param($Task)
    if (-not $Task) { return '' }
    $action = @($Task.Actions) | Select-Object -First 1
    if (-not $action) { return '' }
    return [string]$action.Arguments
}

function Get-OptionValue {
    param([string]$Arguments, [string]$Name)
    if (-not $Arguments) { return $null }
    $quoted = [regex]::Match($Arguments, '(?:^|\s)--' + [regex]::Escape($Name) + '\s+"([^"]+)"')
    if ($quoted.Success) { return $quoted.Groups[1].Value }
    $bare = [regex]::Match($Arguments, '(?:^|\s)--' + [regex]::Escape($Name) + '\s+(\S+)')
    if ($bare.Success) { return $bare.Groups[1].Value }
    return $null
}

function Get-OptionValues {
    param([string]$Arguments, [string]$Name)
    if (-not $Arguments) { return @() }
    $pattern = '(?:^|\s)--' + [regex]::Escape($Name) + '\s+"([^"]+)"'
    return @([regex]::Matches($Arguments, $pattern) | ForEach-Object { $_.Groups[1].Value })
}

$bridgeTask = @(Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) | Where-Object { $_.TaskPath -eq '\' } | Select-Object -First 1
$watchTask = @(Get-ScheduledTask -TaskName $WatchTaskName -ErrorAction SilentlyContinue) | Where-Object { $_.TaskPath -eq '\' } | Select-Object -First 1

if (-not $bridgeTask -and -not $watchTask) {
    throw "未找到已有任务 $TaskName / $WatchTaskName。请先按 README 用 install-windows-task.ps1 安装。"
}

$bridgeArguments = Get-TaskArguments -Task $bridgeTask
$watchArguments = Get-TaskArguments -Task $watchTask

$executable = Get-OptionValue -Arguments $bridgeArguments -Name 'executable'
if (-not $executable) { $executable = Get-OptionValue -Arguments $watchArguments -Name 'executable' }
if (-not $executable) {
    throw "现有任务参数中没有 --executable。请改用 install-windows-task.ps1 显式传入 -Executable 等完整参数。"
}

if ($Port -eq 0) {
    $portText = Get-OptionValue -Arguments $bridgeArguments -Name 'port'
    if ($portText) { $Port = [int]$portText }
}

$workingDirectory = Get-OptionValue -Arguments $bridgeArguments -Name 'working-directory'
if (-not $workingDirectory) { $workingDirectory = Split-Path -Parent $PSScriptRoot }

$mode = $WatchMode
if (-not $mode) { $mode = Get-OptionValue -Arguments $watchArguments -Name 'mode' }
if (-not $mode) { $mode = 'full' }

$projects = @($WatchProjects)
if ($projects.Count -eq 0) { $projects = @(Get-OptionValues -Arguments $watchArguments -Name 'project') }

if (-not $Python) {
    $sourceTask = if ($bridgeTask) { $bridgeTask } else { $watchTask }
    $pythonWindow = [string](@($sourceTask.Actions) | Select-Object -First 1).Execute
    if ($pythonWindow) {
        $candidate = Join-Path (Split-Path -Parent $pythonWindow) 'python.exe'
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { $Python = $candidate }
    }
    if (-not $Python) { $Python = 'python.exe' }
}

$installer = Join-Path $PSScriptRoot 'install-windows-task.ps1'
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw "未找到 $installer" }
if ($projects.Count -gt 0 -and -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'cbm_watch_holder.py') -PathType Leaf)) {
    throw "未找到 $(Join-Path $PSScriptRoot 'cbm_watch_holder.py')"
}

$installArgs = @{
    Executable = $executable
    Python = $Python
    WorkingDirectory = $workingDirectory
    TaskName = $TaskName
    WatchTaskName = $WatchTaskName
}
if ($Port -gt 0) { $installArgs.Port = $Port }
if ($projects.Count -gt 0) {
    $installArgs.WatchProjects = $projects
    $installArgs.WatchMode = $mode
}

Write-Output ("使用 {0} 下的脚本更新计划任务：{1} 个项目，模式 {2}" -f $PSScriptRoot, $projects.Count, $mode)
& $installer @installArgs
