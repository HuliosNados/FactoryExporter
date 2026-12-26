param(
    [Parameter(Mandatory=$true)][string]$OutCsv
)

$ErrorActionPreference = 'Stop'

function TryGet($obj,[string]$prop,$default) {
    try { return $obj.$prop } catch { return $default }
}

$rows = [System.Collections.Generic.List[object]]::new()
$sim = $null
$projects = $null
try {
    $sim = New-Object -ComObject 'Simatic.Simatic.1'
    try { $sim.UnattendedServerMode = $true } catch {}
    $projects = $sim.Projects
    for ($i=1; $i -le $projects.Count; $i++) {
        $p = $null
        try {
            $p = $projects.Item($i)
            $rows.Add([PSCustomObject]@{
                Index=$i
                Name=('' + (TryGet $p 'Name' ''))
                LogPath=('' + (TryGet $p 'LogPath' ''))
            })
        } catch {}
        finally {
            if ($null -ne $p -and [Runtime.InteropServices.Marshal]::IsComObject($p)) {
                try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($p) } catch {}
            }
        }
    }
    $dir = Split-Path -Parent $OutCsv
    if (-not [string]::IsNullOrWhiteSpace($dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $rows.ToArray() | Export-Csv -NoTypeInformation -Encoding UTF8 -LiteralPath $OutCsv
    Write-Host ('STEP7 inventory complete: ' + $rows.Count + ' project(s).')
    try { [Console]::Out.Flush() } catch {}
    # STEP7 V5.x COM finalization can hang PowerShell after useful work is complete.
    # A hard host exit is safe here: inventory is read-only and the CSV is already flushed.
    [Environment]::Exit(0)
}
catch {
    Write-Error ('STEP7 inventory failed: ' + $_.Exception.Message)
    try { [Console]::Error.Flush() } catch {}
    [Environment]::Exit(2)
}
