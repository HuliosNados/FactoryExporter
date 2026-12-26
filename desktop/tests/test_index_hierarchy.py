"""Snapshot-owned hierarchy and bounded metadata pages, never current RAW discovery."""
import copy
import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

import qt_cleanup
import test_pack_index as fixtures
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox
from coordinator import pack_index as api


ROLE = Qt.ItemDataRole.UserRole


def descendants(tree):
    def children(item):
        for index in range(item.childCount()):
            child = item.child(index)
            yield child
            yield from children(child)
    for index in range(tree.topLevelItemCount()):
        item = tree.topLevelItem(index)
        yield item
        yield from children(item)


def project_objects(project):
    rows=[]
    for number in range(project.childCount()):
        item=project.child(number);kind=(item.data(0,ROLE) or {}).get('node_kind')
        if kind=='object':rows.append(item)
        elif kind=='category':rows.extend(project_objects(item))
    return rows


class Deferred:
    def __init__(self):self.calls = []
    def start(self, work, done, failed):self.calls.append((work, done, failed))
    def drain(self):
        for _ in range(100):
            if not self.calls:return
            work, done, failed = self.calls.pop(0)
            done(work())
        raise AssertionError('Unbounded background dispatch')


class IndexHierarchyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.f = fixtures.IndexTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.cat = self.f.cat
        self.b = self.cat.register_project('Panel', 'TIA_PORTAL', {'fixture': 'panel'})['project_pack_id']
        self.c = self.cat.register_project('Standalone', 'STEP7_CLASSIC', {'fixture': 'standalone'})['project_pack_id']
        choices = list(self.f.selection)
        objects = [dict(self.f.obj, object_id='FC' + str(number), provenance={'member': 'raw/FC' + str(number) + '.xml', 'name': 'FC' + str(number)})
                   for number in range(1, 6)]
        for pid in (self.b, self.c):
            version = self.cat.add_version(pid, 'b' * 64, {}, '2026-11-21T00:00:00Z', 100,
                'VERIFIED', 'PARTIAL', metadata={'raw_sha256s': [self.f.sha]})
            choices.append(dict(project_pack_id=pid, version_id=version['version_id']))
            objects.append(dict(self.f.obj, project_pack_id=pid, version_id=version['version_id'],
                                provenance={'member': 'raw/FC1.xml', 'name': 'FC1'}))
        self.s1 = self.cat.create_system('System 1', [self.f.p, self.b])
        self.s2 = self.cat.create_system('System 2', [self.f.p])
        self.index = api.build_index(self.cat, choices, objects)

    def browser(self):
        from factory_desktop.ui.index_browser import IndexBrowser
        tasks = Deferred()
        widget = IndexBrowser(tasks, lambda: self.cat, lambda catalog: [], lambda *args: [])
        self.addCleanup(widget.close)
        widget.page_size = 2
        widget.refresh();tasks.drain()
        return widget, tasks

    def nodes(self, widget, kind, pid=None):
        return [item for item in descendants(widget.results)
                if isinstance(item.data(0, ROLE), dict) and item.data(0, ROLE).get('node_kind') == kind
                and (pid is None or item.data(0, ROLE).get('project_pack_id') == pid)]

    def test_metadata_api_is_paged_and_excludes_full_text_without_writing(self):
        before = {path.relative_to(self.cat.root).as_posix(): path.read_bytes()
                  for path in self.cat.root.rglob('*') if path.is_file()}
        page = api.browse_index(self.cat, self.index['index_id'], project_pack_id=self.f.p, limit=2)
        self.assertEqual(page['total'], 5)
        self.assertEqual(page['next_offset'], 2)
        self.assertEqual(len(page['objects']), 2)
        self.assertTrue(all('text' not in obj and 'text_excerpt' not in obj for obj in page['objects']))
        self.assertTrue(all(obj['index_id'] == self.index['index_id'] for obj in page['objects']))
        tail = api.browse_index(self.cat, self.index['index_id'], project_pack_id=self.f.p, offset=4, limit=2)
        self.assertEqual(len(tail['objects']), 1);self.assertIsNone(tail['next_offset'])
        overview = api.browse_index(self.cat, self.index['index_id'], query='MotorStart', limit=0)
        self.assertEqual(overview['objects'], [])
        self.assertEqual(overview['total'], 7)
        self.assertEqual(overview['project_counts'][self.f.p], 5)
        after = {path.relative_to(self.cat.root).as_posix(): path.read_bytes()
                 for path in self.cat.root.rglob('*') if path.is_file()}
        self.assertEqual(before, after)

    def test_snapshot_hierarchy_uses_saved_membership_and_standalone_project(self):
        self.cat.update_system(self.s1['system_id'], 'Changed live name', [])
        self.cat.create_system('New live relation', [self.c])
        widget, tasks = self.browser()
        systems = self.nodes(widget, 'system')
        self.assertEqual({item.text(0) for item in systems}, {'System 1', 'System 2'})
        self.assertEqual(len(self.nodes(widget, 'project', self.f.p)), 2)
        standalone = self.nodes(widget, 'project', self.c)[0]
        self.assertEqual(standalone.parent().data(0, ROLE)['node_kind'], 'standalone')
        self.assertEqual(self.nodes(widget, 'object'), [])

    def test_project_page_contains_exact_objects_and_source_child_shared_across_systems(self):
        widget, tasks = self.browser()
        projects = self.nodes(widget, 'project', self.f.p)
        projects[0].setExpanded(True);tasks.drain()
        for project in projects:
            objects = project_objects(project)
            self.assertEqual(len(objects), 2)
            hit = objects[0].data(0, ROLE)['hit']
            self.assertEqual(hit['project_pack_id'], self.f.p)
            self.assertEqual(hit['version_id'], self.f.v)
            self.assertNotIn('text', hit)
            self.assertEqual(objects[0].child(0).data(0, ROLE)['hit'], hit)
        more = next(projects[0].child(number) for number in range(projects[0].childCount())
                    if projects[0].child(number).data(0, ROLE)['node_kind'] == 'more')
        widget.results.itemActivated.emit(more, 0);tasks.drain()
        self.assertEqual(len(self.nodes(widget, 'object', self.f.p)), 8)

    def test_search_retains_complete_matching_hierarchy_and_pages_beyond_first_batch(self):
        widget, tasks = self.browser()
        widget.search.setText('MotorStart');widget.find();tasks.drain()
        self.assertIn('7', widget.status.text())
        self.assertEqual(len(self.nodes(widget, 'project')), 4)
        project = self.nodes(widget, 'project', self.f.p)[0]
        project.setExpanded(True);tasks.drain()
        while True:
            more = next((project.child(number) for number in range(project.childCount())
                         if project.child(number).data(0, ROLE)['node_kind'] == 'more'), None)
            if more is None:break
            widget.results.itemActivated.emit(more, 0);tasks.drain()
        self.assertEqual(len(project_objects(project)), 5)

    def test_clearing_search_returns_to_snapshot_browse(self):
        widget, tasks = self.browser()
        widget.search.setText('UnmatchedPhrase');widget.find();tasks.drain()
        self.assertEqual(widget.results.topLevelItemCount(), 0)
        widget.search.clear();tasks.drain()
        self.assertEqual(len(self.nodes(widget, 'project')), 4)

    def test_selecting_object_loads_exact_index_text_and_source_emits_exact_hit(self):
        widget, tasks = self.browser()
        project = self.nodes(widget, 'project', self.f.p)[0]
        project.setExpanded(True);tasks.drain()
        obj = self.nodes(widget, 'object', self.f.p)[0]
        source = obj.child(0);hit = copy.deepcopy(source.data(0, ROLE)['hit'])
        widget.results.setCurrentItem(obj);tasks.drain()
        self.assertIn('MotorStart', widget.text.toPlainText())
        requested = [];widget.source_requested.connect(requested.append)
        widget.results.setCurrentItem(source);tasks.drain();widget.open_source()
        self.assertEqual(requested, [hit])
        widget.results.setCurrentItem(project);tasks.drain();widget.open_source()
        self.assertEqual(requested, [hit])

    def test_late_page_after_snapshot_context_clear_is_ignored(self):
        widget, tasks = self.browser()
        self.nodes(widget, 'project', self.f.p)[0].setExpanded(True)
        self.assertTrue(tasks.calls)
        widget.snapshots.clear();tasks.drain()
        self.assertEqual(widget.results.topLevelItemCount(), 0)

    def test_query_pages_reach_every_match_beyond_the_previous_hundred_hit_limit(self):
        objects = [dict(self.f.obj, object_id='FC' + str(number),
                        provenance={'member': 'raw/FC' + str(number) + '.xml'}) for number in range(105)]
        snapshot = api.build_index(self.cat, self.f.selection, objects)
        first = api.browse_index(self.cat, snapshot['index_id'], query='MotorStart', limit=100)
        tail = api.browse_index(self.cat, snapshot['index_id'], query='MotorStart', offset=first['next_offset'], limit=100)
        self.assertEqual(first['total'], 105)
        self.assertEqual(len({row['object_id'] for row in first['objects'] + tail['objects']}), 105)
        self.assertIsNone(tail['next_offset'])

    def test_older_snapshot_without_saved_navigation_never_uses_live_systems(self):
        manifest = copy.deepcopy(self.index);manifest.pop('navigation')
        with closing(sqlite3.connect(self.cat.root / 'Indexes/indexes.sqlite')) as db:
            db.execute('UPDATE snapshots SET manifest=? WHERE index_id=?',
                       (json.dumps(manifest), manifest['index_id']));db.commit()
        widget, tasks = self.browser()
        self.assertEqual(self.nodes(widget, 'system'), [])
        self.assertEqual(len(self.nodes(widget, 'project')), 3)

    def test_pdf_page_source_preserves_exact_revision_and_page(self):
        from coordinator.pack_documents import Documents
        from factory_desktop.services.pack_payloads import index_objects
        from test_pack_index_sources import pdf_pages
        source = self.cat.root.parent / 'Manual.pdf';source.write_bytes(pdf_pages(['FirstPage', 'ExactSecondPage']))
        revision = Documents(self.cat).import_pdf(source, project_ids=[self.f.p])
        choices = [dict(project_pack_id=self.f.p, revision_id=revision['revision_id'], pages=[1])]
        api.build_index(self.cat, choices, lambda:index_objects(self.cat, choices, self.cat.root.parent))
        widget, tasks = self.browser()
        self.nodes(widget, 'project', self.f.p)[0].setExpanded(True);tasks.drain()
        item = self.nodes(widget, 'object')[0]
        widget.results.setCurrentItem(item);tasks.drain()
        self.assertIn('ExactSecondPage', widget.text.toPlainText())
        self.assertNotIn('FirstPage', widget.text.toPlainText())
        requested = [];widget.source_requested.connect(requested.append);widget.open_source()
        self.assertEqual(requested[0]['revision_id'], revision['revision_id'])
        self.assertEqual(requested[0]['provenance']['page_index'], 1)
        self.assertIn('2', item.text(1))

    def test_passive_browse_never_activates_and_active_snapshot_delete_stays_protected(self):
        widget, tasks = self.browser()
        self.assertIsNone(api.get_active_index(self.cat))
        widget.action('verify');tasks.drain()
        self.assertIn('подтверждена', widget.status.text())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            widget.action('activate');tasks.drain()
            self.assertEqual(api.get_active_index(self.cat)['index_id'], self.index['index_id'])
            widget.action('remove')
        work, done, failed = tasks.calls.pop(0)
        try:work()
        except ValueError as error:failed(str(error))
        else:self.fail('Active snapshot deletion was allowed')
        self.assertEqual(api.get_active_index(self.cat)['index_id'], self.index['index_id'])
        self.assertFalse(widget._busy)


if __name__ == '__main__':unittest.main()

class IndexVisualGrouping(unittest.TestCase):
 def test_only_confirmed_kind_or_source_scope_is_grouped(self):
  from factory_desktop.ui.index_browser import IndexBrowser
  classify=IndexBrowser._visual_group
  for kind,member,expected in [('XML','raw/FB42.xml','PLC'),('XML','raw/hmi/Tags.xml','HMI'),('JSON','raw/drives/params.json','Drive'),('PDF_TEXT','documents/manual.pdf','Документация'),('XML','raw/unknown.xml',None),('XML','raw/DriveLikeName.xml',None)]:
   self.assertEqual(classify(dict(kind=kind,provenance={'member':member})),expected)
