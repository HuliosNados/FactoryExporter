"""Local project catalogue, independent of historical export archives or Siemens."""
import csv,io,os,re,time,uuid,tempfile,ntpath
from pathlib import Path
from coordinator.files import within,no_links,atomic_json,read_json,digest
from coordinator.delivery import validate_destination
from coordinator.contracts import tia_project_suffix
from coordinator.classic_project_kind import (inspect_classic_project, is_starter_legacy_mcp,
    flex_panel, is_wincc_flex_hmi, is_embedded_hmies_hmi, is_ambiguous_backup_hmi)
from factory_desktop.workers.cancellation import check_cancelled

SCHEMA='factory-project-browser-v1'
TIA=re.compile(r'^\.(z?ap)(\d+)(?:[_\.](\d+))?$',re.I)

STARTER_STAGE1_BLOCKER='Выгрузка приводов STARTER будет доступна после подключения адаптера STARTER (Этап 2).'
STARTER_LEGACY_MCP_BLOCKER='Устаревший формат STARTER (≤ V3.0, .mcp): требуется конвертация в формат STEP 7 (.s7p) средствами STARTER.'
STARTER_ONLY_HINT='Для выгрузки ПЛК нужен COM Simatic Manager. Режим «Только приводы» доступен сразу.'

def classify(path):
    """Classify supported Siemens project descriptors without invoking Siemens.

    Standalone legacy STARTER ``.mcp`` files (``<= V3.0`` Jet DB) are recognized
    as ``('STARTER', 'STARTER_LEGACY_MCP')``, while WinCC OLE2 ``.mcp`` files
    and embedded ``u7/*.mcp`` files inside ``.s7p`` containers are ignored.
    """
    candidate=Path(path)
    suffix=candidate.suffix
    if suffix.lower()=='.s7p':return 'CLASSIC','CLASSIC_INSTALLED'
    if suffix.lower()=='.mcp' and is_starter_legacy_mcp(candidate):return 'STARTER','STARTER_LEGACY_MCP'
    if suffix.lower()=='.hmi' and not is_embedded_hmies_hmi(candidate) and is_wincc_flex_hmi(candidate):
        return 'WINCC_FLEX','WINCC_FLEX_2008'
    m=TIA.fullmatch(suffix)
    if m:return 'TIA',m[2]+('.'+m[3] if m[3] else '')
    return None,None


def classic_composition_metadata(path):
    """Keep the same offline composition in filesystem and COM catalogue rows."""
    try:
        info = inspect_classic_project(path)
    except (OSError, ValueError) as error:
        return {'classic_kind': 'UNDETERMINED', 'has_plc': None,
                'classic_inspection_errors': [{'source': Path(path).name, 'reason': str(error)}]}
    keys = ('legacy_mcp_only', 'has_plc', 'has_starter', 'has_hw_drives', 'plc_stations',
            'plc_block_count', 'plc_source_count', 'starter_drives', 'hw_drives', 'starter_markers',
            'has_wincc_flex','wincc_flex_projects','wincc_flex_markers')
    return {'classic_kind': info['kind'], 'classic_inspection_errors': info['errors'],
            **{key: info[key] for key in keys}}


def winccflex_readiness(project, common_issues, capability):
    from coordinator.winccflex_readiness import compatibility_issue
    reasons = list(common_issues)
    panels = project['metadata'].get('wincc_flex_projects') or []
    if not any(p.get('sql_db_version') for p in panels):
        reasons.append('Не найдена активная панель WinCC flexible')
    if not capability.get('static_ready'):
        reasons.extend(capability.get('reasons') or ['Проверьте среду WinCC flexible'])
    elif issue := compatibility_issue(panels, capability.get('major')):
        reasons.append(issue)
    return dict(winccflex_ready=not reasons, winccflex_issues='\n'.join(dict.fromkeys(reasons)))


