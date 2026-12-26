param([string]$ExporterHome='')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')
if([string]::IsNullOrWhiteSpace($ExporterHome)){$ExporterHome=Split-Path -Parent $PSScriptRoot}
Write-Host "ValidatePackage RAW ExporterHome: [$ExporterHome]"
$ExporterHome = ($ExporterHome | ForEach-Object { $_.ToString() }).Trim()
$ExporterHome = $ExporterHome.Trim('"')
if (-not (Test-Path -LiteralPath $ExporterHome)) {
    throw "ExporterHome does not exist: [$ExporterHome]"
}
$ExporterHome=[IO.Path]::GetFullPath($ExporterHome)
Remove-Item -LiteralPath (Join-Path $ExporterHome 'validation\WINDOWS_SELF_TEST.json') -Force -ErrorAction SilentlyContinue
$required=@(
 'tools\python\IdentitySnapshot.py','tools\python\ValidateIdentitySnapshot.py','tools\python\LegacyMigration.py','tools\python\MigrationProof.py','tools\python\PrepareTargetedRecovery.py','tools\python\layer_evidence.py','tools\python\ConsumerBenchmark.py',
 'scripts\RunSelfTest.ps1','scripts\WorkspaceCommon.ps1','scripts\RunPhysicalAssetRegistryDryRun.ps1','scripts\BuildPhysicalAssetReviewPack.ps1','scripts\ApplyPhysicalAssetReview.ps1','tools\python\PhysicalAssetRegistry.py','tools\python\PhysicalAssetReview.py','tests\test_physical_asset_registry.py','tests\test_physical_asset_review.py','config\physical_assets.csv','config\project_asset_bindings.csv','schemas\PHYSICAL_ASSET_REGISTRY.csv','schemas\PROJECT_ASSET_BINDINGS.csv','schemas\PHYSICAL_ASSET_REVIEW_QUEUE.csv','schemas\PHYSICAL_ASSET_REVIEW_DECISIONS.csv','tools\python\PhysicalAssetContinuity.py','tests\test_physical_asset_continuity.py','tools\python\PhysicalAssetBoundary.py','tests\test_physical_asset_boundary.py','scripts\ValidateMachinePackPhysicalBoundary.ps1','tools\python\QueryIsolationAudit.py','tests\test_query_isolation.py','scripts\ValidateMachinePackQueryIsolation.ps1','scripts\ApplyCanonicalAssetMetadata.ps1','scripts\BuildPhysicalAssetContinuitySnapshot.ps1','scripts\ReconcilePhysicalAssetContinuity.ps1','scripts\InitializePhysicalAssetContinuity.ps1','config\asset_canonical_metadata.csv','schemas\PHYSICAL_ASSET_CANONICAL_METADATA.csv','schemas\PROJECT_CONTINUITY_SNAPSHOT.csv','schemas\PROJECT_CONTINUITY_REVIEW.csv','schemas\PROJECT_CONTINUITY_DECISIONS.csv','scripts\Step7Readiness.ps1','scripts\FreezeStep7IdentityBaseline.ps1','tools\python\Step7Baseline.py','tests\test_step7_baseline.py','scripts\ValidateIdentityOnly.ps1','scripts\RunStep7TargetedRecovery.ps1','scripts\Step7IdentityOnly.ps1','scripts\ExportStep7IdentityOnly.ps1','scripts\RunStep7IdentityOnly.ps1','scripts\GetStep7BulkProjectCatalog.ps1','scripts\RunBulkStep7IdentityAudit.ps1','tools\python\BulkIdentityAudit.py','tests\test_bulk_identity_audit.py',
 'scripts\Step7RunSafety.ps1','scripts\ValidateRunSafety.ps1','tools\python\Step7RunSafety.py','tests\test_run_safety.py','tests\run_safety_fixtures.py',
 'scripts\\NightlyRoot.ps1','scripts\\DiscoverFactory.ps1','scripts\\ExportStep7Fast.ps1','scripts\\Step7ComCommon.ps1','scripts\\ExportStep7BatchWorker.ps1','scripts\\ExportStep7RecoveryController.ps1','scripts\\ExportTiaAuto.ps1','scripts\\Step7Incremental.ps1',
 'scripts\Step7Resume.ps1','scripts\ValidateControllerIdentity.ps1','tools\python\RecoveryPreflight.py','tools\python\pack_core.py','tools\python\machine_model.py','tools\python\plc_evidence.py','scripts\BuildStep7Inventory.ps1','scripts\BuildStorageCatalog.ps1','scripts\AnalyzeStorage.ps1','scripts\BuildHandoff.ps1','scripts\BuildMachinePacks.ps1',
 'diagnostics\STEP7_Project_Diagnostic\diagnose.py','diagnostics\STEP7_Project_Diagnostic\Collect_STEP7_Probe.ps1',
 'diagnostics\STEP7_Project_Diagnostic\test_diagnostic.py','diagnostics\STEP7_Project_Diagnostic\README_RU.md',
 'config\exporter.config.json','config\adapter_revisions.json','config\version.json','handoff_templates\00_READ_FIRST.md','MACHINE_PACK_ARCHITECTURE.md','tools\python\BuildMachinePacks.py','tools\python\EnrichMachinePacks.py','tools\python\QueryMachinePack.py','tools\python\ValidateMachinePackChassis.py','tools\cmd\START_BUILD_MACHINE_PACKS.cmd','START_NIGHTLY.cmd','START_MENU.cmd','START_SELF_TEST.cmd','START_KT3_3B_CONTINUITY.cmd','START_KT3_4_BOUNDARY.cmd','START_KT3_5_QUERY_ISOLATION.cmd','WORKSPACE_LAYOUT.txt'
)
$errors=[System.Collections.Generic.List[string]]::new();$warnings=[System.Collections.Generic.List[string]]::new()
foreach($r in $required){$p=Join-Path $ExporterHome $r;if(-not(Test-Path -LiteralPath $p)){$errors.Add('Missing: '+$r)}}
foreach($j in @('config\\exporter.config.json','config\\adapter_revisions.json','config\\version.json')){
 $p=Join-Path $ExporterHome $j;if(Test-Path -LiteralPath $p){try{$null=Get-Content -LiteralPath $p -Raw|ConvertFrom-Json}catch{$errors.Add('Invalid JSON '+$j+': '+$_.Exception.Message)}}
}
foreach($p in @(Get-ChildItem -LiteralPath $ExporterHome -Recurse -Filter '*.ps1' -File -ErrorAction SilentlyContinue)){
 try{$b=[IO.File]::ReadAllBytes($p.FullName);if($b.Length -lt 3 -or $b[0]-ne 0xEF -or $b[1]-ne 0xBB -or $b[2]-ne 0xBF){$warnings.Add('PS1 has no UTF-8 BOM: '+$p.Name)}}catch{}
 try {
  $tokens=$null;$parseErrors=$null
  $tree=[System.Management.Automation.Language.Parser]::ParseFile($p.FullName,[ref]$tokens,[ref]$parseErrors)
  foreach($badPid in @(Get-Step7AutomaticPidWrites $tree)){$errors.Add('Automatic PID write/parameter '+$p.Name+' line '+$badPid.Extent.StartLineNumber)}
  foreach($pe in @($parseErrors)){$errors.Add('PowerShell parse error '+$p.Name+' line '+$pe.Extent.StartLineNumber+': '+$pe.Message)}
 } catch {$errors.Add('PowerShell parser failed '+$p.Name+': '+$_.Exception.Message)}
}
foreach($p in @(Get-ChildItem -LiteralPath $ExporterHome -Recurse -Filter '*.cmd' -File -ErrorAction SilentlyContinue)){
 try{$b=[IO.File]::ReadAllBytes($p.FullName);if($b.Length -ge 3 -and $b[0]-eq 0xEF -and $b[1]-eq 0xBB -and $b[2]-eq 0xBF){$errors.Add('CMD must not have UTF-8 BOM: '+$p.FullName)}}catch{}
}
try {
 $allowedRootCmd=@('START_MENU.cmd','START_NIGHTLY.cmd','START_MAINTENANCE.cmd','START_SCAN_ONLY.cmd','START_SELF_TEST.cmd','START_KT3_3B_CONTINUITY.cmd','START_KT3_4_BOUNDARY.cmd','START_KT3_5_QUERY_ISOLATION.cmd')
 $rootCmd=@(Get-ChildItem -LiteralPath $ExporterHome -Filter '*.cmd' -File -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
 foreach($n in $rootCmd){if($allowedRootCmd -notcontains $n){$errors.Add('Unexpected/obsolete root CMD: '+$n)}}
 foreach($n in $allowedRootCmd){if($rootCmd -notcontains $n){$errors.Add('Missing root CMD: '+$n)}}
 if(@($rootCmd | Where-Object {$_ -match '^START_MACHINE_'}).Count -gt 0){$errors.Add('Machine field-test CMD must not live in package root')}
} catch {$warnings.Add('Could not validate root CMD cleanup: '+$_.Exception.Message)}
# Regression guard for the STEP7 batch-probe bug seen on Windows PowerShell 5.1.
# ConvertFrom-Json can preserve a top-level JSON array as one pipeline object; explicit foreach must enumerate it.
try {
 $sampleParsed='[{"ProjectKey":"a","Path":"C:\\A one\\a.s7p"},{"ProjectKey":"b","Path":"C:\\B two\\b.s7p"}]' | ConvertFrom-Json
 $sampleTargets=[System.Collections.Generic.List[object]]::new()
 foreach($sampleTarget in $sampleParsed){[void]$sampleTargets.Add($sampleTarget)}
 if($sampleTargets.Count -ne 2 -or $sampleTargets[0].ProjectKey -ne 'a' -or $sampleTargets[1].ProjectKey -ne 'b'){
  $errors.Add('STEP7 diagnostic batch target enumeration regression')
 }
} catch {$errors.Add('STEP7 diagnostic batch target self-test failed: '+$_.Exception.Message)}
# v0.6.7.2 regressions: semantic STEP7 ContentId must be independent of physical
# generation path/timestamps, must change when Siemens aggregate source changes, and
# derived signatures must remain content-based.
$tmpRoot=$null
try {
 $inc=Join-Path $ExporterHome 'scripts\Step7Incremental.ps1'
 . $inc
 $tmpRoot=Join-Path ([IO.Path]::GetTempPath()) ('FactoryExporter_inc_'+[Guid]::NewGuid().ToString('N'))
 $a=Join-Path $tmpRoot 'generation_a';$b=Join-Path $tmpRoot 'generation_b'
 foreach($root in @($a,$b)){
  $src=Join-Path $root 'source\Program_1';New-Item -ItemType Directory -Force -Path $src | Out-Null
  [IO.File]::WriteAllText((Join-Path $src 'ALL_BLOCKS.awl'),'FUNCTION_BLOCK FB 1',[Text.Encoding]::Unicode)
  [IO.File]::WriteAllText((Join-Path $src 'SYMBOL_TABLE.asc'),'SYM                     FB 1       FB',[Text.Encoding]::Unicode)
  @([PSCustomObject]@{Project='P';Program='Program_1';Block='FB1';Language='STL';Size='10';KnowHowProtection='False';IsEncrypted='False';Comment='x'}) |
    Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $root 'BLOCK_METADATA.csv')
 }
 $c1=Get-Step7ExportContentSignature -OutDir $a
 $c2=Get-Step7ExportContentSignature -OutDir $b
 if([string]::IsNullOrWhiteSpace($c1) -or $c1 -ne $c2){$errors.Add('STEP7 semantic ContentId depends on generation path or is empty')}
 [IO.File]::SetLastWriteTimeUtc((Join-Path $b 'source\Program_1\ALL_BLOCKS.awl'),[DateTime]::UtcNow.AddMinutes(1))
 $c2t=Get-Step7ExportContentSignature -OutDir $b
 if($c2t -ne $c1){$errors.Add('STEP7 semantic ContentId changed on timestamp-only modification')}
 [IO.File]::WriteAllText((Join-Path $b 'source\Program_1\ALL_BLOCKS.awl'),'FUNCTION_BLOCK FB 2',[Text.Encoding]::Unicode)
 $c3=Get-Step7ExportContentSignature -OutDir $b
 if($c3 -eq $c1){$errors.Add('STEP7 semantic ContentId did not change after aggregate source modification')}
 $d1=Get-Step7DerivedSourceSignature -ExportRoot (Join-Path $a 'source')
 [IO.File]::SetLastWriteTimeUtc((Join-Path $a 'source\Program_1\ALL_BLOCKS.awl'),[DateTime]::UtcNow.AddMinutes(2))
 $d2=Get-Step7DerivedSourceSignature -ExportRoot (Join-Path $a 'source')
 if($d1 -ne $d2){$errors.Add('STEP7 derived signature changed on timestamp-only modification')}
} catch {$errors.Add('STEP7 semantic incremental self-test failed: '+$_.Exception.Message)}
finally {if($tmpRoot -and (Test-Path -LiteralPath $tmpRoot)){Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue}}

