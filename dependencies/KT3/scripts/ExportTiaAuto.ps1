param(
    [Parameter(Mandatory=$true)][string]$ProjectPath,
    [Parameter(Mandatory=$true)][string]$ProjectType,
    [Parameter(Mandatory=$true)][string]$OutDir
)

$ErrorActionPreference = 'Stop'

function FullPath([string]$p) {
    $p = ('' + $p).Trim().Trim('"')
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return [IO.Path]::GetFullPath($p)
}

function SafeName([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { return 'unnamed' }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s = $s.Replace([string]$c, '_') }
    $s = $s.Trim()
    if ($s.Length -gt 100) { $s = $s.Substring(0,100) }
    return $s
}

function ShortHash([string]$text) {
    $sha = [Security.Cryptography.SHA1]::Create()
    try {
        $b = [Text.Encoding]::UTF8.GetBytes($text)
        $h = $sha.ComputeHash($b)
        return ((($h | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0,8))
    } finally { $sha.Dispose() }
}

function Get-ShortFinalXmlPath([string]$targetDir,[string]$typeName,[string]$name,[string]$logicalPath) {
    $cat = SafeName $typeName
    $base = (SafeName $name) + '_' + (ShortHash $logicalPath) + '.xml'
    $normal = Join-Path (Join-Path $targetDir $cat) $base
    if ($normal.Length -le 220) { return $normal }

    # Keep persistent output below legacy MAX_PATH-sensitive Siemens/.NET code paths.
    # Long objects are flattened into one deterministic short-path folder.
    $prefix = SafeName $typeName
    if ($prefix.Length -gt 18) { $prefix = $prefix.Substring(0,18) }
    return (Join-Path $script:ShortExportRoot ($prefix + '_' + (ShortHash ($logicalPath + '|' + $name)) + '.xml'))
}

function Get-TempXmlPath([string]$logicalPath) {
    return (Join-Path $script:TempExportRoot ((ShortHash ($logicalPath + '|' + [Guid]::NewGuid().ToString('N'))) + '.xml'))
}

function Get-CanonicalXmlSha256([string]$path) {
    try {
        # Openness writes a fresh <Created> timestamp on every Export call. The same
        # engineering object reached through two collections would otherwise hash differently.
        $text = [IO.File]::ReadAllText($path)
        $text = [regex]::Replace($text, '<Created>.*?</Created>', '<Created/>', [Text.RegularExpressions.RegexOptions]::Singleline)
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $bytes = [Text.Encoding]::UTF8.GetBytes($text)
            $hash = $sha.ComputeHash($bytes)
            return (($hash | ForEach-Object { $_.ToString('x2') }) -join '')
        } finally { $sha.Dispose() }
    } catch { return '' }
}

function Log([string]$s) {
    $line = ('{0:yyyy-MM-dd HH:mm:ss}  {1}' -f (Get-Date), $s)
    $line | Tee-Object -FilePath $script:LogPath -Append | Write-Host
}

function Get-Prop($obj,[string]$name) {
    if ($null -eq $obj) { return $null }
    try {
        $p = $obj.GetType().GetProperty($name)
        if ($null -eq $p) { return $null }
        return $p.GetValue($obj,$null)
    } catch { return $null }
}

function Get-DisplayName($obj) {
    $n = Get-Prop $obj 'Name'
    if ($null -ne $n -and -not [string]::IsNullOrWhiteSpace([string]$n)) { return [string]$n }
    try { return $obj.GetType().Name } catch { return 'unnamed' }
}

function Get-DesiredVersion([string]$type) {
    switch ($type.ToUpperInvariant()) {
        'TIA_V13' { return '13' }
        'TIA_V14' { return '14' }
        'TIA_V15' { return '15' }
        'TIA_V15_1' { return '15.1' }
        'TIA_V16' { return '16' }
        'TIA_V17' { return '17' }
        'TIA_V18' { return '18' }
        'TIA_V19' { return '19' }
        'TIA_V20' { return '20' }
        default { return '' }
    }
}

