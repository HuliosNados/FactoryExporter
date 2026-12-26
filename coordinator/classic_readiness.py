"""Shared Classic environment validation and workspace-owned static diagnostics.

Historical package self-tests describe a release. They are never mutable global
admission state. Workspace reports are checked against their own recorded bytes.
"""
from .files import atomic_json, digest, read_json, relative_posix, within


def validate_environment(workspace, profile, registration, fingerprint, *, legacy=False):
    """Validate environment facts and local evidence without pinning source code.

    Legacy profiles may lack a workspace self-test reference: their existing
    controls report is sufficient. No report inside the installed app is read.
    Returns the profile; malformed or modified evidence raises ValueError/OSError.
    """
    fresh='CLASSIC_LEGACY_FRESH_READINESS_REQUIRED' if legacy else 'CLASSIC_FRESH_WINDOWS_READINESS_REQUIRED'
    if (profile.get('status')!='WINDOWS_STATIC_CHECKS_PASS'
            or profile.get('machine_fingerprint')!=fingerprint
            or (legacy and profile.get('source_mode')!='ORIGINAL')):
        raise ValueError(fresh)
    if profile.get('registration')!=registration:
        raise ValueError(fresh if legacy else 'CLASSIC_COM_REGISTRATION_CHANGED')
    control=profile['controls' if legacy else 'desktop_self_test']
    error='CLASSIC_LEGACY_READINESS_CHANGED' if legacy else 'CLASSIC_DESKTOP_WINDOWS_TEST_REQUIRED'
    path=within(workspace,control['path'])
    if digest(path)!=control['sha256']:raise ValueError(error)
    report=read_json(path)
    if report.get('Completed') is not True or report.get('NativeCalls')!=0 or report.get('Errors'):
        raise ValueError(error)
    reference=profile.get('base_self_test') if legacy else profile.get('self_test')
    if reference:
        path=within(workspace,reference['path'])
        if digest(path)!=reference['sha256']:raise ValueError('CLASSIC_WINDOWS_SELF_TEST_REQUIRED')
        report=read_json(path)
        if report.get('Completed') is not True or report.get('Errors'):
            raise ValueError('CLASSIC_WINDOWS_SELF_TEST_REQUIRED')
    return profile


def check_syntax(workspace, job, scripts, emit):
    """Parse installed/generated PowerShell without COM or package regression runs.

    All generated inputs, scripts and reports belong to this workspace job.
    The PowerShell parser does not execute the inspected scripts.
    """
    from .classic_execution import powershell, run_hidden
    inputs=job/'SYNTAX_INPUTS.json'; report=job/'SYNTAX.json'; checker=job/'CheckSyntax.ps1'
    atomic_json(inputs,dict(scripts=[str(p) for p in scripts],result=str(report)))
    checker.write_text('''param([string]$InputsPath)
$ErrorActionPreference='Stop'
$spec=Get-Content -Raw -LiteralPath $InputsPath | ConvertFrom-Json
$problems=@();$hashes=@{}
foreach($path in $spec.scripts){
  $tokens=$null;$errors=$null
  $null=[System.Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
  foreach($e in $errors){$problems+=(''+$path+': '+$e.Message)}
  $hashes[$path]=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
@{Completed=($problems.Count -eq 0);NativeCalls=0;Errors=$problems;Warnings=@();Runtime='WindowsPowerShell5.1';InputHashes=$hashes} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $spec.result -Encoding UTF8
if($problems.Count){exit 1}
''',encoding='utf-8-sig')
    result=run_hidden(powershell(False),['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
        '-File',str(checker),'-InputsPath',str(inputs)],job,workspace,emit,lambda:False,
        timeout=120,native=False,operation='check')
    doc=read_json(report)
    if result['worker_exit']!=0 or doc.get('Completed') is not True or doc.get('Errors'):
        raise ValueError('CLASSIC_STATIC_SYNTAX_CHECK_FAILED')
    return {'path':relative_posix(report,workspace),'sha256':digest(report)}


def native_observation(workspace, profile):
    """Report optional historical native evidence without using it as admission.

    Invalid observations are returned as warnings. Every actual export still
    verifies its own source preservation, result bytes and process cleanup.
    """
    ref=profile.get('native_canary')
    if not ref:return False,None
    try:
        path=within(workspace,ref['path'])
        if digest(path)!=ref['sha256']:raise ValueError('CLASSIC_NATIVE_CANARY_CHANGED')
        proof=read_json(path)
        valid=(proof.get('cleanup_proven') is True and proof.get('source_unchanged') is True
            and proof.get('native_calls')==1 and proof.get('worker_exit') in (0,22))
        return valid,None if valid else 'CLASSIC_NATIVE_CANARY_NOT_PROVEN'
    except (OSError,ValueError,KeyError,TypeError) as error:
        return False,'CLASSIC_NATIVE_OBSERVATION_UNAVAILABLE: '+str(error)