# Static guards for the field bugs fixed in v0.6.7.2.
try {
 $step7Text=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7Fast.ps1') -Raw
 $rootText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\NightlyRoot.ps1') -Raw
 $derivedText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\BuildDerivedIndexes.ps1') -Raw
 if($step7Text -notmatch 'STEP7_EXPORT_COMPLETE\.json'){$errors.Add('STEP7 completion marker writer missing')}
 if($rootText -notmatch 'Wait-Step7ProcessWithCompletionMarker'){$errors.Add('STEP7 completion marker supervisor missing')}
 if($step7Text -notmatch 'BULK CACHE HIT'){$errors.Add('STEP7 unchanged aggregate split-skip guard missing')}
 if($step7Text -notmatch 'STEP7_RECOVERY_QUEUE\.json'){$errors.Add('STEP7 phase-1 recovery queue writer missing')}
 if($step7Text -match 'Invoke-Step7BatchFallback -Items'){$errors.Add('STEP7 phase 1 must not launch recovery workers in-process')}
 $workerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7BatchWorker.ps1') -Raw
 if($workerText -notmatch 'CURRENT_BLOCK\.json'){$errors.Add('STEP7 recovery worker CURRENT_BLOCK progress marker missing')}
 if($workerText -notmatch 'Invoke-Step7BlockGenerateSource'){$errors.Add('STEP7 recovery worker shared individual GenerateSource call missing')}
 $controllerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7RecoveryController.ps1') -Raw
 if($controllerText -match 'MACHINE_A_PROBE|MACHINE_B_PROBE'){$errors.Add('Production recovery controller contains asset-specific probe hardcodes')}
 if($controllerText -notmatch 'Get-GenericProbeCandidates'){$errors.Add('Generic project-agnostic STEP7 capability probe selector missing')}
# Generic probe candidate bound is exercised in the production Python and PowerShell behavior suites.
 if($controllerText -notmatch 'BlockTimeoutSeconds'){$errors.Add('STEP7 recovery progress watchdog missing')}
 if($controllerText -notmatch 'StartupTimeoutSeconds'){$errors.Add('STEP7 recovery startup grace watchdog missing')}
 if($controllerText -notmatch 'Read-WorkerStage'){$errors.Add('STEP7 recovery worker stage diagnostics missing')}
 if($workerText -notmatch 'WORKER_STAGE\.json'){$errors.Add('STEP7 recovery worker stage marker missing')}
 if($workerText -notmatch 'BLOCK_MAP_SUMMARY\.json'){$errors.Add('STEP7 recovery block-map diagnostics missing')}
 if($workerText -notmatch 'Resolve-Step7BlocksContainer'){$errors.Add('STEP7 recovery shared Blocks resolver missing')}
 if($rootText -notmatch 'STEP7 phase 1 complete. Starting isolated recovery phase 2'){$errors.Add('NightlyRoot phase-2 supervisor missing')}
 if($step7Text -match 'Defensive flush on malformed source'){$errors.Add('STEP7 splitter still persists malformed unterminated aggregate fragments')}
 if($derivedText -notmatch 'RelativeSourcePath'){$errors.Add('Derived indexes do not normalize SourceFile to relative paths')}
 if($derivedText -match '(?m)^\s*exit(?:\s|$)'){$errors.Add('BuildDerivedIndexes must return to caller; nested exit would bypass STEP7 completion marker')}
} catch {$errors.Add('STEP7 pre-v0.6.9 regression guard failed: '+$_.Exception.Message)}


