param([string]$ExporterHome='')
$ErrorActionPreference='Stop'
if (-not $ExporterHome) {$ExporterHome=Split-Path -Parent $PSScriptRoot}
. (Join-Path $ExporterHome 'scripts\Step7ComCommon.ps1')
. (Join-Path $ExporterHome 'scripts\Step7IdentityOnly.ps1')
$script:IdentityOnlyAssertions=0;$script:ForbiddenExportCalls=0
function Assert-Only([bool]$ok,[string]$message) {if(-not $ok){throw ('IDENTITY_ONLY_TEST: '+$message)};$script:IdentityOnlyAssertions++}
function New-OnlyCollection($Values) {
    $collection=[PSCustomObject]@{Values=@($Values);Count=@($Values).Count}
    $collection | Add-Member ScriptMethod Item {param($Index) return $this.Values[[int]$Index-1]}
    return $collection
}
function New-OnlyProgram([string]$cpu,$Values) {
    $container=[PSCustomObject]@{Name='Blocks';Type='S7Container';ConcreteType=1138689;Next=(New-OnlyCollection $Values)}
    $container | Add-Member ScriptMethod GenerateSource {$script:ForbiddenExportCalls++;throw 'Source generation forbidden'}
    $program=[PSCustomObject]@{Name='S7 Program';LogPath=('Project\Station\'+$cpu+'\S7 Program');
        Module=[PSCustomObject]@{Name=$cpu;LogPath=('Project\Station\'+$cpu)};Parent=[PSCustomObject]@{Name='Project'};
        Next=(New-OnlyCollection @($container))}
    $program | Add-Member ScriptProperty SymbolTable {$script:ForbiddenExportCalls++;throw 'Symbol export forbidden'}
    return $program
}
function New-OnlyContainer([string]$name,$Values,[ValidateSet('Block','Source','Plan','Unknown')][string]$Kind='Block') {
    $container=[PSCustomObject]@{Name=$name;Next=(New-OnlyCollection $Values)}
    if ($Kind -ne 'Unknown') {
        $container | Add-Member -NotePropertyName Type -NotePropertyValue 'S7Container'
        $concrete=$(if($Kind -eq 'Block'){1138689}elseif($Kind -eq 'Source'){1122308}else{17829889})
        $container | Add-Member -NotePropertyName ConcreteType -NotePropertyValue $concrete
    }
    $container | Add-Member ScriptMethod GenerateSource {$script:ForbiddenExportCalls++;throw 'Source generation forbidden'}
    return $container
}
function New-OnlyProgramWithContainers([string]$cpu,[string]$programName,$Containers) {
    $program=[PSCustomObject]@{Name=$programName;LogPath=('Project\Station\'+$cpu+'\'+$programName);
        Module=[PSCustomObject]@{Name=$cpu;LogPath=('Project\Station\'+$cpu)};Parent=[PSCustomObject]@{Name='Project'};
        Next=(New-OnlyCollection $Containers)}
    $program | Add-Member ScriptProperty SymbolTable {$script:ForbiddenExportCalls++;throw 'Symbol export forbidden'}
    return $program
}
function New-OnlyBlock([string]$name) {
    return [PSCustomObject]@{Name=$name;Language='STL';KnowHowProtection=$false;IsEncrypted=$false;Size=1}
}
function Assert-OnlyBlockKeys($Snapshot,[string]$ProgramName,[string[]]$Expected,[string]$Message) {
    $actual=@($Snapshot.Blocks|Where-Object {$_.Program -eq $ProgramName}|Select-Object -ExpandProperty Block|Sort-Object)
    $wanted=@($Expected|Sort-Object)
    Assert-Only ((Compare-Object -ReferenceObject $wanted -DifferenceObject $actual).Count -eq 0) $Message
}
$block=[PSCustomObject]@{Name='DB100';Language='DB';KnowHowProtection=$false;IsEncrypted=$false;Size=64}
$a=New-OnlyProgram 'CPU_A' @($block);$b=New-OnlyProgram 'CPU_B' @($block)
$project=[PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($a,$b))}
$snapshot=Get-Step7IdentityOnlySnapshot $project
Assert-Only ($snapshot.Programs.Count -eq 2 -and $snapshot.Blocks.Count -eq 2) 'Two CPUs with duplicate DB100 retained'
Assert-Only ($snapshot.Programs[0].ControllerId -ne $snapshot.Programs[1].ControllerId) 'Controller separation'
Assert-Only (@($snapshot.Blocks | Where-Object {$_.Block -eq 'DB100'} | Select-Object -ExpandProperty ControllerId -Unique).Count -eq 2) 'Duplicate DB100 remains scoped to two controllers'
Assert-Only ($snapshot.BlockInventoryComplete) 'Inventory completed'
Assert-Only ($script:ForbiddenExportCalls -eq 0) 'No source/symbol export methods called'
$locationBefore=Get-Location
try {
    Set-Location ([IO.Path]::GetTempPath())
    $differentCwd=Get-Step7IdentityOnlySnapshot $project
    Assert-Only ($snapshot.Programs[0].ProgramInstanceId -eq $differentCwd.Programs[0].ProgramInstanceId) 'V4 identity independent of filesystem working directory'
    Assert-Only ($snapshot.Programs[0].ControllerId -eq $differentCwd.Programs[0].ControllerId) 'V4 controller independent of working directory'
} finally {Set-Location $locationBefore}
$reverse=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($b,$a))})
Assert-Only ($snapshot.Programs[0].ProgramInstanceId -eq $reverse.Programs[1].ProgramInstanceId) 'Stable IDs after reorder'
$empty=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @((New-OnlyProgram 'EMPTY' @())))})
Assert-Only ($empty.BlockInventoryComplete -and $empty.Blocks.Count -eq 0) 'Empty Blocks container is complete'
$smallThree=New-OnlyProgram 'COUNT_THREE' @(
    [PSCustomObject]@{Name='OB1';Language='STL';KnowHowProtection=$false;IsEncrypted=$false;Size=1},
    [PSCustomObject]@{Name='FC7';Language='STL';KnowHowProtection=$false;IsEncrypted=$false;Size=1},
    [PSCustomObject]@{Name='DB9';Language='DB';KnowHowProtection=$false;IsEncrypted=$false;Size=1})