def starter_readiness(project, common_issues, capability):
    """Evaluate STARTER using source/output checks and its own x86 COM capability."""
    meta = project['metadata']
    reasons = list(common_issues)
    if meta.get('legacy_mcp_only') or project.get('version') == 'STARTER_LEGACY_MCP':
        reasons.append(STARTER_LEGACY_MCP_BLOCKER)
    elif Path(project['path']).suffix.lower() != '.s7p' or not project.get('source_hash'):
        reasons.append('Нужен доступный файл проекта STARTER (.s7p)')
    elif meta.get('has_starter') is not True:
        reasons.append('В проекте не найдена база приводов Siemens STARTER')
    if not capability.get('available'):
        reasons.extend(capability.get('reasons') or ['Не установлен Siemens STARTER или не зарегистрирован 32-bit COM'])
    elif not capability.get('static_ready'):
        reasons.extend(capability.get('reasons') or ['Нажмите «Проверить среду STARTER» в разделе «Настройки и среда»'])
    return {'starter_ready': not reasons, 'starter_issues': '\n'.join(dict.fromkeys(reasons))}


def load_browser_config(workspace):
    path=within(workspace,'config/project_browser.json')
    default={'schema':SCHEMA,'sources':[],'destination':'','mode':'local','removal_policy':'ask','auto_scan_minutes':30}
    if not path.exists():return default
    doc=read_json(path)
    if doc.get('schema')!=SCHEMA or not isinstance(doc.get('sources'),list) or any(not isinstance(p,str) for p in doc['sources']):raise ValueError('PROJECT_BROWSER_CONFIG')
    result={**default,**doc}
    if result['removal_policy'] not in ('ask','keep','remove'):raise ValueError('PROJECT_SOURCE_REMOVAL_POLICY')
    if type(result['auto_scan_minutes']) is not int or result['auto_scan_minutes'] not in (0,15,30,60):raise ValueError('PROJECT_SOURCE_AUTO_SCAN')
    return result

def save_browser_config(workspace,sources,destination,*,mode='local'):
    if mode not in ('local','archive'):raise ValueError('PROJECT_BROWSER_MODE')
    paths=[];seen=set()
    for p in sources:
        value=str(no_links(Path(p).resolve()));key=ntpath.normcase(ntpath.normpath(value)).casefold()
        if key not in seen:paths.append(value);seen.add(key)
    if len(paths)>5:raise ValueError('PROJECT_SOURCE_LIMIT')
    target=str(no_links(Path(destination).resolve())) if destination else ''
    doc={**load_browser_config(workspace),'schema':SCHEMA,'sources':paths,'destination':target,'mode':mode}
    atomic_json(within(workspace,'config/project_browser.json'),doc);return doc

def _identity(workspace):
    config=within(workspace,'config/classic/identity.json')
    if not config.exists():return {},{},None
    try:
        doc=read_json(config);tables={}
        for name in ('registry','bindings'):
            ref=doc[name];p=within(workspace,ref['path'])
            if digest(p)!=ref['sha256']:raise ValueError('SHA256 не совпадает')
            tables[name]=list(csv.DictReader(io.StringIO(p.read_text(encoding='utf-8-sig'))))
        assets={r['AssetUuid']:r for r in tables['registry'] if r.get('Status')=='ACTIVE'}
        bindings={}
        for r in tables['bindings']:
            if r.get('BindingStatus')=='REVIEWED' and r.get('AssetUuid') in assets:
                bindings.setdefault(ntpath.normcase(ntpath.normpath(r['ProjectPath'])),[]).append(r)
        from coordinator.tia_source_copies import verified_copy_aliases
        try:copies=verified_copy_aliases(workspace,strict=False)
        except (OSError,ValueError,KeyError,TypeError):copies=[]
        for alias in copies:
            origin=bindings.get(ntpath.normcase(ntpath.normpath(alias['original_path'])),[])
            if (len(origin)!=1 or (origin[0]['ProjectKey'],origin[0]['AssetUuid'])
                    != (alias['descriptor_id'],alias['asset_uuid'])):continue
            copied={**origin[0],'ProjectPath':alias['copy_path'],'SourceCopyProof':alias['proof'],
                    'SourceOriginalPath':alias['original_path']}
            bindings.setdefault(ntpath.normcase(ntpath.normpath(alias['copy_path'])),[]).append(copied)
        return assets,bindings,None
    except (OSError,ValueError,KeyError) as e:return {},{},'Привязки машин повреждены или изменились: '+str(e)

