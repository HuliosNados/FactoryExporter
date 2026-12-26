"""Bounded wall-time accounting for guardian work, without per-poll IO.

Elapsed call time includes possible OS descheduling; it does not prove which
part of a Windows call or scheduler caused a historical pause.
"""
import time
from collections import deque
from contextlib import contextmanager

PHASES=frozenset(('WORKER_EXIT_QUERY','OWN_JOB_PROCESS_QUERY','OWN_PID_LOG_IO',
    'SAFETY_SYSTEM_MEMORY','SAFETY_JOB_MEMORY','MEMORY_LOG_IO','PORTAL_OWNERSHIP_IO',
    'DIAGNOSTIC_COUNTERS','DIAGNOSTIC_OPERATION_IO','DIAGNOSTIC_LOG_IO','ACTIVE_JOURNAL_IO','SLEEP'))


class GuardianTiming:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.origin=clock();self.stats={};self.slow=deque(maxlen=32)
    @contextmanager
    def phase(self,name):
        if name not in PHASES:raise ValueError('UNKNOWN_GUARDIAN_TIMING_PHASE')
        start=self.clock();failed=False
        try:yield
        except BaseException:
            failed=True;raise
        finally:
            end=self.clock();elapsed=max(0.0,end-start)
            row=self.stats.setdefault(name,dict(calls=0,failures=0,total_seconds=0.0,max_seconds=0.0,
                over_250ms=0,over_1s=0,over_5s=0))
            row['calls']+=1;row['failures']+=int(failed);row['total_seconds']+=elapsed
            row['max_seconds']=max(row['max_seconds'],elapsed)
            for key,threshold in (('over_250ms',.25),('over_1s',1),('over_5s',5)):
                row[key]+=int(elapsed>threshold)
            if elapsed>.25:self.slow.append(dict(phase=name,start_elapsed_seconds=start-self.origin,
                duration_seconds=elapsed,raised=failed))
    def call(self,name,function,*args,**kwargs):
        with self.phase(name):return function(*args,**kwargs)
    def snapshot(self):
        return dict(schema='KT4_GUARDIAN_PHASE_WALL_TIMING_V1',phases=self.stats,
            recent_slow_calls=list(self.slow),slow_call_limit=32,per_poll_file_io_added=0,
            elapsed_wall_includes_os_descheduling=True,historical_causation_proven=False,
            hard_realtime_guarantee=False)