$smallSeventeen=New-OnlyProgram 'COUNT_SEVENTEEN' @(1..17 | ForEach-Object {
    [PSCustomObject]@{Name=('FC'+$_);Language='STL';KnowHowProtection=$false;IsEncrypted=$false;Size=1}
})
$syntheticCounts=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($smallThree,$smallSeventeen,(New-OnlyProgram 'COUNT_ZERO' @())))})
Assert-Only ($syntheticCounts.BlockInventoryComplete) 'Different synthetic counts are complete'
Assert-Only (@($syntheticCounts.Blocks | Where-Object {$_.ControllerId -eq $syntheticCounts.Programs[0].ControllerId}).Count -eq 3) 'Three-block program retains exact count'
Assert-Only (@($syntheticCounts.Blocks | Where-Object {$_.ControllerId -eq $syntheticCounts.Programs[1].ControllerId}).Count -eq 17) 'Seventeen-block program retains exact count'

# Container resolution is based on composition, never on a localized display name.
# A source folder may legally contain files whose names look like numeric blocks.
$sourceTrap=@((New-OnlyBlock 'FC179'))
$sourceTrap += @(1..27|ForEach-Object {[PSCustomObject]@{Name=('Source_'+$_)}})
$fieldKeys=@('OB1','FC7','FB8','DB9','DB10','UDT2')
$fieldBlocks=@($fieldKeys|ForEach-Object {New-OnlyBlock $_})
$fieldProgram=New-OnlyProgramWithContainers 'TRAP_ONE' 'Trap one' @(
    (New-OnlyContainer 'fuentes-localizadas' $sourceTrap 'Source'),
    (New-OnlyContainer 'contenedor-localizado' $fieldBlocks))
$fieldSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($fieldProgram))})
Assert-Only $fieldSnapshot.BlockInventoryComplete 'One numeric-looking source does not make the block container ambiguous'
Assert-OnlyBlockKeys $fieldSnapshot 'Trap one' $fieldKeys 'Trap regression retains the complete block-key set'

