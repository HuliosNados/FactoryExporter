"""Selected Classic components, pinned reads and a bounded result cache."""
from collections import OrderedDict
import copy,json,re,threading
from pathlib import Path
from coordinator.classic_legacy import path_key
from coordinator.files import within
from coordinator.file_identity import change_signature
from factory_desktop.workers.cancellation import check_cancelled

_CACHE=OrderedDict();_LOCK=threading.RLock();_BYTES=0;_HITS=0;_GENERATION=0
MAX_ENTRIES=12;MAX_BYTES=32*1024*1024;MAX_ENTRY_BYTES=8*1024*1024

def clear_cache():
    """Clear decoded components and their verified version lookups."""
    from .pack_workspace import clear_cache as clear_versions
    from .starter_raw import clear_cache as clear_starter
    global _BYTES,_HITS,_GENERATION
    with _LOCK:
        _CACHE.clear();_BYTES=_HITS=0;_GENERATION+=1
    clear_versions()
    clear_starter()

def cache_info():
    with _LOCK:return dict(entries=len(_CACHE),serialized_bytes=_BYTES,hits=_HITS,max_bytes=MAX_BYTES)

def _signature(prior, relative, *, optional=False):
    try:
        path = within(prior['output'], relative)
    except InterruptedError:
        raise
    except (OSError, ValueError):
        if not optional:
            raise
        # A rejected optional input must bypass the cache. The pinned reader
        # will omit it from the projection while retaining the other blocks.
        return relative, None, None
    ref=prior['members'].get(path_key(path),{})
    signature=change_signature(path)
    return relative,ref.get('sha256'),signature

def _cached(key,build):
    global _BYTES,_HITS
    check_cancelled()
    # A failed/unsupported change-time probe must never become a stable None key.
    if any(signature[2] is None for signature in key[-1]):
        value=build();check_cancelled();return value
    with _LOCK:
        generation=_GENERATION
        if key in _CACHE:
            value,size=_CACHE.pop(key);_CACHE[key]=(value,size);_HITS+=1
            return copy.deepcopy(value)
    value=build();check_cancelled()
    size=len(json.dumps(value,ensure_ascii=False).encode('utf-8'))
    if size<=MAX_ENTRY_BYTES:
        stored=copy.deepcopy(value)
        with _LOCK:
            if generation!=_GENERATION:return value
            old=_CACHE.pop(key,None)
            if old:_BYTES-=old[1]
            _CACHE[key]=(stored,size);_BYTES+=size
            while len(_CACHE)>MAX_ENTRIES or _BYTES>MAX_BYTES:
                _,(_,removed)=_CACHE.popitem(last=False);_BYTES-=removed
    return value

def _node(kind,identifier,name,*,lazy=None,lazy_preview=None):
    node=dict(id=identifier,name=name,kind=kind,children=[],preview={'title':name})
    if lazy:node['lazy']=lazy
    if lazy_preview:node['lazy_preview']=lazy_preview
    return node

def open_lazy_version(workspace,pack,version,projects,library_root=None):
    from .pack_version import classic_context
    project,prior=classic_context(workspace,pack,version,projects,library_root)
    project.update(_raw_deferred=True,raw_count=prior['summary']['exported'])
    prefix=project['id']+':'+version['version_id'];roots=[]
    for kind,label in (('hardware','Аппаратная конфигурация'),('networks','Сети и шины'),('programs','Программы'),('project_symbols','Таблицы символов проекта')):
        roots.append(_node(kind,prefix+':'+kind,label,lazy={'kind':kind}))
    return dict(projects=[project],raws=[],artifacts={project['id']:roots},deferred=True)

