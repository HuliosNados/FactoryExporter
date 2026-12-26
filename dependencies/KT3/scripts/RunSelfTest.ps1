param([string]$ExporterHome='')
$ErrorActionPreference='Stop'
if([string]::IsNullOrWhiteSpace($ExporterHome)){$ExporterHome=Split-Path -Parent $PSScriptRoot}
$ExporterHome=($ExporterHome.ToString()).Trim()
$quote=[char]34
if($ExporterHome.Length -ge 2 -and $ExporterHome[0] -eq $quote -and $ExporterHome[$ExporterHome.Length-1] -eq $quote){
    $ExporterHome=$ExporterHome.Substring(1,$ExporterHome.Length-2)
}
$ExporterHome=[IO.Path]::GetFullPath($ExporterHome)
if(-not (Test-Path -LiteralPath $ExporterHome)){throw "ExporterHome does not exist: [$ExporterHome]"}

$logDir=Join-Path $ExporterHome 'validation\selftest_logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp=Get-Date -Format 'yyyyMMdd_HHmmss'
$logPath=Join-Path $logDir ('selftest_'+$stamp+'.log')
$validator=Join-Path $ExporterHome 'scripts\ValidatePackage.ps1'
$ps64=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
if(-not (Test-Path -LiteralPath $ps64)){$ps64='powershell.exe'}
if(-not (Test-Path -LiteralPath $validator)){throw "Validator does not exist: [$validator]"}

# Windows PowerShell 5.1 converts native stderr redirected with 2>&1 into
# ErrorRecord objects. Python unittest writes normal progress to stderr, so
# piping the child process through Tee-Object under ErrorActionPreference=Stop
# can abort a healthy self-test. Capture stdout/stderr at the process boundary
# instead, then write/display the raw text after the child exits.
$tmpBase='factory_exporter_selftest_'+[Guid]::NewGuid().ToString('N')
$tmpOut=Join-Path $env:TEMP ($tmpBase+'_stdout.log')
$tmpErr=Join-Path $env:TEMP ($tmpBase+'_stderr.log')

Write-Host ('Self-test log: '+$logPath)
Write-Host 'Running package validator...'
try {
    $argLine='-NoProfile -ExecutionPolicy Bypass -File "{0}" -ExporterHome "{1}"' -f $validator,$ExporterHome
    $proc=Start-Process -FilePath $ps64 -ArgumentList $argLine -NoNewWindow -Wait -PassThru -RedirectStandardOutput $tmpOut -RedirectStandardError $tmpErr
    $code=$proc.ExitCode

    $stdout=''
    $stderr=''
    if(Test-Path -LiteralPath $tmpOut){$stdout=[IO.File]::ReadAllText($tmpOut)}
    if(Test-Path -LiteralPath $tmpErr){$stderr=[IO.File]::ReadAllText($tmpErr)}

    $utf8NoBom=New-Object System.Text.UTF8Encoding($false)
    $combined=''
    if(-not [string]::IsNullOrEmpty($stdout)){$combined+=$stdout}
    if(-not [string]::IsNullOrEmpty($stderr)){
        if($combined.Length -gt 0 -and -not $combined.EndsWith("`n")){$combined+="`r`n"}
        $combined+=$stderr
    }
    [IO.File]::WriteAllText($logPath,$combined,$utf8NoBom)

    if(-not [string]::IsNullOrEmpty($stdout)){Write-Host ($stdout.TrimEnd("`r","`n"))}
    if(-not [string]::IsNullOrEmpty($stderr)){Write-Host ($stderr.TrimEnd("`r","`n"))}

    Write-Host ('Self-test exit code: '+$code)
    Write-Host ('Self-test log saved: '+$logPath)
    exit $code
}
finally {
    Remove-Item -LiteralPath $tmpOut,$tmpErr -Force -ErrorAction SilentlyContinue
}
