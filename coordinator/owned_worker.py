"""File-based isolated Consumer worker with bounded lifetime and owned cleanup."""
import ctypes
import importlib.util
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from .files import within,atomic_json,read_json
from .adapters.base import StopRequested

PACKAGE=Path(__file__).resolve().parents[1]


def run_consumer_worker(payload,workspace,timeout=180,stop_requested=lambda:False):
    if getattr(sys,'frozen',False):raise RuntimeError('CONSUMER_REQUIRES_QUALIFIED_PYTHON_LAUNCHER')
    if stop_requested():raise StopRequested('STOP_BEFORE_CHILD_LAUNCH')
    if not 0<timeout<=600:raise ValueError('WORKER_TIMEOUT_BOUND')
    folder=within(workspace,'work/consumer_workers/'+uuid.uuid4().hex);folder.mkdir(parents=True)
    source=folder/'request.json';output=folder/'response.json';atomic_json(source,payload)
    args=['-I','-B',str(PACKAGE/'coordinator/consumer_worker.py'),'--owned-input',str(source),
        '--owned-output',str(output),'--workspace',str(Path(workspace).absolute()),'--parent-pid',str(os.getpid())]
    guardian=None;process=None;cleanup=False;reason=None
    try:
        if os.name=='nt':
            tools=PACKAGE/'native/KT4_TIA_LAB/tools'
            sys.path.insert(0,str(tools))
            try:
                spec=importlib.util.spec_from_file_location('factory_consumer_winjob',tools/'winjob.py')
                module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                class HiddenConsumerJob(module.WinJob):
                    def start(self,executable,arguments,directory):
                        si=module.STARTUPINFO();si.cb=ctypes.sizeof(si)
                        command=ctypes.create_unicode_buffer(subprocess.list2cmdline([str(executable),*map(str,arguments)]))
                        # Create suspended, assign to the existing owned job,
                        # then resume. Console suppression changes no job limits.
                        if not self.k.CreateProcessW(str(executable),command,None,None,False,
                                0x4|0x08000000,None,str(directory),ctypes.byref(si),ctypes.byref(self.proc)):
                            raise ctypes.WinError(ctypes.get_last_error())
                        self.started=True
                        if not self.k.AssignProcessToJobObject(self.handle,self.proc.hProcess):
                            error=ctypes.get_last_error();self.k.TerminateProcess(self.proc.hProcess,90)
                            raise OSError(error,'WORKER_JOB_ASSIGNMENT_FAILED')
                        if self.k.ResumeThread(self.proc.hThread)==0xFFFFFFFF:
                            raise ctypes.WinError(ctypes.get_last_error())
                guardian=HiddenConsumerJob(2*1024**3);guardian.start(sys.executable,args,workspace)
            finally:sys.path.pop(0)
            exited=guardian.exited;exit_code=guardian.exit_code
        else:
            if sys.platform!='linux':raise RuntimeError('OWNED_WORKER_PLATFORM_NOT_QUALIFIED')
            process=subprocess.Popen([sys.executable,*args],stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            exited=lambda:process.poll() is not None;exit_code=lambda:process.returncode
        deadline=time.monotonic()+timeout
        while not exited():
            if stop_requested():reason='STOP';break
            if time.monotonic()>=deadline:reason='TIMEOUT';break
            time.sleep(.05)
        if guardian:
            code=guardian.exit_code() if guardian.exited() else 124
            proof=guardian.terminate_and_verify(5);cleanup=proof['assigned_processes_terminated']
        else:
            if process.poll() is None:process.kill()
            code=process.wait(timeout=5);cleanup=True
        if not cleanup:raise RuntimeError('OWNED_WORKER_CLEANUP_UNPROVEN')
        if reason=='STOP':raise StopRequested('STOPPED_OWNED_CONSUMER_WORKER')
        if reason=='TIMEOUT':raise TimeoutError('OWNED_WORKER_TIMEOUT')
        response=read_json(output,16*1024*1024) if output.exists() else {'status':'DENIED','error':'WORKER_RESPONSE_MISSING'}
        return {'exit_code':code,'response':response,'cleanup_proven':cleanup,'job_path':str(folder)}
    except Exception as error:
        error.cleanup_proven=cleanup or guardian is None and process is None
        raise
    finally:
        if guardian:
            if not cleanup:guardian.terminate_and_verify(5)
            guardian.close()
        if process and process.poll() is None:
            process.kill();process.wait(timeout=5)
