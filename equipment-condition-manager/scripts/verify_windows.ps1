param([int]$Port = 18767)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$verificationRoot = Join-Path $projectRoot ('.test-temp\windows-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $verificationRoot -Force | Out-Null
$testDatabase = Join-Path $verificationRoot 'ecm.sqlite3'
$startScript = Join-Path $PSScriptRoot 'start.ps1'
$stopScript = Join-Path $PSScriptRoot 'stop.ps1'
$healthScript = Join-Path $PSScriptRoot 'health.ps1'
& $startScript -Port $Port -Database $testDatabase -NoBrowser
& $healthScript -Port $Port
& $stopScript -Port $Port
Start-Sleep -Milliseconds 700
$stopped = $false
try { Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 1 | Out-Null } catch { $stopped = $true }
if (-not $stopped) { throw '停止后服务仍可访问' }
& $startScript -Port $Port -Database $testDatabase -NoBrowser
$health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
$collector = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/collector/status" -TimeoutSec 3
if ($collector.running) { throw '首次启动不应自动采集' }
& $stopScript -Port $Port
@{ ok = $true; start = $true; health = $true; stop = $stopped; restart = $health.ok; collector_default_stopped = (-not $collector.running); test_database = $testDatabase } | ConvertTo-Json
