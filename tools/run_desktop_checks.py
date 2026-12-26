"""Reproducible desktop regression with UTF-8 logs and a machine receipt."""
import argparse,json,os,sys,tempfile,time,unittest,faulthandler
from pathlib import Path


class DesktopTestResult(unittest.TextTestResult):
    """Release closed Qt fixtures between modules, before the next event loop."""
    _module = None

    def startTest(self, test):
        module = test.__class__.__module__
        if module != self._module:
            self._module = module
            if 'qt_cleanup' in sys.modules:
                unittest.addModuleCleanup(sys.modules['qt_cleanup'].release_test_windows)
        super().startTest(test)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    root=Path(__file__).resolve().parents[1];output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    sys.path[:0]=[str(root),str(root/'desktop'),str(root/'desktop/tests')]
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    os.environ['FACTORY_SIM_TEST_EVIDENCE']=str(output/'WINDOWS_SIMULATED_RECOVERY.json')
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='fe-default-test-workspace-') as workspace:
        os.environ['FACTORY_WORKSPACE']=workspace
        suite=unittest.defaultTestLoader.discover(str(root/'desktop/tests'))
        with (output/'DESKTOP_TESTS.log').open('w',encoding='utf-8') as log,(output/'WAIT_TRACE.log').open('w',encoding='utf-8') as trace:
            faulthandler.dump_traceback_later(180,repeat=True,file=trace)
            try:result=unittest.TextTestRunner(stream=log,verbosity=2,resultclass=DesktopTestResult).run(suite)
            finally:faulthandler.cancel_dump_traceback_later()
    report={'kind':'OFFLINE + WINDOWS/SIMULATED','tests_run':result.testsRun,
            'passed':result.testsRun-len(result.failures)-len(result.errors)-len(result.skipped),
            'failures':len(result.failures),'errors':len(result.errors),
            'skipped':[{'test':str(test),'reason':reason} for test,reason in result.skipped],
            'successful':result.wasSuccessful(),'seconds':round(time.monotonic()-started,3),
            'native_export_qualified':False}
    (output/'DESKTOP_TESTS.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False));return 0 if result.wasSuccessful() else 1

if __name__=='__main__':raise SystemExit(main())