function Find-PublicApi([string]$desired) {
    $roots = @(
        'C:\Program Files\Siemens\Automation',
        'C:\Program Files (x86)\Siemens\Automation'
    )
    $cands = @()
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        try {
            foreach ($portal in (Get-ChildItem -LiteralPath $root -Directory -Filter 'Portal V*' -ErrorAction SilentlyContinue)) {
                $pub = Join-Path $portal.FullName 'PublicAPI'
                if (-not (Test-Path -LiteralPath $pub)) { continue }
                $dirs = @((Get-Item -LiteralPath $pub)) + @(Get-ChildItem -LiteralPath $pub -Directory -ErrorAction SilentlyContinue)
                foreach ($d in $dirs) {
                    $dll = Join-Path $d.FullName 'Siemens.Engineering.dll'
                    if (-not (Test-Path -LiteralPath $dll)) { continue }
                    $portalName = $portal.Name
                    $apiName = $d.Name
                    $portalExact = $false
                    $apiExact = $false
                    if ($desired -eq '15.1') {
                        $portalExact = ($portalName -match '(?i)^Portal V15[_\.]1$')
                        $apiExact = ($apiName -match '(?i)^V15\.1$')
                    } elseif (-not [string]::IsNullOrEmpty($desired)) {
                        $portalExact = ($portalName -match ('(?i)^Portal V' + [regex]::Escape($desired) + '$'))
                        $apiExact = ($apiName -match ('(?i)^V' + [regex]::Escape($desired) + '(?:\.0)?(?:\s*SP[0-9]+)?$'))
                    }
                    # Never borrow an old-version API hosted by a newer Portal.
                    # Field evidence: V14 API under Portal V15 starts product V15 and .ap14 refuses to open.
                    if (-not [string]::IsNullOrEmpty($desired) -and (-not $portalExact -or -not $apiExact)) { continue }
                    $cands += [PSCustomObject]@{Path=$d.FullName;Dll=$dll;Portal=$portalName;Api=$apiName}
                }
            }
        } catch {}
    }
    if ($cands.Count -eq 0) { return $null }
    return ($cands | Sort-Object Path | Select-Object -First 1)
}

function Get-SafeAssemblyTypes($assembly) {
    try { return @($assembly.GetTypes()) }
    catch [System.Reflection.ReflectionTypeLoadException] { return @($_.Exception.Types | Where-Object { $null -ne $_ }) }
    catch { return @() }
}

function Get-LoadedTypeByFullName([string]$fullName) {
    foreach ($asm in [AppDomain]::CurrentDomain.GetAssemblies()) {
        try {
            $t = $asm.GetType($fullName,$false)
            if ($null -ne $t) { return $t }
        } catch {}
    }
    return $null
}

# Resolve Siemens Openness dependencies from the selected PublicAPI directory.
# This is required on systems with several TIA versions installed side-by-side.
$ResolverCode = @"
using System;
using System.IO;
using System.Reflection;

public static class FactoryTiaAssemblyResolverV0632
{
    private static string ApiPath;
    private static ResolveEventHandler Handler;

    private static Assembly Resolve(object sender, ResolveEventArgs args)
    {
        try
        {
            string name = new AssemblyName(args.Name).Name + ".dll";
            string path = Path.Combine(ApiPath, name);
            if (File.Exists(path)) return Assembly.LoadFrom(path);
        }
        catch { }
        return null;
    }

    public static void Install(string apiPath)
    {
        ApiPath = apiPath;
        if (Handler == null)
        {
            Handler = Resolve;
            AppDomain.CurrentDomain.AssemblyResolve += Handler;
        }
    }
}
"@

try { Add-Type -TypeDefinition $ResolverCode -Language CSharp -ErrorAction Stop }
catch { if ($_.Exception.Message -notmatch 'already exists') { throw } }

# Keep all strict FileInfo handling inside CLR code so PowerShell's adapter cannot wrap it.
$BridgeCode = @"
using System;
using System.IO;
using System.Reflection;

public static class FactoryTiaBridge
{
    private static object Unwrap(object value)
    {
        if (value == null) return null;
        for (int i = 0; i < 4; i++)
        {
            Type t = value.GetType();
            if (t.FullName != "System.Management.Automation.PSObject") break;
            PropertyInfo p = t.GetProperty("BaseObject", BindingFlags.Instance | BindingFlags.Public);
            if (p == null) break;
            object next = p.GetValue(value, null);
            if (next == null || Object.ReferenceEquals(next, value)) break;
            value = next;
        }
        return value;
    }

