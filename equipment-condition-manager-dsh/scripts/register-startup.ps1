param([switch]$Remove, [switch]$Apply)
$ErrorActionPreference = 'Stop'
$taskName = 'ECM-Local-ReadOnly'
$startScript = Join-Path $PSScriptRoot 'start.ps1'
if (-not $Apply) {
    Write-Output '可选：添加 -Apply 注册当前用户登录时启动；加 -Remove -Apply 取消。此配置只启动 ECM 服务，设备采集仍需人工启用。'
    exit 0
}
if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    exit 0
}
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$startScript`" -NoBrowser"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Description 'ECM 本机只读工况 API；采集默认关闭' | Out-Null
