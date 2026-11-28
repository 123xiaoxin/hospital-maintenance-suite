param([int]$Port = 8767)
$ErrorActionPreference = 'Stop'
$health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
if ($health.application -ne 'equipment-condition-manager' -or -not $health.ok) { throw 'ECM 健康检查失败' }
$health | ConvertTo-Json
