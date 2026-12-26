import unittest
from factory_desktop.services.pack_compare import compare_members, starter_semantic_diff, text_diff
class PackCompareTests(unittest.TestCase):
    def test_partial_absence_is_not_deletion(self):
        old={'name':'FB1','owner':'cpu','sha256':'a'}
        self.assertEqual(compare_members([old],[],after_complete=False)[0]['state'],'MISSING_UNKNOWN')
        self.assertEqual(compare_members([old],[],after_complete=True)[0]['state'],'ABSENT')
    def test_exact_pin_and_real_text_diff(self):
        a={'name':'FB1','owner':'cpu','sha256':'a'};b=dict(a,sha256='b')
        self.assertEqual(compare_members([a],[a])[0]['state'],'SAME')
        self.assertEqual(compare_members([a],[b])[0]['state'],'CHANGED')
        self.assertIn('-CALL FB1',text_diff('CALL FB1\n','CALL FB2\n'))
    def test_ambiguous_keys_fail_closed(self):
        with self.assertRaises(ValueError):compare_members([{'name':'FB1'},{'name':'FB1'}],[])

    def test_starter_absences_require_observed_complete_artifacts(self):
        params = 'Device,DriveObject,Parameter,Index,Value\n'
        bico = 'Device,DriveObject,Parameter,Index,Target\n'
        cases = (
            ('DRIVE_PARAMS.csv', params, params + 'D1,Axis1,p1120,0,5\n'),
            ('BICO_LINKS.csv', bico, bico + 'D1,Axis1,p840,0,2090:0\n'),
            ('TOPOLOGY.json', '{"components":[]}',
             '{"components":[{"device":"D1","name":"CU","mlfb":"MLFB1"}]}'),
        )
        for member, empty, before in cases:
            with self.subTest(member=member):
                complete = starter_semantic_diff(member, before, empty)
                self.assertIn('удалено: 1', complete.casefold())
                for after, after_complete in ((empty, False), ('', True), (' \r\n', True)):
                    with self.subTest(after=after, after_complete=after_complete):
                        diff = starter_semantic_diff(member, before, after, after_complete=after_complete)
                        self.assertIn('Нет наблюдения (неполная выгрузка): 1', diff)
                        self.assertTrue(any(line.startswith('? ') for line in diff.splitlines()))
                        self.assertNotIn('удалено', diff.casefold())
                        self.assertFalse(any(line.startswith('- ') for line in diff.splitlines()))

    def test_starter_parameter_metadata_is_reported_with_or_without_setpoint_changes(self):
        header = 'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source\n'
        before = header + 'D1,Axis1,p1120,0,Ramp-up,5,10,1,s,XML\n'
        for fields, changed, expected in (
            ('Ramp-up,5,12,1,s,XML', 0, 'DefaultValue: 10 -> 12'),
            ('Ramp-up,5,10,1,s,COM', 0, 'Source: XML -> COM'),
            ('Ramp time,5,10,1,s,XML', 0, 'Name: Ramp-up -> Ramp time'),
            ('Ramp time,8,12,0,ms,COM', 1, 'DefaultValue: 10 -> 12; Source: XML -> COM; Name: Ramp-up -> Ramp time'),
        ):
            with self.subTest(fields=fields):
                after = header + f'D1,Axis1,p1120,0,{fields}\n'
                diff = starter_semantic_diff('DRIVE_PARAMS.csv', before, after)
                self.assertIn(f'Изменено параметров: {changed}', diff)
                self.assertIn('Заводские/служебные: 1', diff)
                self.assertIn(expected, diff)
                self.assertNotIn('Инженерные значения параметров совпадают', diff)
                if changed:
                    self.assertIn('+ p1120 (Ramp time) = 8 ms [Changed=0]', diff)

    def test_starter_csv_conflicts_report_each_ambiguous_side_once(self):
        for member, column in (('DRIVE_PARAMS.csv', 'Value'), ('BICO_LINKS.csv', 'Target')):
            header = f'Device,DriveObject,Parameter,Index,{column}\n'
            row = 'D1,Axis1,p1120,1,'
            before = header + row + '10\n' + row + '10\n'
            after = header + row + '20\n' + row + '30\n'
            with self.subTest(member=member):
                diff = starter_semantic_diff(member, before, after)
                self.assertIn('Конфликты ключей: 1', diff)
                self.assertIn('КОНФЛИКТ КЛЮЧА (предыдущая версия): p1120 [Index=1]', diff)
                self.assertIn('КОНФЛИКТ КЛЮЧА (выбранная версия): p1120 [Index=1]', diff)
                self.assertIn(f'({column}: 10, 10)', diff)
                self.assertIn(f'({column}: 20, 30)', diff)
                self.assertFalse(any(line.startswith(('- ', '+ ', '? ')) for line in diff.splitlines()))
