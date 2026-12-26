# Factory Exporter workspace helpers (Windows PowerShell 5.1 compatible)
Set-StrictMode -Version 2.0

function Resolve-FactoryExporterWorkspaceRoot {
    param(
        [string]$WorkspaceRoot = '',
        [string]$ExporterHome = ''
    )

    if (-not [string]::IsNullOrWhiteSpace($WorkspaceRoot)) {
        return [IO.Path]::GetFullPath(($WorkspaceRoot.Trim().Trim('"')))
    }

    if (-not [string]::IsNullOrWhiteSpace($env:FACTORY_EXPORTER_WORKSPACE)) {
        return [IO.Path]::GetFullPath(($env:FACTORY_EXPORTER_WORKSPACE.Trim().Trim('"')))
    }

    if (-not [string]::IsNullOrWhiteSpace($ExporterHome)) {
        $eh = [IO.Path]::GetFullPath(($ExporterHome.Trim().Trim('"')))
        $parent = Split-Path -Parent $eh
        if (-not [string]::IsNullOrWhiteSpace($parent)) {
            $leaf = Split-Path -Leaf $parent
            if ($leaf -ieq 'Exporter_Folder') { return $parent }
        }
    }

    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        return [IO.Path]::GetFullPath((Join-Path $env:USERPROFILE 'Desktop\Exporter_Folder'))
    }

    throw 'WorkspaceRoot could not be resolved. Pass -WorkspaceRoot explicitly.'
}

function Resolve-FactoryProjectsRoot {
    param(
        [string]$ProjectsRoot = '',
        [Parameter(Mandatory=$true)][string]$WorkspaceRoot
    )

    if (-not [string]::IsNullOrWhiteSpace($ProjectsRoot)) {
        $p = [IO.Path]::GetFullPath(($ProjectsRoot.Trim().Trim('"')))
        if (-not (Test-Path -LiteralPath $p -PathType Container)) { throw "ProjectsRoot not found: $p" }
        return $p
    }

    # If an engineering projects folder exists inside the workspace, prefer it.
    $inside = Join-Path $WorkspaceRoot 'projects'
    if (Test-Path -LiteralPath $inside -PathType Container) { return [IO.Path]::GetFullPath($inside) }

    throw ("ProjectsRoot not found. Checked: '{0}'. Pass -ProjectsRoot explicitly." -f $inside)
}

function Initialize-FactoryExporterWorkspaceLayout {
    param([Parameter(Mandatory=$true)][string]$WorkspaceRoot)
    $dirs = @(
        $WorkspaceRoot,
        (Join-Path $WorkspaceRoot 'state'),
        (Join-Path $WorkspaceRoot 'state\physical_identity'),
        (Join-Path $WorkspaceRoot 'work'),
        (Join-Path $WorkspaceRoot 'work\KT3'),
        (Join-Path $WorkspaceRoot 'logs'),
        (Join-Path $WorkspaceRoot 'archives')
    )
    foreach ($d in $dirs) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
}
