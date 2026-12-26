"""Telemetry overlay over the installed Classic scripts, with code provenance."""
import hashlib
from pathlib import Path
from .files import digest,read_json,within

PACKAGE=Path(__file__).resolve().parents[1]
ENGINE=PACKAGE/'dependencies/KT3'
SUPPORT=PACKAGE/'native/classic'


def verify_engine():
    """Require readable engine resources and report their current hashes.

    The historical manifest supplies the resource inventory, not an admission
    lock on code bytes. Edits and Git newline conversion do not revoke readiness.
    Missing files and paths escaping the installed engine still fail normally.
    """
    names=read_json(SUPPORT/'ENGINE_PINS.json')['files']
    return {name:digest(within(ENGINE,name)) for name in names}


def replace_once(source,old,new):
    if source.count(old)!=1:raise ValueError('CLASSIC_OVERLAY_ANCHOR_CHANGED')
    return source.replace(old,new,1)


def build_overlay(source=None):
    """Instrument current code; exact overlay anchors still enforce compatibility."""
    verify_engine();path=ENGINE/'scripts/ExportStep7Fast.ps1'
    source=path.read_text(encoding='utf-8-sig') if source is None else source
    helper=(SUPPORT/'Progress.ps1').read_text(encoding='utf-8-sig')
    source=replace_once(source,'$ErrorActionPreference = "Stop"','$ErrorActionPreference = "Stop"\n$script:DesktopCopyWaitSeconds=35\n'+helper)
    source=replace_once(source,'    Write-Host $s','    Write-Host $s\n    Update-ClassicLog $s')
    start=source.index('function Resolve-Step7Project($sim,');end=source.index('$ProjectPath = FullPath $ProjectPath',start)
    source=source[:start]+'''function Resolve-Step7Project($sim,[string]$projectPath,[string]$projectName,[bool]$logCandidates=$false) {
    $expected=Normalize-Step7Path $projectPath
    $parent=Normalize-Step7Path (Split-Path $projectPath -Parent)
    $deadline=[DateTime]::UtcNow.AddSeconds([int]$script:DesktopCopyWaitSeconds)
    do {
        $r=Resolve-Step7ProjectCommon $sim $projectPath $projectName $logCandidates
        $actual=Normalize-Step7Path (''+$r.Match.LogPath)
        if ($null -ne $r.Match -and ($actual -ceq $expected -or $actual -ceq $parent)) {return $r.Match}
        if ([DateTime]::UtcNow -ge $deadline) {break}
        Start-Sleep -Milliseconds 300
    } while ($true)
    Write-Step7RunJsonAtomic ([PSCustomObject]@{Code='CLASSIC_EXACT_COPY_PATH_REQUIRED';Expected=$expected;Actual=$actual}) (Join-Path $OutDir 'DESKTOP_COPY_BLOCKER.json')
    return $null
}

'''+source[end:]
    source=replace_once(source,'Get-Step7HierarchyInventory -Project $project','Get-Step7HierarchyInventory -Project $project -IdentityVersion 4')
    source=replace_once(source,'Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName','Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName -IdentityVersion 4')
    source=replace_once(source,"$sourceLayoutMode = 'CONTROLLER_AWARE_V3'","$sourceLayoutMode = 'CONTROLLER_AWARE_V4'")
    anchor='            KnowHowProtection=$kh;File=$singleFile;Message=$msg\n        }'
    source=replace_once(source,anchor,anchor+'\n        Publish-ClassicProgress')
    source=replace_once(source,'            $sym.Export($symTmp)',r'''            $symScratch = Join-Path ([IO.Path]::GetTempPath()) ('s7sym_' + [Guid]::NewGuid().ToString('N').Substring(0,12) + '.asc')
            Remove-Item -LiteralPath $symScratch -Force -ErrorAction SilentlyContinue
            try {
                $sym.Export($symScratch)
                if ((Test-Path -LiteralPath $symScratch) -and ((Get-Item -LiteralPath $symScratch).Length -gt 0)) {
                    Move-Item -LiteralPath $symScratch -Destination $symTmp -Force
                }
            } finally {
                Remove-Item -LiteralPath $symScratch -Force -ErrorAction SilentlyContinue
            }''')
    source=replace_once(source,'        $blocks.GenerateSource($bulkTmp, 0)',
        '        $script:DesktopBulkActive=$true\n        Publish-ClassicProgress -Force\n        try { $blocks.GenerateSource($bulkTmp, 0) } finally { $script:DesktopBulkActive=$false }')
    source=replace_once(source,'AddLog "[3/7] Enumerating programs; exporting one aggregate source per program ..."',
        'AddLog "[3/7] Enumerating programs; exporting one aggregate source per program ..."\nPublish-ClassicProgress')
    return source


def normalize_progress(doc,run_id):
    if doc.get('RunId')!=run_id:raise ValueError('CLASSIC_PROGRESS_RUN_MISMATCH')
    from .progress import number
    phase=doc.get('Phase','CLASSIC_CONNECTING')
    if phase not in ('CLASSIC_CONNECTING','CLASSIC_RESOLVING','CLASSIC_INVENTORY','CLASSIC_EXPORTING','CLASSIC_VERIFYING','CLASSIC_SUMMARY','CLASSIC_INDEXING'):raise ValueError('CLASSIC_PROGRESS_PHASE')
    done=number(doc.get('ProgramsDone'));total=number(doc.get('ProgramsTotal'))
    if total is not None and (total==0 or done is None or done>total):total=None
    return {'phase':phase,'processed':done,'total':total,'progress_unit':'программ STEP7',
        'blocks_processed':number(doc.get('BlocksProcessed')),'exported':number(doc.get('BlocksExported')),
        'protected':number(doc.get('BlocksProtected')),'remaining':number(doc.get('BlocksMissing')),
        'current_program':str(doc.get('Program',''))[:512],'current_object':str(doc.get('Block',''))[:128],
        'worker_progress_utc':doc.get('UpdatedUtc')}
