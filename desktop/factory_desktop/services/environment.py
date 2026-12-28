"""Read-only, independent engineering capability checks. Never starts Siemens."""
import os,sys,platform,ntpath
from pathlib import Path
from coordinator.files import read_json,digest,within

def probe_environment(workspace):
    from coordinator.classic_context import registration
    from coordinator.classic_native_reader import probe_native_reader_status
    from coordinator.classic_overlay import ENGINE,verify_engine
    from coordinator.native_context import machine_fingerprint,validate_c3_workspace,require_effective_openness_token
    from coordinator.settings import load_settings
    from coordinator.starter_readiness import probe_starter_status
    root=Path(workspace)
    native_reader=probe_native_reader_status(root)
    classic={'available':False,'static_ready':False,'native_qualified':False,'reasons':[],
             'engine':native_reader['engine'],'native_reader':native_reader}
    tia={'portal_available':False,'apis':{},'portal_paths':[],'openness_member':False,'fixed_workspace':False}
    from coordinator.winccflex_readiness import probe_winccflex_status
    winccflex=probe_winccflex_status(root)
    starter=probe_starter_status(root)
    if os.name!='nt':
        classic['reasons'].append('Нужна Windows с STEP7 / Simatic Manager')
        return {'platform':platform.system(),'classic':classic,'classic_native':native_reader,'tia':tia,'starter':starter,'winccflex':winccflex}
    if native_reader['engine'] == 'com_legacy':
        try:
            reg=registration();manager=Path(reg['dll_path']).parent/'S7tgtopx.exe'
            classic.update(registration=reg,manager_path=str(manager),available=manager.is_file())
            if not classic['available']:classic['reasons'].append('Не найден файл Simatic Manager: '+str(manager))
        except (OSError,ValueError,RuntimeError) as e:classic['reasons'].append('Не установлен STEP7 / Simatic Manager или COM: '+str(e))
        if classic['available']:
            try:
                settings=load_settings(root)
                if not settings.classic_enabled:raise ValueError('Запусти проверку среды Simatic Manager')
                profile=read_json(within(root,'config/classic/readiness.json'))
                verify_engine()
                from coordinator.classic_readiness import validate_environment
                validate_environment(root,profile,reg,machine_fingerprint())
                classic.update(static_ready=True,first_project_id=profile.get('canary_descriptor_id'))
                from coordinator.classic_readiness import native_observation
                qualified,warning=native_observation(root,profile)
                classic['native_qualified']=qualified
                if warning:classic['diagnostic_warning']=warning
            except (OSError,ValueError,KeyError,RuntimeError) as e:classic['reasons'].append(str(e));classic['static_ready']=False
    from coordinator.tia_v17 import direct_worker_available, installed_api_directories, environment_api
    api_directories=installed_api_directories()
    tia['apis'] = {v: str(p / 'Siemens.Engineering.dll') for v,p in api_directories.items()}
    tia['portal_paths'] = [str(p.parent.parent / 'Bin/Siemens.Automation.Portal.exe') for p in api_directories.values()]
    tia['portal_available']=bool(tia['portal_paths'])
    if tia['portal_available']:
        try:require_effective_openness_token();tia['openness_member']=True
        except (ValueError,RuntimeError,OSError):pass
    try:validate_c3_workspace(root);tia['fixed_workspace']=True
    except ValueError:pass
    tia['project_ready'], tia['project_issues'] = {}, {}
    if tia['openness_member']:
        for generation in tia['apis']:
            try:
                environment_api(root, generation, check_token=False)
                worker_ok, worker_reason = direct_worker_available(generation)
                if not worker_ok:
                    raise ValueError(worker_reason)
                tia['project_ready'][generation] = True
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                tia['project_issues'][generation] = str(error)
    tia['v17_project_ready'] = bool(tia['project_ready'].get('17'))
    if '17' in tia['project_issues']:
        tia['v17_project_issue'] = tia['project_issues']['17']
    return {'platform':platform.system(),'classic':classic,'classic_native':native_reader,'tia':tia,'starter':starter,'winccflex':winccflex}
