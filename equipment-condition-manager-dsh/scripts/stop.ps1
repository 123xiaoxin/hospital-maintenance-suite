param([int]$Port = 8767)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
python -m ecm.cli stop --url "http://127.0.0.1:$Port"
if ($LASTEXITCODE -ne 0) { throw 'ECM 安全停止失败' }
