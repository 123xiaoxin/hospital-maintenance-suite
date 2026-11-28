$ErrorActionPreference = 'Stop'
try {
 $python = (Get-Command python.exe -ErrorAction Stop).Source
 $pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
 if (!(Test-Path -LiteralPath $pythonw)) { $pythonw = $python }
 $script = Join-Path $PSScriptRoot 'launch_workbench.py'
 Start-Process -FilePath $pythonw -ArgumentList @(('"' + $script + '"')) -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
} catch {
 Write-Host $_.Exception.Message
 exit 1
}
