"""Offscreen Qt UI tests for Project Pack and RAW version deletion."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup

from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from coordinator.files import canonical, digest, publish_bytes
from coordinator.pack_catalog import initialise
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from factory_desktop.ui.pack_catalogue import (
    PackCatalogue,
    ProjectPackRemoval,
    VersionRemoval,
)
from factory_desktop.ui.project_pack_view import ProjectPackView
from factory_desktop.ui.theme import stylesheet
from test_pack_catalogue import fixtures


class ImmediateTasks:
    """Synchronous task runner for deterministic offscreen Qt integration tests."""
    def start(self, work, done, failed):
        try:
            result = work()
        except Exception as error:
            failed(error)
        else:
            done(result)


class PackDeletionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_catalogue_context_delete_is_separate_from_project_activation(self):
        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                widget = PackCatalogue()
                self.addCleanup(widget.close)
                widget.theme = theme
                widget.setStyleSheet(stylesheet(theme))
                widget.resize(980, 650)
                projects, systems = fixtures()
                widget.set_catalog(projects[:8], systems)
                widget.show()
                self.app.processEvents()

                self.assertEqual(widget.model.columnCount(), 5)
                table = widget.project_table
                index = widget.model.index(0, 0)
                point = table.visualRect(index).center()
                open_spy = QSignalSpy(widget.open_project)
                delete_spy = QSignalSpy(widget.delete_project)
                QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(open_spy.count(), 0)

                menu = widget._build_context_menu('p0')
                self.addCleanup(menu.deleteLater)
                delete = next(action for action in menu.actions() if action.text() == 'Удалить Project Pack…')
                delete.trigger()
                self.assertEqual(delete_spy.count(), 1)
                self.assertEqual(delete_spy.at(0), ['p0'])
                self.assertEqual(open_spy.count(), 0)

                QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(open_spy.count(), 1)
                self.assertEqual(open_spy.at(0), ['p0'])
                self.assertEqual(delete_spy.count(), 1)

    def test_project_pack_view_header_delete_and_version_actions_menu(self):
        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                view = ProjectPackView()
                self.addCleanup(view.close)
                view.setStyleSheet(stylesheet(theme))
                view.header.setStyleSheet(stylesheet(theme))
                view.header.resize(940, 120)
                view.header.show()
                self.addCleanup(view.header.close)
                version = dict(
                    version_id='v-1',
                    receipt_sha256='a' * 64,
                    exported_at='2026-11-21T12:00:00+00:00',
                    completeness='COMPLETE',
                    integrity='VERIFIED',
                    size_bytes=4096,
                    is_primary=True,
                )
                view.set_pack(dict(
                    project_pack_id='p-1',
                    display_name='Line PLC',
                    environment='TIA_PORTAL',
                    completeness='COMPLETE',
                    size_bytes=4096,
                    versions=[version],
                ))
                self.app.processEvents()

                self.assertEqual(view.delete_button.text(), 'Удалить')
                self.assertEqual(view.delete_button.objectName(), 'dangerButton')
                self.assertLessEqual(view.delete_button.geometry().right(), view.header.width())

                proj_spy = QSignalSpy(view.delete_project_requested)
                QTest.mouseClick(view.delete_button, Qt.MouseButton.LeftButton)
                self.assertEqual(proj_spy.count(), 1)

                ver_spy = QSignalSpy(view.delete_version_requested)
                menu = view._build_version_menu(version)
                self.addCleanup(menu.deleteLater)
                del_action = next((a for a in menu.actions() if a.text() == 'Удалить версию RAW…'), None)
                self.assertIsNotNone(del_action)
                del_action.trigger()
                self.assertEqual(ver_spy.count(), 1)
                self.assertEqual(ver_spy.at(0)[0]['version_id'], 'v-1')

    def test_deletion_dialogs_default_unchecked_checkbox_and_blocked_index_state(self):
        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                inspection = dict(
                    scope='project',
                    project_pack_id='p-1',
                    display_name='KM5',
                    version_count=2,
                    size_bytes=2048,
                    disk_bytes_estimate=1024,
                    affected_systems=[{'system_id': 's1', 'display_name': 'КТС-1'}],
                    linked_documents=[{'document_id': 'd1', 'display_name': 'Схема'}],
                    inactive_index_count=1,
                    blocked=False,
                    block_reason='',
                    skipped_paths=[],
                )
                dlg = ProjectPackRemoval(inspection)
                self.addCleanup(dlg.close)
                dlg.setStyleSheet(stylesheet(theme))
                dlg.show()
                self.app.processEvents()

                self.assertEqual(dlg.objectName(), 'libraryDialog')
                self.assertEqual(dlg.confirm_button.objectName(), 'dangerButton')
                self.assertFalse(dlg.delete_files_checkbox.isChecked())
                self.assertTrue(dlg.confirm_button.isEnabled())
                self.assertIn('КТС-1', dlg.notice.text())
                self.assertIn('PDF', dlg.notice.text())
                self.assertIn('индекса', dlg.notice.text())
                self.assertIn('Siemens', dlg.files_hint.text())

                spy = QSignalSpy(dlg.confirmed)
                dlg.delete_files_checkbox.setChecked(True)
                QTest.mouseClick(dlg.confirm_button, Qt.MouseButton.LeftButton)
                self.assertEqual(spy.count(), 1)
                self.assertEqual(spy.at(0), [True])

                # Blocked by active index -> confirm button & checkbox disabled, reason visible
                blocked_dlg = VersionRemoval(dict(
                    scope='version',
                    project_pack_id='p-1',
                    display_name='KM5',
                    version_id='v-1',
                    exported_at='2026-11-21T12:00:00+00:00',
                    completeness='COMPLETE',
                    size_bytes=512,
                    is_primary=True,
                    remaining_version_count=1,
                    disk_bytes_estimate=512,
                    blocked=True,
                    block_reason='Удаление заблокировано: эта версия RAW используется действующим индексом.',
                    inactive_index_count=0,
                    skipped_paths=[],
                ))
                self.addCleanup(blocked_dlg.close)
                blocked_dlg.setStyleSheet(stylesheet(theme))
                blocked_dlg.show()
                self.app.processEvents()
                self.assertFalse(blocked_dlg.confirm_button.isEnabled())
                self.assertFalse(blocked_dlg.delete_files_checkbox.isEnabled())
                self.assertIn('заблокировано', blocked_dlg.notice.text().lower())

    def test_engineering_browser_end_to_end_version_and_project_deletion(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        workspace = root / 'ws'
        workspace.mkdir()
        lib = root / 'Lib'
        catalog = initialise(lib)

        p1 = catalog.register_project('LineA', 'TIA_PORTAL', {'id': 'a'})
        pid = p1['project_pack_id']
        for vid, payload, primary in (
            ('77777777-7777-4777-8777-777777777777', b'<A1/>', True),
            ('88888888-8888-4888-8888-888888888888', b'<A2/>', False),
        ):
            vdir = lib / 'RAW/versions' / vid
            pfile = vdir / 'payload/OB1.xml'
            pfile.parent.mkdir(parents=True, exist_ok=True)
            pfile.write_bytes(payload)
            psha = digest(pfile)
            mpath = vdir / 'MANIFEST.json'
            publish_bytes(
                mpath,
                canonical(dict(schema='factory-portable-raw-v1', version_id=vid, files=[dict(relative_path='OB1.xml', path='payload/OB1.xml', sha256=psha, bytes=len(payload))])) + b'\n',
                immutable=True,
            )
            rbytes = canonical(dict(schema='factory-job-receipt-v2', execution_kind='NATIVE', audit=dict(kind='NATIVE', verified=True), result=dict(files=[dict(path='OB1.xml', sha256=psha, bytes=len(payload))])))
            rsha = digest(pfile)  # placeholder replaced by real receipt sha
            rpath = lib / 'Catalog/Receipts' / (vid + '.tmp')
            rpath.parent.mkdir(parents=True, exist_ok=True)
            rpath.write_bytes(rbytes)
            rsha = digest(rpath)
            final_r = lib / f'Catalog/Receipts/{rsha}.json'
            rpath.rename(final_r)
            catalog.add_version(
                pid, rsha,
                dict(kind='portable_bundle', manifest_path=f'RAW/versions/{vid}/MANIFEST.json', manifest_sha256=digest(mpath)),
                '2026-11-21T10:00:00Z' if primary else '2026-11-22T10:00:00Z',
                len(payload), 'VERIFIED', 'COMPLETE',
                make_primary=primary, version_id=vid,
                metadata=dict(receipt_reference=dict(path=f'Catalog/Receipts/{rsha}.json', sha256=rsha)),
            )

        browser = EngineeringBrowser(workspace, ImmediateTasks())
        self.addCleanup(browser.close)
        browser._root = str(lib)
        browser.resize(980, 680)
        browser.show()
        browser.refresh(str(lib))
        self.app.processEvents()

        self.assertEqual(browser.catalogue.model.rowCount(), 1)
        browser.open_project(pid)
        self.assertEqual(browser.stack.currentWidget(), browser.versions_page)
        self.assertEqual(browser.versions.topLevelItemCount(), 2)

        # Delete primary version via signal with disk cleanup checked
        v1_record = next(v for v in browser._packs[pid]['versions'] if v['is_primary'])
        browser.project_pack.delete_version_requested.emit(v1_record)
        self.app.processEvents()
        self.assertIsInstance(browser._removal, VersionRemoval)
        browser._removal.delete_files_checkbox.setChecked(True)
        browser._removal.confirm_button.click()
        self.app.processEvents()

        self.assertEqual(browser.versions.topLevelItemCount(), 1)
        self.assertIsNone(catalog.get_project(pid)['primary_version_id'])
        self.assertFalse((lib / 'RAW/versions/77777777-7777-4777-8777-777777777777').exists())
        self.assertIn('Удалена версия RAW', browser.notice.text())

        # Delete the currently open Project Pack via header button -> returns to catalogue!
        browser.project_pack.delete_button.click()
        self.app.processEvents()
        self.assertIsInstance(browser._removal, ProjectPackRemoval)
        browser._removal.delete_files_checkbox.setChecked(True)
        browser._removal.confirm_button.click()
        self.app.processEvents()

        self.assertEqual(browser.stack.currentWidget(), browser.catalogue)
        self.assertEqual(browser.catalogue.model.rowCount(), 0)
        self.assertFalse((lib / 'RAW/versions/88888888-8888-4888-8888-888888888888').exists())
        self.assertIn('Удалён Project Pack', browser.notice.text())

    def test_engineering_browser_deletes_unregistered_workspace_legacy_without_resurrection(self):
        import hashlib, json, sqlite3
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        workspace = root / 'ws'
        (workspace / 'state/jobs/receipts').mkdir(parents=True)
        lib = root / 'Lib'
        initialise(lib)
        source_file = root / 'Siemens/LineZ.ap17'
        source_file.parent.mkdir()
        source_file.write_bytes(b'ORIG')

        raw_rel = 'state/jobs/tia_v17/job-z/raw/OB1.xml'
        raw_path = workspace / raw_rel
        raw_path.parent.mkdir(parents=True)
        raw_path.write_bytes(b'<Z/>')
        req = dict(
            source=dict(format='TIA_PORTAL', exact_version='17', path=str(source_file), display_name='LineZ', descriptor_id=str(source_file)),
            identity=dict(scope='PROJECT_ONLY'),
            delivery=dict(destination=str(lib)),
        )
        rec = dict(
            schema='factory-job-receipt-v2', job_id='job-z', execution_kind='NATIVE', native_verified=True,
            audit=dict(verified=True, kind='NATIVE'), request=req,
            result=dict(schema='factory-tia-v17-result-v1', files=[dict(path=raw_rel, bytes=4, sha256=digest(raw_path))]),
        )
        rec_bytes = canonical(rec)
        rec_path = workspace / 'state/jobs/receipts/job-z.json'
        rec_path.write_bytes(rec_bytes)
        det = dict(sealed=True, cleanup_proven=True, receipt=dict(path='state/jobs/receipts/job-z.json', sha256=hashlib.sha256(rec_bytes).hexdigest()))
        db = sqlite3.connect(workspace / 'state/jobs/queue.sqlite')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
        db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)', ('job-z', 'SUCCEEDED', json.dumps(req), json.dumps(det), '2026-11-22T01:00:00+00:00'))
        db.commit()

        browser = EngineeringBrowser(workspace, ImmediateTasks())
        self.addCleanup(browser.close)
        browser._root = str(lib)
        browser.refresh(str(lib))
        self.app.processEvents()
        self.assertEqual(browser.catalogue.model.rowCount(), 1)
        pid = browser.catalogue.model.rows[0]['project_pack_id']

        # Open delete dialog & cancel -> must NOT register or mutate library
        browser.delete_project(pid)
        self.app.processEvents()
        browser._removal.cancel_button.click()
        self.app.processEvents()
        from coordinator.pack_catalog import Catalog
        self.assertEqual(Catalog(lib).list_projects(), [])

        # Delete & confirm (keep files) -> must vanish and NOT resurrect on refresh!
        browser.delete_project(pid)
        self.app.processEvents()
        browser._removal.confirm_button.click()
        self.app.processEvents()
        self.assertEqual(browser.catalogue.model.rowCount(), 0)
        self.assertTrue(raw_path.is_file())
        browser.refresh(str(lib))
        self.app.processEvents()
        self.assertEqual(browser.catalogue.model.rowCount(), 0)


if __name__ == '__main__':
    unittest.main()