def lazy_program_tables(prior, prefix, key, *, has_sources, symbol_artifact):
    from .raw_artifacts import DERIVED_SYMBOLS

    controller, program = key
    scope = {'controller': controller, 'program': program}
    identifier = f'{prefix}:{controller}:{program}'
    result = []
    uses_fallback = symbol_artifact == DERIVED_SYMBOLS
    if symbol_artifact and not uses_fallback:
        result.append(_node('table', identifier + ':symbols', 'Таблица символов',
                            lazy_preview=dict(scope, kind='program_symbols')))
    if has_sources:
        for filename, label in (('CROSS_REFERENCE_DERIVED.csv', 'Перекрёстные ссылки'),
                                ('PROGRAM_STRUCTURE.csv', 'Вызовы блоков')):
            if path_key(prior['output'] / ('derived/' + filename)) in prior['members']:
                result.append(_node('table', f'{identifier}:{filename}', label,
                                    lazy_preview=dict(scope, kind='derived', filename=filename)))
    if uses_fallback:
        filename = 'SYMBOLS_PARSED.csv'
        result.append(_node('table', f'{identifier}:{filename}', 'Таблица символов',
                            lazy_preview=dict(scope, kind='derived', filename=filename)))
    return result

def _project_symbols(prior,prefix):
    from . import raw_artifacts as a
    document=a._document(prior,a.STORED_SYMBOLS,'factory-classic-stored-symbols-v1','PROJECT_SYMBOL_TABLES')
    children=[]
    for row in a._records(document,'entries'):
        identifier=row.get('table_id')
        if row.get('state')=='EXPORTED' and isinstance(identifier,str) and re.fullmatch(r'[0-9]{1,10}',identifier):
            children.append(_node('table',prefix+':symbols:'+identifier,'Таблица символов '+identifier,lazy_preview={'kind':'stored_symbol','table_id':identifier}))
    return dict(children=children)

def _program_raws(prior,project):
    from .classic_history import _block_rows
    raws=_block_rows(prior,project)
    return prior['adapt_raws'](raws) if prior.get('adapt_raws') else raws

def _table(prior,project,prefix,spec):
    from . import raw_artifacts as a
    kind=spec['kind']
    if kind=='stored_symbol':
        identifier=spec.get('table_id','')
        if not re.fullmatch(r'[0-9]{1,10}',identifier):raise ValueError('Недопустимый ID таблицы символов')
        nodes=a._stored_symbol_nodes(prior,prefix,table_id=identifier)
        return dict(preview=nodes[0]['preview'] if nodes else {'title':'Таблица символов','message':'Таблица недоступна или изменилась.'})
    controller,program=spec['controller'],spec['program'];key=(controller,program)
    raws=_program_raws(prior,project)
    owners={f"source/controllers/{r['owner'] or 'unresolved_'+r['software_id']}/programs/{r['software_id']}/blocks/{r['name']}.awl".casefold():(r['owner'] or 'unresolved_'+r['software_id'],r['software_id']) for r in raws}
    filename=spec.get('filename')
    has_sources=key in owners.values()
    programs=a._program_rows(prior) if not has_sources or kind=='program_symbols' or filename=='SYMBOLS_PARSED.csv' else {}
    if not has_sources and (key not in programs or key not in a._unavailable_blocks(prior,programs)):
        raise ValueError('Программа не найдена в выбранной версии')
    relative=f'source/controllers/{controller}/programs/{program}/SYMBOL_TABLE.asc'
    if kind=='program_symbols':
        relative=a._program_symbol_relative(prior,key,programs.get(key,{}))
        rows=a._asc_rows(a._member_bytes(prior,relative))
        node=a._table(prefix+':symbols','Таблица символов',relative,a._SYMBOLS,rows)
        return dict(preview=node['preview'])
    if filename not in ('CROSS_REFERENCE_DERIVED.csv','PROGRAM_STRUCTURE.csv','SYMBOLS_PARSED.csv'):raise ValueError('Неизвестная таблица')
    if filename=='SYMBOLS_PARSED.csv':
        relative=a._program_symbol_relative(prior,key,programs.get(key,{}))
    tables=a._derived_tables(prior,prefix,owners,{relative.casefold():key},filenames={filename})
    nodes=tables.get(key,[])
    return dict(preview=nodes[0]['preview'] if nodes else {'title':'Инженерная таблица','message':'В этой программе нет строк выбранной таблицы.'})

