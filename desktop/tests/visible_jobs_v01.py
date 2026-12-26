"""Visible Windows/SIMULATED acceptance; never reads/launches plant projects."""
import argparse,json,os,sys,time
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[2]),str(Path(__file__).resolve().parents[1])]
from PySide6.QtCore import Qt,QEventLoop,QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from coordinator import managed_queue as q
from coordinator.cli import demo_request
from coordinator.store import JobStore
from factory_desktop.services.project_browser import save_browser_config
from factory_desktop.services import coordinator_jobs
from factory_desktop.ui.window import MainWindow


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    ws=output/'test_workspace';ws.mkdir(exist_ok=True)
    sources=[output/'Исходники #1',output/'Другой источник']
    for n,path in enumerate(sources):
        path.mkdir(exist_ok=True);(path/f'Линия {n+1}.ap17').write_bytes(b'SYNTHETIC UI FIXTURE ONLY')
    save_browser_config(ws,sources,output/'Проверка выгрузки')
    app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False);app.setStyle('Fusion')
    w=MainWindow(ws,auto_load=False);w.set_animations(False);w.resize(1366,768);w.show()
    w._environment_capabilities={'classic':{'available':False},'tia':{'portal_available':False,'apis':{},'openness_member':False}}
    def wait(predicate,message,seconds=20):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            if predicate():return
            loop=QEventLoop();QTimer.singleShot(35,loop.quit);loop.exec()
        raise AssertionError(message+'\n'+'\n'.join(w.local_log))
    def idle():wait(lambda:not w.tasks.active,'GUI background tasks did not finish')
    def refresh():w.refresh_progress();idle()
    screenshots=[];steps=[];original=coordinator_jobs.start_coordinator;workers=[]
    def start(*a,**kw):
        result=original(*a,simulation_delay=.18,**kw);workers.append(result['pid']);return result
    def snap(name):
        app.processEvents();QTest.qWait(40);path=output/(name+'.png');assert w.grab().save(str(path));screenshots.append(str(path))
    try:
        w.refresh();idle();assert len(w.project_model.rows)==2
        w.source_picker._select(str(sources[1]));assert len(w.project_model.rows)==2;steps.append('source_selection_keeps_all_projects')
        for theme in ('dark','light'):
            w.set_theme(theme);snap('projects-'+theme)
        w.set_theme('dark')
        docs=[]
        for index in range(3):
            doc=demo_request(16);doc['source']['path']=f'ИМИТАЦИЯ · КМ{index+1}';docs.append(doc)
        q.append_requests(ws,docs)
        w.show_page(3);refresh();assert q.snapshot(ws)['control']['mode']=='idle'
        snap('jobs-waiting');steps.append('adding_does_not_start')
        with patch.object(coordinator_jobs,'start_coordinator',side_effect=start):
            QTest.mouseClick(w.queue_start_button,Qt.MouseButton.LeftButton);idle()
            wait(lambda:any(r['state']=='RUNNING' for r in q.snapshot(ws)['rows']),'No simulated dispatch')
            refresh();w.job_table.setCurrentIndex(w.job_proxy.index(2,0));app.processEvents()
            assert 'КМ1' in w.progress_title.text();snap('jobs-running-other-selected');steps.append('selection_does_not_change_current')
            QTest.mouseClick(w.stop_live_button,Qt.MouseButton.LeftButton);idle()
            wait(lambda:q.snapshot(ws)['control']['mode']=='paused','Pause did not reach safe boundary')
            refresh();snap('jobs-paused');steps.append('pause_stops_worker')
            QTest.mouseClick(w.queue_start_button,Qt.MouseButton.LeftButton);idle()
            wait(lambda:any(r['state']=='RUNNING' for r in q.snapshot(ws)['rows']),'No resumed dispatch')
            refresh();QTest.mouseClick(w.queue_skip_button,Qt.MouseButton.LeftButton);idle()
            wait(lambda:q.snapshot(ws)['control']['mode']=='idle','Queue did not finish',30)
            refresh();assert q.snapshot(ws)['rows'][0]['queue_result']=='skipped'
            for theme in ('dark','light'):
                w.set_theme(theme);snap('jobs-completed-'+theme)
            steps.append('skip_advances_queue')
            for column in range(9):
                w.job_table.sortByColumn(column,Qt.SortOrder.DescendingOrder);w.job_table.sortByColumn(column,Qt.SortOrder.AscendingOrder)
            steps.append('nine_columns_sort_both_ways')
            w.job_table.sortByColumn(0,Qt.SortOrder.AscendingOrder)
            index=w.job_proxy.index(1,1);w.job_table.setCurrentIndex(index)
            w.job_table.scrollTo(index);app.processEvents()
            QTest.mouseClick(w.job_table.viewport(),Qt.MouseButton.LeftButton,pos=w.job_table.visualRect(index).center())
            QTest.mouseDClick(w.job_table.viewport(),Qt.MouseButton.LeftButton,pos=w.job_table.visualRect(index).center());idle()
            assert w._detail_dialogs;dialog=w._detail_dialogs[0]
            path=output/'job-result-card.png';assert dialog.grab().save(str(path));screenshots.append(str(path));dialog.close()
            steps.append('double_click_human_result_card')
            q.clear_processed(ws);refresh();assert not w.job_model.rows
            w.job_tabs.setCurrentIndex(1);idle();assert len(w.job_model.rows)>=3
            snap('jobs-history');steps.append('clear_keeps_history')
        with JobStore(ws) as store:
            receipts=[]
            from coordinator.files import read_json,digest
            for row in store.list_jobs():
                if not row['sealed']:continue
                ref=row['details']['receipt'];assert digest(ws/ref['path'])==ref['sha256']
                receipt=read_json(ws/ref['path']);assert receipt['execution_kind']=='SIMULATED';assert receipt['result']['native_calls']==0;receipts.append(ref)
        report={'kind':'WINDOWS / SIMULATED','platform':app.platformName(),'passed':True,'steps':steps,
                'screenshots':screenshots,'receipts':receipts,'native_exports_started':0}
        (output/'WINDOWS_JOBS_V01.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False))
    finally:
        import psutil
        for identifier in workers:
            try:
                process=psutil.Process(identifier)
                for child in process.children(recursive=True):
                    try:child.kill()
                    except psutil.NoSuchProcess:pass
                process.kill()
            except psutil.NoSuchProcess:pass
        idle();w.close()
    return 0

if __name__=='__main__':raise SystemExit(main())
