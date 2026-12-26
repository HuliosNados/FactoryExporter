import qt_cleanup,unittest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

class IndexSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def make(self):
        from factory_desktop.ui.index_selection import IndexSelection
        widget=IndexSelection([{'project_pack_id':'p','display_name':'PLC','versions':[{'receipt_sha256':'raw','exported_at':'2026-11-21','is_primary':True}],
            'documents':[{'document_id':'d','display_name':'Diagram','primary_revision_id':'r','revisions':[{'revision_id':'r','created_at':'2026-11-21','page_count':8}]}]}])
        self.addCleanup(widget.close);return widget
    def test_primary_selection_keeps_exact_raw_and_pdf_revision(self):
        widget=self.make();widget.select_primary();choices=widget.choices()
        self.assertEqual(choices,[{'project_pack_id':'p','receipt_sha256':'raw'},{'project_pack_id':'p','revision_id':'r'}])
    def test_pdf_page_range_is_explicit_and_invalid_input_is_not_silently_ignored(self):
        widget=self.make();pdf=widget.leaves[-1];pdf.setCheckState(0,Qt.CheckState.Checked)
        widget.page_inputs['r'].setText('1-3, 8');self.assertEqual(widget.choices()[0]['pages'],[0,1,2,7])
        widget.page_inputs['r'].setText('9')
        with self.assertRaises(ValueError):widget.choices()
    def test_empty_selection_is_rejected(self):
        widget=self.make()
        with self.assertRaises(ValueError):widget.choices()

    def test_member_projects_nest_under_system_pack_with_group_checkbox_and_filter(self):
        from factory_desktop.ui.index_selection import IndexSelection
        rows = [
            {
                'project_pack_id': 'p_hmi',
                'display_name': 'Line5 HMI',
                'versions': [{'receipt_sha256': 'raw_hmi', 'exported_at': '2026-11-21', 'is_primary': True}],
                'documents': [],
            },
            {
                'project_pack_id': 'p_plc',
                'display_name': 'SYNTH_PLC_05',
                'versions': [
                    {'receipt_sha256': 'raw_bad', 'exported_at': '2026-11-22', 'raw_marker': {'state': 'FAILED', 'reason': 'missing'}},
                ],
                'documents': [
                    {'document_id': 'd_plc', 'display_name': 'PLC Doc', 'primary_revision_id': 'r_plc',
                     'revisions': [{'revision_id': 'r_plc', 'created_at': '2026-11-21', 'page_count': 4}]},
                ],
            },
            {
                'project_pack_id': 'p_solo',
                'display_name': 'Standalone PLC',
                'versions': [{'receipt_sha256': 'raw_solo', 'exported_at': '2026-11-21', 'is_primary': True}],
                'documents': [],
            },
            {
                'system_id': 'sys_1',
                'display_name': 'Линия 5',
                'member_project_pack_ids': ['p_hmi', 'p_plc'],
                'versions': [],
                'documents': [
                    {'document_id': 'd_sys', 'display_name': 'System Diagram', 'primary_revision_id': 'r_sys',
                     'revisions': [{'revision_id': 'r_sys', 'created_at': '2026-11-21', 'page_count': 12}]},
                ],
            },
        ]
        widget = IndexSelection(rows)
        self.addCleanup(widget.close)

        # Only 2 top-level roots: System Pack (containing p_hmi & p_plc) + p_solo.
        top_names = [widget.tree.topLevelItem(i).text(0) for i in range(widget.tree.topLevelItemCount())]
        self.assertEqual(top_names, ['Линия 5 · System Pack', 'Standalone PLC'])

        sys_root = widget.tree.topLevelItem(0)
        child_names = [sys_root.child(i).text(0) for i in range(sys_root.childCount())]
        self.assertEqual(child_names, ['Line5 HMI', 'SYNTH_PLC_05', 'System Diagram'])

        # Checking the System Pack checkbox selects all non-blocked member & system sources in 1 click.
        sys_root.setCheckState(0, Qt.CheckState.Checked)
        selected = widget.choices()
        self.assertEqual(
            selected,
            [
                {'project_pack_id': 'p_hmi', 'receipt_sha256': 'raw_hmi'},
                {'project_pack_id': 'p_plc', 'revision_id': 'r_plc'},
                {'system_id': 'sys_1', 'revision_id': 'r_sys'},
            ],
        )

        # Filtering by System Pack name keeps its differently-named member projects visible.
        widget.filter.setText('Линия')
        self.assertFalse(sys_root.isHidden())
        self.assertTrue(widget.tree.topLevelItem(1).isHidden())
        self.assertFalse(sys_root.child(0).isHidden())
        self.assertFalse(sys_root.child(1).isHidden())

        # Filtering by a member project name surfaces the parent System Pack and hides unrelated siblings.
        widget.filter.setText('SYNTH_PLC')
        self.assertFalse(sys_root.isHidden())
        self.assertTrue(sys_root.child(0).isHidden())
        self.assertFalse(sys_root.child(1).isHidden())

    def test_shared_member_project_across_two_systems_is_deduplicated(self):
        from factory_desktop.ui.index_selection import IndexSelection
        rows = [
            {
                'project_pack_id': 'p_shared',
                'display_name': 'Shared PLC',
                'versions': [{'receipt_sha256': 'raw_shared', 'exported_at': '2026-11-21', 'is_primary': True}],
                'documents': [],
            },
            {'system_id': 's1', 'display_name': 'System 1', 'member_project_pack_ids': ['p_shared'], 'versions': [], 'documents': []},
            {'system_id': 's2', 'display_name': 'System 2', 'member_project_pack_ids': ['p_shared'], 'versions': [], 'documents': []},
        ]
        widget = IndexSelection(rows)
        self.addCleanup(widget.close)
        widget.tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(widget.choices(), [{'project_pack_id': 'p_shared', 'receipt_sha256': 'raw_shared'}])
        self.assertEqual(widget.tree.topLevelItem(1).checkState(0), Qt.CheckState.Checked)
        self.assertIn('Выбрано источников: 1 / 1', widget.summary.text())

    def test_checking_system_or_project_picks_single_primary_or_latest_version_not_history(self):
        from factory_desktop.ui.index_selection import IndexSelection
        rows = [
            {
                'project_pack_id': 'p_multi',
                'display_name': 'MultiVersion PLC',
                'versions': [
                    {'receipt_sha256': 'raw_primary', 'exported_at': '2026-11-13 03:35:50', 'is_primary': True},
                    {'receipt_sha256': 'raw_old', 'exported_at': '2026-11-12 16:51:24', 'is_primary': False},
                    {'receipt_sha256': 'raw_bad', 'exported_at': '2026-11-11 22:09:58', 'raw_marker': {'state': 'FAILED', 'reason': 'missing'}},
                ],
                'documents': [],
            },
            {
                'system_id': 'sys_multi',
                'display_name': 'System Multi',
                'member_project_pack_ids': ['p_multi'],
                'versions': [],
                'documents': [],
            },
        ]
        widget = IndexSelection(rows)
        self.addCleanup(widget.close)
        sys_root = widget.tree.topLevelItem(0)
        proj_node = sys_root.child(0)

        # Clicking System Pack picks ONLY the single primary RAW version (not raw_old), and marks both nodes Checked.
        sys_root.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(widget.choices(), [{'project_pack_id': 'p_multi', 'receipt_sha256': 'raw_primary'}])
        self.assertEqual(proj_node.checkState(0), Qt.CheckState.Checked)
        self.assertEqual(sys_root.checkState(0), Qt.CheckState.Checked)

        # Unchecking System Pack clears everything cleanly.
        sys_root.setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(proj_node.checkState(0), Qt.CheckState.Unchecked)
        with self.assertRaises(ValueError):
            widget.choices()