$multiTrap=@('FC179','DB77','OB88'|ForEach-Object {New-OnlyBlock $_})
$multiTrap += @(1..9|ForEach-Object {[PSCustomObject]@{Name=('Ordinary_source_'+$_)}})
$smallPrograms=@()
foreach($smallCount in 1..3) {
    $smallKeys=@(1..$smallCount|ForEach-Object {'FC'+$_})
    $smallPrograms += New-OnlyProgramWithContainers ('SMALL_'+$smallCount) ('Small '+$smallCount) @(
        (New-OnlyContainer ('source-area-'+$smallCount) $multiTrap 'Source'),
        (New-OnlyContainer ('localized-area-'+$smallCount) @($smallKeys|ForEach-Object {New-OnlyBlock $_})))
}
$smallSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection $smallPrograms)})
Assert-Only $smallSnapshot.BlockInventoryComplete 'Small block containers beat several sparse numeric-looking source names'
foreach($smallCount in 1..3) {
    Assert-OnlyBlockKeys $smallSnapshot ('Small '+$smallCount) @(1..$smallCount|ForEach-Object {'FC'+$_}) ('Full key set retained for '+$smallCount+'-block container')
}

$equalA=New-OnlyContainer 'first-local-name' @((New-OnlyBlock 'FC1'),(New-OnlyBlock 'DB2')) 'Unknown'
$equalB=New-OnlyContainer 'second-local-name' @((New-OnlyBlock 'FC3'),(New-OnlyBlock 'DB4')) 'Unknown'
$equalProgram=New-OnlyProgramWithContainers 'EQUAL' 'Equal candidates' @($equalA,$equalB)
$equalSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($equalProgram))})
Assert-Only (-not $equalSnapshot.BlockInventoryComplete) 'Equivalent block-like containers fail closed'
Assert-Only ($equalSnapshot.Programs[0].BlockInventoryStatus -eq 'READ_PARTIAL' -and $equalSnapshot.Blocks.Count -eq 0) 'Ambiguous candidates publish no guessed block keys'
Assert-Only ($equalSnapshot.Programs[0].BlockInventoryReason -eq 'BLOCK_CONTAINER_AMBIGUOUS_OR_MISSING') 'Ambiguity reason is explicit'
Assert-Only ($fieldSnapshot.GenerateSourceCalls -eq 0 -and $fieldSnapshot.FullStep7Exports -eq 0 -and $smallSnapshot.GenerateSourceCalls -eq 0 -and $smallSnapshot.FullStep7Exports -eq 0) 'Regression snapshots preserve zero-export invariants'
Assert-Only ($script:ForbiddenExportCalls -eq 0) 'Resolver inspects structure without invoking GenerateSource'


# v0.8.2.4 block-scope semantics: PLC completeness is based on block-bearing
# program instances, not every IS7Program exposed by the project collection.
function New-OnlyProgramAtPath([string]$programName,[string]$programPath,[string]$moduleName,[string]$modulePath,$Containers) {
    $program=[PSCustomObject]@{Name=$programName;LogPath=$programPath;
        Module=[PSCustomObject]@{Name=$moduleName;LogPath=$modulePath};Parent=[PSCustomObject]@{Name='Project'};
        Next=(New-OnlyCollection $Containers)}
    $program | Add-Member ScriptProperty SymbolTable {$script:ForbiddenExportCalls++;throw 'Symbol export forbidden'}
    return $program
}

$auxEmpty=New-OnlyProgramAtPath 'Aux empty localized' 'Project\Station\network-object\device-object\Aux empty localized' 'device-module' 'Project\Station\network-object\device-object\device-module' @()
$auxSourceItems=@([PSCustomObject]@{Name='source-a';Type=2;Next=(New-OnlyCollection @())},[PSCustomObject]@{Name='source-b';Type=2;Next=(New-OnlyCollection @())})
$auxSources=New-OnlyProgramAtPath 'Aux sources localized' 'Project\Station\another-net\another-device\Aux sources localized' 'another-module' 'Project\Station\another-net\another-device\another-module' @(
    (New-OnlyContainer 'quellen-lokalisiert' $auxSourceItems 'Source'))
