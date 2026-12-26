param(
    [string]$ExporterHome = '',
    [string]$WorkspaceRoot = '',
    [string]$OutputRoot = '',
    [string]$AssetFilter = '',
    [switch]$DryRun,
    [switch]$RequireAllBound
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($ExporterHome)) {
    $ExporterHome = Split-Path -Parent $PSScriptRoot
}
$ExporterHome = [IO.Path]::GetFullPath($ExporterHome.Trim().Trim('"'))
. (Join-Path $PSScriptRoot 'WorkspaceCommon.ps1')
$WorkspaceRoot = Resolve-FactoryExporterWorkspaceRoot -WorkspaceRoot $WorkspaceRoot -ExporterHome $ExporterHome
Initialize-FactoryExporterWorkspaceLayout -WorkspaceRoot $WorkspaceRoot

function Find-Python3 {
    try {
        $cmd = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($null -ne $cmd) { return [PSCustomObject]@{ Exe = $cmd.Source; Prefix = @('-3') } }
    } catch {}
    try {
        $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($null -ne $cmd) { return [PSCustomObject]@{ Exe = $cmd.Source; Prefix = @() } }
    } catch {}
    try {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($null -ne $cmd) { return [PSCustomObject]@{ Exe = $cmd.Source; Prefix = @() } }
    } catch {}
    return $null
}

function Resolve-FactoryExportForMachinePacks {
    param([string]$Requested,[string]$Workspace,[string]$Exporter)
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        return [IO.Path]::GetFullPath($Requested.Trim().Trim('"'))
    }
    $candidates = [System.Collections.Generic.List[string]]::new()
    [void]$candidates.Add((Join-Path $Workspace 'FactoryExport'))
    try {
        $projects = Resolve-FactoryProjectsRoot -WorkspaceRoot $Workspace
        [void]$candidates.Add((Join-Path $projects 'FactoryExport'))
    } catch {}
    foreach ($candidate in $candidates) {
        if ((Test-Path -LiteralPath (Join-Path $candidate 'state.csv') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $candidate 'assets') -PathType Container)) {
            return [IO.Path]::GetFullPath($candidate)
        }
    }
    throw ('FactoryExport not found. Put it under Exporter_Folder\FactoryExport or keep it under the engineering ProjectsRoot\FactoryExport, or pass -OutputRoot. Checked: ' + ($candidates -join '; '))
}

function Ensure-PhysicalIdentityState {
    param([string]$Workspace,[string]$Exporter)
    $target = Join-Path $Workspace 'state\physical_identity\current'
    $registry = Join-Path $target 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
    $bindings = Join-Path $target 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    if ((Test-Path -LiteralPath $registry -PathType Leaf) -and (Test-Path -LiteralPath $bindings -PathType Leaf)) {
        return [PSCustomObject]@{Root=$target;Registry=$registry;Bindings=$bindings}
    }
    $prior = Join-Path $Workspace 'state\physical_identity\authoritative_092'
    $priorRegistry = Join-Path $prior 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
    $priorBindings = Join-Path $prior 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    if ((Test-Path -LiteralPath $priorRegistry -PathType Leaf) -and (Test-Path -LiteralPath $priorBindings -PathType Leaf)) {
        $seedRegistry = $priorRegistry
        $seedBindings = $priorBindings
    } else {
        $seed = Join-Path $Exporter 'accepted_baselines\physical_identity_092'
        $seedRegistry = Join-Path $seed 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
        $seedBindings = Join-Path $seed 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    }
    if (-not (Test-Path -LiteralPath $seedRegistry -PathType Leaf) -or -not (Test-Path -LiteralPath $seedBindings -PathType Leaf)) {
        throw 'Authoritative physical identity state is missing and package seed is unavailable.'
    }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Copy-Item -LiteralPath $seedRegistry -Destination $registry -Force
    Copy-Item -LiteralPath $seedBindings -Destination $bindings -Force
    return [PSCustomObject]@{Root=$target;Registry=$registry;Bindings=$bindings}
}

$OutputRoot = Resolve-FactoryExportForMachinePacks -Requested $OutputRoot -Workspace $WorkspaceRoot -Exporter $ExporterHome
if (-not (Test-Path -LiteralPath (Join-Path $OutputRoot 'state.csv') -PathType Leaf)) { throw "state.csv not found: $OutputRoot" }
if (-not (Test-Path -LiteralPath (Join-Path $OutputRoot 'assets') -PathType Container)) { throw "assets not found: $OutputRoot" }

$identity = Ensure-PhysicalIdentityState -Workspace $WorkspaceRoot -Exporter $ExporterHome
$canonical = Join-Path $ExporterHome 'config\asset_canonical_metadata.csv'
$python = Find-Python3
if ($null -eq $python) { throw 'Python 3 not found. Machine Pack builder requires Python 3.9+.' }

$builder = Join-Path $ExporterHome 'tools\python\BuildMachinePacks.py'
$aliases = Join-Path $ExporterHome 'config\asset_aliases.csv'
if (-not (Test-Path -LiteralPath $builder)) { throw "Builder not found: $builder" }

$boundaryDir = Join-Path $WorkspaceRoot 'work\KT3\boundary_094'
New-Item -ItemType Directory -Force -Path $boundaryDir | Out-Null
$boundaryReport = Join-Path $boundaryDir 'LAST_MACHINE_PACK_BOUNDARY.json'

Write-Host '==============================================================='
Write-Host 'MACHINE PACK BUILD - OFFLINE ONLY / PHYSICAL ASSET HARD BOUNDARY'
Write-Host ('Workspace:     ' + $WorkspaceRoot)
Write-Host ('FactoryExport: ' + $OutputRoot)
Write-Host ('Registry:      ' + $identity.Registry)
Write-Host ('Bindings:      ' + $identity.Bindings)
Write-Host 'Ownership rule: ACTIVE asset_uuid + REVIEWED/PROVEN ProjectKey binding only.'
Write-Host 'Legacy AssetId / names / folders NEVER determine Machine Pack membership.'
Write-Host 'No STEP7/TIA/WinCC process is started by this command.'
Write-Host '==============================================================='

$builderArgs = @($python.Prefix) + @(
    $builder,
    '--factory-export', $OutputRoot,
    '--physical-registry', $identity.Registry,
    '--physical-bindings', $identity.Bindings,
    '--boundary-report', $boundaryReport
)
if (Test-Path -LiteralPath $canonical) { $builderArgs += @('--canonical-metadata', $canonical) }
if (Test-Path -LiteralPath $aliases) { $builderArgs += @('--aliases', $aliases) }
if (-not [string]::IsNullOrWhiteSpace($AssetFilter)) { $builderArgs += @('--asset', $AssetFilter) }
if ($RequireAllBound) { $builderArgs += '--require-all-bound' }
if ($DryRun) { $builderArgs += '--dry-run' }
& $python.Exe @builderArgs
if ($LASTEXITCODE -ne 0) { throw "BuildMachinePacks failed, ExitCode=$LASTEXITCODE. Boundary report: $boundaryReport" }

if ($DryRun) { Write-Host ('DRY RUN complete. Boundary report: ' + $boundaryReport) -ForegroundColor Green }
else { Write-Host ('DONE: ' + (Join-Path $OutputRoot 'machine_packs')) -ForegroundColor Green }
