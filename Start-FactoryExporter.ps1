<#
.SYNOPSIS
    Portable launcher for Factory Exporter Desktop from a Git source checkout.
.DESCRIPTION
    Resolves only paths relative to this repository root (no hardcoded machine
    or user paths). Supports optional virtual-environment creation via -SetupVenv
    and custom workspace selection via -Workspace.
#>
[CmdletBinding()]
param(
    [string]$Workspace = '',
    [string]$Python = '',
    [switch]$SetupVenv,
    [switch]$Queue
)

$ErrorActionPreference = 'Stop'

$RepoRoot = $PSScriptRoot
$AppScript = Join-Path $RepoRoot 'desktop\app.py'
$Requirements = Join-Path $RepoRoot 'desktop\requirements.txt'
$VenvDir = Join-Path $RepoRoot '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'

if (-not (Test-Path -LiteralPath $AppScript -PathType Leaf)) {
    throw "Entry point not found: $AppScript"
}

function Find-BasePython {
    $pyLauncher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($null -ne $pyLauncher) {
        return @($pyLauncher.Source, '-3')
    }
    $pyCmd = Get-Command 'python.exe' -ErrorAction SilentlyContinue
    if ($null -ne $pyCmd) {
        return @($pyCmd.Source)
    }
    return $null
}

$PythonExe = ''

if (-not [string]::IsNullOrWhiteSpace($Python)) {
    $candidate = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Python.Trim().Trim('"'))
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "Specified Python interpreter not found: $candidate"
    }
    $PythonExe = $candidate
} elseif (Test-Path -LiteralPath $VenvPython -PathType Leaf) {
    $PythonExe = $VenvPython
} elseif ($SetupVenv) {
    $base = Find-BasePython
    if ($null -eq $base) {
        throw 'Python 3.12+ not found on PATH. Install Python 3 or pass -Python explicitly.'
    }
    Write-Host "Creating virtual environment in $VenvDir ..."
    $baseExe = $base[0]
    $basePrefix = if ($base.Count -gt 1) { @($base[1..($base.Count - 1)]) } else { @() }
    & $baseExe @($basePrefix + @('-m', 'venv', $VenvDir))
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        throw "Failed to create virtual environment at $VenvDir (exit code $LASTEXITCODE)."
    }
    Write-Host "Installing dependencies from $Requirements ..."
    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        throw "pip upgrade failed (exit code $LASTEXITCODE)."
    }
    & $VenvPython -m pip install -r $Requirements
    if ($LASTEXITCODE -ne 0) {
        throw "Dependency installation failed (exit code $LASTEXITCODE)."
    }
    $PythonExe = $VenvPython
} else {
    $base = Find-BasePython
    if ($null -ne $base) {
        $baseExe = $base[0]
        $basePrefix = if ($base.Count -gt 1) { @($base[1..($base.Count - 1)]) } else { @() }
        $checkOut = & $baseExe @($basePrefix + @('-c', 'import PySide6, psutil, pypdfium2, sys; print(sys.executable)')) 2>$null
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace(($checkOut | Select-Object -Last 1))) {
            $PythonExe = ($checkOut | Select-Object -Last 1).Trim()
        }
    }
    if ([string]::IsNullOrWhiteSpace($PythonExe)) {
        Write-Error (
            "Virtual environment '$VenvDir' was not found and system Python is missing required packages (PySide6, psutil, pypdfium2).`n" +
            "Run '.\Start-FactoryExporter.ps1 -SetupVenv' to create .venv and install dependencies from desktop\requirements.txt, " +
            "or pass '-Python <path-to-python.exe>' explicitly."
        )
        exit 1
    }
}

$env:PYTHONDONTWRITEBYTECODE = '1'
$AppArgs = @('-B', $AppScript)
if (-not [string]::IsNullOrWhiteSpace($Workspace)) {
    $resolvedWorkspace = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Workspace.Trim().Trim('"'))
    $AppArgs += @('--workspace', $resolvedWorkspace)
}
if ($Queue) {
    $AppArgs += '--queue'
}

& $PythonExe @AppArgs
exit $LASTEXITCODE