    public static object OpenProject(object projects, string projectPath)
    {
        object target = Unwrap(projects);
        if (target == null) throw new InvalidOperationException("Projects object is null");
        foreach (MethodInfo m in target.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public))
        {
            if (m.Name != "Open") continue;
            ParameterInfo[] p = m.GetParameters();
            if (p.Length == 1 && p[0].ParameterType == typeof(FileInfo))
            {
                return m.Invoke(target, new object[] { new FileInfo(projectPath) });
            }
        }
        throw new MissingMethodException("No Projects.Open(System.IO.FileInfo) overload found");
    }

    public static string Export(object candidate, string filePath)
    {
        try
        {
            object target = Unwrap(candidate);
            if (target == null) return "Target is null";
            foreach (MethodInfo m in target.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public))
            {
                if (m.Name != "Export") continue;
                ParameterInfo[] p = m.GetParameters();
                if (p.Length != 2) continue;
                if (p[0].ParameterType != typeof(FileInfo)) continue;
                if (!p[1].ParameterType.IsEnum) continue;
                DirectoryInfo dir = new FileInfo(filePath).Directory;
                if (dir != null && !dir.Exists) dir.Create();
                object opt = Enum.Parse(p[1].ParameterType, "WithDefaults", true);
                m.Invoke(target, new object[] { new FileInfo(filePath), opt });
                return null;
            }
            return "No Export(FileInfo, enum) overload";
        }
        catch (TargetInvocationException tie)
        {
            Exception e = tie.InnerException ?? tie;
            return e.GetType().FullName + ": " + e.Message;
        }
        catch (Exception e)
        {
            return e.GetType().FullName + ": " + e.Message;
        }
    }
}
"@

try { Add-Type -TypeDefinition $BridgeCode -Language CSharp -ErrorAction Stop }
catch { if ($_.Exception.Message -notmatch 'already exists') { throw } }

function Get-SoftwareContainerService($deviceItem,$softwareContainerType) {
    try {
        $generic = $deviceItem.GetType().GetMethods() | Where-Object {
            $_.Name -eq 'GetService' -and $_.IsGenericMethodDefinition -and
            $_.GetGenericArguments().Count -eq 1 -and $_.GetParameters().Count -eq 0
        } | Select-Object -First 1
        if ($null -eq $generic) { return $null }
        $closed = $generic.MakeGenericMethod(@($softwareContainerType))
        return $closed.Invoke($deviceItem,$null)
    } catch { return $null }
}

function Walk-DeviceItems($items,$softwareContainerType,[ref]$targets,[string]$path='') {
    foreach ($di in $items) {
        $name = Get-DisplayName $di
        $here = if ([string]::IsNullOrWhiteSpace($path)) { $name } else { $path + '/' + $name }
        $container = Get-SoftwareContainerService $di $softwareContainerType
        if ($null -ne $container) {
            $software = Get-Prop $container 'Software'
            if ($null -ne $software) {
                $targets.Value += [PSCustomObject]@{DeviceItem=$di;Software=$software;Path=$here;SoftwareType=$software.GetType().FullName}
                Log ('Software: ' + $here + ' -> ' + $software.GetType().FullName)
            }
        }
        $children = Get-Prop $di 'DeviceItems'
        if ($null -ne $children) { Walk-DeviceItems $children $softwareContainerType $targets $here }
    }
}

$script:Visited = New-Object 'System.Collections.Generic.HashSet[int]'
$script:Meta = [System.Collections.Generic.List[object]]::new()
$script:Exported = 0
$script:Failed = 0
$script:DuplicatesSkipped = 0
$script:CoveredChildExportsSkipped = 0
$script:ExportHashes = @{}

function Is-InterestingProperty([string]$name) {
    return ($name -match '(?i)Block|Group|Folder|Screen|Template|Popup|Slide|Script|Tag|Text|Graphic|List|Connection|Cycle|DataType|Recipe|Alarm|Table|Program')
}