def output_issue(destination,workspace,sources):
    if not destination:return 'Не выбрана папка выгрузки'
    try:
        target=validate_destination(destination,workspace)
        for p in sources:validate_destination(target,workspace,p)
        target.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryFile(dir=target) as f:f.write(b'factory-exporter-write-check');f.flush()
    except (OSError,ValueError) as e:return 'Папка выгрузки недоступна или пересекается с исходниками: '+str(e)
    return None

def _paths(sources, *, on_discovered=None):
    found={};warnings=[];last_emit=time.monotonic();last_count=0
    for raw in sources:
        check_cancelled()
        try:
            p=no_links(Path(raw).resolve())
            if p.is_dir():
                for folder,dirs,files in os.walk(p,followlinks=False,onerror=lambda e:warnings.append(str(e))):
                    check_cancelled()
                    dirs[:]=[n for n in dirs if not Path(folder,n).is_symlink() and not Path(folder,n).is_junction()]
                    for name in files:
                        file=Path(folder)/name
                        if '.backup' in name.casefold() and is_ambiguous_backup_hmi(file):
                            warnings.append('Неоднозначное имя резервной копии WinCC flexible · '+str(file))
                            continue
                        if classify(file)[0]:found[ntpath.normcase(str(file))]=file
                    if len(found)>200000:raise ValueError('PROJECT_SCAN_LIMIT')
                    if on_discovered is not None and len(found)>last_count:
                        now=time.monotonic()
                        if len(found)-last_count>=15 or now-last_emit>=0.15:
                            on_discovered(len(found));last_count=len(found);last_emit=now
            elif classify(p)[0]:
                found[ntpath.normcase(str(p))]=p
                if on_discovered is not None and len(found)>last_count:
                    on_discovered(len(found));last_count=len(found);last_emit=time.monotonic()
            else:warnings.append('Не найден каталог или неподдерживаемый тип проекта: '+str(p))
        except (OSError,ValueError) as e:warnings.append(str(e))
    return list(found.values()),warnings

