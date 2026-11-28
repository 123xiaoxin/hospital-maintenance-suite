param([int]$Port = 8767, [string]$Database = '', [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not $Database) { $Database = Join-Path $projectRoot 'data\ecm.sqlite3' }
$serviceUrl = "http://127.0.0.1:$Port"
$ready = $false
try {
    $health = Invoke-RestMethod -Uri "$serviceUrl/api/v1/health" -TimeoutSec 2
    if ($health.application -ne 'equipment-condition-manager') { throw '该端口不是 ECM 服务' }
    $ready = $true
} catch {
    if ($_.Exception.Message -eq '该端口不是 ECM 服务') { throw }
}
if (-not $ready) {
    $pythonPath = (Get-Command python).Source
    $arguments = @('-m', 'ecm.server', '--port', "$Port", '--db', "`"$Database`"")
    $serviceProcess = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 250
        try {
            $health = Invoke-RestMethod -Uri "$serviceUrl/api/v1/health" -TimeoutSec 1
            if ($health.application -eq 'equipment-condition-manager') { $ready = $true; break }
        } catch {}
        if ($serviceProcess.HasExited) { throw 'ECM 启动失败，请检查 data\ecm.log' }
    }
    if (-not $ready) { throw 'ECM 启动超时，请检查 data\ecm.log' }
}
Write-Output "ECM 已就绪：$serviceUrl"
if (-not $NoBrowser) { Start-Process $serviceUrl }