function Walk-SiemensObject($obj,[string]$path,[string]$targetDir,[int]$depth=0) {
    if ($null -eq $obj -or $depth -gt 12) { return }
    $hash = [System.Runtime.CompilerServices.RuntimeHelpers]::GetHashCode($obj)
    if ($script:Visited.Contains($hash)) { return }
    [void]$script:Visited.Add($hash)

    try { $type = $obj.GetType() } catch { return }
    $name = Get-DisplayName $obj
    $script:Meta.Add([PSCustomObject]@{Path=$path;Name=$name;Type=$type.FullName})

    # TagTable export already serializes all child HMI tags, including logical address,
    # datatype, cycle, connection and multilingual metadata. Exporting each child Tag
    # again is redundant and caused 447/863 repeated EngineeringTargetInvocationException
    # failures in the field. Keep the Tag object in inventory, but do not export it twice.
    if ($type.FullName -eq 'Siemens.Engineering.Hmi.Tag.Tag') {
        $script:CoveredChildExportsSkipped++
        return
    }

    $hasExport = $false
    try { $hasExport = (@($type.GetMethods() | Where-Object { $_.Name -eq 'Export' }).Count -gt 0) } catch {}
    if ($hasExport) {
        # Siemens Openness can reject otherwise valid objects when the destination
        # path itself is too long. Export to a short TEMP path first, then move the
        # unique XML into the persistent output tree.
        $file = Get-ShortFinalXmlPath $targetDir $type.Name $name $path

        # Field finding: V15/V15.1 PLC objects repeatedly returned
        # SpecificPathException when exported through the temporary staging path.
        # Earlier HMI exports on the same Portal versions were reliable when
        # exporting directly to the persistent absolute FileInfo path.
        # V17+ keeps the temp-then-move path because it is tolerant of specific paths.
        $directPre17 = ($script:ApiMajor -gt 0 -and $script:ApiMajor -lt 17)
        $exportPath = $file
        if (-not $directPre17) { $exportPath = Get-TempXmlPath $path }

        try {
            $dest = Split-Path -Parent $exportPath
            New-Item -ItemType Directory -Force -Path $dest | Out-Null
        } catch {}

        $err = [FactoryTiaBridge]::Export($obj,$exportPath)
        if ([string]::IsNullOrWhiteSpace([string]$err)) {
            $xmlHash = Get-CanonicalXmlSha256 $exportPath
            if (-not [string]::IsNullOrWhiteSpace($xmlHash) -and $script:ExportHashes.ContainsKey($xmlHash)) {
                $script:DuplicatesSkipped++
                try { Remove-Item -LiteralPath $exportPath -Force -ErrorAction SilentlyContinue } catch {}
                Log ('Duplicate XML skipped: ' + $path + ' == ' + $script:ExportHashes[$xmlHash])
            } else {
                try {
                    if (-not $directPre17) {
                        $dest = Split-Path -Parent $file
                        New-Item -ItemType Directory -Force -Path $dest | Out-Null
                        Move-Item -LiteralPath $exportPath -Destination $file -Force
                    }
                    if (-not [string]::IsNullOrWhiteSpace($xmlHash)) { $script:ExportHashes[$xmlHash] = $file }
                    $script:Exported++
                } catch {
                    $script:Failed++
                    Log ('Export persist failed: ' + $path + ' | ' + $_.Exception.Message)
                    try { Remove-Item -LiteralPath $exportPath -Force -ErrorAction SilentlyContinue } catch {}
                }
            }
        } else {
            # Compatibility fallback for pre-V17: if Siemens still reports
            # SpecificPathException, retry once into a very short public path.
            if ($directPre17 -and ('' + $err) -match '(?i)specific path') {
                $compatRoot = Join-Path $env:PUBLIC 'FactoryTiaTmp'
                try { New-Item -ItemType Directory -Force -Path $compatRoot | Out-Null } catch {}
                $compatFile = Join-Path $compatRoot ((ShortHash ($path + '|' + [Guid]::NewGuid().ToString('N'))) + '.xml')
                Log ('Pre-V17 specific-path retry: ' + $path)
                $err2 = [FactoryTiaBridge]::Export($obj,$compatFile)
                if ([string]::IsNullOrWhiteSpace([string]$err2) -and (Test-Path -LiteralPath $compatFile)) {
                    $xmlHash = Get-CanonicalXmlSha256 $compatFile
                    if (-not [string]::IsNullOrWhiteSpace($xmlHash) -and $script:ExportHashes.ContainsKey($xmlHash)) {
                        $script:DuplicatesSkipped++
                        Remove-Item -LiteralPath $compatFile -Force -ErrorAction SilentlyContinue
                        Log ('Duplicate XML skipped: ' + $path + ' == ' + $script:ExportHashes[$xmlHash])
                    } else {
                        $dest = Split-Path -Parent $file
                        New-Item -ItemType Directory -Force -Path $dest | Out-Null
                        Move-Item -LiteralPath $compatFile -Destination $file -Force
                        if (-not [string]::IsNullOrWhiteSpace($xmlHash)) { $script:ExportHashes[$xmlHash] = $file }
                        $script:Exported++
                    }
                } else {
                    $script:Failed++
                    Log ('Export failed: ' + $path + ' | first=' + $err + ' | compat=' + $err2)
                    Remove-Item -LiteralPath $compatFile -Force -ErrorAction SilentlyContinue
                }
            } else {
                $script:Failed++
                Log ('Export failed: ' + $path + ' | ' + $err)
            }
            try {
                if (-not $directPre17) { Remove-Item -LiteralPath $exportPath -Force -ErrorAction SilentlyContinue }
            } catch {}
        }
    }

    try { $props = @($type.GetProperties()) } catch { $props = @() }
    foreach ($p in $props) {
        if ($p.GetIndexParameters().Count -ne 0) { continue }
        $pname = $p.Name
        if (-not (Is-InterestingProperty $pname)) { continue }
        if ($pname -match '(?i)^Parent$|^Project$|^TiaPortal$|^Device$') { continue }
        try { $v = $p.GetValue($obj,$null) } catch { continue }
        if ($null -eq $v -or $v -is [string]) { continue }

        if ($v -is [System.Collections.IEnumerable]) {
            $idx = 0
            foreach ($child in $v) {
                if ($null -eq $child) { continue }
                try { $ns = $child.GetType().Namespace } catch { $ns = '' }
                if ($ns -and $ns.StartsWith('Siemens.Engineering')) {
                    Walk-SiemensObject $child ($path + '/' + $pname + '[' + $idx + ']') $targetDir ($depth+1)
                }
                $idx++
            }
        } else {
            try { $ns = $v.GetType().Namespace } catch { $ns = '' }
            if ($ns -and $ns.StartsWith('Siemens.Engineering')) {
                Walk-SiemensObject $v ($path + '/' + $pname) $targetDir ($depth+1)
            }
        }
    }
}

