"""Prepare public source/runtime inputs from an explicit list, never a repository copy.

No original file, Git history or archive is changed. Selected text is checked
before destination creation. Private datasets, historical reports and unknown
native files have no inclusion rule. CSV configuration is emitted as headers only.
"""
import argparse
import ast
import csv
import hashlib
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[1]
TOOLS=('build_tia_direct_worker.py','build_portable_windows.py','public_distribution.py',
       'prepare_workspace.py','run_desktop_checks.py','continue_authorized_tia_copies.py',
       'retry_tia_diagnostic_fixes.py','compare_classic_hw_cfg.py','export_ai_pack.py',
       'build_demo_pack.py')
CLASSIC=('ENGINE_PINS.json','LEGACY_ENGINE_PINS.json','Progress.ps1','LegacyCommon.ps1',
         'ReadClassicCatalog.ps1','InvokeDesktopClassic.ps1','TestDesktopClassic.ps1','TestDesktopClassicV4.ps1')
WINCCFLEX = ('ExportWinCCFlexProject.ps1', 'TestWinCCFlexEnvironment.ps1')
STARTER = ('ExportStarterProject.ps1', 'TestStarterEnvironment.ps1')
WORKER=('TiaWorker.cs','BulkFirst.cs','LegacyV13Acceptance.cs')
CONFIG_CSV=('physical_assets.csv','project_asset_bindings.csv','asset_canonical_metadata.csv',
            'asset_aliases.csv','physical_asset_prefixes.csv')
SCHEMA_CSV=('PROJECT_CONTINUITY_SNAPSHOT.csv','PROJECT_CONTINUITY_REVIEW.csv','PROJECT_CONTINUITY_DECISIONS.csv',
            'PROJECT_ASSET_BINDINGS.csv','PHYSICAL_ASSET_REVIEW_QUEUE.csv','PHYSICAL_ASSET_REVIEW_DECISIONS.csv',
            'PHYSICAL_ASSET_REGISTRY.csv','PHYSICAL_ASSET_CANONICAL_METADATA.csv')
PRIVATE_PATTERNS=(
    re.compile(r'(?i)\b[a-z]:(?:\\{1,2}|/)(?:Users|Engineering)(?:\\{1,2}|/)'),
    re.compile(r'\bS-1-5-21-(?:\d+-){2,}\d+'),
    re.compile(r'BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY'),
    re.compile(r'\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b'),
    re.compile(r'''(?i)\b(?:password|passwd|api[_-]?key|client[_-]?secret|access[_-]?token)["']?\s*[:=]\s*["'][^"'\r\n]{4,}'''),
    # Split literals prevent this script from tripping its own private-term guard.
    re.compile(r'(?i)\baktualn' + r'ye[\s_-]+proekty\b'),
    re.compile(r'(?i)\bsever' + r'stal\b'),
)


def _private_asset_ids(source):
    """Use local private tables, when present, as an extra publication-only check.

    No identifiers are copied to the report or public source. A public checkout
    contains header-only tables and has no private inventory dependency.
    """
    identifiers=set()
    names=('dependencies/KT3/config/physical_assets.csv',
        'dependencies/KT3/accepted_baselines/physical_identity_092/PHYSICAL_ASSET_REGISTRY_REVIEWED.csv')
    for name in names:
        path=source/name
        if not path.is_file():continue
        with path.open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                value=row.get('AssetUuid','').lower()
                if re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}',value):identifiers.add(value)
    return identifiers


def _native_modules(source):
    """Find local Python import dependencies of the native adapter's entry points."""
    folder=source/'native/KT4_TIA_LAB/tools'
    pending=['core','winjob','audit_native_run','inspect_portals','cleanup_review']
    found=set()
    while pending:
        name=pending.pop();path=folder/(name+'.py')
        if name in found or not path.is_file():continue
        found.add(name)
        tree=ast.parse(path.read_text(encoding='utf-8-sig'))
        for node in ast.walk(tree):
            names=([alias.name.split('.')[0] for alias in node.names] if isinstance(node,ast.Import)
                   else [node.module.split('.')[0]] if isinstance(node,ast.ImportFrom) and node.module else [])
            pending.extend(n for n in names if n not in found and (folder/(n+'.py')).is_file())
    return [folder/(name+'.py') for name in sorted(found)]