# v0.6.9 shared STEP7 COM core regression guards.
try {
 $commonText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\Step7ComCommon.ps1') -Raw
 $step7Text=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7Fast.ps1') -Raw
 $workerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7BatchWorker.ps1') -Raw
 $controllerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7RecoveryController.ps1') -Raw
 if($commonText -notmatch 'Resolve-Step7BlocksContainer'){$errors.Add('Shared STEP7 Blocks resolver missing')}
 if($commonText -notmatch 'Resolve-Step7ProjectCommon'){$errors.Add('Shared STEP7 project resolver missing')}
 if($commonText -notmatch 'Invoke-Step7BlockGenerateSource'){$errors.Add('Shared STEP7 individual GenerateSource helper missing')}
 if($commonText -notmatch 'Get-Step7BlockSourceValidation'){$errors.Add('Shared STEP7 source validator missing')}
 if($step7Text -notmatch 'Step7ComCommon\.ps1'){$errors.Add('Phase 1 does not load shared STEP7 COM core')}
 if($workerText -notmatch 'Step7ComCommon\.ps1'){$errors.Add('Recovery worker does not load shared STEP7 COM core')}
 if($workerText -match 'function\s+FindBlocksContainer'){$errors.Add('Recovery worker reintroduced duplicate Blocks navigation')}
 if($workerText -match 'function\s+ResolveProject'){$errors.Add('Recovery worker reintroduced duplicate project navigation')}
 if($workerText -notmatch 'ExpectedBlockCount'){$errors.Add('Recovery worker metadata block-count validation missing')}
 if($workerText -notmatch 'RequiredBlock'){$errors.Add('Recovery worker required-block validation missing')}
 if($workerText -notmatch 'BLOCK_CONTAINER\.json'){$errors.Add('Recovery BLOCK_CONTAINER diagnostics missing')}
 if($workerText -notmatch 'BLOCK_MAP_SUMMARY\.json'){$errors.Add('Recovery BLOCK_MAP_SUMMARY diagnostics missing')}
 if($controllerText -notmatch 'ProbeOnly'){$errors.Add('Probe-only recovery mode missing')}
 if($controllerText -notmatch "Mass recovery STOPPED"){$errors.Add('Strict capability gate missing')}
 if($controllerText -notmatch 'ProjectTimeoutSeconds'){$errors.Add('Project-stage watchdog missing')}
 if($controllerText -notmatch 'BlockTimeoutSeconds'){$errors.Add('Per-block watchdog missing')}
 if($controllerText -notmatch 'ShutdownTimeoutSeconds'){$errors.Add('Shutdown watchdog missing')}

 if($rootText -notmatch 'STEP7_FAST_R13_STABLE_CLASSIFIED'){$errors.Add('NightlyRoot does not advertise STEP7 stable classified adapter revision')}
 if($rootText -match 'IdleTimeoutSeconds'){$errors.Add('NightlyRoot still passes removed IdleTimeoutSeconds to v0.6.9 recovery controller')}
 if($rootText -notmatch 'ProjectTimeoutSeconds 180 -BlockTimeoutSeconds 60 -ShutdownTimeoutSeconds 10'){$errors.Add('NightlyRoot phase-2 stage-specific watchdog arguments are not wired')}
 if($step7Text -match 'function\s+FindBlocksContainer'){$errors.Add('Phase 1 reintroduced a duplicate Blocks-container resolver')}
 if($step7Text -notmatch '\$blockResolution\.BlockMap'){$errors.Add('Phase 1 is not consuming the shared Blocks map')}
 if($controllerText -notmatch 'FreshProbeValid'){$errors.Add('Capability probe is not freshness-proven independently from canonical cache')}
 if($controllerText -notmatch 'ResultGraceSeconds'){$errors.Add('Post-result worker progress watchdog missing')}
 $progressNeedle = "current=' + `$Program"
 if($controllerText.IndexOf($progressNeedle,[System.StringComparison]::Ordinal) -lt 0){$errors.Add('Recovery controller does not surface live current-block progress')}
 # Explicit probe behavior is exercised by ValidateRunSafety.ps1 and test_run_safety.py.
 if($controllerText -notmatch 'MANUAL_REQUIRED_TRUNCATED_SOURCE'){$errors.Add('STEP7 deterministic truncated-source manual classification missing')}
 if($controllerText -notmatch 'MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE'){$errors.Add('STEP7 SCL manual-required classification missing')}
 if($controllerText -notmatch 'DONE_STEP7_CLASSIFIED'){$errors.Add('STEP7 classified-complete final status missing')}
 if($controllerText -notmatch 'STEP7_CLASSIFICATION_SUMMARY\.json'){$errors.Add('STEP7 classification summary sidecar missing')}
 if($controllerText -notmatch 'STEP7_PROTECTED\.csv'){$errors.Add('STEP7 protected report missing')}
 if($controllerText -notmatch 'STEP7_MANUAL_REQUIRED\.csv'){$errors.Add('STEP7 manual-required report missing')}
 if($controllerText -match 'Get-Step7BlockSourceValidation \$canonical'){$errors.Add('Controller re-parses canonical AWL during harvest; validation must stay inside isolated worker')}
 if($step7Text -notmatch '"PROTECTED"'){$errors.Add('STEP7 protected/Safety final block classification missing')}
 if($step7Text -notmatch 'STEP7_PROTECTED\.csv'){$errors.Add('Phase 1 protected report missing')}

 $tmpV=Join-Path ([IO.Path]::GetTempPath()) ('FactoryExporter_v069_'+[Guid]::NewGuid().ToString('N'))
 New-Item -ItemType Directory -Force -Path $tmpV|Out-Null
 try {
  . (Join-Path $ExporterHome 'scripts\Step7ComCommon.ps1')
  $okf=Join-Path $tmpV 'DB10.awl';[IO.File]::WriteAllText($okf,"DATA_BLOCK DB 10`r`nBEGIN`r`nEND_DATA_BLOCK",[Text.Encoding]::Unicode)
  $trf=Join-Path $tmpV 'DB11.awl';[IO.File]::WriteAllText($trf,"DATA_BLOCK DB 11`r`nBEGIN",[Text.Encoding]::Unicode)
  $vf=Get-Step7BlockSourceValidation $okf 'DB10';if(-not$vf.Ok -or $vf.Status-ne'OK'){$errors.Add('Shared validator rejects a complete DB source')}
  $vt=Get-Step7BlockSourceValidation $trf 'DB11';if($vt.Status-ne'TRUNCATED'){$errors.Add('Shared validator does not detect truncated DB source')}
 } finally {if(Test-Path -LiteralPath $tmpV){Remove-Item -LiteralPath $tmpV -Recurse -Force -ErrorAction SilentlyContinue}}
} catch {$errors.Add('v0.6.9 shared STEP7 core self-test failed: '+$_.Exception.Message)}


