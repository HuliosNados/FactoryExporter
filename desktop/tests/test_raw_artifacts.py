import csv
import tempfile
import unittest
from pathlib import Path

from coordinator.classic_legacy import legacy_request
from coordinator.files import atomic_json, digest
from coordinator.store import JobStore
from factory_desktop.services.classic_catalog import build_catalog


def nodes(children):
    for node in children:
        yield node
        yield from nodes(node['children'])


class RawArtifactsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.workspace, self.destination = root / 'workspace', root / 'out'
        self.output = self.destination / 'export'
        source = root / 'source' / 'project.s7p'
        source.parent.mkdir()
        source.write_bytes(b'fixture')
        self.rows = [{'Index': 1, 'Name': 'Project', 'LogPath': str(source)}]
        request = legacy_request({'path': str(source), 'metadata': {
            'classic_route': 'LEGACY_ORIGINAL', 'com_log_path': str(source)}},
            destination=self.destination, mode='incremental')
        identifier = request['request_id']
        status, programs = [], []
        for controller, program, name in [('cpu', 'one', 'S7 Program'), ('drive', 'two', 'S120_CU310_DP'),
                                          ('', 'three', 'Unassigned program')]:
            folder = f"source/controllers/{controller or 'unresolved_' + program}/programs/{program}"
            block = self.output / folder / 'blocks/FC1.awl'
            block.parent.mkdir(parents=True)
            block.write_text('FUNCTION FC 1 : VOID\nEND_FUNCTION\n', encoding='utf-8')
            status.append({'ControllerId': controller, 'ProgramInstanceId': program, 'Program': name,
                           'Block': 'FC1', 'Status': 'OK_INDIVIDUAL', 'Bytes': block.stat().st_size,
                           'File': str(block)})
            programs.append({'ControllerId': controller, 'ProgramInstanceId': program, 'ProgramName': name,
                             'ControllerDisplay': 'CPU 315-2 PN/DP' if controller == 'cpu' else 'Drive axis',
                             'StationName': 'Station' if controller else '', 'SourceDirectory': str(self.output / folder),
                             'IdentityStatus': 'PROVEN' if controller else 'CONTROLLER_UNRESOLVED',
                             'ModulePresent': 'True' if controller else 'False',
                             'ModuleReadStatus': 'PRESENT' if controller else 'NULL_OR_UNASSIGNED',
                             'SymbolFile': str(self.output / folder / 'SYMBOL_TABLE.asc')})
        self.write_csv('BLOCK_EXPORT_STATUS.csv', status)
        for owner, program_id, name, display in (
            ('cpu', 'empty', 'Metadata-only program', 'CPU 315-2 PN/DP'),
            ('empty-cp', 'table-only', 'Table-only program', 'CP 343-1 without AWL'),
        ):
            folder = self.output / f'source/controllers/{owner}/programs/{program_id}'
            folder.mkdir(parents=True)
            programs.append({**programs[0], 'ControllerId': owner, 'ProgramInstanceId': program_id,
                             'ProgramName': name, 'ControllerDisplay': display, 'SourceDirectory': str(folder),
                             'SymbolFile': str(folder / 'SYMBOL_TABLE.asc')})
        Path(programs[-1]['SymbolFile']).write_text(
            f"126,{'Table only symbol':24}{'I 1.0':12}{'BOOL':10}No code\n", encoding='utf-16')
        self.write_csv('STEP7_PROGRAM_INSTANCES.csv', programs)
        (self.output / 'source/controllers/cpu/programs/one/SYMBOL_TABLE.asc').write_text(
            f"126,{'Local symbol':24}{'I 0.0':12}{'BOOL':10}Program only\n", encoding='utf-16')
        self.ref_path = self.write_csv('derived/CROSS_REFERENCE_DERIVED.csv', [
            {'Block': 'FC1', 'ReferenceType': 'SYMBOL', 'Reference': 'Axis', 'ResolvedAddress': 'Q0.0',
             'SourceFile': r'controllers\cpu\programs\one\blocks\FC1.awl'},
            {'Block': 'FC1', 'ReferenceType': 'ABSOLUTE', 'Reference': 'I 1.0', 'ResolvedAddress': 'I1.0',
             'SourceFile': r'controllers\drive\programs\two\blocks\FC1.awl'},
            {'Block': 'FC1', 'ReferenceType': 'ABSOLUTE', 'Reference': 'I 9.0', 'ResolvedAddress': 'I9.0',
             'SourceFile': r'other\controllers\cpu\programs\one\blocks\FC1.awl'},
        ])
        self.write_csv('derived/PROGRAM_STRUCTURE.csv', [
            {'Caller': 'FC1', 'TargetRaw': 'FC 100', 'Target': 'FC100',
             'SourceFile': r'controllers\cpu\programs\one\blocks\FC1.awl'},
        ])
        symbol_path = self.write_csv('stored_symbols/11049/SYMBOLS.csv', [
            {'symbol': 'Project symbol', 'address_iec': 'I 1.0', 'address_local': 'E 1.0',
             'data_type': 'BOOL', 'comment': 'Stored offline'},
        ])
        atomic_json(self.output / 'STEP7_STORED_SYMBOLS.json', {
            'schema': 'factory-classic-stored-symbols-v1', 'scope': 'PROJECT_SYMBOL_TABLES', 'entries': [
                {'table_id': '11049', 'parent_id': '110', 'state': 'EXPORTED', 'name': 'Simboli',
                 'csv': 'stored_symbols/11049/SYMBOLS.csv', 'csv_sha256': digest(symbol_path), 'rows': 1},
            ],
        })
        dp_port = {'id': 20, 'type': 2364799, 'name': 'MPI/DP', 'kind': 'HARDWARE_OBJECT', 'domain': 's7hkdmax'}
        module = {'id': 2, 'type': 1315001, 'name': 'CPU 315-2 PN/DP', 'kind': 'HARDWARE_OBJECT',
                  'submodules': [dp_port],
                  'domain': 's7hkcomx', 'module_slot': 2, 'catalog_order_number': '6ES7 315-2EH14-0AB0'}
        station = {'id': 3, 'type': 1314969, 'domain': 's7hstatx', 'kind': 'STATION',
                   'name': 'Station', 'station_family': 'S7-300'}
        rack = {'id': 4, 'type': 1314992, 'domain': 's7hss30x', 'kind': 'HARDWARE_OBJECT', 'name': 'Rack 0'}
        shared_rack = {**rack, 'id': 40, 'name': 'Shared rack'}
        shared_cpu_1 = {**module, 'id': 41, 'name': 'CPU 1', 'submodules': []}
        shared_cpu_2 = {**module, 'id': 42, 'name': 'CPU 2', 'submodules': []}
        system = {'id': 10, 'type': 1314971, 'domain': 's7hdpssx', 'kind': 'PROFIBUS_MASTER_SYSTEM', 'name': 'DP',
                  'unit_type': 1314969, 'unit_id': 3}
        pn_system = {'id': 30, 'type': 1316787, 'domain': 's7hssiox', 'kind': 'PROFINET_IO_SYSTEM', 'name': 'PN IO',
                     'unit_type': 1314969, 'unit_id': 3}
        pn_drive = {'id': 31, 'type': 19799129, 'domain': 'u7tdevcx', 'kind': 'RELATED_PROJECT_OBJECT',
                    'name': '6SL3 040-1MA01-0Axx', 'unit_type': 1316787, 'unit_id': 30}
        device = {'id': 11, 'type': 1314988, 'domain': 's7hslntx', 'kind': 'PROFIBUS_DEVICE', 'name': 'Remote I/O'}
        unknown = {'id': 12, 'type': 1314988, 'domain': 's7hslntx', 'kind': 'PROFIBUS_DEVICE', 'name': 'Unknown'}
        cp = {'id': 13, 'type': 2367632, 'domain': 's7wb53ax', 'kind': 'RELATED_PROJECT_OBJECT',
              'name': 'CP 343-1 Lean', 'unit_type': 1314992, 'unit_id': 4}
        cp_unassigned = {**cp, 'id': 14, 'name': 'CP343-1', 'unit_id': 99}
        cp_shared = {**cp, 'id': 15, 'name': 'CP343-1 Shared', 'unit_id': 40}

        def relation(relation_id, source, target):
            return {'relation_id': relation_id, 'source': [source['type'], source['id']],
                    'target': [target['type'], target['id']], 'resolution': 'EXACT'}

        atomic_json(self.output / 'STEP7_HARDWARE_NETWORK.json', {
            'schema': 'factory-classic-hardware-v1', 'scope': 'SAVED_OFFLINE_METADATA', 'complete': False,
            'objects': [module, dp_port, station, rack, shared_rack, shared_cpu_1, shared_cpu_2,
                        system, pn_system, pn_drive, device, unknown, cp, cp_unassigned, cp_shared],
            'network_systems': [system, pn_system],
            'relations': [relation(1315824, station, system), relation(1315825, system, station),
                          relation(1315834, system, dp_port), relation(1315835, dp_port, system),
                          relation(1315877, station, pn_system), relation(1315876, pn_system, station),
                          relation(1315880, pn_system, pn_drive),
                          relation(1315826, rack, cp), relation(1315838, station, cp),
                          relation(1315826, shared_rack, cp_shared), relation(1315838, station, cp_shared)],
            'device_memberships': [
                {'device': [1314988, 11], 'system': [1314971, 10], 'domain': 's7hslntx', 'resolution': 'EXACT'},
                {'device': [1314988, 12], 'system': [1314971, 10], 'domain': 's7hslntx', 'resolution': 'AMBIGUOUS'},
            ],
            'station_hardware': [{'station': station, 'racks': [{'rack': rack, 'modules': [module]},
                                 {'rack': shared_rack, 'modules': [shared_cpu_1, shared_cpu_2]}]}],
            'netpro_subnets': [{'type': 'MPI', 'name': 'MPI-Net1', 'default_name': 'MPI(1)', 'name_offset': 10}],
        })
        started = '2026-11-05T12:00:00+00:00'
        atomic_json(self.output / 'STEP7_EXPORT_COMPLETE.json', {
            'RunId': 'run', 'RunStartedUtc': started, 'ProjectPath': str(source),
            'ExpectedUserBlocks': 3, 'BlocksOk': 3, 'BlocksProtected': 0, 'BlocksFailed': 0})
        members = [*self.output.rglob('*.*')]
        receipt = self.workspace / f'state/jobs/receipts/{identifier}/receipt.json'
        atomic_json(receipt, {'schema': 'factory-job-receipt-v2', 'job_id': identifier,
            'execution_kind': 'NATIVE', 'request': request, 'audit': {'kind': 'NATIVE', 'verified': True},
            'result': {'schema': 'factory-classic-legacy-result-v1', 'direct_output': True,
                       'source_unchanged': True, 'cleanup_proven': True, 'source_mode': 'ORIGINAL',
                       'source_path': str(source), 'output_path': str(self.output), 'run_id': 'run',
                       'run_started_utc': started, 'exported': 3, 'remaining': 0, 'protected': 0,
                       'raw_files': [{'path': str(p), 'sha256': digest(p), 'bytes': p.stat().st_size}
                                     for p in members]}})
        with JobStore(self.workspace) as store:
            store.accept(request)
            for state in ('PREPARING', 'RUNNING', 'VERIFYING'):
                store.transition(identifier, state)
            store.transition(identifier, 'SUCCEEDED', sealed=True, cleanup_proven=True,
                receipt={'path': receipt.relative_to(self.workspace).as_posix(), 'sha256': digest(receipt)})

    def write_csv(self, name, rows):
        path = self.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('w', encoding='utf-16', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)
        return path

    def load(self, destination=None):
        from factory_desktop.services import raw_artifacts
        destination = destination or self.destination
        catalog = build_catalog(self.workspace, self.rows, destination, include_history=True)
        return catalog, raw_artifacts.catalog_artifacts(self.workspace, catalog['projects'], destination, catalog['raws'])

    def test_program_cp_owners_follow_verified_hardware_without_merging_stations(self):
        from factory_desktop.services.raw_artifacts import _group_cp_programs, _node

        station_name, cpu_name, cp_name = 'Station A', 'CPU 315-2 PN/DP', 'CP 343-1 Lean'
        station = _node('station', station_name, 'station', children=[
            _node('rack', 'Rack 0', 'rack', children=[
                _node('mounted-cpu', cpu_name, 'controller', children=[_node('mounted-cp', cp_name, 'module')])
            ])
        ])
        hardware = [_node('hw', 'Hardware', 'hardware', children=[station])]

        def owner(key, name, station):
            row = {'IdentityStatus': 'PROVEN', 'StationName': station,
                   'StationLogPath': f'Project\\{station}', 'ModuleLogPath': f'Project\\{station}\\{name}',
                   'ModuleName': name}
            return row, _node(key, name, 'controller')

        cpu, cp = owner('cpu', cpu_name, station_name), owner('cp', cp_name, station_name)
        unrelated = owner('cp-other', cp_name, 'Station B')
        roots = _group_cp_programs([cp, unrelated, cpu], hardware)
        self.assertEqual([node['id'] for node in roots], ['cp-other', 'cpu'])
        self.assertEqual(cpu[1]['children'][0]['id'], 'cp')

    def test_exact_program_owns_its_awl_and_derived_rows(self):
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        programs = {n['name']: n for n in nodes(roots) if n['kind'] == 'program'}
        cpu, drive = programs['S7 Program'], programs['S120_CU310_DP']
        for program, reference in [(cpu, 'Axis'), (drive, 'I 1.0')]:
            block = next(n for n in nodes(program['children']) if n['kind'] == 'block')
            raw = next(r for r in catalog['raws'] if r['id'] == block['id'])
            self.assertIs(raw, block['preview'])
            xref = next(n['preview'] for n in program['children'] if n['name'] == 'Перекрёстные ссылки')
            self.assertEqual(len(xref['rows']), 1)
            self.assertIn(reference, xref['rows'][0])
        self.assertNotIn('Q0.0', str(cpu))
        self.assertIn('FC 100', str(cpu))
        self.assertNotIn('FC 100', str(drive))
        self.assertIn('Local symbol', str(cpu))
        self.assertNotIn('Local symbol', str(drive))

    def test_project_displays_saved_hardware_network_drive_and_symbols(self):
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        self.assertIn('6ES7 315-2EH14-0AB0', str(roots))
        self.assertTrue(any(n['kind'] == 'drive' and n['name'] == 'Drive axis' for n in nodes(roots)))
        self.assertFalse(any(n['name'] == 'MPI-Net1' for n in nodes(roots)))
        self.assertIn('MPI-Net1', next(n['preview']['topology']['netpro']['rows'] for n in roots if n['name'] == 'Сети и шины')[0])
        self.assertIn('Project symbol', str(roots))
        self.assertFalse(any('Project symbol' in str(n) for n in nodes(roots) if n['kind'] == 'program'))
        project_symbols = next(n for n in roots if n['name'] == 'Таблицы символов проекта')
        self.assertEqual([n['name'] for n in project_symbols['children']], ['Таблица символов 11049'])
        topology = next(n['preview']['topology'] for n in roots if n['name'] == 'Сети и шины')
        labels = {n['id']: n['label'] for n in topology['nodes']}
        edges = {(labels[left], labels[right], kind)
                 for (left, right), kind in zip(topology['edges'], topology['edge_kinds'])}
        self.assertIn(('CPU 315-2 PN/DP', 'DP', 'owns'), edges)
        self.assertIn(('DP', 'Remote I/O', 'membership'), edges)
        self.assertIn(('Station', 'PN IO', 'owns'), edges)
        self.assertIn(('PN IO', '6SL3 040-1MA01-0Axx', 'membership'), edges)
        self.assertIn({'label': 'Unknown', 'role': 'device', 'protocol': 'PROFIBUS'},
                      [{k: v for k, v in n.items() if k != 'id'} for n in topology['nodes']])
        self.assertFalse(any('Unknown' in edge for edge in edges))
        self.assertEqual({n['label'] for n in topology['nodes'] if n['role'] == 'controller'},
                         {'CPU 315-2 PN/DP', 'CPU 1', 'CPU 2'})

    def test_hardware_groups_network_devices_and_cp_by_confirmed_owner(self):
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        hardware = next(n for n in roots if n['kind'] == 'hardware')
        station = next(n for n in hardware['children'] if n['name'] == 'Station')
        rack = next(n for n in station['children'] if n['name'] == 'Rack 0')
        cpu = next(n for n in rack['children'] if n['name'] == 'CPU 315-2 PN/DP')
        cp = next(n for n in cpu['children'] if n['name'] == 'CP 343-1 Lean')
        self.assertIn(('Стойка STEP 7', 'Rack 0'), cp['preview']['fields'])
        shared = next(n for n in station['children'] if n['name'] == 'Shared rack')
        self.assertIn('CP343-1 Shared', [n['name'] for n in shared['children']])
        self.assertFalse(any(n['kind'] == 'network' for n in nodes(hardware['children'])))
        self.assertIn(('Мастер-шина', 'DP'), cpu['preview']['fields'])
        network = next(n for n in roots if n['name'] == 'Сети и шины')
        self.assertEqual({n['name']: [child['name'] for child in n['children']]
                          for n in network['children'] if n['kind'] == 'network'},
                         {'DP': ['Remote I/O'], 'PN IO': ['6SL3 040-1MA01-0Axx']})
        unassigned = next(n for n in hardware['children'] if n['name'] == 'Без подтверждённой привязки')
        self.assertEqual({n['name'] for n in unassigned['children']}, {'CP343-1'})
        unlinked = next(n for n in network['children'] if n['name'] == 'Участники без подтверждённой привязки')
        self.assertEqual([n['name'] for n in unlinked['children']], ['Unknown'])

    def test_verified_unassigned_program_keeps_its_canonical_awl(self):
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        programs = next(n for n in roots if n['kind'] == 'programs')
        self.assertEqual(programs['name'], 'Программы')
        cpu = next(n for n in programs['children'] if n['kind'] == 'controller')
        self.assertEqual([n['name'] for n in cpu['children']], ['S7 Program'])
        unknown = next(n for n in programs['children'] if n['name'] == 'Контроллер не определён')
        program, = unknown['children']
        self.assertEqual(program['name'], 'Unassigned program')
        block = next(n for n in program['children'] if n['kind'] == 'block')
        self.assertEqual(block['preview']['owner'], '')
        self.assertIn('unresolved_three', block['preview']['path'])
        self.assertEqual(len(catalog['raws']), 3)

    def test_programs_branch_hides_metadata_and_table_only_programs(self):
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        programs = next(n for n in roots if n['kind'] == 'programs')
        self.assertEqual({n['name'] for n in nodes(programs['children']) if n['kind'] == 'program'},
                         {'S7 Program', 'S120_CU310_DP', 'Unassigned program'})
        self.assertNotIn('CP 343-1 without AWL', str(programs))
        self.assertNotIn('Table only symbol', str(programs))

    def test_project_symbol_tables_visible_without_programs_branch(self):
        (self.output / 'STEP7_PROGRAM_INSTANCES.csv').unlink()
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        self.assertFalse(any(n['kind'] == 'programs' for n in roots))
        self.assertTrue(any(n['name'] == 'Таблицы символов проекта' for n in roots))

    def test_changed_and_unpinned_members_stay_hidden(self):
        with self.ref_path.open('ab') as stream:
            stream.write(b' ')
        self.write_csv('derived/SYMBOLS_PARSED.csv', [
            {'Symbol': 'Unpinned', 'SourceFile': r'controllers\cpu\programs\one\SYMBOL_TABLE.asc'},
        ])
        catalog, tree = self.load()
        roots = tree[catalog['projects'][0]['id']]
        self.assertNotIn('Перекрёстные ссылки', str(roots))
        self.assertNotIn('Unpinned', str(roots))
        self.assertIn('FC 100', str(roots))
        self.assertEqual(self.load(self.destination.parent / 'other')[1], {})
