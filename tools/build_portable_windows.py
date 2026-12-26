"""Build the Windows onedir application and its private stdlib-only Python."""
import argparse,json,os,shutil,subprocess,sys
from pathlib import Path

def main():
    p=argparse.ArgumentParser();p.add_argument('--destination',type=Path,required=True);p.add_argument('--build-work',type=Path,required=True)
    p.add_argument('--tia-direct-package',type=Path,help='Verified derived worker package to stage for TIA V13–V17; original dependencies are preserved')
    args=p.parse_args();source=Path(__file__).resolve().parents[1];destination=args.destination.absolute();work=args.build_work.absolute()
    sys.path.insert(0,str(source))
    sys.path.insert(0,str(source/'desktop'))
    from factory_desktop.version import VERSION
    if os.name!='nt':raise RuntimeError('WINDOWS_BUILD_REQUIRED')
    distribution=destination/'FactoryExporterNext/desktop';distribution.mkdir(parents=True,exist_ok=True);work.mkdir(parents=True,exist_ok=True)
    from tools.public_distribution import stage_public_tree
    from coordinator.starter_readiness import starter_bridge_pin
    public_source=work/'public-source'
    public_report=stage_public_tree(source,public_source)
    # --add-data places these same directories under the onedir _internal root.
    from coordinator.winccflex_readiness import winccflex_bridge_pin
    winccflex_bridge_pin(public_source)
    starter_bridge_pin(public_source)
    source=public_source
    dependency_source=source/'dependencies'
    if args.tia_direct_package:
        from coordinator.files import digest,read_json
        package=args.tia_direct_package.resolve();proof=read_json(package/'BUILD.json')
        if proof.get('schema')!='factory-tia-direct-worker-v1' or proof.get('protocol_version')!=2 or digest(package/'TiaWorker.exe')!=proof['sha256'] or (package/'TiaWorker.exe').stat().st_size!=proof['bytes']:
            raise ValueError('TIA_DIRECT_PACKAGE_INVALID')
        # A supplied build may have local diagnostic fields. Publish only the
        # protocol/integrity fields consumed by runtime, never arbitrary metadata.
        public_proof={key:proof[key] for key in ('schema','protocol_version','capabilities','sha256','bytes',
            'derived_source_sha256','source_files') if key in proof}
        dependency_source=work/'staged-dependencies'
        if dependency_source.exists():raise FileExistsError('Use a fresh build-work for worker staging')
        shutil.copytree(source/'dependencies',dependency_source,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        for name in ('TIA_DIRECT','TIA_DIRECT_ALL'):
            target=dependency_source/name;target.mkdir(exist_ok=True)
            shutil.copy2(package/'TiaWorker.exe',target/'TiaWorker.exe')
            (target/'BUILD.json').write_text(json.dumps(public_proof,ensure_ascii=False,indent=2),encoding='utf-8')
    command=[sys.executable,'-B','-m','PyInstaller','--noconfirm','--clean','--onedir','--windowed',
        '--paths',str(source),'--paths',str(source/'desktop'),'--collect-submodules','coordinator',
        '--collect-submodules','factory_desktop','--hidden-import','tools.prepare_workspace',
        '--collect-all','pypdfium2','--collect-all','pypdfium2_raw',
        '--add-data',str(dependency_source)+os.pathsep+'dependencies',
        '--add-data',str(source/'native')+os.pathsep+'native',
        '--add-data',str(source/'desktop/factory_desktop/ui/assets')+os.pathsep+'factory_desktop/ui/assets',
        '--add-data',str(source/'desktop/factory_desktop/locales')+os.pathsep+'factory_desktop/locales',
        '--add-data',str(source/'coordinator')+os.pathsep+'coordinator',
        '--name','FactoryExporterDesktop','--distpath',str(distribution),'--workpath',str(work/'build'),
        '--specpath',str(work),'--exclude-module','PySide6.QtWebEngineCore','--exclude-module','PySide6.QtWebEngineWidgets',str(source/'desktop/app.py')]
    with (work/'BUILD.log').open('w',encoding='utf-8') as log:
        result=subprocess.run(command,cwd=source,stdout=log,stderr=subprocess.STDOUT)
    if result.returncode:raise RuntimeError('PYINSTALLER_BUILD_FAILED: '+str(work/'BUILD.log'))
    app=distribution/'FactoryExporterDesktop'
    # Qt6Core imports the Windows ICU ABI. PyInstaller may collect a third-party
    # ICU with renamed exports from PATH, which prevents QtCore from loading.
    for name in ('icuuc.dll', 'icudt78.dll'):
        (app/'_internal'/name).unlink(missing_ok=True)
    runtime=app/'runtime';runtime.mkdir(exist_ok=True)
    base=Path(sys.base_prefix)
    for path in base.iterdir():
        if path.is_file() and (path.suffix.lower()=='.dll' or path.name.lower() in ('python.exe','pythonw.exe','license.txt')):
            shutil.copy2(path,runtime/path.name)
    for name in ('Lib','DLLs'):
        shutil.copytree(base/name,runtime/name,dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('site-packages','__pycache__','test','turtledemo','idlelib','ensurepip'))
    (distribution/'docs').mkdir(exist_ok=True)
    shutil.copy2(source/'docs/PORTABILITY_RU.md',distribution/'docs/PORTABILITY_RU.md')
    shutil.copy2(source/'docs/WINCC_FLEXIBLE_RU.md',distribution/'docs/WINCC_FLEXIBLE_RU.md')
    for root_doc in ('README.md','README_RU.md','LICENSE','THIRD_PARTY_NOTICES.md'):
        if (source/root_doc).is_file():
            shutil.copy2(source/root_doc,destination/root_doc)
    demo_pack=source/'samples/DemoLine_01_PortablePack.zip'
    if demo_pack.is_file():
        (destination/'samples').mkdir(exist_ok=True)
        shutil.copy2(demo_pack,destination/'samples'/demo_pack.name)
    env=os.environ.copy();env['PATH']=os.environ['SystemRoot']+'/System32';env.pop('PYTHONHOME',None);env.pop('PYTHONPATH',None)
    private=subprocess.run([str(runtime/'python.exe'),'-I','-B','-c','import sys,unittest,sqlite3,xml.etree.ElementTree;print(sys.executable);print(sys.version)'],
                           env=env,capture_output=True,text=True,timeout=30)
    if private.returncode:raise RuntimeError('PRIVATE_RUNTIME_FAILED: '+private.stderr)
    report={'schema':'factory-portable-build-v1','application_version':VERSION,'native_export_qualified':False,
            'exe':(app/'FactoryExporterDesktop.exe').relative_to(destination).as_posix(),
            'private_python':(runtime/'python.exe').relative_to(destination).as_posix(),'private_runtime_check':'\n'.join(private.stdout.splitlines()[1:]),
            'external_python_required':False,'public_inputs':public_report}
    (destination/'BUILD_RESULT.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (destination/'README_RU.txt').write_text('Factory Exporter '+VERSION+' — Офлайн-библиотека проектов Siemens (RU / EN / DE / 中文 / ES)\n\nЗапуск: FactoryExporterNext\\desktop\\FactoryExporterDesktop\\FactoryExporterDesktop.exe\n'
        'Python устанавливать отдельно не нужно. Распакуйте всю папку в доступное для записи место.\n'
        'Язык интерфейса выбирается автоматически по системе (EN по умолчанию) и переключается внизу левой панели или в «Настройках и среде».\n'
        'Проекты: добавьте до пяти источников. Выбор источника не фильтрует общий список. Добавление в очередь не запускает простаивающий движок.\n'
        'Очередь выгрузки: нажмите «Запустить очередь». Пауза останавливает адаптер на безопасной границе; незавершённый шаг при продолжении может повториться.\n'
        'Повтор создаёт новую попытку в конце очереди. Удаление и очистка сохраняют историю и результаты.\n'
        'Simatic Manager, TIA Portal, STARTER и WinCC flexible проверяются независимо. Для просмотра RAW, LAD/FBD, паспортов приводов, экранов HMI и PDF софт Siemens не требуется.\n'
        'Для настоящей выгрузки нужен установленный соответствующий Siemens-компонент и свежая проверка среды.\n'
        'Classic работает с исходными проектами без обязательных копий, использует прежние skip/resume и Phase1/Phase2.\n'
        'Для WinCC flexible 2008 проверьте среду SQL Server в настройках. Для MDF 611 и 782 вместе нужен SQL Server 2014. Обрабатываются только копии.\n'
        'Siemens STARTER использует 32-битный COM. Перед выгрузкой нажмите «Проверить среду STARTER». Экспорт выполняется на изолированной копии проекта .s7p.\n'
        'Каждое задание проверяет сохранность источника и завершение своих процессов; сборка сама Siemens не запускает.\n'
        'TIA V13–V17 открывает выбранные исходные проекты напрямую через отдельный воркер. Для новой версии воркера Siemens может запросить разрешение Openness.\n'
        'Активный рабочий каталог создаётся заново; исходные Siemens-проекты и действующие native-допуски в комплект не входят.\n'
        'Комплект содержит только выбранные программные компоненты и пустые схемы конфигурации.\n'
        'Производственные данные и исторические отчёты исключены.\n',encoding='utf-8')
    (destination/'README.txt').write_text('Factory Exporter '+VERSION+' — Offline Siemens Engineering Library (EN / RU / DE / 中文 / ES)\n\nLaunch: FactoryExporterNext\\desktop\\FactoryExporterDesktop\\FactoryExporterDesktop.exe\n'
        'No external Python installation is required. Extract the entire archive to any writable folder.\n'
        'UI language auto-detects from Windows (English international default) and switches in one click from the sidebar footer or "Settings & Environment".\n'
        'No Siemens software is required on this PC to browse saved RAW packs, STL/LAD/FBD diagrams, SINAMICS Drive Passports, WinCC flexible HMI screens, PDFs, diffs, or Search Index.\n'
        'To test immediately without Siemens installed: open "Transfer (ZIP)" -> "Import" -> "Open Archive..." and import DemoLine_01_PortablePack.zip.\n'
        'For live offline exports from .s7p / .ap* / .hmi, install the matching Siemens tool (or local SQL Server 2014 for WinCC flexible 2008) on the export workstation and run the environment check in Settings.\n'
        'All exports are strictly offline and read-only: original Siemens projects are never modified and no connection to a live PLC is ever made.\n'
        'See README.md, LICENSE (MIT), and THIRD_PARTY_NOTICES.md in this folder for full documentation and license notices.\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))

if __name__=='__main__':main()
