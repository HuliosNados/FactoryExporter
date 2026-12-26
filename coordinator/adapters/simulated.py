"""Explicit operator demonstration backend: generated XML is never Siemens RAW."""
import hashlib
import time
import uuid
import xml.etree.ElementTree as ET
from ..files import within, read_json, atomic_json, publish_bytes, digest, canonical, relative_posix, source_path
from .base import InterruptedExecution, StopRequested


def task_key(row):return (row['owner'],row['software'],row['object_id'])


class SimulatedAdapter:
    kind='SIMULATED'

    def __init__(self,workspace,scenario='success',delay=0):
        self.workspace=source_path(workspace);self.scenario=scenario;self.delay=delay
        if scenario not in ('success','partial','interrupt','malformed','source_changed','cleanup_unknown','timeout'):
            raise ValueError('SIMULATION_SCENARIO')
        if not 0<=delay<=30:raise ValueError('SIMULATION_DELAY')

    def preflight(self,request):return {'eligible':request['execution_kind']==self.kind,'reasons':[]}

    def _valid_file(self,row,selected):
        try:
            if task_key(row) not in selected:return False
            path=within(self.workspace,row['path'])
            if path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:return False
            node=ET.fromstring(path.read_bytes())
            return node.tag=='SIMULATED' and all(node.get(k)==row[k] for k in ('owner','software','object_id'))
        except (KeyError,OSError,ValueError,ET.ParseError):return False

    def execute(self,request,emit,stop_requested):
        if request['execution_kind']!=self.kind:raise ValueError('ADAPTER_KIND_MISMATCH')
        selected={task_key(row) for row in request['selection']}
        pin=hashlib.sha256(canonical(request)).hexdigest()
        relative='work/jobs/'+request['request_id']
        checkpoint=within(self.workspace,relative+'/checkpoint.json');completed={}
        if checkpoint.exists():
            saved=read_json(checkpoint)
            if saved.get('request_sha256')!=pin:raise ValueError('CHECKPOINT_SOURCE_OR_REQUEST_CHANGED')
            for row in saved.get('completed',[]):
                if self._valid_file(row,selected):completed[task_key(row)]=row
        new=0;attempt=uuid.uuid4().hex
        emit(completed=len(completed),total=len(selected),remaining=len(selected)-len(completed))
        for task in request['selection']:
            if stop_requested():raise StopRequested('STOP_AT_OPERATION_BOUNDARY')
            if task_key(task) in completed:continue
            if self.scenario=='timeout':raise TimeoutError('SIMULATED_TIMEOUT')
            key=hashlib.sha256(canonical(task)).hexdigest()
            path=within(self.workspace,relative+'/raw/'+attempt+'/'+key+'.xml')
            data=ET.tostring(ET.Element('SIMULATED',**task),encoding='utf-8',xml_declaration=True)
            publish_bytes(path,data,immutable=True)
            row={**task,'path':relative_posix(path,self.workspace),'sha256':digest(path),'bytes':len(data)}
            completed[task_key(task)]=row;new+=1
            atomic_json(checkpoint,{'schema':'factory-simulation-checkpoint-v1','request_sha256':pin,'completed':list(completed.values())})
            emit(completed=len(completed),total=len(selected),remaining=len(selected)-len(completed))
            if self.scenario=='interrupt':raise InterruptedExecution('SIMULATED_INTERRUPTION')
            if self.delay:time.sleep(self.delay)
            if self.scenario=='partial':break
        result={'schema':'factory-simulation-result-v1','execution_kind':self.kind,'files':list(completed.values()),
            'request_sha256':pin,'new_exports':new,'remaining':len(selected)-len(completed),
            'source_unchanged':self.scenario!='source_changed','cleanup_proven':self.scenario!='cleanup_unknown',
            'native_calls':0,'whole_project_complete':False}
        if self.scenario=='malformed':result['files'][0]['sha256']='0'*64
        return result

    def audit(self,result,request):
        selected={task_key(row) for row in request['selection']}
        if result.get('schema')!='factory-simulation-result-v1' or result.get('execution_kind')!='SIMULATED':raise ValueError('RESULT_KIND')
        if result.get('request_sha256')!=hashlib.sha256(canonical(request)).hexdigest():raise ValueError('RESULT_REQUEST_PIN')
        if result.get('source_unchanged') is not True or result.get('cleanup_proven') is not True:raise ValueError('SOURCE_OR_CLEANUP_NOT_PROVEN')
        rows=result.get('files',[]);keys=[task_key(row) for row in rows]
        if len(keys)!=len(set(keys)) or not set(keys).issubset(selected):raise ValueError('RESULT_SCOPE')
        if any(not self._valid_file(row,selected) for row in rows):raise ValueError('RAW_AUDIT_FAILED')
        if result.get('remaining')!=len(selected)-len(rows):raise ValueError('INCONSISTENT_COVERAGE')
        return {'verified':True,'kind':'SIMULATED','files_verified':len(rows),'native_verified':False}