def _program_symbol_dependencies(prior):
    """Track only symbol inputs already named by the verified receipt."""
    from .raw_artifacts import DERIVED_SYMBOLS

    output = prior['output']
    dependencies = []
    for member_key, member in prior['members'].items():
        check_cancelled()
        if not member_key.endswith('\\symbol_table.asc'):
            continue
        relative = '/'.join(Path(member['path']).parts[-6:])
        # Match receipt identity with the same Windows namespace rules as pinned reads.
        if (path_key(output / relative) == member_key
                and re.fullmatch(r'source/controllers/[a-z0-9_-]+/programs/[a-z0-9_-]+/SYMBOL_TABLE\.asc',
                                 relative, re.I | re.ASCII)):
            dependencies.append(relative)
    if path_key(output / DERIVED_SYMBOLS) in prior['members']:
        dependencies.append(DERIVED_SYMBOLS)
    return sorted(dependencies)


def load_component(workspace,pack,version,projects,spec,library_root=None):
    if pack.get('environment')=='STARTER' or str(spec.get('kind') or '').startswith('starter_'):
        from .starter_raw import load_starter_component
        return load_starter_component(workspace,pack,version,projects,spec,library_root)
    from .pack_version import classic_context
    from . import raw_artifacts as a
    check_cancelled();project,prior=classic_context(workspace,pack,version,projects,library_root)
    kind=spec.get('kind');prefix=project['id']+':'+version['version_id']
    dependencies={'hardware':[a.HARDWARE],'networks':[a.HARDWARE],'network_overview':[a.HARDWARE],
                  'programs':[a.PROGRAMS,a.BLOCK_STATUS,a.HARDWARE],'project_symbols':[a.STORED_SYMBOLS]}.get(kind)
    if dependencies is None:
        dependencies=[a.PROGRAMS,a.BLOCK_STATUS]
        if kind=='derived':dependencies+=['derived/'+str(spec.get('filename'))]
        elif kind=='program_symbols':dependencies+=[f"source/controllers/{spec['controller']}/programs/{spec['program']}/SYMBOL_TABLE.asc"]
        elif kind=='stored_symbol':dependencies=[a.STORED_SYMBOLS,f"stored_symbols/{spec['table_id']}/SYMBOLS.csv"]
        else:raise ValueError('Неизвестный раздел RAW')
    signatures=tuple(_signature(prior,relative) for relative in dependencies)
    if kind=='programs':
        signatures += tuple(_signature(prior, relative, optional=True)
                            for relative in _program_symbol_dependencies(prior))
    scope=(str(prior['output']),version['version_id'],project['id'],project['name'],project['version'],version['receipt_sha256'])
    key=(*scope,json.dumps(spec,sort_keys=True),signatures)
    def hardware():
        # Hardware and network projections share the same verified document.
        signature=signatures[dependencies.index(a.HARDWARE)]
        return _cached((*scope,'hardware_nodes',(signature,)),lambda:a._hardware_nodes(prior,prefix))
    def build():
        if kind in ('hardware','networks','network_overview'):
            roots=hardware();target=next((r for r in roots if r['kind']==('hardware' if kind=='hardware' else 'network')),None)
            preview=target['preview'] if target else {'message':'Данные раздела отсутствуют или изменились.'}
            if kind=='network_overview':preview={key:value for key,value in preview.items() if key!='title'}
            return dict(children=target['children'] if target else [],preview=preview)
        if kind=='programs':
            raws=_program_raws(prior,project)
            children=a._program_nodes(prior,prefix,raws,hardware(),defer_tables=True)
            return dict(children=children,raws=raws,preview={'title':'Программы','fields':[
                ('Групп программ',str(len(children))),('Файлов блоков в выгрузке',str(len(raws)))],
                'message':'Выберите блок или таблицу для просмотра.'})
        if kind=='project_symbols':return _project_symbols(prior,prefix)
        return _table(prior,project,prefix,spec)
    return _cached(key,build)
