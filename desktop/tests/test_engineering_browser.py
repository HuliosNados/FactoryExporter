import qt_cleanup
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication

class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):self.calls.append((work,done,failed))

class EngineeringBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def make(self):
        from factory_desktop.ui.engineering_browser import EngineeringBrowser
        tasks=Deferred();widget=EngineeringBrowser(Path('.'),tasks);self.addCleanup(widget.close);return widget,tasks
    def test_catalogue_refresh_does_not_replace_open_raw(self):
        widget,tasks=self.make();widget.stack.setCurrentWidget(widget.raw_browser)
        widget.refresh('X:/missing')
        self.assertEqual(widget.stack.currentWidget(),widget.raw_browser)
    def test_late_version_cannot_replace_new_selection(self):
        widget,tasks=self.make();widget._packs={'p':dict(project_pack_id='p',display_name='P',versions=[])}
        widget._current='p';widget.open_version({'version_id':'one'})
        widget.open_version({'version_id':'two'})
        tasks.calls[-2][1]({'projects':[{'id':'old','name':'old'}],'raws':[],'artifacts':{}})
        self.assertNotIn('old',widget.raw_browser._nodes)
    def test_read_only_catalogue_does_not_claim_full_integrity(self):
        widget,tasks=self.make();widget.apply_catalog({'projects':[dict(project_pack_id='p',display_name='P',environment='TIA_PORTAL',versions=[],integrity='VERIFIED',completeness='UNKNOWN')],'warnings':[]})
        row=widget.catalogue.model.rows[0]
        self.assertEqual(row['integrity'],'Квитанция проверена');self.assertEqual(row['completeness'],'Не определена')
    def test_explicit_write_registers_only_selected_projects(self):
        widget,tasks=self.make();widget._catalog=object();widget._scan={'projects':[{'project_pack_id':'selected'},{'project_pack_id':'unrelated'}]}
        with patch('factory_desktop.services.pack_sources.register_saved_packs') as register:
            widget._prepare(['selected'])
        self.assertEqual(register.call_args.args[1]['projects'],[{'project_pack_id':'selected'}])
    def test_read_provider_never_initialises_missing_library(self):
        widget,tasks=self.make()
        with patch('factory_desktop.ui.engineering_browser.initialise') as create:
            with self.assertRaises(ValueError):widget._read_catalog()
        create.assert_not_called()
    def test_old_catalogue_read_does_not_discard_newly_created_library(self):
        widget,tasks=self.make();widget.refresh('X:/empty')
        created=object();widget._catalog=created;widget._library_epoch+=1
        tasks.calls[0][1](({'projects':[],'warnings':[]},None))
        self.assertIs(widget._catalog,created);self.assertEqual(len(tasks.calls),2)

    def test_refresh_reuses_completed_and_in_flight_catalogues_until_changed(self):
        from factory_desktop.services import pack_sources
        from factory_desktop.ui.engineering_browser import EngineeringBrowser

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = root / 'state/jobs/queue.sqlite'
            queue.parent.mkdir(parents=True)
            tasks = Deferred()
            widget = EngineeringBrowser(root, tasks)
            self.addCleanup(widget.close)
            with closing(sqlite3.connect(queue)) as db, patch.object(
                pack_sources, 'scan_library_sources', wraps=pack_sources.scan_library_sources,
            ) as scan:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('PRAGMA wal_autocheckpoint=0')
                db.execute('CREATE TABLE jobs(id,state,request,details,updated)')
                db.commit()
                destination = root / 'delivery'
                widget.refresh(destination)
                widget.refresh(destination, [{'id': 'latest'}])
                self.assertEqual(len(tasks.calls), 1)
                work, done, _ = tasks.calls[-1]
                done(work())
                widget.refresh(destination, [{'id': 'new-project'}])
                self.assertEqual(widget._source_projects, [{'id': 'new-project'}])
                self.assertEqual(len(tasks.calls), 1)
                original_database = queue.read_bytes()
                db.execute("INSERT INTO jobs VALUES ('queued','QUEUED','{}','{}','now')")
                db.commit()
                self.assertEqual(queue.read_bytes(), original_database)
                for target, options in ((destination, {}), (destination, {'force': True}),
                                        (root / 'other-delivery', {})):
                    widget.refresh(target, **options)
                    work, done, _ = tasks.calls[-1]
                    done(work())
                self.assertEqual(len(tasks.calls), 4)
                self.assertEqual(scan.call_count, 4)

    def test_opening_registered_version_leaves_in_flight_scan_current(self):
        from coordinator.pack_catalog import initialise
        from factory_desktop.services import pack_sources
        from factory_desktop.ui.engineering_browser import EngineeringBrowser
        import test_pack_sources as fixtures

        fixture = fixtures.PackSourcesTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.add()
        catalog = initialise(fixture.root / 'out')
        pack_sources.register_saved_packs(catalog, fixture.scan())
        tasks = Deferred()
        widget = EngineeringBrowser(fixture.root, tasks)
        self.addCleanup(widget.close)
        widget.refresh(catalog.root)
        scan, done, _ = tasks.calls[0]
        result = scan()
        self.app.processEvents()
        shown = widget._scan
        generation, epoch = widget._scan_active
        widget._scan_event(dict(kind='progress', generation=generation, library_epoch=epoch,
                                catalog=catalog, done=1, total=2, partial_projects=[]))
        self.assertIs(widget._scan, shown)
        self.assertEqual(widget.scan_count.text(), '1 / 2')
        pid = next(iter(widget._packs))
        widget.open_project(pid)
        with patch.object(pack_sources, 'register_saved_packs', wraps=pack_sources.register_saved_packs) as register, patch(
            'factory_desktop.services.pack_version.load_saved_version',
            return_value={'projects': [], 'raws': [], 'artifacts': {}},
        ):
            widget.open_version(widget._packs[pid]['versions'][0])
            load, loaded, _ = tasks.calls[1]
            loaded(load())
        done(result)
        self.assertEqual(len(tasks.calls), 2)
        register.assert_not_called()
        self.assertIs(widget.stack.currentWidget(), widget.raw_browser)

    def test_main_window_keeps_catalogue_between_pages_and_project_snapshots(self):
        from factory_desktop.ui.window import MainWindow, ShellSection

        with tempfile.TemporaryDirectory() as folder:
            window = MainWindow(Path(folder), auto_load=False)
            self.addCleanup(window.close)
            browser = window.engineering_browser
            browser.tasks = tasks = Deferred()
            with patch.object(browser, 'refresh', wraps=browser.refresh) as refresh:
                window.apply_snapshot({'mode': 'local', 'projects': []})
                window.change_page(ShellSection.CATALOGUE)
                work, done, _ = tasks.calls[0]
                done(work())
                for section in (ShellSection.PROJECTS, ShellSection.JOBS, ShellSection.CATALOGUE,
                                ShellSection.INDEX, ShellSection.TRANSFER, ShellSection.CATALOGUE):
                    window.change_page(section)
                    window.apply_snapshot({'mode': 'local', 'projects': []})
                self.assertEqual(refresh.call_count, 1)
                window.refresh_button.click()
                self.assertTrue(refresh.call_args.kwargs['force'])
                self.assertEqual(len(tasks.calls), 2)

    def test_operator_job_completion_forces_one_catalogue_refresh(self):
        from factory_desktop.ui.window import MainWindow, ShellSection

        with tempfile.TemporaryDirectory() as folder:
            window = MainWindow(Path(folder), auto_load=False)
            self.addCleanup(window.close)
            browser = window.engineering_browser
            browser.tasks = tasks = Deferred()
            window.apply_snapshot({'mode': 'local', 'projects': []})
            window.change_page(ShellSection.CATALOGUE)
            work, done, _ = tasks.calls[0]
            done(work())
            window.change_page(ShellSection.JOBS)
            receipt = {'job_id': 'finished', 'state': 'SUCCEEDED', 'sealed': True,
                       'details': {'receipt': {'sha256': 'a' * 64}}}
            with patch.object(browser, 'refresh', wraps=browser.refresh) as refresh, patch.multiple(
                window, update_operator_table=lambda: None, watch_worker_attempt=lambda _: None,
                render_progress=lambda _: None, render_operator_controls=lambda _: None,
            ):
                window.apply_operator_progress(({'rows': []}, {}, None))
                window.apply_operator_progress(({'rows': [receipt]}, {}, None))
                window.apply_operator_progress(({'rows': [receipt]}, {}, None))
                refresh.assert_called_once_with(window.browser_config.get('destination'), [], force=True)
            self.assertEqual(len(tasks.calls), 2)

if __name__=='__main__':unittest.main()