$mixedScope=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($a,$b,$auxEmpty,$auxSources))})
Assert-Only $mixedScope.BlockInventoryComplete 'Auxiliary program-like objects do not poison complete PLC block inventory'
Assert-Only ($mixedScope.BlockInventoryRequiredPrograms -eq 2) 'Two block-bearing PLC programs are in required scope'
Assert-Only ($mixedScope.BlockInventoryNotRequiredPrograms -eq 2) 'Two auxiliary programs are explicitly outside block scope'
Assert-Only ($mixedScope.BlockInventoryUnknownPrograms -eq 0) 'Mixed typed/topology fixture has no unknown scope'
Assert-Only (@($mixedScope.Programs|Where-Object {$_.BlockInventoryScope -eq 'NOT_REQUIRED' -and $_.BlockInventoryStatus -eq 'NOT_APPLICABLE'}).Count -eq 2) 'Auxiliary scope is explicit in program evidence'
Assert-Only (@($mixedScope.Blocks|Select-Object -ExpandProperty Block).Count -eq 2) 'Auxiliary programs add no guessed PLC blocks'

# Bulk field evidence showed empty program-like objects at several hierarchy depths,
# including one-level modules and moduleless top-level engineering objects. A complete
# Program.Next Count=0 proves there is no direct BlockContainer, so no name/device
# heuristic is needed and the scope is safely NOT_REQUIRED.
$emptyOneLevel=New-OnlyProgramAtPath 'Empty one-level' 'Project\Panel\runtime-module\Empty one-level' 'runtime-module' 'Project\Panel\runtime-module' @()
$emptyModuleless=[PSCustomObject]@{Name='Empty moduleless';LogPath='Project\engineering-object';Module=$null;Parent=[PSCustomObject]@{Name='Project'};Next=(New-OnlyCollection @())}
$emptyModuleless | Add-Member ScriptProperty SymbolTable {$script:ForbiddenExportCalls++;throw 'Symbol export forbidden'}
$emptyEvidenceSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($emptyOneLevel,$emptyModuleless))})
Assert-Only $emptyEvidenceSnapshot.BlockInventoryComplete 'Complete zero-item programs have proven zero-block inventory'
Assert-Only ($emptyEvidenceSnapshot.BlockInventoryNotRequiredPrograms -eq 2 -and $emptyEvidenceSnapshot.BlockInventoryUnknownPrograms -eq 0) 'Zero-item evidence removes false UNKNOWN scope'
Assert-Only (@($emptyEvidenceSnapshot.Programs|Where-Object {$_.BlockInventoryScopeReason -eq 'EMPTY_PROGRAM_NO_SOFTWARE_ITEMS'}).Count -eq 2) 'Zero-item scope reason is explicit and name-independent'
Assert-Only (@($emptyEvidenceSnapshot.Programs|Where-Object {$_.BlockInventoryStatus -eq 'NOT_APPLICABLE'}).Count -eq 2) 'Zero-item programs publish NOT_APPLICABLE inventory status'

# Exact COM type metadata must defeat even a source-only folder whose file names all
# look like PLC block keys. No composition heuristic may publish them as blocks.
$numericSourceItems=@('FC101','DB102','OB103','FB104'|ForEach-Object {New-OnlyBlock $_})
$numericSourceOnly=New-OnlyProgramAtPath 'Source only localized' 'Project\Station\net-x\device-x\Source only localized' 'module-x' 'Project\Station\net-x\device-x\module-x' @(
    (New-OnlyContainer 'contenedor-fuente' $numericSourceItems 'Source'))
$numericSourceSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($numericSourceOnly))})
Assert-Only $numericSourceSnapshot.BlockInventoryComplete 'Typed source-only program is outside PLC block completeness'
Assert-Only ($numericSourceSnapshot.Blocks.Count -eq 0) 'Typed source container cannot leak numeric-looking names into PLC blocks'
Assert-Only ($numericSourceSnapshot.Programs[0].BlockInventoryStatus -eq 'NOT_APPLICABLE') 'Typed source-only program is explicitly not applicable'
Assert-Only ($numericSourceSnapshot.Programs[0].BlockInventoryReason -eq 'NO_TYPED_BLOCK_CONTAINER') 'Typed source-only inventory reason is explicit'