# v0.8.2 retains the v0.7.0.1 STEP7 post-export resume checkpoint regression guards.
try {
 $rootText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\NightlyRoot.ps1') -Raw
 if($rootText -notmatch '\$checkpointFingerprint = \$fingerprint'){$errors.Add('STEP7 post-export checkpoint variable missing')}
 if($rootText -notmatch 'STEP7 post-export fingerprint refreshed'){$errors.Add('STEP7 post-export fingerprint refresh logging missing')}
 if($rootText -notmatch 'METADATA_CHURN_ONLY'){$errors.Add('STEP7 metadata-churn semantic guard logging missing')}
 if($rootText -notmatch 'STEP7_FINGERPRINT_CHECKPOINT\.json'){$errors.Add('STEP7 fingerprint checkpoint evidence sidecar missing')}
 if($rootText -notmatch 'Fingerprint=\$checkpointFingerprint'){$errors.Add('STEP7 completed state/result does not use post-export checkpoint fingerprint')}
 if($rootText -notmatch "ExporterVersion='0\.8\.2\.5'"){$errors.Add('NightlyRoot checkpoint state version is not 0.8.2.5')}
 $adapterText=Get-Content -LiteralPath (Join-Path $ExporterHome 'config\adapter_revisions.json') -Raw
 if($adapterText -notmatch 'STEP7_FAST_R13_STABLE_CLASSIFIED'){$errors.Add('v0.8.2 must keep STEP7 adapter revision stable for resume compatibility')}
} catch {$errors.Add('v0.8.2 STEP7 resume checkpoint self-test failed: '+$_.Exception.Message)}

# v0.7.0 direct COM target regression guards.
try {
 $commonText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\Step7ComCommon.ps1') -Raw
 $step7Text=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7Fast.ps1') -Raw
 $workerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7BatchWorker.ps1') -Raw
 $controllerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7RecoveryController.ps1') -Raw
 if($commonText -notmatch 'Resolve-Step7ProjectAtIndexCommon'){$errors.Add('Direct STEP7 project resolver missing from shared COM core')}
 if($step7Text -notmatch 'STEP7_COM_TARGET\.json'){$errors.Add('Phase 1 does not persist STEP7_COM_TARGET.json')}
 if($step7Text -notmatch 'ProjectIndex = \$projectResolvedIndex'){$errors.Add('Recovery queue does not persist resolved ProjectIndex')}
 if($workerText -notmatch 'PROJECT_DIRECT_BEGIN'){$errors.Add('Recovery worker direct project stage missing')}
 if($workerText -notmatch 'RESOLVED_COM_TARGET\.json'){$errors.Add('Recovery worker does not persist resolved target evidence')}
 if($controllerText -notmatch 'Get-ComTargetFromLatestInventory'){$errors.Add('Recovery controller inventory-backed direct-target bootstrap missing')}
 if($controllerText -notmatch 'ProjectIndexHint'){$errors.Add('Recovery controller explicit project-index hint missing')}
 if($controllerText -notmatch 'STEP7_COM_TARGET\.json'){$errors.Add('Recovery controller target sidecar missing')}
 if($controllerText -notmatch 'COM target refreshed'){$errors.Add('Recovery controller cannot learn refreshed target from worker fallback')}
} catch {$errors.Add('v0.7.0 direct COM target self-test failed: '+$_.Exception.Message)}

