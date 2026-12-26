"""Structural checks for the catalogue and its reusable System Pack link."""
import unittest

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QSplitter, QTableView

from factory_desktop.ui.pack_catalogue import PackCatalogue
from factory_desktop.ui.pack_catalogue_view import ProjectLink, ROLE
from test_pack_catalogue import fixtures


class CatalogueVisualStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sidebar_and_project_table_are_separate_visible_panes(self):
        widget = PackCatalogue()
        self.addCleanup(widget.close)
        widget.resize(1100, 700)
        widget.set_catalog(*fixtures())
        widget.show()
        self.app.processEvents()

        splitter = widget.catalogue_splitter
        self.assertIsInstance(splitter, QSplitter)
        self.assertTrue(splitter.widget(0).isAncestorOf(widget.create_button))
        self.assertTrue(splitter.widget(0).isAncestorOf(widget.system_list))
        self.assertTrue(splitter.widget(1).isAncestorOf(widget.search))
        self.assertTrue(splitter.widget(1).isAncestorOf(widget.project_table))
        self.assertIsInstance(widget.project_table, QTableView)
        self.assertEqual(widget.system_list.count(), 4)
        self.assertEqual(widget.model.rowCount(), 100)
        self.assertEqual(widget.model.columnCount(), 5)
        self.assertEqual(widget.slice_list.currentRow(), 0)

    def test_search_reveals_both_parent_systems_and_retains_active_scope(self):
        widget = PackCatalogue()
        self.addCleanup(widget.close)
        widget.set_catalog(*fixtures())
        systems = widget.system_list
        systems.setCurrentRow(next(n for n in range(systems.count()) if systems.item(n).data(ROLE) == 's3'))
        widget.search.setText('KM5')
        self.assertEqual(widget.model.rowCount(), 0)
        self.assertEqual({systems.item(n).data(ROLE) for n in range(systems.count())
                          if not systems.item(n).isHidden()}, {'s1', 's2', 's3'})
        widget.search.clear()
        self.assertEqual(systems.currentItem().data(ROLE), 's3')
        self.assertEqual(widget.model.rowCount(), 2)

    def test_russian_numeric_collation_matches_the_approved_catalogue(self):
        widget = PackCatalogue()
        self.addCleanup(widget.close)
        widget.set_catalog([dict(project_pack_id=name, display_name=name)
                            for name in ('KM10', 'Alpha', 'Участок', 'KM2')], [])
        self.assertEqual([row['display_name'] for row in widget.model.rows],
                         ['Участок', 'Alpha', 'KM2', 'KM10'])

    def test_imported_project_link_name_is_literal_text(self):
        name = '<b>Участок 2</b>'
        link = ProjectLink(dict(display_name=name))
        self.addCleanup(link.close)
        self.assertEqual(link.title.text(), name)
        self.assertEqual(link.title.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn('&lt;b&gt;', link.title.toolTip())