$ProjectPath = FullPath $ProjectPath
$OutDir = FullPath $OutDir
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$exportRoot = Join-Path $OutDir 'tia_openness'
New-Item -ItemType Directory -Force -Path $exportRoot | Out-Null
$script:ShortExportRoot = Join-Path $exportRoot '_short'
New-Item -ItemType Directory -Force -Path $script:ShortExportRoot | Out-Null
$script:TempExportRoot = Join-Path $env:TEMP ('FactoryTia_' + $PID)
New-Item -ItemType Directory -Force -Path $script:TempExportRoot | Out-Null
$script:LogPath = Join-Path $OutDir 'TIA_OPENNESS_LOG.txt'
Remove-Item $script:LogPath -ErrorAction SilentlyContinue

$desired = Get-DesiredVersion $ProjectType
$script:ApiMajor = 0
try { $script:ApiMajor = [int]([double]$desired) } catch {}
Log ('Factory Exporter v0.7.1 built-in TIA Openness')
Log ('Project=' + $ProjectPath)
Log ('ProjectType=' + $ProjectType + ' desired API=' + $desired)

$api = Find-PublicApi $desired
if ($null -eq $api) {
    Log ('No matching TIA PublicAPI found for ' + $ProjectType)
    exit 31
}
Log ('PublicAPI=' + $api.Path)

[FactoryTiaAssemblyResolverV0632]::Install($api.Path)
# Load only the main assembly. All dependencies are resolved lazily from this exact PublicAPI.
$engAsm = [Reflection.Assembly]::LoadFrom($api.Dll)
$TiaPortalType = $engAsm.GetType('Siemens.Engineering.TiaPortal',$true)
$modeType = $engAsm.GetType('Siemens.Engineering.TiaPortalMode',$true)
$mode = [Enum]::Parse($modeType,'WithoutUserInterface',$true)
$ctor = $TiaPortalType.GetConstructor([Type[]]@($modeType))
if ($null -eq $ctor) { throw 'TiaPortal(TiaPortalMode) constructor not found.' }

