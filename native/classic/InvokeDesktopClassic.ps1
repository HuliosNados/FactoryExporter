param([Parameter(Mandatory=$true)][string]$PayloadPath,[Parameter(Mandatory=$true)][string]$ArgumentsPath,[Parameter(Mandatory=$true)][string]$FailurePath)
$ErrorActionPreference='Stop'
try {
    $document=Get-Content -LiteralPath $ArgumentsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $payloadArguments=@{}
    foreach($property in $document.PSObject.Properties) {$payloadArguments[$property.Name]=$property.Value}
    & $PayloadPath @payloadArguments
    exit $LASTEXITCODE
} catch {
    $failure=[ordered]@{schema='factory-classic-worker-failure-v1';message=$_.Exception.Message;location=$_.InvocationInfo.PositionMessage;stack=$_.ScriptStackTrace;error_id=$_.FullyQualifiedErrorId;exception_type=$_.Exception.GetType().FullName}
    [IO.File]::WriteAllText($FailurePath,($failure|ConvertTo-Json -Depth 5),(New-Object Text.UTF8Encoding($false)))
    exit 1
}
