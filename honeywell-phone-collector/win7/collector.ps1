param(
    [string]$OutputRoot = '',
    [string]$InputPath = ''
)

$ErrorActionPreference = 'Stop'

function Assert-LocalPath([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full.StartsWith('\\')) { throw 'Network paths are not supported.' }
    $root = [System.IO.Path]::GetPathRoot($full)
    $drive = New-Object System.IO.DriveInfo($root)
    if ($drive.DriveType -eq [System.IO.DriveType]::Network) { throw 'Network drives are not supported.' }
    return $full
}

function New-SessionDirectory([string]$Root) {
    $full = Assert-LocalPath $Root
    [System.IO.Directory]::CreateDirectory($full) | Out-Null
    $directory = Join-Path $full ('session-' + [Guid]::NewGuid().ToString('N'))
    [System.IO.Directory]::CreateDirectory($directory) | Out-Null
    return $directory
}

function Get-StreamSha256($Stream) {
    $Stream.Position = 0
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($Stream))).Replace('-', '') }
    finally { $sha.Dispose() }
}

try {
    if ([string]::IsNullOrEmpty($OutputRoot)) { $OutputRoot = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'output' }
    if ([string]::IsNullOrEmpty($InputPath)) { $InputPath = Read-Host 'Enter full path of an existing LOCAL file (or leave empty to cancel)' }
    $InputPath = $InputPath.Trim().Trim('"')
    if ([string]::IsNullOrEmpty($InputPath)) { throw 'No input file selected.' }
    $sourcePath = Assert-LocalPath $InputPath
    $source = Get-Item -LiteralPath $sourcePath -ErrorAction Stop
    if ($source.PSIsContainer) { throw 'Choose one file, not a directory.' }
    $session = New-SessionDirectory $OutputRoot
    $destination = Join-Path $session $source.Name
    $temporary = $destination + '.partial'
    # Prevent ordinary writers from changing the source while it is checked and copied.
    # If a writer already has it open, opening here fails rather than claiming a valid copy.
    $input = [System.IO.File]::Open($source.FullName, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try {
        $before = Get-StreamSha256 $input
        $input.Position = 0
        $output = [System.IO.File]::Open($temporary, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        try {
            $buffer = New-Object byte[] 65536
            while (($count = $input.Read($buffer, 0, $buffer.Length)) -gt 0) { $output.Write($buffer, 0, $count) }
            $output.Flush()
            $copyHash = Get-StreamSha256 $output
            $after = Get-StreamSha256 $input
            if ($before -ne $after -or $before -ne $copyHash) { throw 'Integrity verification failed; partial copy must not be used.' }
        } finally { $output.Dispose() }
    } finally { $input.Dispose() }
    $manifestName = 'COPY_SHA256.txt'
    if ($source.Name -ieq $manifestName) { $manifestName = '_COPY_SHA256.txt' }
    $manifest = Join-Path $session $manifestName
    $manifestPartial = $manifest + '.partial'
    $manifestStream = [System.IO.File]::Open($manifestPartial, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {
        $manifestWriter = New-Object System.IO.StreamWriter($manifestStream, [System.Text.Encoding]::UTF8)
        try {
            $manifestWriter.WriteLine('File: ' + $source.Name)
            $manifestWriter.WriteLine('SHA-256: ' + $copyHash)
            $manifestWriter.WriteLine('Source before and after copy and copied bytes matched.')
            $manifestWriter.WriteLine('This does not establish source authenticity or real-time validity.')
        } finally { $manifestWriter.Dispose() }
    } finally { $manifestStream.Dispose() }
    [System.IO.File]::Move($manifestPartial, $manifest)
    [System.IO.File]::Move($temporary, $destination)
    Write-Host ('Copied to: ' + $destination)
    Write-Host ('SHA-256: ' + $copyHash)
    Write-Host 'Only already-completed local files should be copied. Check file integrity after transfer.'
    exit 0
} catch {
    Write-Host ('ERROR: ' + $_.Exception.Message)
    exit 1
}
