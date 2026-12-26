param()
$ErrorActionPreference = 'Stop'

Write-Host ''
Write-Host 'TIA Openness unattended preflight' -ForegroundColor Cyan
Write-Host 'If Siemens shows an Openness access prompt, choose YES TO ALL, then accept UAC.' -ForegroundColor Yellow
Write-Host 'That creates a persistent Siemens Openness firewall allow-list entry for PowerShell.' -ForegroundColor Yellow
Write-Host ''

$roots = @(
    'C:\Program Files\Siemens\Automation',
    'C:\Program Files (x86)\Siemens\Automation'
)
$cands = @()
foreach ($root in $roots) {
    if (-not (Test-Path -LiteralPath $root)) { continue }
    Get-ChildItem -LiteralPath $root -Directory -Filter 'Portal V*' -ErrorAction SilentlyContinue | ForEach-Object {
        $portal = $_
        $pub = Join-Path $portal.FullName 'PublicAPI'
        if (-not (Test-Path -LiteralPath $pub)) { return }
        Get-ChildItem -LiteralPath $pub -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            $dll = Join-Path $_.FullName 'Siemens.Engineering.dll'
            if (Test-Path -LiteralPath $dll) {
                $cands += [PSCustomObject]@{Portal=$portal.Name;Api=$_.Name;Path=$_.FullName;Dll=$dll}
            }
        }
    }
}

# Keep exact hosted API versions only, avoiding V14/V15 compatibility DLLs under newer portals.
$cands = @($cands | Where-Object {
    $pv = $_.Portal -replace '^Portal V','' -replace '_','.'
    $av = $_.Api -replace '^V',''
    ($pv -eq $av) -or ($pv -eq '15.1' -and $av -eq '15.1')
} | Sort-Object Portal,Api -Unique)

if ($cands.Count -eq 0) {
    Write-Host 'No exact TIA PublicAPI installations found.' -ForegroundColor Red
    exit 2
}

$probe = Join-Path $env:TEMP 'Factory_OpennessTrust_Probe.ps1'
@'
param([string]$ApiPath,[string]$Dll,[string]$Label)
$ErrorActionPreference='Stop'
$resolverCode = @"
using System;
using System.IO;
using System.Reflection;
public static class FactoryTrustResolver {
    public static string ApiPath;
    public static Assembly Resolve(object s, ResolveEventArgs e) {
        try {
            string p = Path.Combine(ApiPath, new AssemblyName(e.Name).Name + ".dll");
            if (File.Exists(p)) return Assembly.LoadFrom(p);
        } catch {}
        return null;
    }
    public static void Install(string p) {
        ApiPath=p;
        AppDomain.CurrentDomain.AssemblyResolve += Resolve;
    }
}
"@
try { Add-Type -TypeDefinition $resolverCode -Language CSharp -ErrorAction Stop } catch {}
[FactoryTrustResolver]::Install($ApiPath)
$asm=[Reflection.Assembly]::LoadFrom($Dll)
$t=$asm.GetType('Siemens.Engineering.TiaPortal',$true)
$m=$asm.GetType('Siemens.Engineering.TiaPortalMode',$true)
$mode=[Enum]::Parse($m,'WithoutUserInterface',$true)
$ctor=$t.GetConstructor([Type[]]@($m))
Write-Host ("Opening " + $Label + " Openness connection...") -ForegroundColor Cyan
$portal=$null
try {
    $portal=$ctor.Invoke([object[]]@($mode))
    $p=$t.GetProperty('Projects').GetValue($portal,$null)
    Write-Host ("OK: " + $Label) -ForegroundColor Green
} finally {
    if ($null -ne $portal) {
        try { $portal.Dispose() } catch {}
    }
}
'@ | Set-Content -LiteralPath $probe -Encoding UTF8

$ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$results = [System.Collections.Generic.List[object]]::new()
foreach ($c in $cands) {
    Write-Host ('--- ' + $c.Portal + ' / ' + $c.Api + ' ---') -ForegroundColor White
    $a = @('-NoProfile','-ExecutionPolicy','Bypass','-File',$probe,'-ApiPath',$c.Path,'-Dll',$c.Dll,'-Label',($c.Portal + '/' + $c.Api))
    & $ps @a
    $rc = $LASTEXITCODE
    if ($rc -ne 0) {
        Write-Host ('FAILED preflight: ' + $c.Portal + ' exit=' + $rc) -ForegroundColor Red
    }
    $results.Add([PSCustomObject]@{Portal=$c.Portal;Api=$c.Api;Path=$c.Path;ExitCode=$rc;OK=($rc -eq 0)})
}
$markerDir = Join-Path $env:LOCALAPPDATA 'FactoryExporter'
New-Item -ItemType Directory -Force -Path $markerDir | Out-Null
$marker = Join-Path $markerDir 'openness_preflight.json'
[PSCustomObject]@{Generated=(Get-Date).ToString('o');Computer=$env:COMPUTERNAME;User=$env:USERNAME;Results=$results} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $marker -Encoding UTF8
Write-Host ('Preflight marker: ' + $marker) -ForegroundColor DarkGray
Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue
Write-Host ''
Write-Host 'Preflight finished. If every Siemens prompt was answered YES TO ALL, unattended TIA runs should no longer stop for Openness confirmation.' -ForegroundColor Green
Write-Host 'Press any key to close.'
$null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