# A nested program is still required when COM explicitly exposes a BlockContainer.
$nestedBrokenCollection=[PSCustomObject]@{Count=2}
$nestedBrokenCollection | Add-Member ScriptMethod Item {param($Index) throw 'nested block collection unreadable'}
$nestedBrokenContainer=[PSCustomObject]@{Name='lokaler-container';Type='S7Container';ConcreteType=1138689;Next=$nestedBrokenCollection}
$nestedBroken=New-OnlyProgramAtPath 'Nested PLC localized' 'Project\Station\fieldbus\smart-controller\Nested PLC localized' 'smart-module' 'Project\Station\fieldbus\smart-controller\smart-module' @($nestedBrokenContainer)
$nestedBrokenSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($nestedBroken))})
Assert-Only (-not $nestedBrokenSnapshot.BlockInventoryComplete) 'Typed nested BlockContainer remains fail-closed when unreadable'
Assert-Only ($nestedBrokenSnapshot.Programs[0].BlockInventoryScope -eq 'REQUIRED') 'Typed nested BlockContainer cannot be excluded by hierarchy depth'
Assert-Only ($nestedBrokenSnapshot.Programs[0].BlockInventoryStatus -eq 'READ_PARTIAL') 'Unreadable nested PLC block inventory remains partial'

# Unknown structure must never be silently excluded from completeness.
$unknownChild=[PSCustomObject]@{Name='mystery-child';Next=$nestedBrokenCollection}
$uncertain=New-OnlyProgramAtPath 'Unknown localized' 'Project\Station\direct-module\Unknown localized' 'direct-module' 'Project\Station\direct-module' @($unknownChild)
$uncertainSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($uncertain))})
Assert-Only (-not $uncertainSnapshot.BlockInventoryComplete) 'Uncertain program scope fails closed when inventory is incomplete'
Assert-Only ($uncertainSnapshot.Programs[0].BlockInventoryScope -eq 'UNKNOWN') 'Uncertain program scope is recorded explicitly'
Assert-Only ($uncertainSnapshot.Programs[0].BlockInventoryStatus -eq 'READ_PARTIAL') 'Unknown incomplete scope remains READ_PARTIAL'

