import csv,tempfile,unittest,uuid,json
from pathlib import Path
from coordinator.files import atomic_json,digest
from factory_desktop.services import project_browser as browser

def capabilities(classic=False,tia=False):
    return {'classic':{'available':classic,'static_ready':classic,'native_qualified':False,'reasons':[]},
            'tia':{'portal_available':tia,'apis':{'17':'fixture.dll'} if tia else {},'openness_member':tia,'fixed_workspace':False},'platform':'Windows'}

class ProjectBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.ws=self.root/'workspace';self.ws.mkdir()
        self.sources=self.root/'sources';self.sources.mkdir();self.dest=self.root/'exports'
        self.sm=self.sources/'Machine_A/plc.s7p';self.sm.parent.mkdir();self.sm.write_bytes(b'SYNTHETIC_SM')
        (self.sm.parent/'Global').mkdir();(self.sm.parent/'ombstx').mkdir()
        self.tia=self.sources/'Machine_B/hmi.ap17';self.tia.parent.mkdir();self.tia.write_bytes(b'SYNTHETIC_TIA')
    def scan(self,caps=None):return browser.scan_projects(self.ws,[self.sources],self.dest,capabilities=caps or capabilities())
    def test_no_siemens_and_no_cf1_still_lists_both_families(self):
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.ws,'com_legacy')
        snapshot=self.scan();self.assertEqual(len(snapshot['projects']),2)
        self.assertEqual({r['family'] for r in snapshot['projects']},{'CLASSIC','TIA'})
        self.assertTrue(all(not r['ready'] for r in snapshot['projects']))
        self.assertTrue(any('STEP7' in r['issues'] for r in snapshot['projects'] if r['family']=='CLASSIC'))
        self.assertTrue(any('TIA Portal' in r['issues'] for r in snapshot['projects'] if r['family']=='TIA'))
    def test_missing_tia_does_not_block_classic_trial_readiness(self):
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.ws,'com_legacy')
        projects=self.scan(capabilities(classic=True))['projects']
        sm=next(r for r in projects if r['family']=='CLASSIC');tia=next(r for r in projects if r['family']=='TIA')
        self.assertTrue(sm['ready']);self.assertEqual(sm['readiness_code'],'READY_FOR_TRIAL')
        self.assertFalse(tia['ready']);self.assertIn('TIA Portal',tia['issues'])
    def test_missing_selected_file_is_an_actionable_row(self):
        missing=self.sources/'missing.s7p'
        result=browser.scan_projects(self.ws,[missing],self.dest,capabilities=capabilities(classic=True))
        self.assertEqual(len(result['projects']),1);row=result['projects'][0]
        self.assertFalse(row['ready']);self.assertIn('Не найден файл',row['issues'])
    def test_missing_classic_container_files_block_readiness(self):
        from coordinator.settings import set_classic_engine
        set_classic_engine(self.ws,'com_legacy')
        (self.sm.parent/'Global').rmdir()
        row=next(r for r in self.scan(capabilities(classic=True))['projects'] if r['family']=='CLASSIC')
        self.assertFalse(row['ready']);self.assertIn('Global',row['issues'])
    def test_same_basename_in_different_containers_is_not_merged(self):
        other=self.sources/'Machine_C/plc.s7p';other.parent.mkdir();other.write_bytes(self.sm.read_bytes())
        rows=[r for r in self.scan()['projects'] if r['family']=='CLASSIC']
        self.assertEqual(len(rows),2);self.assertNotEqual(rows[0]['id'],rows[1]['id'])
    def test_configuration_survives_restart_and_never_requires_cf1(self):
        browser.save_browser_config(self.ws,[self.sources],self.dest)
        config=browser.load_browser_config(self.ws)
        self.assertEqual(config['sources'],[str(self.sources)])
        self.assertEqual(config['destination'],str(self.dest))
        self.assertEqual(browser.load_browser_config(self.root/'fresh')['sources'],[])
    def test_destination_inside_sources_is_blocked_without_writing_source(self):
        output=self.sources/'output'
        result=browser.scan_projects(self.ws,[self.sources],output,capabilities=capabilities(classic=True))
        self.assertTrue(all(not r['ready'] for r in result['projects']))
        self.assertFalse(output.exists());self.assertEqual(self.sm.read_bytes(),b'SYNTHETIC_SM')
    def test_reviewed_uuid_and_project_key_are_retained(self):
        asset=str(uuid.uuid4());reg=self.ws/'config/classic/registry.csv';bind=self.ws/'config/classic/bindings.csv';reg.parent.mkdir(parents=True)
        for path,rows in [(reg,[{'AssetUuid':asset,'Status':'ACTIVE','DisplayName':'Machine A'}]),
                          (bind,[{'AssetUuid':asset,'ProjectKey':'existing_key','ProjectPath':str(self.sm),'BindingStatus':'REVIEWED'}])]:
            with path.open('w',newline='',encoding='utf-8') as f:
                w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
        atomic_json(reg.parent/'identity.json',{'registry':{'path':reg.relative_to(self.ws).as_posix(),'sha256':digest(reg)},
                    'bindings':{'path':bind.relative_to(self.ws).as_posix(),'sha256':digest(bind)}})
        row=next(r for r in self.scan()['projects'] if r['family']=='CLASSIC')
        self.assertEqual(row['asset_uuid'],asset);self.assertEqual(row['id'],'existing_key')
        self.assertEqual(row['metadata']['identity_scope'],'PHYSICAL_ASSET')
        bind.write_text('CORRUPTED',encoding='utf-8')
        row=next(r for r in self.scan(capabilities(classic=True))['projects'] if r['family']=='CLASSIC')
        self.assertTrue(row['ready'],row['issues'])
        self.assertEqual(row['identity_status'],'PROJECT_ONLY')
        self.assertFalse(row['metadata'].get('authoritative'))
        self.assertTrue(any('Привязки' in warning for warning in self.scan(capabilities(classic=True))['warnings']))
    def test_tia_archive_and_unsupported_version_show_clear_operator_reasons(self):
        """Compressed .zap* archives and unsupported .ap18+ must never emit legacy C3/OPEN_ONLY wording."""
        zap = self.sources / 'Archive_15_1/line.zap15_1'
        zap.parent.mkdir()
        zap.write_bytes(b'SYNTHETIC_ZAP')
        ap18 = self.sources / 'Future_18/line.ap18'
        ap18.parent.mkdir()
        ap18.write_bytes(b'SYNTHETIC_AP18')
        rows = {Path(r['path']).name: r for r in self.scan(capabilities(classic=True, tia=True))['projects']}
        self.assertFalse(rows['line.zap15_1']['ready'])
        self.assertIn('Архив TIA Portal (.zap15_1)', rows['line.zap15_1']['issues'])
        self.assertIn('Project → Retrieve', rows['line.zap15_1']['issues'])
        self.assertIn('.ap15_1', rows['line.zap15_1']['issues'])
        self.assertNotIn('native-контекст', rows['line.zap15_1']['issues'])
        self.assertNotIn('OPEN_ONLY', rows['line.zap15_1']['issues'])
        self.assertFalse(rows['line.ap18']['ready'])
        self.assertIn('TIA Portal V18', rows['line.ap18']['issues'])
        self.assertIn('не подключён маршрут выгрузки', rows['line.ap18']['issues'])
        self.assertNotIn('C3 Worker', rows['line.ap18']['issues'])
        self.assertNotIn('OPEN_ONLY', rows['line.ap18']['issues'])

if __name__=='__main__':unittest.main()