# v0.7.0 watchdog/quarantine regression guards.
try {
 $controllerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7RecoveryController.ps1') -Raw
 if($controllerText -notmatch 'Stop-WorkerProcessFast'){$errors.Add('Nonblocking recovery worker terminator missing')}
 if($controllerText -notmatch 'WATCHDOG_FIRE\.json'){$errors.Add('Durable watchdog evidence missing')}
 if($controllerText -notmatch 'WORKER_TERMINATION\.json'){$errors.Add('Worker termination evidence missing')}
 if($controllerText -notmatch 'CONTROLLER_HEARTBEAT\.json'){$errors.Add('Controller heartbeat evidence missing')}
 if($controllerText -notmatch 'STEP7_RECOVERY_QUARANTINE\.json'){$errors.Add('Persistent poison-block quarantine missing')}
 if($controllerText -notmatch 'RECOVERY_TIMEOUT_QUARANTINED'){$errors.Add('Timeout quarantine status missing')}
 $syncKillNeedle='& taskkill.exe'
 if($controllerText.IndexOf($syncKillNeedle,[System.StringComparison]::OrdinalIgnoreCase) -ge 0){$errors.Add('Recovery controller reintroduced synchronous taskkill.exe')}
 $qNeedle="Add-RecoveryQuarantine `$quarantinePath `$script:Quarantine `$queueGeneration `$Program `$current 'BLOCK_TIMEOUT'"
 $kNeedle="Stop-WorkerProcessFast `$proc `$attemptDir 'BLOCK_TIMEOUT'"
 $qPos=$controllerText.IndexOf($qNeedle,[System.StringComparison]::Ordinal)
 $kPos=$controllerText.IndexOf($kNeedle,[System.StringComparison]::Ordinal)
 if($qPos -lt 0 -or $kPos -lt 0 -or $qPos -gt $kPos){$errors.Add('Block timeout does not persist quarantine before worker termination')}
 if($controllerText -notmatch 'elapsed=.*results='){$errors.Add('Live watchdog heartbeat console progress missing')}
} catch {$errors.Add('v0.7.0 watchdog/quarantine self-test failed: '+$_.Exception.Message)}


# v0.8.2 Machine Pack chassis regression guards.
try {
 $step7Text=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7Fast.ps1') -Raw
 $workerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7BatchWorker.ps1') -Raw
 $controllerText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ExportStep7RecoveryController.ps1') -Raw
 $rootText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\NightlyRoot.ps1') -Raw
 $packText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\BuildMachinePacks.ps1') -Raw
 if($step7Text -notmatch 'STEP7_PROGRAM_INSTANCES\.csv'){$errors.Add('STEP7 program-instance evidence is missing')}
 if($step7Text -notmatch 'ProgramInstanceId'){$errors.Add('STEP7 block metadata does not carry ProgramInstanceId')}
 if($step7Text -notmatch 'ControllerId'){$errors.Add('STEP7 block metadata does not carry ControllerId')}
 if($step7Text -notmatch '\$controllerAwareLayout = \$true'){$errors.Add('Actual STEP7 exports are not forced into controller-aware layout')}
 if($workerText -notmatch 'ProgramLogPath'){$errors.Add('Recovery worker cannot disambiguate duplicate program names by ProgramLogPath')}
 if($workerText -notmatch 'ProgramIndex'){$errors.Add('Recovery worker cannot disambiguate duplicate program names by ProgramIndex')}
 if($controllerText -notmatch 'ProgramInstanceId'){$errors.Add('Recovery controller loses ProgramInstanceId')}
 if($rootText -notmatch 'Refreshing Machine Packs from existing FactoryExport evidence'){$errors.Add('Nightly offline Machine Pack refresh is not wired')}
 if($packText -notmatch 'OFFLINE ONLY'){$errors.Add('Machine Pack wrapper does not clearly declare offline-only behavior')}
 $cfgObj=Get-Content -LiteralPath (Join-Path $ExporterHome 'config\exporter.config.json') -Raw | ConvertFrom-Json
 if(-not [bool]$cfgObj.build_machine_packs_after_run){$warnings.Add('Automatic offline Machine Pack refresh is disabled in config')}
 $verObj=Get-Content -LiteralPath (Join-Path $ExporterHome 'config\version.json') -Raw | ConvertFrom-Json
 if((''+$verObj.version) -ne '0.9.5.1'){$errors.Add('Package version.json is not 0.9.5.1')}
} catch {$errors.Add('v0.8.2 Machine Pack chassis self-test failed: '+$_.Exception.Message)}