$tia = $null
$project = $null
try {
    Log 'Starting TIA Portal without user interface...'
    $tia = $ctor.Invoke([object[]]@($mode))
    try {
        $projectsProp = $tia.GetType().GetProperty('Projects')
        if ($null -eq $projectsProp) { throw 'TiaPortal.Projects property not found.' }
        $projects = $projectsProp.GetValue($tia,$null)
    }
    catch [System.Reflection.TargetInvocationException] {
        $real = $_.Exception.InnerException
        if ($null -eq $real) { $real = $_.Exception }
        throw ('TiaPortal.Projects getter failed: ' + $real.GetType().FullName + ': ' + $real.Message)
    }
    if ($null -eq $projects) { throw 'TiaPortal.Projects returned null.' }
    Log 'Opening project read-only-by-policy (no Save/Compile/Download calls)...'
    $project = [FactoryTiaBridge]::OpenProject($projects,$ProjectPath)
    if ($null -eq $project) { throw 'Project open returned null.' }
    Log ('Opened project: ' + (Get-DisplayName $project))

    $softwareContainerType = Get-LoadedTypeByFullName 'Siemens.Engineering.HW.Features.SoftwareContainer'
    if ($null -eq $softwareContainerType) {
        foreach ($asm in [AppDomain]::CurrentDomain.GetAssemblies()) {
            foreach ($t in (Get-SafeAssemblyTypes $asm)) {
                if ($t.Name -eq 'SoftwareContainer') { $softwareContainerType=$t; break }
            }
            if ($null -ne $softwareContainerType) { break }
        }
    }
    if ($null -eq $softwareContainerType) { throw 'SoftwareContainer type not found.' }

    $targets = @()
    $devices = Get-Prop $project 'Devices'
    foreach ($dev in $devices) {
        $items = Get-Prop $dev 'DeviceItems'
        if ($null -ne $items) { Walk-DeviceItems $items $softwareContainerType ([ref]$targets) (Get-DisplayName $dev) }
    }

    $targets | Select-Object Path,SoftwareType | Export-Csv -NoTypeInformation -Encoding UTF8 -Path (Join-Path $exportRoot 'SOFTWARE_TARGETS.csv')
    Log ('Software targets=' + $targets.Count)
    if ($targets.Count -eq 0) { throw 'No PLC/HMI software targets found.' }

    $i = 0
    foreach ($t in $targets) {
        $i++
        $dir = Join-Path $exportRoot (('SW_{0:00}_' -f $i) + (SafeName (Get-DisplayName $t.DeviceItem)))
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        Walk-SiemensObject $t.Software ('Software/' + $t.Path) $dir 0
    }

    $script:Meta | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 (Join-Path $exportRoot 'OBJECT_INVENTORY.json')
    @(
        'Factory Exporter v0.7.1 TIA Openness',
        ('Generated=' + (Get-Date)),
        ('Project=' + $ProjectPath),
        ('ProjectType=' + $ProjectType),
        ('PublicAPI=' + $api.Path),
        ('SoftwareTargets=' + $targets.Count),
        ('ObjectsVisited=' + $script:Meta.Count),
        ('XMLExported=' + $script:Exported),
        ('ExportFailures=' + $script:Failed),
        ('DuplicateXMLSkipped=' + $script:DuplicatesSkipped),
        ('CoveredChildExportsSkipped=' + $script:CoveredChildExportsSkipped),
        '',
        'Policy: no project Save, Compile, Download, Upload, Force or CPU control calls are made.'
    ) | Set-Content -Encoding UTF8 (Join-Path $exportRoot 'EXPORT_SUMMARY.txt')

    Log ('Finished. XML exported=' + $script:Exported + ' duplicates=' + $script:DuplicatesSkipped + ' failures=' + $script:Failed)
    if ($script:Exported -le 0) { exit 34 }
    if ($script:Failed -gt 0) { exit 35 }
    exit 0
}
catch {
    $msg = $_.Exception.Message
    if ($null -ne $_.Exception.InnerException) { $msg += ' | Inner: ' + $_.Exception.InnerException.Message }
    Log ('FATAL: ' + $msg)
    exit 33
}
finally {
    if ($null -ne $project) {
        try {
            $close = $project.GetType().GetMethod('Close',[Type[]]@())
            if ($null -ne $close) { [void]$close.Invoke($project,$null) }
        } catch {}
    }
    if ($null -ne $tia) { try { $tia.Dispose() } catch {} }
    if (-not [string]::IsNullOrWhiteSpace($script:TempExportRoot)) {
        try { Remove-Item -LiteralPath $script:TempExportRoot -Recurse -Force -ErrorAction SilentlyContinue } catch {}
    }
}