# Reproduce the field-relevant COM shape: the reported Count is correct, one-based
# Item access stops before the last element, and collection enumeration still yields all
# children. The historical CSV is an oracle only; production code never reads it.
function New-OnlyEnumerableProgram([string]$cpu,[string]$programName,$blockRows) {
    $values=New-Object System.Collections.ArrayList
    foreach($row in @($blockRows)) {
        [void]$values.Add([PSCustomObject]@{Name=$row.Block;Language='';KnowHowProtection=$false;IsEncrypted=$false;Size=0})
    }
    $container=[PSCustomObject]@{Name='Blocks';Type='S7Container';ConcreteType=1138689;Next=$values}
    return [PSCustomObject]@{Name=$programName;LogPath=('Project\\Station\\'+$cpu+'\\'+$programName);
        Module=[PSCustomObject]@{Name=$cpu;LogPath=('Project\\Station\\'+$cpu)};Parent=[PSCustomObject]@{Name='Project'};
        Next=(New-OnlyCollection @($container))}
}
$oraclePath=Join-Path $ExporterHome 'tests\fixtures\MACHINE_A_LEGACY_BLOCK_METADATA_ORACLE.csv'
if (Test-Path -LiteralPath $oraclePath) {
    $oracle=@(Import-Csv -LiteralPath $oraclePath)
} else {
    $oracle=@(
        [PSCustomObject]@{Program='MACHINE_A_Program_1';Block='OB1'},
        [PSCustomObject]@{Program='MACHINE_A_Program_1';Block='FB1'},
        [PSCustomObject]@{Program='MACHINE_A_Program_1';Block='DB10'},
        [PSCustomObject]@{Program='MACHINE_B_Program_1';Block='OB1'},
        [PSCustomObject]@{Program='MACHINE_B_Program_1';Block='FC2'},
        [PSCustomObject]@{Program='MACHINE_B_Program_1';Block='DB20'}
    )
}
$oraclePrograms=@($oracle | Group-Object Program)
$oracleMocks=@();$oracleCpu=0
foreach($oracleProgram in $oraclePrograms) {
    $oracleCpu++
    $oracleMocks += New-OnlyEnumerableProgram ('ORACLE_CPU_'+$oracleCpu) $oracleProgram.Name $oracleProgram.Group
}
$oracleSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection $oracleMocks)})
Assert-Only ($oracleSnapshot.BlockInventoryComplete) 'Oracle-shaped collection is complete through enumerator fallback'
foreach($oracleProgram in $oraclePrograms) {
    $expected=@($oracleProgram.Group | ForEach-Object {$_.Block} | Sort-Object)
    $actual=@($oracleSnapshot.Blocks | Where-Object {$_.Program -eq $oracleProgram.Name} | Select-Object -ExpandProperty Block | Sort-Object)
    Assert-Only ((Compare-Object -ReferenceObject $expected -DifferenceObject $actual).Count -eq 0) ('Full block-key set matches oracle for '+$oracleProgram.Name)
    $programRecord=@($oracleSnapshot.Programs | Where-Object {$_.ProgramName -eq $oracleProgram.Name})
    Assert-Only ($programRecord.Count -eq 1 -and $programRecord[0].BlockInventoryStatus -eq 'READ') ('Complete status for '+$oracleProgram.Name)
    Assert-Only ($programRecord[0].BlockInventoryReadMethod -eq 'TYPED_ENUMERATOR_FALLBACK') ('Enumerator fallback recorded for '+$oracleProgram.Name)
}
$brokenCollection=[PSCustomObject]@{Count=3}
$brokenCollection | Add-Member ScriptMethod Item {param($Index) throw 'indexed read unavailable'}
$brokenContainer=[PSCustomObject]@{Name='Blocks';Type='S7Container';ConcreteType=1138689;Next=$brokenCollection}
$brokenProgram=[PSCustomObject]@{Name='Broken';LogPath='Project\\Station\\BROKEN\\Broken';Module=[PSCustomObject]@{Name='BROKEN';LogPath='Project\\Station\\BROKEN'};Parent=[PSCustomObject]@{Name='Project'};Next=(New-OnlyCollection @($brokenContainer))}
$brokenSnapshot=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($brokenProgram))})
Assert-Only (-not $brokenSnapshot.BlockInventoryComplete -and $brokenSnapshot.Programs[0].BlockInventoryStatus -eq 'READ_PARTIAL') 'Unreadable collection remains partial without guessed blocks'
$duplicateFailed=$false
try {$null=Get-Step7IdentityOnlySnapshot ([PSCustomObject]@{Name='Project';Programs=(New-OnlyCollection @($a,$a))})}catch{$duplicateFailed=$true}
Assert-Only $duplicateFailed 'Indistinguishable objects stop capture'
$script:ComCalls=0
function New-Step7ComSession {$script:ComCalls++;throw 'No COM allowed'}
$dryDir=Join-Path ([IO.Path]::GetTempPath()) ('identity_dry_'+[Guid]::NewGuid().ToString('N'))
$dry=& (Join-Path $ExporterHome 'scripts\RunStep7IdentityOnly.ps1') -ProjectPath 'C:\fixture\p.s7p' -ProjectName 'P' -OutDir $dryDir
$dryObject=($dry -join "`n") | ConvertFrom-Json
Assert-Only ($dryObject.Mode -eq 'STEP7_IDENTITY_ONLY_DRY_RUN' -and $dryObject.SiemensSessions -eq 0) 'Default wrapper is dry run'
Assert-Only (-not (Test-Path -LiteralPath $dryDir)) 'Dry run creates no output'
Assert-Only ($script:ComCalls -eq 0 -and $script:ForbiddenExportCalls -eq 0) 'Mocks prove no COM/source operation'
# AST guard supplements the executable mock: no source export call in either identity entry point.
foreach($name in @('Step7IdentityOnly.ps1','ExportStep7IdentityOnly.ps1','RunStep7IdentityOnly.ps1')) {
    $tokens=$null;$errors=$null
    $tree=[Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot $name),[ref]$tokens,[ref]$errors)
    Assert-Only (@($errors).Count -eq 0) ('Parse '+$name)
    $forbidden=@($tree.FindAll({param($n) $n -is [Management.Automation.Language.InvokeMemberExpressionAst] -and
        (''+$n.Member.Value) -match '^(GenerateSource|Export|Save|Compile|Download|Upload)$'},$true))
    Assert-Only ($forbidden.Count -eq 0) ('No prohibited source/project method '+$name)
}
[PSCustomObject]@{Suite='IdentityOnly';Passed=$script:IdentityOnlyAssertions;SiemensSessions=0;GenerateSourceCalls=$script:ForbiddenExportCalls;LiveSiemensValidation=$false}
