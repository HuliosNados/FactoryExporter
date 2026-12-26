import unittest,tempfile
from pathlib import Path
from unittest.mock import patch
from factory_desktop.services.raw_artifacts import _table
from factory_desktop.ui.raw_preview import prepare_artifact

class FullRawTablesTests(unittest.TestCase):
    def test_table_keeps_rows_beyond_old_2000_cap(self):
        node=_table('t','T','x.csv',[('a','A')],[{'a':str(i)} for i in range(3501)])
        self.assertEqual(len(node['preview']['rows']),3501)
    def test_selected_csv_can_read_beyond_small_default_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'symbols.csv';path.write_text('Symbol,Comment\n'+''.join(f'S{i},'+('a'*110)+'\n' for i in range(9000)),encoding='utf-8')
            with patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS',(Path(folder),)):
                result=prepare_artifact({'path':str(path)})
            self.assertEqual(len(result['rows']),9000);self.assertFalse(result['truncated'])

if __name__=='__main__':unittest.main()