def evaluate_project_readiness(workspace, row, *, output_error='', capabilities=None,
                               base_reasons=(), discovery_only=False):
    """Evaluate adapter readiness for one discovered/cached project row without re-walking disk."""
    if capabilities is None:
        from .environment import probe_environment
        capabilities = probe_environment(workspace)
    path = Path(row['path'])
    family = row.get('family')
    version = row.get('version', '')
    source_hash = row.get('source_hash')
    reasons = list(base_reasons)
    if output_error:
        reasons.append(output_error)
    meta = row.setdefault('metadata', {})
    if meta.get('has_wincc_flex'):
        meta.update(winccflex_readiness(row, reasons, capabilities.get('winccflex') or {}))
    if family == 'STARTER' or meta.get('classic_kind') == 'PLC_AND_STARTER':
        meta.update(starter_readiness(row, reasons, capabilities.get('starter') or {}))
    if family == 'CLASSIC':
        cap = capabilities.get('classic') or {}
        engine = cap.get('engine')
        if not engine:
            from coordinator.settings import DEFAULT_CLASSIC_ENGINE, load_settings
            try:
                engine = load_settings(workspace).classic_engine
            except (OSError, ValueError):
                engine = DEFAULT_CLASSIC_ENGINE
        native_cap = cap.get('native_reader') or {'available': True, 'ready': True}
        if engine == 'native_reader' and native_cap.get('ready', True):
            if source_hash and not (path.parent / 'ombstx').is_dir():
                reasons.append('Не найдена папка контейнера STEP7: ombstx')
            ready = not reasons
            if ready:
                meta['classic_route'] = 'NATIVE_READER'
                meta['classic_engine'] = 'native_reader'
            elif meta.get('classic_route') == 'NATIVE_READER':
                meta.pop('classic_route', None)
            if not ready and meta.get('starter_ready'):
                reasons.append(STARTER_ONLY_HINT)
            code = 'READY' if ready else 'BLOCKED'
            label = 'Готов к выгрузке' if ready else 'Требуется действие'
        else:
            if meta.get('classic_route') == 'NATIVE_READER':
                meta.pop('classic_route', None)
            meta['classic_engine'] = 'com_legacy'
            if source_hash:
                for required in ('Global', 'ombstx'):
                    if not (path.parent / required).is_dir():
                        reasons.append('Не найдена папка контейнера STEP7: ' + required)
            if not cap.get('available'):
                reasons.append('Нет STEP7 / Simatic Manager или не зарегистрирован COM')
            elif not cap.get('static_ready'):
                reasons.extend(cap.get('reasons') or ['Нужна свежая проверка среды Simatic Manager'])
            ready = not reasons
            if not ready and meta.get('starter_ready'):
                reasons.append(STARTER_ONLY_HINT)
            code = ('READY' if cap.get('native_qualified') else 'READY_FOR_TRIAL') if ready else 'BLOCKED'
            label = {'READY': 'Готов к выгрузке', 'READY_FOR_TRIAL': 'Готов к первой контрольной выгрузке',
                     'BLOCKED': 'Требуется действие'}[code]
    elif family in ('STARTER', 'WINCC_FLEX'):
        reasons = meta['starter_issues' if family == 'STARTER' else 'winccflex_issues'].splitlines()
        ready = not reasons
        code = 'READY' if ready else 'BLOCKED'
        label = 'Готов к выгрузке' if ready else 'Требуется действие'
    elif path.suffix.lower() == tia_project_suffix(version):
        cap = capabilities['tia']
        length = len(str(path.parent.resolve()).encode('utf-16-le')) // 2
        if length > 143:
            reasons.append(
                f'Siemens TIA Portal не открывает этот каталог: длина {length} символов при пределе 143 '
                '(имя файла не считается). Скопируйте всю папку проекта с вложенными файлами в короткое обычное '
                'расположение, например C:\\Projects\\TIA, и добавьте новую папку в «Проекты».'
            )
        if not (path.parent / 'System/PEData.plf').is_file():
            reasons.append('Не найден файл данных проекта System/PEData.plf')
        if version not in cap.get('apis', {}):
            reasons.append('Не установлен TIA Portal V' + version + ' с Openness')
        elif not cap.get('openness_member'):
            reasons.append('В текущем сеансе Windows нет допуска Siemens TIA Openness')
        elif not cap.get('project_ready', {}).get(version, version == '17' and cap.get('v17_project_ready')):
            reasons.append('Проверьте среду TIA Portal V' + version + ' в этом разделе')
        ready = not reasons
        code = 'READY' if ready else 'BLOCKED'
        label = 'Готов к выгрузке' if ready else 'Требуется действие'
    elif path.suffix.lower().startswith('.zap'):
        unpacked_suffix = tia_project_suffix(version)
        if unpacked_suffix:
            reasons.append(
                f'Архив TIA Portal ({path.suffix}): распакуйте проект через Project → Retrieve '
                f'в TIA Portal V{version} в папку с файлом {unpacked_suffix} (путь до 143 символов) '
                'и нажмите «Обновить».'
            )
        else:
            reasons.append(
                f'Архив TIA Portal ({path.suffix}): распакуйте проект в TIA Portal; '
                f'для версии V{version} не подключён маршрут выгрузки (поддерживаются V13–V17).'
            )
        ready = not reasons
        code = 'READY' if ready else 'BLOCKED'
        label = 'Готов к выгрузке' if ready else 'Требуется действие'
    elif family == 'TIA' and tia_project_suffix(version) is None:
        reasons.append(
            f'Для TIA Portal V{version} не подключён маршрут выгрузки '
            '(поддерживаются распакованные проекты TIA Portal V13–V17).'
        )
        ready = not reasons
        code = 'READY' if ready else 'BLOCKED'
        label = 'Готов к выгрузке' if ready else 'Требуется действие'
    else:
        cap = capabilities['tia']
        if not cap.get('portal_available'):
            reasons.append('Не установлен TIA Portal')
        if version not in cap.get('apis', {}):
            reasons.append('Не найден Siemens.Engineering.dll / Openness для V' + version)
        if not cap.get('openness_member'):
            reasons.append('Нет действующего допуска Siemens TIA Openness')
        if not cap.get('fixed_workspace'):
            reasons.append('Сохранённый C3 Worker требует прежнего рабочего пути')
        if version not in ('14', '15', '15.1', '16', '17'):
            reasons.append('Для этой версии не подключён маршрут выгрузки')
        if discovery_only:
            reasons.append('Нужна явная проверка native-контекста для этого исходника')
        if not reasons:
            try:
                from .coordinator_jobs import bound_project_request
                from coordinator.adapters.tia import TiaAdapter
                request = bound_project_request(row, workspace)
                verdict = TiaAdapter(workspace).preflight(request)
                if not verdict['eligible']:
                    raise ValueError('; '.join(verdict['reasons']))
            except (OSError, ValueError, KeyError, RuntimeError) as e:
                reasons.append('Нужны действующий native-контекст и OPEN_ONLY-проба: ' + str(e))
        else:
            reasons.append('Нужны точный native-контекст и свежая OPEN_ONLY-проба для этого исходника')
        ready = not reasons
        code = 'READY' if ready else 'BLOCKED'
        label = 'Готов к выгрузке' if ready else 'Требуется действие'
    row.update(ready=ready, readiness_code=code, readiness=label, status=code,
               issues='\n'.join(dict.fromkeys(reasons)), error_count=len(dict.fromkeys(reasons)))
    return row


