"""Application entry point, no native exporter imports."""
import os,sys,tempfile,traceback,json
from datetime import datetime,timezone
from pathlib import Path
if not getattr(sys,'frozen',False):sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from coordinator.runtime import configure_runtime
configure_runtime()
if '--coordinator-mode' in sys.argv:
    from coordinator.cli import main as coordinator_main
    raise SystemExit(coordinator_main(sys.argv[sys.argv.index('--coordinator-mode')+1:]))
from factory_desktop.paths import APPLICATION_ROOT as ROOT
sys.dont_write_bytecode=True
os.environ.setdefault('PYTHONDONTWRITEBYTECODE','1')
os.environ.setdefault('QT_LOGGING_RULES','qt.qpa.fonts=false')
from factory_desktop.paths import default_workspace
from coordinator.files import within
STATE_ROOT=within(default_workspace(),'state/ui')

def main():
    global STATE_ROOT
    import argparse
    from factory_desktop.version import VERSION
    parser=argparse.ArgumentParser(description='Factory Exporter Desktop '+VERSION)
    parser.add_argument('--workspace',type=Path)
    parser.add_argument('--queue',action='store_true',help='Open the export queue on startup')
    parser.add_argument('--offline-library-check',type=Path,help='Run isolated synthetic library acceptance and save evidence; no Siemens or real queue access')
    parser.add_argument('--offline-native-reader-check', type=Path,
                        help='Write a JSON report from an isolated Classic export and Project Pack merge')
    parser.add_argument('--classic-projects', nargs=2, type=Path, metavar=('FIRST', 'SECOND'))
    parser.add_argument('--expected-blocks', nargs=2, type=int, metavar=('FIRST', 'SECOND'))
    args=parser.parse_args()
    if args.offline_native_reader_check is not None:
        if args.classic_projects is None or args.expected_blocks is None:
            parser.error('--offline-native-reader-check requires --classic-projects and --expected-blocks')
        from factory_desktop.diagnostics.native_reader_check import run
        return run(args.offline_native_reader_check, args.classic_projects, args.expected_blocks)
    if args.classic_projects is not None or args.expected_blocks is not None:
        parser.error('--classic-projects and --expected-blocks require --offline-native-reader-check')
    STATE_ROOT=within(Path(args.workspace or default_workspace()).resolve(),'state/ui')
    STATE_ROOT.mkdir(parents=True,exist_ok=True)
    if args.offline_library_check:
        from factory_desktop.diagnostics.library_check import run
        return run(args.offline_library_check)
    from coordinator.runtime import configure_workspace_temp
    from factory_desktop.ui.window import DEFAULT_WORKSPACE
    tempfile.tempdir=str(configure_workspace_temp(args.workspace or DEFAULT_WORKSPACE))
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from factory_desktop.i18n import init_language, install_qt_i18n, tr
    from factory_desktop.ui.window import MainWindow
    app=QApplication(sys.argv); app.setStyle('Fusion'); app.setApplicationName('Factory Exporter Desktop')
    init_language(args.workspace or DEFAULT_WORKSPACE, auto_detect=True)
    install_qt_i18n(app)
    def error_hook(kind,value,tb):
        path=STATE_ROOT/'gui_errors.log'
        with path.open('a',encoding='utf-8') as out:out.write(''.join(traceback.format_exception(kind,value,tb)))
    sys.excepthook=error_hook
    def session_status(phase,stats=None):
        import psutil
        record={'phase':phase,'pid':os.getpid(),'timestamp_utc':datetime.now(timezone.utc).isoformat(),'frozen':bool(getattr(sys,'frozen',False)),'rss_bytes':psutil.Process().memory_info().rss,'statistics':stats or {}}
        path=STATE_ROOT/'session_status.json'; temporary=path.with_suffix('.tmp'); temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8'); temporary.replace(path)
    state={'window':None,'rebind':None,'rebuilding':False}
    def bind_window(win):
        win.snapshot_applied.connect(lambda stats:session_status('SNAPSHOT_READY',stats))
        win.language_changed.connect(on_language_changed)
        state['window']=win
        if state['rebind'] is not None:
            state['rebind'](win)
    def on_language_changed(_code):
        old=state['window']
        if old is None or state['rebuilding']:
            return
        browser=getattr(old,'engineering_browser',None)
        busy=(
            bool(getattr(old,'_export_running',False))
            or bool(getattr(old,'tasks',None) and old.tasks.active)
            or bool(browser and (getattr(browser,'_transfer_busy',False) or getattr(browser,'_deletion_running',False)))
        )
        if busy:
            old.statusBar().showMessage(tr('Язык изменён. Часть открытых вкладок полностью обновится после завершения текущей операции.'),8000)
            return
        state['rebuilding']=True
        geom=old.geometry(); maximized=old.isMaximized()
        page=old.pages.currentIndex(); settings_row=old.settings_sections.currentRow()
        lib_view=None
        if page==2 and browser is not None:
            cur=browser.stack.currentWidget()
            if cur is browser.index_browser:lib_view='index'
            elif cur is browser.transfer:lib_view='transfer'
            else:lib_view='catalogue'
        def recreate():
            try:
                new_win=MainWindow(workspace=args.workspace) if args.workspace else MainWindow()
                bind_window(new_win)
                new_win.setGeometry(geom)
                if page==2 and lib_view=='index':
                    new_win.engineering_browser.show_library_index(); new_win.show_page(2)
                elif page==2 and lib_view=='transfer':
                    new_win.engineering_browser.show_transfer(); new_win.show_page(2)
                elif page==7 and settings_row>=0:
                    new_win.show_page(7); new_win.settings_sections.setCurrentRow(settings_row)
                else:
                    new_win.show_page(page)
                if maximized:new_win.showMaximized()
                else:new_win.show()
                old.close(); old.deleteLater()
            finally:
                state['rebuilding']=False
        QTimer.singleShot(0,recreate)
    window=MainWindow(workspace=args.workspace) if args.workspace else MainWindow()
    if args.queue:window.show_page(3)
    bind_window(window)
    window.show()
    from factory_desktop.services.ui_diagnostics import start_ui_diagnostics
    state['rebind']=start_ui_diagnostics(window,app,STATE_ROOT)
    session_status('WINDOW_SHOWN')
    return app.exec()
if __name__=='__main__':
    try:sys.exit(main())
    except Exception:
        STATE_ROOT.mkdir(parents=True,exist_ok=True)
        (STATE_ROOT/'bootstrap_error.log').write_text(traceback.format_exc(),encoding='utf-8')
        raise
