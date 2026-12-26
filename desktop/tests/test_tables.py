import qt_cleanup
import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.tables import RecordModel, FilterProxy, natural_key

class TableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_natural_machine_order(self):
        self.assertEqual(sorted(['КМ100', 'КМ10', 'КМ3', 'КМ2'], key=natural_key), ['КМ2','КМ3','КМ10','КМ100'])

    def test_sort_and_filters_preserve_occurrences(self):
        rows = [dict(id='a',name='КМ10',format='TIA',version='17',machine='UNKNOWN',status='partial',raw_count=2),
                dict(id='b',name='КМ2',format='STEP7',version='5.5',machine='КМ2',status='not attempted',raw_count=0),
                dict(id='c',name='КМ2',format='TIA',version='16',machine='UNKNOWN',status='partial',raw_count=1)]
        model = RecordModel([('Название','name')], rows)
        proxy = FilterProxy()
        proxy.setSourceModel(model)
        proxy.sort(0)
        self.assertEqual(proxy.rowCount(), 3)
        proxy.set_query('КМ2')
        self.assertEqual(proxy.rowCount(), 2)
        proxy.set_filters({'format':'TIA', 'machine':'UNKNOWN'})
        self.assertEqual(proxy.rowCount(), 1)
        self.assertEqual(proxy.record(proxy.index(0,0))['id'], 'c')
        proxy.set_query('')
        proxy.set_filters({'has_raw':'Нет'})
        self.assertEqual(proxy.rowCount(), 1)
        self.assertEqual(proxy.record(proxy.index(0,0))['id'], 'b')

    def test_atomic_reset_and_numeric_sort(self):
        model = RecordModel([('Размер','size')], [dict(id='a',size=100),dict(id='b',size=9)])
        proxy = FilterProxy(); proxy.setSourceModel(model); proxy.sort(0)
        self.assertEqual(proxy.record(proxy.index(0,0))['id'],'b')
        model.replace([dict(id='c',size=1)])
        self.assertEqual(proxy.rowCount(),1)

if __name__ == '__main__': unittest.main()
