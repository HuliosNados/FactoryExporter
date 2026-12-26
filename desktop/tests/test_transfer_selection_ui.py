"""Transfer choices are exact, project-scoped and frozen before worker dispatch."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QDialog
from coordinator.pack_catalog import initialise
from coordinator.files import digest
from factory_desktop.ui.index_selection import IndexSelection
from factory_desktop.ui.pack_transfer import PackTransfer


class Deferred:
    def __init__(self):
        self.calls = []
    def start(self, work, done, failed):
        self.calls.append((work, done, failed))
    def finish(self):
        work, done, failed = self.calls.pop(0)
        done(work())


class TransferSelectionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.catalog = initialise(self.root / 'Library')
        self.a = self.catalog.register_project('A', 'STEP7_CLASSIC', {'anchor': 'A'})
        self.b = self.catalog.register_project('B', 'STEP7_CLASSIC', {'anchor': 'B'})
        self.av = self.catalog.add_version(self.a['project_pack_id'], 'a' * 64,
            {'kind': 'fixture'}, '2026-11-21T00:00:00Z', 10, 'VERIFIED', 'COMPLETE')
        self.bv = self.catalog.add_version(self.b['project_pack_id'], 'b' * 64,
            {'kind': 'fixture'}, '2026-11-21T00:00:00Z', 10, 'VERIFIED', 'COMPLETE')
        self.projects = [dict(self.catalog.get_project(p['project_pack_id']),
                              versions=self.catalog.list_versions(p['project_pack_id'])) for p in (self.a, self.b)]
        for project in self.projects:
            project['documents'] = [dict(document_id='shared-document', display_name='Shared PDF',
                primary_revision_id='shared-revision', revisions=[dict(revision_id='shared-revision',
                    created_at='2026-11-21T00:00:00Z', source_name='Shared.pdf')])]
        self.tasks = Deferred()

    def widget(self):
        widget = PackTransfer(self.tasks, lambda: self.catalog, lambda ids: self.catalog,
            lambda catalog, version: [], selection_metadata=lambda ids: copy.deepcopy(self.projects))
        self.addCleanup(widget.close)
        widget.refresh(self.projects, [])
        for number in range(widget.tree.topLevelItemCount()):
            widget.tree.topLevelItem(number).setCheckState(0, Qt.CheckState.Checked)
        return widget

    def test_card_policy_survives_deferred_widget_deletion_and_rebuild(self):
        from PySide6.QtCore import QCoreApplication,QEvent
        from PySide6.QtWidgets import QTreeWidgetItem,QCheckBox
        widget=self.widget();tree=widget.import_tree
        item=QTreeWidgetItem(['Imported','Тот же проект']);item.setData(0,Qt.ItemDataRole.UserRole,('p','SAME_PROJECT'));tree.addTopLevelItem(item)
        combo=QComboBox();combo.addItem('Пропустить','skip');combo.addItem('Добавить в историю','history')
        widget.import_cards.rebuild(tree,{'p':combo})
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        combo.setCurrentIndex(1);self.assertEqual(combo.currentData(),'history')
        self.assertEqual(widget.import_cards.findChildren(QCheckBox),[])
        widget.import_cards.rebuild(tree,{'p':combo})
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.assertEqual(combo.currentData(),'history')
        combo.activated.emit(1);self.assertIs(tree.currentItem(),item)

    def test_system_selection_requires_content_for_every_member(self):
        dialog = IndexSelection(self.projects, page_ranges=False,
            required_project_ids=[self.a['project_pack_id'], self.b['project_pack_id']])
        self.addCleanup(dialog.close)
        dialog.leaves[0].setCheckState(0, Qt.CheckState.Checked)
        with self.assertRaises(ValueError):
            dialog.choices()
        for item in dialog.leaves:
            choice = item.data(0, Qt.ItemDataRole.UserRole)[0]
            if choice['project_pack_id'] == self.b['project_pack_id'] and 'revision_id' in choice:
                item.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(len(dialog.choices()), 2)
        self.assertEqual(dialog.page_inputs, {})

    def test_manual_selection_resolves_receipts_after_registration_and_scopes_pdf_links(self):
        widget = self.widget()
        widget.mode.setCurrentIndex(widget.mode.findData('manual'))
        choices = [dict(project_pack_id=self.a['project_pack_id'], revision_id='shared-revision'),
                   dict(project_pack_id=self.b['project_pack_id'], receipt_sha256='b' * 64)]
        captured = {}
        class Selection:
            def __init__(self, projects, parent, **kwargs):
                captured.update(kwargs)
            def exec(self):return QDialog.DialogCode.Accepted
            def choices(self):return choices
        with patch('factory_desktop.ui.pack_transfer.IndexSelection', Selection, create=True), \
             patch('factory_desktop.ui.pack_transfer.QFileDialog.getSaveFileName', return_value=(str(self.root / 'Out.zip'), '')), \
             patch('coordinator.pack_transfer.export_packs', return_value={}) as export:
            widget.export_selected()
            # Even programmatic changes after dispatch cannot change this job.
            widget.mode.setCurrentIndex(widget.mode.findData('all'))
            widget.include_documents.setChecked(False)
            choices.clear()
            self.tasks.finish()
        self.assertFalse(captured['page_ranges'])
        self.assertEqual(set(captured['required_project_ids']), {self.a['project_pack_id'], self.b['project_pack_id']})
        kwargs = export.call_args.kwargs
        self.assertEqual(kwargs['version_ids'], [self.bv['version_id']])
        self.assertEqual(kwargs['document_selections'], {
            self.a['project_pack_id']: ['shared-revision'], self.b['project_pack_id']: []})
        self.assertTrue(kwargs['include_documents'])

    def test_busy_disables_content_and_project_changes_and_signals_root_guard(self):
        widget = self.widget()
        changes = []
        widget.busy_changed.connect(changes.append)
        widget.busy(True)
        self.assertFalse(widget.tree.isEnabled())
        self.assertFalse(widget.mode.isEnabled())
        self.assertFalse(widget.include_raw.isEnabled())
        self.assertFalse(widget.include_documents.isEnabled())
        self.assertTrue(widget.cancel.isEnabled())
        widget.busy(False)
        self.assertEqual(changes, [True, False])

    def test_documents_only_all_history_exports_with_raw_disabled(self):
        widget = self.widget()
        widget.mode.setCurrentIndex(widget.mode.findData('all'))
        widget.include_raw.setChecked(False)
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getSaveFileName', return_value=(str(self.root / 'Docs.zip'), '')), \
             patch('coordinator.pack_transfer.export_packs', return_value={}) as export:
            widget.export_selected()
            self.tasks.finish()
        self.assertEqual(export.call_args.kwargs['version_ids'], 'all')
        self.assertFalse(export.call_args.kwargs['include_raw'])
        self.assertTrue(export.call_args.kwargs['include_documents'])

    def test_cancel_button_targets_the_current_operation_event(self):
        widget = self.widget()
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getSaveFileName', return_value=(str(self.root / 'Cancel.zip'), '')), \
             patch('coordinator.pack_transfer.export_packs', return_value={}) as export:
            widget.export_selected()
            widget.cancel.click()
            work, done, failed = self.tasks.calls[0]
            work()
        self.assertTrue(export.call_args.kwargs['cancel']())

    def test_new_operation_does_not_keep_previous_completed_progress(self):
        widget = self.widget()
        widget.overall.setValue(100)
        widget.current.setValue(100)
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getSaveFileName', return_value=(str(self.root / 'Next.zip'), '')):
            widget.export_selected()
        self.assertEqual(widget.overall.value(), 0)
        self.assertEqual(widget.current.value(), 0)

    def test_late_progress_from_an_invalidated_operation_is_ignored(self):
        widget = self.widget()
        request, cancel, progress = widget._begin()
        widget.show_progress(dict(_request=request, stage='COPY', overall_done=1, overall_total=2))
        before = widget.notice.text()
        widget.invalidate()
        widget.show_progress(dict(_request=request, stage='COMPLETE', overall_done=1, overall_total=1))
        self.assertEqual(widget.notice.text(), before)
        self.assertLess(widget.overall.value(), 100)

    def test_same_uuid_different_identity_defaults_to_separate_project(self):
        widget = self.widget()
        foreign = dict(self.a, source_identity={'anchor': 'different'}, versions=[])
        inspection = {'manifest': {'projects': [foreign], 'documents': []}}
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getOpenFileName', return_value=(str(self.root / 'In.zip'), '')), \
             patch('coordinator.pack_transfer.inspect_archive', return_value=inspection):
            widget.inspect_selected()
            self.tasks.finish()
        self.assertEqual(widget._policies[self.a['project_pack_id']].currentData(), 'separate')
        self.assertIn('друг', widget.tree.topLevelItem(0).text(1).casefold())

    def test_manual_mixed_content_zip_roundtrip_keeps_shared_pdf_link_scope(self):
        from coordinator.pack_documents import Documents
        from coordinator.pack_transfer import inspect_archive, import_packs
        from test_pack_documents import pdf_bytes
        pdf = self.root / 'Схема 你好.pdf'
        pdf.write_bytes(pdf_bytes())
        docs = Documents(self.catalog)
        revision = docs.import_pdf(pdf, project_ids=[self.a['project_pack_id'], self.b['project_pack_id']])
        raw = self.root / 'Block.xml'
        raw.write_bytes(b'<Block/>')
        widget = self.widget()
        widget.resolver = lambda catalog, version: [dict(relative_path='PLC/Block.xml', source=raw,
                                                         sha256=digest(raw), bytes=raw.stat().st_size)]
        widget.mode.setCurrentIndex(widget.mode.findData('manual'))
        selected = [dict(project_pack_id=self.a['project_pack_id'], revision_id=revision['revision_id']),
                    dict(project_pack_id=self.b['project_pack_id'], receipt_sha256='b' * 64)]
        class Selection:
            def __init__(self, *args, **kwargs):pass
            def exec(self):return QDialog.DialogCode.Accepted
            def choices(self):return selected
        archive = self.root / 'Перенос 你好.zip'
        with patch('factory_desktop.ui.pack_transfer.IndexSelection', Selection), \
             patch('factory_desktop.ui.pack_transfer.QFileDialog.getSaveFileName', return_value=(str(archive), '')):
            widget.export_selected()
            self.tasks.finish()
        manifest = inspect_archive(archive)['manifest']
        projects = {project['project_pack_id']: project for project in manifest['projects']}
        self.assertEqual(projects[self.a['project_pack_id']]['versions'], [])
        self.assertEqual([version['version_id'] for version in projects[self.b['project_pack_id']]['versions']], [self.bv['version_id']])
        self.assertEqual([link['project_pack_id'] for link in manifest['documents'][0]['links']], [self.a['project_pack_id']])
        target = initialise(self.root / 'Imported library')
        report = import_packs(target, archive)
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['added_document_revisions'], 1)
        self.assertEqual(len(Documents(target).list_documents(self.a['project_pack_id'])), 1)
        self.assertEqual(Documents(target).list_documents(self.b['project_pack_id']), [])

    def test_cancelled_import_keeps_incomplete_progress_and_reports_pdf_revisions(self):
        widget = self.widget()
        widget._archive = str(self.root / 'In.zip')
        widget._inspection = {'manifest': {'projects': []},'archive_sha256':'a'*64}
        widget._root_id = self.catalog.library_id
        widget.overall.setValue(100)
        widget.current.setValue(100)
        report = dict(imported_projects=1, added_versions=1, skipped_projects=0,
            added_document_revisions=2, errors=[], warnings=[], cancelled=True)
        with patch.object(widget,'_confirm_plan',return_value=True),patch('coordinator.pack_transfer.import_packs', return_value=report):
            widget.import_reviewed()
            self.tasks.finish()
        self.assertLess(widget.overall.value(), 100)
        self.assertLess(widget.current.value(), 100)
        self.assertIn('PDF', widget.notice.text())
        self.assertIn('2', widget.notice.text())
        self.assertIn('отмен', widget.notice.text())

    def test_registration_stages_have_russian_labels(self):
        widget = self.widget()
        for stage in ('REGISTERED', 'DOCUMENTS_REGISTERED'):
            widget.show_progress(dict(stage=stage, overall_done=1, overall_total=2))
            self.assertNotIn(stage, widget.notice.text())

    def test_returning_from_plan_does_not_start_import(self):
        widget=self.widget();widget._archive='review.zip';widget._inspection={'manifest':{'projects':[]},'archive_sha256':'a'*64};widget._root_id=self.catalog.library_id
        with patch.object(widget,'_confirm_plan',return_value=False):widget.import_reviewed()
        self.assertEqual(self.tasks.calls,[]);self.assertFalse(widget._running)

    def test_mass_decision_stays_inside_verified_class(self):
        from PySide6.QtWidgets import QTreeWidgetItem
        widget=self.widget();widget.tree.clear();widget._inspection={'manifest':{'projects':[]}};widget._policies={}
        for pid,category in (('a','SAME_PROJECT'),('b','SAME_PROJECT'),('c','NAME_ONLY')):
            item=QTreeWidgetItem([pid]);item.setData(0,Qt.ItemDataRole.UserRole,(pid,category));widget.tree.addTopLevelItem(item)
            combo=QComboBox();combo.addItem('Пропустить','skip');combo.addItem('История','history');widget._policies[pid]=combo
        widget._policies['a'].setCurrentIndex(1);widget.tree.setCurrentItem(widget.tree.topLevelItem(0));widget.apply_to_similar()
        self.assertEqual(widget._policies['b'].currentData(),'history');self.assertEqual(widget._policies['c'].currentData(),'skip')

    def test_plan_invalidated_during_confirmation_does_not_start_import(self):
        widget=self.widget();widget._archive='review.zip';widget._inspection={'manifest':{'projects':[]},'archive_sha256':'a'*64};widget._root_id=self.catalog.library_id
        def confirm(policies):
            self.assertTrue(widget._running);widget.invalidate();return True
        with patch.object(widget,'_confirm_plan',side_effect=confirm):widget.import_reviewed()
        self.assertEqual(self.tasks.calls,[]);self.assertFalse(widget._running)


if __name__ == '__main__':
    unittest.main()
