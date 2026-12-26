<#
.SYNOPSIS
    32-bit (x86) smoke probe for Siemens STARTER COM automation (Simotion.Application).
.DESCRIPTION
    Must run under 32-bit SysWOW64 WindowsPowerShell because U7WSCOAX.DLL is a
    32-bit InprocServer32 COM server. Never opens any user project; only creates
    and releases Simotion.Application to verify COM health and read version info.
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ResultPath
)

$ErrorActionPreference = 'Stop'

function Write-JsonAtomic {
    param([string]$Path, [object]$Object)
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $tmp = "$Path.tmp.$PID"
    $json = $Object | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText($tmp, $json, [System.Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

$app = $null
$result = [ordered]@{
    ok           = $false
    progid       = 'Simotion.Application'
    arch         = $(if ([Environment]::Is64BitProcess) { 'x64' } else { 'x86' })
    version      = ''
    install_path = ''
    projects_count = $null
    error        = $null
}

try {
    if ([Environment]::Is64BitProcess) {
        throw 'STARTER_X86_REQUIRED: TestStarterEnvironment.ps1 must run in 32-bit SysWOW64 PowerShell.'
    }
    $app = New-Object -ComObject 'Simotion.Application'
    try {
        $inst = $app.Installation
        if ($null -ne $inst) {
            try { $result.version = [string]$inst.Version } catch {}
            try { $result.install_path = [string]$inst.InstallationPath } catch {}
        }
    } catch {}
    try {
        $projects = $app.Projects
        if ($null -ne $projects) {
            $result.projects_count = [int]$projects.Count
        }
    } catch {}
    $result.ok = $true
}
catch {
    $result.ok = $false
    $result.error = $_.Exception.Message
}
finally {
    if ($null -ne $app) {
        try { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($app) } catch {}
        $app = $null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
    [GC]::Collect()
    Write-JsonAtomic -Path $ResultPath -Object $result
}

if (-not $result.ok) {
    exit 1
}
exit 0