# v0.8.3 bulk identity audit orchestration guards. Production identity capture remains unchanged.
try {
 $bulkText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\RunBulkStep7IdentityAudit.ps1') -Raw
 $catalogText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\GetStep7BulkProjectCatalog.ps1') -Raw
 $bulkPyText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\BulkIdentityAudit.py') -Raw
 foreach($requiredToken in @('RunStep7IdentityOnly.ps1','PROJECTS_RESOLVED.csv','BULK_IDENTITY_AUDIT.csv','BULK_IDENTITY_COMPLETE.json','GenerateSourceCalls=0','FullStep7Exports=0','Step7Readiness.ps1','TakeProjects','$catalogProc.WaitForExit()','$catalogProc.Refresh()')) {
  if($bulkText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Bulk identity audit contract missing: '+$requiredToken)}
 }
 foreach($forbidden in @('ExportStep7Fast.ps1','LegacyMigration.py','BuildMachinePacks.ps1')) {
  if($bulkText -match [regex]::Escape($forbidden)){$errors.Add('Bulk identity audit invokes forbidden pipeline stage: '+$forbidden)}
 }
 if(($bulkText+$catalogText) -match '(?i)GenerateSource\s*\('){$errors.Add('Bulk identity audit contains a GenerateSource invocation')}
 if($catalogText -match '(?i)\.Save\s*\(|\.Open\s*\(|\.Compile\s*\(|\.Download\s*\(|\.Upload\s*\('){$errors.Add('Bulk COM catalog contains a mutating/opening Siemens call')}
 foreach($requiredToken in @('NOT_VISIBLE','CATALOG_INCOMPLETE','COM_PATH_AMBIGUOUS','validate_snapshot','RESULT_MISSING')) {
  if($bulkPyText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Bulk identity audit fail-closed helper missing: '+$requiredToken)}
 }
 if($bulkPyText -match '(?i)subprocess|Popen|CreateProcess'){$errors.Add('Offline bulk identity helper must not start external processes')}
 $baselineText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\Step7Baseline.py') -Raw
 $baselineWrapperText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\FreezeStep7IdentityBaseline.ps1') -Raw
 foreach($requiredToken in @('HISTORICAL_COPY','DUPLICATE_COPY','NESTED_COPY','UNRESOLVED_NOT_VISIBLE','STEP7_BASELINE_COMPLETE.json','BASELINE_INPUT_HASH_MISMATCH')) {
  if($baselineText -notmatch [regex]::Escape($requiredToken)){$errors.Add('STEP7 baseline freeze contract missing: '+$requiredToken)}
 }
 if($baselineText -match 'MACHINE_A|MACHINE_B|LINE_01|LINE_02'){$errors.Add('STEP7 baseline classifier contains asset-specific hardcodes')}
 if($baselineText -match '(?i)subprocess|Popen|CreateProcess'){$errors.Add('STEP7 baseline classifier must remain offline')}
 if($baselineWrapperText -notmatch 'Step7Baseline.py'){$errors.Add('STEP7 baseline PowerShell wrapper is not wired')}
 if($bulkText -notmatch 'FreezeStep7IdentityBaseline.ps1'){$errors.Add('Bulk identity run does not auto-freeze a run-local STEP7 baseline')}
} catch {$errors.Add('v0.8.3 bulk identity/baseline static self-test failed: '+$_.Exception.Message)}

# v0.8.2.4 identity block-scope regression guards.
try {
 $identityScopeText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\Step7IdentityOnly.ps1') -Raw
 foreach($requiredToken in @('BlockInventoryScope','RequiresBlockInventory','BlockInventoryScopeReason','COM_TYPED_BLOCK_CONTAINER','COM_TYPED_NO_BLOCK_CONTAINER','EMPTY_PROGRAM_NO_SOFTWARE_ITEMS')) {
  if($identityScopeText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Identity block-scope contract missing: '+$requiredToken)}
 }
 if($identityScopeText -match 'MACHINE_A|MACHINE_B|PLANT_HARDCODE'){
  $errors.Add('Production identity block-scope logic contains asset-specific field hardcodes')
 }
 if($identityScopeText -notmatch 'ConcreteType'){$errors.Add('Identity block-scope COM ConcreteType evidence missing')}
 if($identityScopeText -notmatch "Scope='UNKNOWN'"){$errors.Add('Identity block-scope fail-closed UNKNOWN state missing')}
} catch {$errors.Add('v0.8.2.4 identity block-scope static self-test failed: '+$_.Exception.Message)}

# v0.8.2.5 reviewed legacy-program migration binding guards.
try {
 $migrationText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\LegacyMigration.py') -Raw
 foreach($requiredToken in @('REVIEWED_PROGRAM_BINDING','PROGRAM_BINDING_BLOCK_SET_MISMATCH','PROGRAM_BINDING_DUPLICATE_LEGACY_BLOCK','PROGRAM_BINDING_DUPLICATE_CURRENT_BLOCK','--program-bindings')) {
  if($migrationText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Legacy program-binding contract missing: '+$requiredToken)}
 }
 if($migrationText -match 'MACHINE_A|MACHINE_B|PLANT_HARDCODE'){$errors.Add('Production migration logic contains asset-specific program/count hardcodes')}
 $rowTemplate=Get-Content -LiteralPath (Join-Path $ExporterHome 'machine_pack_templates\schemas\LEGACY_IDENTITY_BINDINGS.csv') -Raw
 if($rowTemplate -notmatch 'MappingBasis'){$errors.Add('LEGACY_IDENTITY_BINDINGS row template is missing MappingBasis')}
 $programTemplate=Get-Content -LiteralPath (Join-Path $ExporterHome 'machine_pack_templates\schemas\LEGACY_PROGRAM_BINDINGS.csv') -Raw
 foreach($field in @('LegacyProjectPath','LegacyProgram','MetadataSha256','ControllerId','ProgramInstanceId','MappingBasis','EvidenceFile','EvidenceSha256')) {
  if($programTemplate -notmatch [regex]::Escape($field)){$errors.Add('LEGACY_PROGRAM_BINDINGS template field missing: '+$field)}
 }
} catch {$errors.Add('v0.8.2.5 legacy program-binding static self-test failed: '+$_.Exception.Message)}

# v0.8.2.6 builder-only canonical migration provenance guards.
try {
 $builderText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\BuildMachinePacks.py') -Raw
 $modelText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\machine_model.py') -Raw
 foreach($requiredToken in @('publish_migration_provenance','MIGRATION_PROVENANCE_CHANGED_DURING_BUILD','MIGRATION_BINDINGS.csv','migration_provenance')) {
  if(($builderText+$modelText) -notmatch [regex]::Escape($requiredToken)){$errors.Add('Machine Pack migration-provenance contract missing: '+$requiredToken)}
 }
 foreach($requiredToken in @('STEP7_MIGRATION_COMPLETE.json','MIGRATION_REPORT.json','LEGACY_PROGRAM_BINDINGS.csv','REVIEW_EVIDENCE_HASH_MISMATCH','MIGRATION_PROVENANCE_INVALID')) {
  if($modelText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Canonical migration-provenance validation missing: '+$requiredToken)}
 }
 if($modelText -match 'MACHINE_A|MACHINE_B|PLANT_HARDCODE'){$errors.Add('Machine Pack provenance logic contains asset-specific program/count hardcodes')}
} catch {$errors.Add('v0.8.2.6 Machine Pack migration-provenance static self-test failed: '+$_.Exception.Message)}

# Executable mocked hierarchy/resume tests. This script never activates COM.
try {
 $identityResult = & (Join-Path $ExporterHome 'scripts\ValidateControllerIdentity.ps1') -ExporterHome $ExporterHome
 Write-Host ('Controller identity/resume assertions passed: ' + $identityResult.Passed)
} catch {$errors.Add('Controller identity/resume self-test failed: ' + $_.Exception.Message)}

# Behavioral run/probe regression tests; mock process plus production Python gates, no COM.
try {
 $runSafetyResult = & (Join-Path $ExporterHome 'scripts\ValidateRunSafety.ps1') -ExporterHome $ExporterHome
 Write-Host ('Recovery/run-safety assertions passed: ' + $runSafetyResult.Passed)
} catch {$errors.Add('Recovery/run-safety self-test failed: ' + $_.Exception.Message)}

try {
 $identityOnlyResult = & (Join-Path $ExporterHome 'scripts\ValidateIdentityOnly.ps1') -ExporterHome $ExporterHome
 Write-Host ('Identity-only assertions passed: ' + $identityOnlyResult.Passed)
} catch {$errors.Add('Identity-only self-test failed: '+$_.Exception.Message)}

# v0.8.3 bulk identity helper behavior tests; no COM or Siemens processes.
$bulkTest=Join-Path $ExporterHome 'tests\test_bulk_identity_audit.py'
if(Test-Path -LiteralPath $bulkTest){
 $bulkPy=$null;$bulkUseLauncher=$false
 try{$bulkPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $bulkPy){$bulkUseLauncher=$true}else{try{$bulkPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $bulkPy){$errors.Add('Python 3.9+ not found: bulk identity audit helper cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($bulkUseLauncher){& $bulkPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_bulk_identity_audit.py' | Out-Host}
   else{& $bulkPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_bulk_identity_audit.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Bulk identity audit Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Bulk identity audit Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}


# v0.9.0 KT3.1 physical asset registry dry-run; filesystem fixtures only, no COM.
$physicalTest=Join-Path $ExporterHome 'tests\test_physical_asset_registry.py'
if(Test-Path -LiteralPath $physicalTest){
 $physicalPy=$null;$physicalUseLauncher=$false
 try{$physicalPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $physicalPy){$physicalUseLauncher=$true}else{try{$physicalPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $physicalPy){$errors.Add('Python 3.9+ not found: physical asset registry cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($physicalUseLauncher){& $physicalPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_registry.py' | Out-Host}
   else{& $physicalPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_registry.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Physical asset registry Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Physical asset registry Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}


# v0.9.2 KT3.2b physical asset review-pack/apply behavior; filesystem only, no COM.
$physicalReviewTest=Join-Path $ExporterHome 'tests\test_physical_asset_review.py'
if(Test-Path -LiteralPath $physicalReviewTest){
 $physicalReviewPy=$null;$physicalReviewUseLauncher=$false
 try{$physicalReviewPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $physicalReviewPy){$physicalReviewUseLauncher=$true}else{try{$physicalReviewPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $physicalReviewPy){$errors.Add('Python 3.9+ not found: physical asset review-pack cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($physicalReviewUseLauncher){& $physicalReviewPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_review.py' | Out-Host}
   else{& $physicalReviewPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_review.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Physical asset review-pack Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Physical asset review-pack Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}

# v0.9.3.1 workspace-root contract. Generated KT3 state/work must stay under one workspace.
try {
 $workspaceText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\WorkspaceCommon.ps1') -Raw
 $initText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\InitializePhysicalAssetContinuity.ps1') -Raw
 $startText=Get-Content -LiteralPath (Join-Path $ExporterHome 'START_KT3_3B_CONTINUITY.cmd') -Raw
 foreach($requiredToken in @('Exporter_Folder','FACTORY_EXPORTER_WORKSPACE','Resolve-FactoryProjectsRoot','Initialize-FactoryExporterWorkspaceLayout')) {
  if($workspaceText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Workspace contract missing: '+$requiredToken)}
 }
 foreach($requiredToken in @('work\KT3\discovery_current','work\KT3\continuity_0931','state\physical_identity\authoritative_092','DiscoverFactory.ps1','Get-FileHash')) {
  if($initText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Continuity workspace initialization missing: '+$requiredToken)}
 }
 if($initText -match 'Factory_Physical_Registry_091_DRYRUN'){$errors.Add('Continuity init still depends on historical Desktop dry-run path')}
 if($startText -notmatch 'Exporter_Folder'){$errors.Add('KT3.3b start wrapper does not root outputs under Exporter_Folder')}
} catch {$errors.Add('v0.9.3.1 workspace-root self-test failed: '+$_.Exception.Message)}

# v0.9.4 KT3.4 Machine Pack physical-asset hard boundary.
try {
 $boundaryText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\PhysicalAssetBoundary.py') -Raw
 $builderBoundaryText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\BuildMachinePacks.py') -Raw
 $packWrapperText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\BuildMachinePacks.ps1') -Raw
 foreach($requiredToken in @('AUTHORITATIVE_ASSET_UUID_ONLY','BINDING_CONFLICT_PROJECT_KEY','PHYSICAL_BOUNDARY_ASSET_CONFLICT','NO_AUTHORITATIVE_PROJECT_ASSET_BINDING')) {
  if($boundaryText -notmatch [regex]::Escape($requiredToken)){$errors.Add('KT3.4 physical boundary contract missing: '+$requiredToken)}
 }
 foreach($requiredToken in @('--physical-registry','--physical-bindings','plan_machine_pack_boundary','identity_context','physical_identity=identity_ctx or {}')) {
  if($builderBoundaryText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Machine Pack authoritative-boundary wiring missing: '+$requiredToken)}
 }
 if($builderBoundaryText -match "grouped\[aid\]\.append\(row\)"){$errors.Add('Machine Pack builder still groups state rows directly by legacy AssetId')}
 foreach($requiredToken in @('state\physical_identity\current','state\physical_identity\authoritative_092','PHYSICAL_ASSET_REGISTRY_REVIEWED.csv','PROJECT_ASSET_BINDINGS_REVIEWED.csv','Legacy AssetId / names / folders NEVER determine Machine Pack membership')) {
  if($packWrapperText -notmatch [regex]::Escape($requiredToken)){$errors.Add('Machine Pack PowerShell hard-boundary contract missing: '+$requiredToken)}
 }
} catch {$errors.Add('v0.9.4 KT3.4 physical-boundary static self-test failed: '+$_.Exception.Message)}

# v0.9.4 physical-boundary behavior tests; filesystem only, no COM.
$physicalBoundaryTest=Join-Path $ExporterHome 'tests\test_physical_asset_boundary.py'
if(Test-Path -LiteralPath $physicalBoundaryTest){
 $physicalBoundaryPy=$null;$physicalBoundaryUseLauncher=$false
 try{$physicalBoundaryPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $physicalBoundaryPy){$physicalBoundaryUseLauncher=$true}else{try{$physicalBoundaryPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $physicalBoundaryPy){$errors.Add('Python 3.9+ not found: physical asset hard boundary cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($physicalBoundaryUseLauncher){& $physicalBoundaryPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_boundary.py' | Out-Host}
   else{& $physicalBoundaryPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_boundary.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Physical asset hard-boundary Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Physical asset hard-boundary Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}


# v0.9.5 KT3.5 Machine Pack reader/query isolation by authoritative asset_uuid.
try {
 $queryText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\QueryMachinePack.py') -Raw
 $queryAuditText=Get-Content -LiteralPath (Join-Path $ExporterHome 'tools\python\QueryIsolationAudit.py') -Raw
 $queryWrapperText=Get-Content -LiteralPath (Join-Path $ExporterHome 'scripts\ValidateMachinePackQueryIsolation.ps1') -Raw
 foreach($requiredToken in @('physical-asset-query-scope-v1','QUERY_SCOPE_INDEX_HASH_MISMATCH','QUERY_SCOPE_INDEX_ASSET_MISMATCH','QUERY_SCOPE_PHYSICAL_IDENTITY_MISMATCH','QUERY_SCOPE_PROJECT_SET_MISMATCH','EXACT_AUTHORITATIVE_ASSET_UUID_ONLY')) {
  if(($queryText+$queryAuditText) -notmatch [regex]::Escape($requiredToken)){$errors.Add('KT3.5 query isolation contract missing: '+$requiredToken)}
 }
 foreach($requiredToken in @('query_isolation_095','BuildMachinePacks.py','QueryIsolationAudit.py','Offline only','work\KT3')) {
  if($queryWrapperText -notmatch [regex]::Escape($requiredToken)){$errors.Add('KT3.5 field wrapper contract missing: '+$requiredToken)}
 }
 if($queryText -match '(?i)subprocess|Popen|CreateProcess'){$errors.Add('QueryMachinePack reader must never start external processes')}
} catch {$errors.Add('v0.9.5 KT3.5 query-isolation static self-test failed: '+$_.Exception.Message)}

# v0.9.5 query-isolation behavior tests; filesystem only, no COM.
$queryIsolationTest=Join-Path $ExporterHome 'tests\test_query_isolation.py'
if(Test-Path -LiteralPath $queryIsolationTest){
 $queryPy=$null;$queryUseLauncher=$false
 try{$queryPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $queryPy){$queryUseLauncher=$true}else{try{$queryPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $queryPy){$errors.Add('Python 3.9+ not found: query isolation cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($queryUseLauncher){& $queryPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_query_isolation.py' | Out-Host}
   else{& $queryPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_query_isolation.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Query isolation Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Query isolation Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}

# v0.9.3 KT3.3b canonical metadata + authoritative project continuity; filesystem only, no COM.
$physicalContinuityTest=Join-Path $ExporterHome 'tests\test_physical_asset_continuity.py'
if(Test-Path -LiteralPath $physicalContinuityTest){
 $physicalContinuityPy=$null;$physicalContinuityUseLauncher=$false
 try{$physicalContinuityPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $physicalContinuityPy){$physicalContinuityUseLauncher=$true}else{try{$physicalContinuityPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $physicalContinuityPy){$errors.Add('Python 3.9+ not found: physical asset continuity cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($physicalContinuityUseLauncher){& $physicalContinuityPy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_continuity.py' | Out-Host}
   else{& $physicalContinuityPy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_physical_asset_continuity.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('Physical asset continuity Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('Physical asset continuity Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}

# v0.8.3.3 baseline-freeze behavior tests; filesystem fixtures only, no COM.
$baselineTest=Join-Path $ExporterHome 'tests\test_step7_baseline.py'
if(Test-Path -LiteralPath $baselineTest){
 $baselinePy=$null;$baselineUseLauncher=$false
 try{$baselinePy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $baselinePy){$baselineUseLauncher=$true}else{try{$baselinePy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $baselinePy){$errors.Add('Python 3.9+ not found: STEP7 baseline freeze cannot be validated.')}
 else{
  $oldPythonPath=$env:PYTHONPATH
  try{
   $env:PYTHONPATH=(Join-Path $ExporterHome 'tools\python')+';'+(Join-Path $ExporterHome 'tests')
   if($baselineUseLauncher){& $baselinePy.Source -3 -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_step7_baseline.py' | Out-Host}
   else{& $baselinePy.Source -m unittest discover -s (Join-Path $ExporterHome 'tests') -p 'test_step7_baseline.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('STEP7 baseline freeze Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('STEP7 baseline freeze Python unit test launch failed: '+$_.Exception.Message)}
  finally{$env:PYTHONPATH=$oldPythonPath}
 }
}

$diagTest=Join-Path $ExporterHome 'diagnostics\STEP7_Project_Diagnostic\test_diagnostic.py'
if(Test-Path -LiteralPath $diagTest){
 $py=$null;$useLauncher=$false
 try{$py=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $py){$useLauncher=$true}else{try{$py=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $py){$warnings.Add('Python 3.9+ not found: integrated STEP7 diagnostic will use legacy fallback at runtime.')}
 else{
  try{
   $diagDir=Split-Path -Parent $diagTest
   if($useLauncher){& $py.Source -3 -m unittest discover -s $diagDir -p 'test_*.py' | Out-Host}
   else{& $py.Source -m unittest discover -s $diagDir -p 'test_*.py' | Out-Host}
   if($LASTEXITCODE -ne 0){$errors.Add('STEP7 diagnostic Python unit tests failed, ExitCode='+$LASTEXITCODE)}
  }catch{$errors.Add('STEP7 diagnostic Python unit test launch failed: '+$_.Exception.Message)}
 }
}

# Executable Machine Pack acceptance test: two PLCs with the same ProgramName/DB100 must remain distinct.
try {
 $mpTest=Join-Path $ExporterHome 'tools\python\ValidateMachinePackChassis.py'
 $mpPy=$null;$mpUseLauncher=$false
 try{$mpPy=Get-Command 'py.exe' -ErrorAction SilentlyContinue}catch{}
 if($null -ne $mpPy){$mpUseLauncher=$true}else{try{$mpPy=Get-Command 'python.exe' -ErrorAction SilentlyContinue}catch{}}
 if($null -eq $mpPy){$errors.Add('Python 3.9+ not found: Machine Pack chassis cannot be built or validated.')}
 else{
  if($mpUseLauncher){& $mpPy.Source -3 $mpTest | Out-Host}else{& $mpPy.Source $mpTest | Out-Host}
  if($LASTEXITCODE -ne 0){$errors.Add('Machine Pack chassis Python self-test failed, ExitCode='+$LASTEXITCODE)}
 }
} catch {$errors.Add('Machine Pack chassis Python self-test launch failed: '+$_.Exception.Message)}

Write-Host ('ExporterHome: '+$ExporterHome)
Write-Host ('Errors: '+$errors.Count+' Warnings: '+$warnings.Count)
foreach($x in $errors){Write-Host ('ERROR: '+$x) -ForegroundColor Red}
foreach($x in $warnings){Write-Host ('WARN: '+$x) -ForegroundColor Yellow}
if($errors.Count -gt 0){exit 2}
if ($warnings.Count -eq 0 -and $PSVersionTable.PSVersion.Major -eq 5 -and $PSVersionTable.PSVersion.Minor -eq 1 -and $env:OS -eq 'Windows_NT') {
 . (Join-Path $ExporterHome 'scripts\Step7Readiness.ps1')
 $readiness=[PSCustomObject]@{Completed=$true;Errors=0;Warnings=0;Runtime='WindowsPowerShell5.1';
    CheckedAt=[DateTime]::UtcNow.ToString('o');InputHashes=(Get-Step7ReadinessHashes $ExporterHome)}
 Write-Step7RunJsonAtomic $readiness (Join-Path $ExporterHome 'validation\WINDOWS_SELF_TEST.json')
}
Write-Host 'SELF TEST PASSED' -ForegroundColor Green
exit 0
