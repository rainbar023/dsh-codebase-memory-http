[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$Python = 'python.exe',
    [string]$WorkingDirectory = (Split-Path -Parent $PSScriptRoot),
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [string]$TaskName = 'Codebase Memory MCP HTTP Bridge'
)

$ErrorActionPreference = 'Stop'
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
$bridgePath = Join-Path $PSScriptRoot 'cbm_http_bridge.py'
$arguments = '-u "{0}" --executable "{1}" --host 127.0.0.1 --port {2} --working-directory "{3}"' -f $bridgePath, $resolvedExecutable, $Port, $resolvedWorkingDirectory
$action = New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory $resolvedWorkingDirectory
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
$existingTask = Get-ScheduledTask | Where-Object { $_.TaskName -eq $TaskName -and $_.TaskPath -eq '\' }
if ($existingTask) {
    Set-ScheduledTask -TaskName $TaskName -Action $action -Settings $settings | Out-Null
    Stop-ScheduledTask -TaskName $TaskName
} else {
    $userName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userName
    $principal = New-ScheduledTaskPrincipal -UserId $userName -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
}
Start-ScheduledTask -TaskName $TaskName
Write-Output "已启动无窗口转接服务，地址 http://127.0.0.1:$Port/mcp。请检查 /health 并在 DSH 中调用 cbm_projects。"
