# Readiness proof is written only by the full Windows package validator.
function Get-Step7ReadinessHashes([string]$ExporterHome) {
    $hashes=@{}
    foreach($file in @(Get-ChildItem -LiteralPath $ExporterHome -Recurse -File)) {
        $relative=$file.FullName.Substring($ExporterHome.TrimEnd('\').Length).TrimStart('\').Replace('\','/')
        if ($relative -like 'history/*') { continue }
        if ($file.Extension -in @('.ps1','.py') -or $relative -like 'config/*.json') {
            $hashes[$relative]=(Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    return $hashes
}
function Assert-Step7OfflineReadiness([string]$ExporterHome) {
    $proof=Join-Path $ExporterHome 'validation\WINDOWS_SELF_TEST.json'
    if (-not (Test-Path -LiteralPath $proof)) { throw 'FATAL_RUN_START_SELF_TEST_FIRST: handoff requires Windows PowerShell 5.1 validation before Siemens.' }
    $result=Get-Content -LiteralPath $proof -Raw | ConvertFrom-Json
    if ($result.Completed -ne $true -or $result.Errors -ne 0 -or $result.Warnings -ne 0 -or $result.Runtime -ne 'WindowsPowerShell5.1') {
        throw 'FATAL_WINDOWS_SELF_TEST_NOT_CLEAN'
    }
    $actual=Get-Step7ReadinessHashes $ExporterHome
    if (@($result.InputHashes.PSObject.Properties).Count -ne $actual.Count) { throw 'FATAL_WINDOWS_SELF_TEST_STALE' }
    foreach($key in $actual.Keys) {
        if ((''+$result.InputHashes.$key) -cne $actual[$key]) {throw ('FATAL_WINDOWS_SELF_TEST_STALE: '+$key)}
    }
}
