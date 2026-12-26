import qt_cleanup,unittest,threading
from pathlib import Path
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QStandardItem
from factory_desktop.ui.raw_browser import RawBrowser

class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):
        handle=SimpleNamespace(cancel_event=threading.Event());self.calls.append((work,done,failed,handle));return handle

class LazyUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def make(self):
        tasks=Deferred();widget=RawBrowser(Path('.'),tasks);self.addCleanup(widget.close)
        widget.set_component_loader(lambda spec:dict(children=[dict(id='cpu',kind='controller',name='PLC',children=[],preview={})]))
        widget.set_catalog([{'id':'p','name':'P','format':'STEP7_CLASSIC','_raw_deferred':True}],[],{'p':[dict(id='programs',kind='programs',name='Программы',children=[],preview={},lazy={'kind':'programs'})]})
        return widget,tasks
    def test_expansion_starts_one_background_load_and_inserts_returned_children(self):
        widget,tasks=self.make();self.assertFalse(tasks.calls)
        key=next(k for k,n in widget._nodes.items() if n['kind']=='programs')
        widget._ensure_path(key);widget._ensure_children(key);widget._ensure_children(key)
        self.assertEqual(len(tasks.calls),1)
        work,done,failed,handle=tasks.calls[0];done(work())
        self.assertEqual([widget._nodes[k]['name'] for k in widget._children[key]],['PLC'])
    def test_lazy_placeholder_shows_loading_and_reports_failure(self):
        widget,tasks=self.make()
        key=next(k for k,n in widget._nodes.items() if n['kind']=='programs')
        widget._ensure_path(key)
        self.assertFalse(tasks.calls)
        placeholder=QStandardItem.child(widget._items[key],0)
        self.assertEqual(placeholder.text(),'Загрузка…')
        self.assertTrue(placeholder.font().italic())
        widget._ensure_children(key)
        self.assertEqual(len(tasks.calls),1)
        tasks.calls[0][2]('Проблема чтения')
        self.assertEqual(placeholder.text(),'Не удалось загрузить')
        self.assertEqual(placeholder.toolTip(),'Проблема чтения')
    def test_switching_version_cancels_and_discards_old_component(self):
        widget,tasks=self.make();key=next(k for k,n in widget._nodes.items() if n['kind']=='programs')
        widget._ensure_path(key);widget._ensure_children(key);work,done,failed,handle=tasks.calls[0]
        widget.set_catalog([{'id':'other','name':'Other'}],[])
        self.assertTrue(handle.cancel_event.is_set());done(work())
        self.assertFalse(any(n['name']=='PLC' for n in widget._nodes.values()))
    def test_table_preview_is_not_loaded_just_by_indexing_it(self):
        widget,tasks=self.make();widget.set_catalog([{'id':'p','name':'P'}],[],{'p':[dict(id='table',kind='table',name='Символы',children=[],preview={},lazy_preview={'kind':'stored_symbol','table_id':'1'})]})
        self.assertEqual(tasks.calls,[])
        key=next(k for k,n in widget._nodes.items() if n['kind']=='table');widget._ensure_path(key)
        widget.view.setCurrentIndex(widget.proxy.mapFromSource(widget._items[key].index()))
        self.assertEqual(len(tasks.calls),1)
    def test_search_unopened_programs_loads_inventory_and_reapplies_current_query(self):
        widget,tasks=self.make()
        widget.set_component_loader(lambda spec:dict(children=[dict(id='fc',kind='block',name='FC42',preview={})]))
        widget.search.setText('FC1');self.assertEqual(len(tasks.calls),1)
        widget.search.setText('FC42');self.assertEqual(len(tasks.calls),1)
        work,done,failed,handle=tasks.calls[0];done(work())
        key=next(k for k,n in widget._nodes.items() if n['name']=='FC42')
        self.assertTrue(widget.proxy.mapFromSource(widget._items[key].index()).isValid())
        self.assertEqual(len(tasks.calls),1)

if __name__=='__main__':unittest.main()
