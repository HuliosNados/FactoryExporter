import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt,QItemSelectionModel
from factory_desktop.ui.raw_preview import RawPreview,_read_table

class RawPagingTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.w=RawPreview();self.w.resize(700,500);self.w.show();self.addCleanup(self.w.close)
  self.w.show_node({'name':'9000 rows','kind':'table','preview':{'columns':['Name','Comment'],'rows':[[f'KM{n}',f'Note {n}'] for n in range(9000)]}})
 def test_page_reaches_final_available_row_without_reading_raw(self):
  model=self.w._table.model();self.assertEqual(model.rowCount(),500)
  for _ in range(17):self.w.table_next.click()
  self.assertEqual(model.index(499,0).data(),'KM8999')
  self.assertFalse(self.w.table_next.isEnabled());self.assertIn('9000',self.w.table_count.text())
 def test_search_and_natural_sort_cover_all_pages_and_keep_widths(self):
  self.w._table.setColumnWidth(1,450)
  self.w.table_search.setText('Note 8999');self.assertEqual(self.w._table.model().rowCount(),1)
  self.assertEqual(self.w._table.model().index(0,0).data(),'KM8999')
  self.w.table_search.clear();self.w._table.sortByColumn(0,Qt.SortOrder.DescendingOrder)
  self.assertEqual(self.w._table.model().index(0,0).data(),'KM8999')
  self.assertEqual(self.w._table.columnWidth(1),450)
 def test_pager_hides_when_filtered_rows_fit_on_one_page(self):
  self.assertFalse(self.w.table_page_size.isHidden())
  self.w.table_search.setText('Note 8999')
  self.assertTrue(all(widget.isHidden() for widget in (
   self.w.table_previous, self.w.table_next, self.w.table_page_size)))
  self.w.table_search.clear()
  self.assertFalse(self.w.table_page_size.isHidden())
 def test_copy_selected_cells_uses_full_text_and_current_page(self):
  self.w.table_search.setText('Note 8999');self.w.table_copy.click()
  self.assertIn('KM8999\tNote 8999',self.app.clipboard().text())
  self.w._table.selectionModel().select(self.w._table.model().index(0,1),QItemSelectionModel.SelectionFlag.ClearAndSelect)
  self.w.table_copy.click();self.assertEqual(self.app.clipboard().text().strip(),'Note 8999')
 def test_local_csv_reader_keeps_more_than_two_thousand_available_rows(self):
  columns,rows,limited=_read_table('Name\n'+''.join(f'KM{n}\n' for n in range(3000)),',',False)
  self.assertEqual(len(rows),3000);self.assertFalse(limited)
 def test_switching_to_source_hides_table_tools_and_resets_search(self):
  self.w.table_search.setText('8999');self.w.show_artifact({'name':'FC1'},{'format':'AWL','text':'NETWORK\n'})
  self.assertFalse(self.w.table_search.isVisible())
  self.w.show_node({'name':'new','preview':{'columns':['Name'],'rows':[['Other']]}})
  self.assertEqual(self.w.table_search.text(),'');self.assertEqual(self.w._table.model().rowCount(),1)
 def test_columns_can_be_reordered_hidden_persisted_and_reset(self):
  self.w.show_node({'name':'tags','kind':'table','preview':{'columns':['Name','Addr','Type'],'rows':[['T1','M1.0','Bool']]}})
  header=self.w._table.horizontalHeader()
  self.assertTrue(header.sectionsMovable())
  header.moveSection(header.visualIndex(2),0)
  self.assertEqual([header.logicalIndex(v) for v in range(3)],[2,0,1])
  self.w._toggle_table_column(1,False)
  self.assertTrue(header.isSectionHidden(1))
  self.assertIn('2/3',self.w.table_columns.text())
  self.w.table_copy.click()
  self.assertEqual(self.app.clipboard().text().strip(),'Bool\tT1')
  # Re-opening another table with the same columns preserves order & hidden columns.
  self.w.show_node({'name':'tags2','kind':'table','preview':{'columns':['Name','Addr','Type'],'rows':[['T2','M2.0','Int']]}})
  self.assertEqual([header.logicalIndex(v) for v in range(3)],[2,0,1])
  self.assertTrue(header.isSectionHidden(1))
  # Reset restores original order and visibility.
  self.w._reset_table_columns()
  self.assertEqual([header.logicalIndex(v) for v in range(3)],[0,1,2])
  self.assertFalse(header.isSectionHidden(1))
  self.assertEqual(self.w.table_columns.text(),'Столбцы')
  # Movable header computes live drop-slot boundary across section midpoints.
  self.app.processEvents()
  header._press_logical=0
  same_x,same_changed=header._compute_drop_slot(header.sectionViewportPosition(0)+10)
  self.assertFalse(same_changed)
  right_of_mid=header.sectionViewportPosition(2)+header.sectionSize(2)-5
  move_x,move_changed=header._compute_drop_slot(right_of_mid)
  self.assertTrue(move_changed)
  self.assertGreater(move_x,same_x)
  header._clear_drag()
