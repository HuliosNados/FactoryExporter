"""Deferred Classic views retain receipt scope and proven owner placement."""
import csv
import io
import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import test_raw_artifacts as fixtures
from coordinator.files import atomic_json, digest
from coordinator.pack_catalog import Catalog, initialise
from coordinator.pack_transfer import export_packs, import_packs
from factory_desktop.services import raw_artifacts
from factory_desktop.services.pack_payloads import resolve_payloads
from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.services.raw_lazy import clear_cache, load_component


class RawLazyParityTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.RawArtifactsTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        clear_cache()
        self.addCleanup(clear_cache)

    def program_rows(self):
        text = (self.f.output / 'STEP7_PROGRAM_INSTANCES.csv').read_text(encoding='utf-16')
        return list(csv.DictReader(io.StringIO(text)))

    def reseal(self, recorded_path=str):
        """Create consistent evidence in the temporary fixture, never originals."""
        with sqlite3.connect(self.f.workspace / 'state/jobs/queue.sqlite') as db:
            job, details = db.execute('SELECT id,details FROM jobs').fetchone()
            details = json.loads(details)
            receipt = self.f.workspace / details['receipt']['path']
            document = json.loads(receipt.read_text(encoding='utf-8'))
            document['result']['raw_files'] = [
                dict(path=recorded_path(path), sha256=digest(path), bytes=path.stat().st_size)
                for path in self.f.output.rglob('*') if path.is_file()]
            atomic_json(receipt, document)
            details['receipt']['sha256'] = digest(receipt)
            db.execute('UPDATE jobs SET details=? WHERE id=?', (json.dumps(details), job))
            db.commit()

    def selected(self, portable=False):
        discovered = scan_saved_packs(self.f.workspace, self.f.destination)
        if not portable:
            pack = discovered['projects'][0]
            return pack, pack['versions'][0], None
        parent = self.f.destination.parent
        source = initialise(parent / 'Source library')
        register_saved_packs(source, discovered)
        pack = source.list_projects()[0]
        archive = parent / 'Classic.zip'
        export_packs(source, archive, [pack['project_pack_id']],
                     resolver=lambda version: list(resolve_payloads(source, version, self.f.workspace)))
        target = initialise(parent / 'Target library')
        self.assertEqual(import_packs(target, archive)['errors'], [])
        moved = parent / 'Перенос 你好'
        target.root.rename(moved)
        target = Catalog(moved)
        pack = target.get_project(pack['project_pack_id'])
        return pack, target.list_versions(pack['project_pack_id'])[0], moved

    def component(self, selected, spec):
        pack, version, library = selected
        return load_component(self.f.workspace, pack, version, [], spec, library)

    def test_portable_preview_reuses_the_manifest_index_until_manifest_changes(self):
        from factory_desktop.services import pack_payloads
        from factory_desktop.services.preview import preview_raw

        selected = self.selected(portable=True)
        _, version, library = selected
        records = self.component(selected, {'kind': 'programs'})['raws']
        with patch.object(pack_payloads, 'portable_manifest', wraps=pack_payloads.portable_manifest) as manifest:
            for record in records:
                self.assertTrue(preview_raw(record)['text'])
            self.assertEqual(manifest.call_count, 1)
        path = Path(library) / version['locator']['manifest_path']
        path.write_bytes(b' ' * path.stat().st_size)
        with self.assertRaisesRegex(ValueError, 'Опись переносимой версии изменилась'):
            pack_payloads.verify_portable_member(records[0])

    def test_conflicting_symbol_file_is_not_offered_or_read_by_lazy_view(self):
        rows = self.program_rows()
        rows[0]['SymbolFile'] = str(self.f.output / 'source/controllers/drive/programs/two/SYMBOL_TABLE.asc')
        self.f.write_csv('STEP7_PROGRAM_INSTANCES.csv', rows)
        self.reseal()
        selected = self.selected()
        programs = self.component(selected, {'kind': 'programs'})
        cpu_program = next(node for node in fixtures.nodes(programs['children'])
                           if node['kind'] == 'program' and node['name'] == 'S7 Program')
        self.assertFalse(any(node.get('lazy_preview', {}).get('kind') == 'program_symbols'
                             for node in cpu_program['children']))

    def test_direct_lazy_symbol_request_rejects_conflicting_symbol_file(self):
        rows = self.program_rows()
        rows[0]['SymbolFile'] = str(self.f.output / 'source/controllers/drive/programs/two/SYMBOL_TABLE.asc')
        self.f.write_csv('STEP7_PROGRAM_INSTANCES.csv', rows)
        self.reseal()
        with self.assertRaises(ValueError):
            self.component(self.selected(), dict(kind='program_symbols', controller='cpu', program='one'))

    def test_portable_rejected_symbol_remap_cannot_fall_back_to_block_inventory(self):
        rows = self.program_rows()
        rows[0]['SymbolFile'] = r'C:\Foreign\SYMBOL_TABLE.asc'
        # All blocks are assigned, so _unassigned_programs cannot accidentally
        # reject this metadata before the deferred inventory reader is reached.
        rows[2]['ControllerId'] = 'unresolved_three'
        self.f.write_csv('STEP7_PROGRAM_INSTANCES.csv', rows)
        statuses = list(csv.DictReader(io.StringIO(
            (self.f.output / 'BLOCK_EXPORT_STATUS.csv').read_text(encoding='utf-16'))))
        statuses[2]['ControllerId'] = 'unresolved_three'
        self.f.write_csv('BLOCK_EXPORT_STATUS.csv', statuses)
        self.reseal()
        selected = self.selected(portable=True)
        with self.assertRaises(ValueError):
            self.component(selected, {'kind': 'programs'})
        with self.assertRaises(ValueError):
            self.component(selected, dict(kind='program_symbols', controller='cpu', program='one'))
        pack, version, library = selected
        with self.assertRaises(ValueError):
            load_saved_version(self.f.workspace, pack, version, [], library)

    def test_program_symbols_still_load_from_relocated_portable_version(self):
        selected = self.selected(portable=True)
        self.f.output.rename(self.f.destination / 'Original output unavailable')
        result = self.component(selected, dict(kind='program_symbols', controller='cpu', program='one'))
        self.assertIn('Local symbol', str(result['preview']['rows']))

    def cp_evidence(self, *, proven=True):
        rows = self.program_rows()
        for index, name in ((0, 'CPU 315-2 PN/DP'), (1, 'CP 343-1 Lean')):
            rows[index].update(ModuleName=name, StationLogPath=r'Project\Station',
                               ModuleLogPath='Project\\Station\\' + name,
                               ControllerDisplay=name)
        rows[1]['ProgramName'] = 'CP Program'
        if not proven:
            rows[1]['IdentityStatus'] = 'UNRESOLVED'
        self.f.write_csv('STEP7_PROGRAM_INSTANCES.csv', rows)
        self.reseal()

    def test_lazy_programs_preserve_proven_cp_owner_after_portable_root_rename(self):
        self.cp_evidence()
        for portable in (False, True):
            with self.subTest(portable=portable):
                selected = self.selected(portable)
                seen = []
                original = raw_artifacts._member_bytes
                def record(prior, relative, **kwargs):
                    seen.append(relative)
                    return original(prior, relative, **kwargs)
                with patch.object(raw_artifacts, '_member_bytes', side_effect=record):
                    result = self.component(selected, {'kind': 'programs'})
                cpu = next(node for node in result['children'] if node['name'] == 'CPU 315-2 PN/DP')
                cp = next((node for node in cpu['children'] if node['name'] == 'CP 343-1 Lean'), None)
                self.assertIsNotNone(cp)
                self.assertEqual(cp['kind'], 'module')
                self.assertNotIn('CP 343-1 Lean', [node['name'] for node in result['children']])
                self.assertIn('STEP7_HARDWARE_NETWORK.json', seen)
                self.assertIn('source/controllers/cpu/programs/one/SYMBOL_TABLE.asc', seen)
                self.assertFalse(any(name.endswith('.awl') or name.startswith('derived/') for name in seen))
                pack, version, library = selected
                full = load_saved_version(self.f.workspace, pack, version, [], library)
                full_programs = next(node for node in full['artifacts'][pack['project_pack_id']]
                                     if node['kind'] == 'programs')
                full_cp = next(node for node in fixtures.nodes(full_programs['children'])
                               if node['kind'] == 'module' and node['name'] == 'CP 343-1 Lean')
                self.assertEqual([node['name'] for node in cp['children']],
                                 [node['name'] for node in full_cp['children']])

    def test_unproven_cp_remains_separate(self):
        self.cp_evidence(proven=False)
        result = self.component(self.selected(), {'kind': 'programs'})
        cp = next(node for node in result['children'] if node['name'] == 'CP 343-1 Lean')
        self.assertEqual(cp['kind'], 'controller')


if __name__ == '__main__':
    unittest.main()
