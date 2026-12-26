"""Windows Qt acceptance for UX 05b.1 (run with PySide6 installed)."""
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from factory_desktop.ui.raw_preview import RawPreview, _EngineeringTable
from factory_desktop.ui.version_compare import VersionComparison
from factory_desktop.ui.theme import palette, stylesheet


class ImmediateTasks:
    def start(self, work, done, failed):
        try:
            done(work())
        except Exception as exc:
            failed(exc)


class UX05B1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_table_search_looks_in_every_column_and_aliases_output_addresses(self):
        model = _EngineeringTable(['Символ', 'Адрес IEC', 'Тип данных', 'Комментарий'],
                                  [['MotorEnable', 'A140.0', 'BOOL', 'Пуск стана'],
                                   ['Other', 'I1.0', 'INT', 'Контроль']], None)
        for query in ('motor', 'Q140.0', 'a140.0', 'bool', 'пуск'):
            model.apply_query(query)
            self.assertEqual(len(model.filtered), 1, query)
        model.apply_query('q140.1')
        self.assertEqual(len(model.filtered), 0)

    def test_project_root_is_passport_while_network_branch_has_tabs(self):
        preview = RawPreview()
        self.addCleanup(preview.close)
        topology = {'nodes': [{'id': 'a', 'label': 'PLC'}], 'edges': []}
        preview.show_node({'kind': 'project', 'name': 'KM5', 'preview': {
            'fields': [('Проект', 'KM5')], 'topology': topology}})
        self.assertTrue(preview._network_tools.isHidden())
        self.assertIn('Паспорт', preview._message.text())
        preview.show_node({'kind': 'network', 'name': 'Сети', 'preview': {
            'topology': topology}})
        self.assertFalse(preview._network_tools.isHidden())

    def test_comparison_same_hash_shows_saved_source(self):
        before = dict(id='before', name='FB1.awl', sha256='same', owner='PLC',
                      software_id='Program', path='before.awl')
        after = dict(before, id='after', path='after.awl')
        widget = VersionComparison('.', ImmediateTasks(), [before], [after], True)
        self.addCleanup(widget.close)
        with patch('factory_desktop.ui.version_compare.preview_raw',
                   return_value={'text': 'NETWORK 1\nA I0.0\n= Q0.0\n'}):
            widget.select(widget.tree.topLevelItem(0))
        self.assertIn('NETWORK 1', widget.diff.toPlainText())
        self.assertIn('совпадают', widget.selection_state.text())

    def test_comparison_changed_shows_unified_diff(self):
        before = dict(id='before', name='FB1.awl', sha256='old', owner='PLC',
                      software_id='Program', path='before.awl')
        after = dict(before, id='after', sha256='new', path='after.awl')
        widget = VersionComparison('.', ImmediateTasks(), [before], [after], True)
        self.addCleanup(widget.close)
        with patch('factory_desktop.ui.version_compare.preview_raw',
                   side_effect=[{'text': 'OLD\n'}, {'text': 'NEW\n'}]):
            widget.select(widget.tree.topLevelItem(0))
        self.assertIn('-OLD', widget.diff.toPlainText())
        self.assertIn('+NEW', widget.diff.toPlainText())

    def test_checkboxes_share_kit_across_themes(self):
        for name in ('light', 'dark'):
            p = palette(name)
            self.assertIn('background:' + p['check_bg'], stylesheet(name))
            self.assertIn('image:url(', stylesheet(name))


if __name__ == '__main__':
    unittest.main()
