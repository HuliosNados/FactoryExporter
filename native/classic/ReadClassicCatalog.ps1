param([Parameter(Mandatory=$true)][string]$OutFile)
$ErrorActionPreference='Stop'
# Explicit action only: enumerate Projects, never Open/Save/Compile or export.
$rows=[System.Collections.Generic.List[object]]::new();$errors=[System.Collections.Generic.List[object]]::new()
$reported=0;$sim=$null;$projects=$null;$complete=$false
try {
    $sim=New-Object -ComObject 'Simatic.Simatic.1'
    try { $sim.UnattendedServerMode=$true } catch {}
    $projects=$sim.Projects;$reported=[int]$projects.Count
    for ($index=1;$index -le $reported;$index++) {
        $project=$null
        try {
            $project=$projects.Item($index)
            $rows.Add([PSCustomObject]@{Index=$index;Name=(''+$project.Name);LogPath=(''+$project.LogPath)})
        } catch { $errors.Add([PSCustomObject]@{index=$index;message=$_.Exception.Message}) }
        finally { if($null -ne $project -and [Runtime.InteropServices.Marshal]::IsComObject($project)){try{[void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($project)}catch{}} }
    }
    $complete=($errors.Count -eq 0 -and $rows.Count -eq $reported)
} catch { $errors.Add([PSCustomObject]@{index=0;message=$_.Exception.Message}) }
$doc=[PSCustomObject]@{schema='factory-classic-com-catalog-v1';projects=$rows.ToArray();reported_count=$reported;complete=$complete;errors=$errors.ToArray();generated_utc=[DateTimeOffset]::UtcNow.ToString('o')}
$parent=Split-Path $OutFile -Parent
if(-not [IO.Path]::IsPathRooted($OutFile) -or -not (Test-Path -LiteralPath $parent -PathType Container)){throw 'CLASSIC_CATALOG_OWNED_OUTPUT_REQUIRED'}
[IO.File]::WriteAllText($OutFile,($doc|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($true))
try{[Console]::Out.Flush();[Console]::Error.Flush()}catch{}
# A read-only STEP7 COM host can hang releasing COM; terminate this owned host only.
[Environment]::Exit($(if($complete){0}else{2}))
