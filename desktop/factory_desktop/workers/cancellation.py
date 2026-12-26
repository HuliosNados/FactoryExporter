"""Cooperative cancellation, independent of Qt and native exporter modules."""
import threading
_local=threading.local()

def bind(event):_local.event=event

def check_cancelled():
    event=getattr(_local,'event',None)
    if event is not None and event.is_set():raise InterruptedError('GUI task cancelled')
