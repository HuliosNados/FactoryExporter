# Pure offline resume predicate. No Siemens/COM dependency.
function Test-Step7UnchangedDone {
    param($Previous,[string]$Fingerprint,[bool]$Force=$false)
    if ($Force -or $null -eq $Previous -or [string]::IsNullOrWhiteSpace($Fingerprint)) { return $false }
    return (('' + $Previous.LastStatus) -match '^DONE' -and ('' + $Previous.Fingerprint) -eq $Fingerprint)
}
