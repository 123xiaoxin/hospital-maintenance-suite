param([Parameter(Mandatory=$true)][string]$CopyPath,
      [Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference = 'Stop'
# Self-authored SELECT-only extraction. Never execute stored queries or macros.
$lab = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../artifacts/honeywell-h2'))
$copy = (Resolve-Path -LiteralPath $CopyPath).Path
$output = [IO.Path]::GetFullPath($OutputPath)
if (-not $copy.StartsWith($lab + [IO.Path]::DirectorySeparatorChar) -or
    -not $output.StartsWith($lab + [IO.Path]::DirectorySeparatorChar) -or
    (Test-Path -LiteralPath $output)) { throw 'Use an isolated H2 copy and a new H2 output file' }
foreach ($candidate in @($copy, (Split-Path -Parent $output))) {
    $part = $candidate
    while ($part) {
        if ((Test-Path -LiteralPath $part) -and ((Get-Item -LiteralPath $part -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Reparse points are not valid analysis paths'
        }
        $next = Split-Path -Parent $part
        if ($next -eq $part) { break }
        $part = $next
    }
}
$before = (Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash
$connection = [System.Data.Odbc.OdbcConnection]::new()
$builder = [System.Data.Odbc.OdbcConnectionStringBuilder]::new()
$builder['Driver'] = 'Microsoft Access Driver (*.mdb, *.accdb)'
$builder['Dbq'] = $copy
$builder['ReadOnly'] = '1'
$connection.ConnectionString = $builder.ConnectionString
$queries = [ordered]@{
    items = 'SELECT [ItemID],[ItemName],[Mask],[ItemDescription],[ParentItemId],[ItemNumber],[TagDeleted] FROM [tblItems]'
    classes = 'SELECT [Mask],[Class],[FriendlyName],[Version] FROM [tblClasses]'
    points = 'SELECT [ParentID],[EXCEL5000PointPointUserAddress],[EXCEL5000PointPointControllerID],[EXCEL5000PointPointExcel5000ItemType],[EXCEL5000PointPointAssociatedDisplayNumber],[EXCEL5000PointPointHistorySlowPV],[EXCEL5000PointPointHistoryFastPV],[EXCEL5000PointPointHIstoryExtendedPV],[EXCEL5000PointPointTrendParameter],[EXCEL5000PointPointTrendNumber],[EXCEL5000PointPointAlarmPriority1],[EXCEL5000PointPointControlLevel],[EXCEL5000PointPointDiscovered],[EXCEL5000PointPointBACnetEnable],[EXCEL5000PointPointBACnetType] FROM [tbl00000]'
    controllers = 'SELECT [ParentID],[EXCEL5000PointControllerControllerID],[EXCEL5000PointControllerCbusNumber],[EXCEL5000PointControllerPointServerAlias],[EXCEL5000PointControllerRemoteBus],[EXCEL5000PointControllerRemoteController],[EXCEL5000PointControllerAssociatedDisplayNumber] FROM [tbl00002]'
}
$result = [ordered]@{schema_version=1;method='INSTALLED_ACCESS_ODBC_READONLY_SELECT_ALLOWLIST';queries=$queries;tables=[ordered]@{};sha256_before=$before;network_access=$false;stored_queries_executed=$false}
try {
    $connection.Open()
    $result['driver'] = $connection.Driver
    $result['server_version'] = $connection.ServerVersion
    foreach ($entry in $queries.GetEnumerator()) {
        $command=$connection.CreateCommand(); $command.CommandText=$entry.Value; $command.CommandTimeout=20
        $reader=$command.ExecuteReader(); $rows=[Collections.Generic.List[object]]::new()
        try {
            while ($reader.Read()) {
                if ($rows.Count -ge 10000) { throw 'Row budget exceeded' }
                $row=[ordered]@{}
                for ($i=0; $i -lt $reader.FieldCount; $i++) {
                    $row[$reader.GetName($i)] = $(if ($reader.IsDBNull($i)) {$null} else {$reader.GetValue($i)})
                }
                $rows.Add($row)
            }
        } finally { $reader.Close(); $command.Dispose() }
        $result.tables[$entry.Key] = @($rows.ToArray())
    }
} finally { $connection.Close(); $connection.Dispose() }
$result['sha256_after'] = (Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash
if ($before -ne $result.sha256_after) { throw 'Analysis copy changed; do not accept extraction' }
$result | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $output -Encoding utf8
[ordered]@{driver=$result.driver;counts=@($result.tables.GetEnumerator() | ForEach-Object {[ordered]@{table=$_.Key;rows=$_.Value.Count}});copy_unchanged=$true} | ConvertTo-Json -Depth 5
