
param(
    [string]$StateCsv = ".\state.csv",
    [string]$OutDir = ".\reports"
)

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$rows = @()
if (Test-Path $StateCsv) {
    $rows = Import-Csv $StateCsv
}

function Get-StateStatus($row) {
    if ($null -ne $row.PSObject.Properties['LastStatus'] -and -not [string]::IsNullOrWhiteSpace(('' + $row.LastStatus))) { return '' + $row.LastStatus }
    return '' + $row.Status
}
$doneLike = @($rows | Where-Object { (Get-StateStatus $_) -match 'DONE|COVERED' }).Count
$partial = @($rows | Where-Object { (Get-StateStatus $_) -match 'PARTIAL' }).Count
$todoFailed = @($rows | Where-Object { (Get-StateStatus $_) -match 'TODO|FAILED|TIMEOUT' }).Count

$summary = @(
    "FACTORY COVERAGE REPORT"
    "Generated: $(Get-Date)"
    ""
    "DATABASE TOTAL"
    "============="
    "Rows: $($rows.Count)"
    "DONE-like: $doneLike"
    "PARTIAL: $partial"
    "TODO/FAILED: $todoFailed"
    ""
    "THIS REPORT IS GENERATED FROM STATE.CSV"
)

$summary | Set-Content (Join-Path $OutDir "COVERAGE_SUMMARY.txt") -Encoding UTF8