def scan_projects(workspace,sources,destination,*,capabilities=None,include_raw=True,discovery_only=False,
                  validation_sources=None,on_progress=None,include_starter_history=True):
    """Discover projects, evaluate adapter readiness and attach saved RAW summaries."""
    if capabilities is None:
        from .environment import probe_environment
        capabilities=probe_environment(workspace)
    discover_cb=(lambda count:on_progress({'phase':'discovering','found':count,'done':0,'total':None,'projects':None})) if on_progress is not None else None
    files,warnings=_paths(sources,on_discovered=discover_cb);assets,bindings,identity_error=_identity(workspace)
    output_error=output_issue(destination,workspace,sources if validation_sources is None else validation_sources)
    sorted_files=sorted(files,key=lambda p:str(p).casefold())
    total=len(sorted_files);projects=[];last_emit=time.monotonic()
    for index,path in enumerate(sorted_files,1):
        check_cancelled()
        family,version=classify(path)
        if family is None:
            # A descriptor may disappear or change format after filesystem discovery.
            continue
        reasons=[];source_hash=None
        try:
            if not path.is_file():raise FileNotFoundError(str(path))
            source_hash=digest(path)
            if path.stat().st_size==0:reasons.append('Файл проекта пуст')
        except (OSError,ValueError) as e:reasons.append('Не найден файл проекта или нет доступа: '+str(e))
        key=ntpath.normcase(ntpath.normpath(str(path)));reviewed=bindings.get(key,[])
        if len(reviewed)>1:warnings.append('Неоднозначные привязки физической машины: '+str(path))
        if identity_error:warnings.append(identity_error)
        from coordinator.source_identity import project_uuid as registered_project_uuid
        project_uuid=(registered_project_uuid(workspace,path) if source_hash else
            str(uuid.uuid5(uuid.NAMESPACE_URL,'factory-exporter-local-project:'+key)))
        row={'id':'local_'+project_uuid,'project_uuid':project_uuid,'name':path.stem,'path':str(path),'family':family,
             'format':'WINCC_FLEXIBLE' if family=='WINCC_FLEX' else 'STEP7_CLASSIC' if family=='CLASSIC' else 'STARTER' if family=='STARTER' else 'TIA_PORTAL',
             'version':version,'source_hash':source_hash,
             'source_state':'Доступен' if source_hash else 'Не найден','raw_count':0,'coverage':{'complete':False},
             'machine':'Локальный проект','identity_status':'PROJECT_ONLY','metadata':{'identity_scope':'PROJECT_ONLY','source_state':'AVAILABLE' if source_hash else 'MISSING'}}
        if family in ('CLASSIC','STARTER') and source_hash:
            composition = classic_composition_metadata(path)
            row['metadata'].update(composition)
            if composition['classic_kind'] == 'STARTER_ONLY':
                family = 'STARTER'
                version = 'STARTER_LEGACY_MCP' if composition['legacy_mcp_only'] else 'STARTER'
                row.update(family=family, format='STARTER', version=version)
        if len(reviewed)==1:
            binding=reviewed[0];asset=assets[binding['AssetUuid']]
            row.update(id=binding['ProjectKey'],descriptor_id=binding['ProjectKey'],asset_uuid=binding['AssetUuid'],
                       machine=asset.get('DisplayName') or asset.get('LegacyAssetId') or binding['AssetUuid'],identity_status='REVIEWED')
            row['metadata'].update(identity_scope='PHYSICAL_ASSET',authoritative=True)
            if binding.get('SourceCopyProof'):
                row.update(id='local_'+project_uuid,name=path.stem+' · копия для короткого пути')
                row['metadata'].update(source_copy_proof=binding['SourceCopyProof'],
                    source_original_path=binding['SourceOriginalPath'],identity_scope='VERIFIED_SOURCE_COPY',
                    source_copy_proof_scope='CREATION_SNAPSHOT')
        if family == 'WINCC_FLEX':
            row['metadata'].update(has_wincc_flex=True, wincc_flex_projects=[flex_panel(path)])
        evaluate_project_readiness(workspace, row, output_error=output_error, capabilities=capabilities,
                                   base_reasons=reasons, discovery_only=discovery_only)
        projects.append(row)
        if on_progress is not None:
            now=time.monotonic()
            if index%12==0 or (now-last_emit)>=0.15 or index==total:
                on_progress({'phase':'scanning','found':total,'done':index,'total':total,
                             'projects':[dict(item) for item in projects]})
                last_emit=now
    if on_progress is not None and total==0:
        on_progress({'phase':'scanning','found':0,'done':0,'total':0,'projects':[]})
    from .tia_raw import catalog_tia_raw, catalog_tia_summaries
    if include_raw:
        raws=catalog_tia_raw(workspace,projects)
    else:
        catalog_tia_summaries(workspace,projects)
        raws=[]
    if include_starter_history:
        from .starter_raw import catalog_starter_summaries
        catalog_starter_summaries(workspace, projects)
        from .winccflex_raw import catalog_winccflex_summaries
        catalog_winccflex_summaries(workspace, projects)
        classic_rows = [p for p in projects if p.get('family') == 'CLASSIC']
        if classic_rows and destination:
            from .classic_history import catalog_raws
            catalog_raws(workspace, classic_rows, destination, summary_only=True)
    return {'projects':projects,'raws':raws,'errors':[],'warnings':warnings,'capabilities':capabilities,'destination':str(destination or ''),
            'sources':[{'name':'Выбранные исходные проекты','status':'LOCAL_READ_ONLY','path':str(p)} for p in sources],
            'mode':'local','tia_raw_deferred':not include_raw}
