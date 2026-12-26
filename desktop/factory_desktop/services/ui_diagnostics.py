"""Local GUI heartbeat and bounded hang evidence; no engineering operations."""
import faulthandler
import os
import threading
import time
from datetime import datetime,timezone
from pathlib import Path
from PySide6.QtCore import QTimer,QPoint
from coordinator.files import atomic_json


def start_ui_diagnostics(window,app,directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    stopped=threading.Event();heartbeat=[time.monotonic()];generation=[0];target=[window]
    def sample():
        win=target[0]
        if win is None:
            return
        heartbeat[0]=time.monotonic();generation[0]+=1
        try:
            snap=getattr(win,'_operator_snapshot',None) or {}
            record=dict(pid=os.getpid(),timestamp_utc=datetime.now(timezone.utc).isoformat(),
                frame=generation[0],mode=snap.get('control',{}).get('mode'),
                current_job_id=snap.get('control',{}).get('current_job_id'),
                title=win.progress_title.text(),details=win.progress_details.text(),
                bottom=win.worker_status_label.property('plainStatus') or win.worker_status_label.text(),progress_loading=win.progress_loading,
                auto_refresh=win.auto_progress.isChecked(),timer_active=win.timer.isActive(),
                background_tasks=len(win.tasks.active))
            def geometry(widget):
                point=widget.mapTo(win,QPoint(0,0))
                return dict(visible=widget.isVisible(),x=point.x(),y=point.y(),width=widget.width(),height=widget.height())
            record['progress_widgets']={'overall':geometry(win.overall_progress_bar),'project':geometry(win.progress_bar)}
            record['jobs_tab']=win.job_tabs.currentIndex()
            atomic_json(directory/'ui_health.json',record)
        except (OSError,RuntimeError):pass
    timer=QTimer(app);timer.setInterval(2000);timer.timeout.connect(sample);timer.start()
    window._ui_health_timer=timer
    def rebind(new_window):
        target[0]=new_window
        if new_window is not None:
            new_window._ui_health_timer=timer
    def watchdog():
        dumped=False
        while not stopped.wait(5):
            stale=time.monotonic()-heartbeat[0]>20
            if stale and not dumped:
                try:
                    with (directory/'ui_hang_threads.log').open('a',encoding='utf-8') as out:
                        out.write('\n'+datetime.now(timezone.utc).isoformat()+' GUI heartbeat older than 20 seconds\n')
                        out.flush();faulthandler.dump_traceback(file=out,all_threads=True)
                except (OSError,RuntimeError):pass
            dumped=stale
    app.aboutToQuit.connect(stopped.set)
    threading.Thread(target=watchdog,name='Factory UI heartbeat',daemon=True).start()
    sample()
    return rebind