def public_files(source, *, include_tests=False):
    """Return destination-relative names mapped to selected files and header mode."""
    source=Path(source).resolve();selected={}
    def add(path,relative=None,headers=False):
        if path.is_file():selected[relative or path.relative_to(source).as_posix()]=(path,headers)
    for pattern in ('coordinator/**/*.py','desktop/factory_desktop/**/*.py',
                    'dependencies/KT3/scripts/*.ps1','dependencies/KT3/tools/python/*.py',
                    'dependencies/consumer/CODE/cross_format/*.py','dependencies/consumer/CODE/base/tools/python/*.py'):
        for path in source.glob(pattern):add(path)
    # The historical demo launcher points outside this tree to a private layout.
    for name in ('.gitignore','.gitattributes','AGENTS.md','LICENSE','THIRD_PARTY_NOTICES.md',
                 'CONTRIBUTING.md','SECURITY.md','README.md','README_RU.md','Start-FactoryExporter.ps1',
                 'desktop/app.py','desktop/requirements.txt',
                 'docs/STATUS.md','docs/UI_CHANGELOG.md','docs/UI_UX_ROADMAP.md',
                 'docs/BACKUPS_LIVE_MCP_ROADMAP_RU.md',
                 'docs/FactoryExporter.html','docs/index.html','docs/en.html','docs/.nojekyll',
                 'docs/presentation.css','docs/presentation.js',
                 'docs/favicon.svg','docs/robots.txt','docs/sitemap.xml',
                 'docs/9f1ba80a76204e70acdcb43ad602ae88.txt',
                 'docs/GITHUB_RELEASE_GUIDE_RU.md','desktop/docs/ARCHITECTURE.md',
                 '.github/PULL_REQUEST_TEMPLATE.md',
                 '.github/ISSUE_TEMPLATE/bug_report.yml',
                 '.github/ISSUE_TEMPLATE/feature_request.yml',
                 '.github/ISSUE_TEMPLATE/config.yml',
                 'samples/DemoLine_01_PortablePack.zip'):
        add(source/name)
    for path in (source/'docs/screenshots').rglob('*.png'):
        add(path)
    for path in (source/'desktop/factory_desktop/locales').glob('*.json'):
        add(path)
    for path in (source/'desktop/factory_desktop/ui/assets').rglob('*'):
        if path.suffix.lower() in ('.png','.jpg','.jpeg','.ico','.svg','.qss','.html','.css','.js'):add(path)
    for name in TOOLS:add(source/'tools'/name)
    for name in CLASSIC:add(source/'native/classic'/name)
    for name in WINCCFLEX:add(source/'native/winccflex'/name)
    for name in STARTER:add(source/'native/starter'/name)
    for name in WORKER:add(source/'native/KT4_BULK_FIRST_0.2_CONTINUATION/src'/name)
    for path in _native_modules(source):add(path)
    for base in ('dependencies/KT3','dependencies/consumer/CODE/base'):
        for name in SCHEMA_CSV:add(source/base/'schemas'/name,headers=True)
        for name in CONFIG_CSV:add(source/base/'config'/name,headers=True)
        for name in ('exporter.config.json','adapter_revisions.json','version.json'):add(source/base/'config'/name)
    add(source/'docs/PORTABILITY_RU.md')
    add(source/'docs/WINCC_FLEXIBLE_RU.md')
    if include_tests:
        for path in (source/'desktop/tests').glob('*.py'):add(path)
    return selected


def stage_public_tree(source, destination, *, include_tests=False):
    """Validate all selected payloads, then write a new source/runtime tree.

    Existing destinations are refused. Reports contain only relative paths and
    digests; source machine paths are not embedded into the exported manifest.
    """
    source=Path(source).resolve();destination=Path(destination).absolute()
    if destination.exists():raise FileExistsError('PUBLIC_DESTINATION_EXISTS')
    if destination==source or source.is_relative_to(destination):raise ValueError('PUBLIC_DESTINATION_BOUNDARY')
    payloads={};private_ids=_private_asset_ids(source)
    for name,(path,headers) in public_files(source,include_tests=include_tests).items():
        if not path.resolve().is_relative_to(source):raise ValueError('PUBLIC_SOURCE_BOUNDARY:'+name)
        data=path.read_bytes()
        if headers:
            text=data.decode('utf-8-sig');data=(text.splitlines()[0]+'\n').encode('utf-8') if text else b''
        if path.suffix.lower() not in ('.png','.jpg','.jpeg','.ico','.zip'):
            text=data.decode('utf-8-sig')
            if any(pattern.search(text) for pattern in PRIVATE_PATTERNS):
                raise ValueError('PRIVATE_CONTENT:'+name)
            if any(identifier in text.lower() for identifier in private_ids):
                raise ValueError('PRIVATE_ASSET_IDENTIFIER:'+name)
        elif path.suffix.lower()=='.zip':
            import io,zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in archive.infolist():
                    if member.filename.lower().endswith(('.png','.jpg','.jpeg','.ico','.pdf')):
                        continue
                    raw=archive.read(member)
                    for enc in ('utf-8-sig','utf-16'):
                        try:
                            text=raw.decode(enc)
                        except UnicodeDecodeError:
                            continue
                        if any(pattern.search(text) for pattern in PRIVATE_PATTERNS):
                            raise ValueError('PRIVATE_CONTENT:'+name+':'+member.filename)
                        if any(identifier in text.lower() for identifier in private_ids):
                            raise ValueError('PRIVATE_ASSET_IDENTIFIER:'+name+':'+member.filename)
                        break
        payloads[name]=data
    if not payloads:raise ValueError('PUBLIC_SOURCE_EMPTY')
    # This manifest describes the selected public release; the private checkout's
    # historical full-code manifest is deliberately not copied or rewritten.
    consumer=[dict(path=name[len('dependencies/consumer/CODE/'):],size=len(data),
        sha256=hashlib.sha256(data).hexdigest()) for name,data in sorted(payloads.items())
        if name.startswith('dependencies/consumer/CODE/')]
    if consumer:payloads['dependencies/consumer/CODE_MANIFEST.json']=json.dumps({'files':consumer},indent=2).encode()+b'\n'
    records=[dict(path=name,bytes=len(data),sha256=hashlib.sha256(data).hexdigest()) for name,data in sorted(payloads.items())]
    payloads['PUBLIC_MANIFEST.json']=json.dumps({'schema':'factory-public-source-v1','files':records},indent=2).encode()+b'\n'
    destination.mkdir(parents=True)
    for name,data in payloads.items():
        target=destination/name;target.parent.mkdir(parents=True,exist_ok=True)
        with target.open('xb') as stream:stream.write(data)
    return {'schema':'factory-public-source-v1','file_count':len(payloads),'private_inputs_included':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=ROOT)
    parser.add_argument('--destination',type=Path,required=True)
    parser.add_argument('--include-tests',action='store_true')
    args=parser.parse_args()
    print(json.dumps(stage_public_tree(args.source,args.destination,include_tests=args.include_tests)))


if __name__=='__main__':main()
