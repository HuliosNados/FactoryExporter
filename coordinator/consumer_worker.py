"""Isolated subprocess entry; no pyc writes into frozen dependencies."""
import json
import sys
import os
import argparse
from pathlib import Path


def main():
    sys.dont_write_bytecode=True
    package=Path(__file__).resolve().parents[1]
    sys.path.insert(0,str(package))
    from coordinator.consumer_bridge import verify_code,CODE
    from coordinator.files import within,read_json,atomic_json
    parser=argparse.ArgumentParser();parser.add_argument('--owned-input');parser.add_argument('--owned-output');parser.add_argument('--workspace');parser.add_argument('--parent-pid',type=int)
    args=parser.parse_args()
    if args.parent_pid and sys.platform=='linux':
        import ctypes,signal,resource
        if ctypes.CDLL(None).prctl(1,signal.SIGKILL)!=0:raise RuntimeError('PARENT_DEATH_GUARD_FAILED')
        if os.getppid()!=args.parent_pid:return 125
        resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
    def finish(response,code):
        output=json.dumps(response,ensure_ascii=False).encode('utf-8')
        if len(output)>12*1024*1024:raise ValueError('CONSUMER_RESPONSE_BOUND')
        if args.owned_output:
            root=Path(args.workspace).absolute()
            path=within(root,Path(args.owned_output).absolute().relative_to(root).as_posix())
            atomic_json(path,response)
        else:sys.stdout.buffer.write(output+b'\n')
        return code
    try:
        if args.owned_input:
            root=Path(args.workspace).absolute()
            path=within(root,Path(args.owned_input).absolute().relative_to(root).as_posix())
            request=read_json(path,256*1024)
            data=json.dumps(request).encode()
        else:data=sys.stdin.buffer.read(256*1024+1)
        if len(data)>256*1024:raise ValueError('CONSUMER_REQUEST_BOUND')
        request=json.loads(data)
        verify_code();sys.path.insert(0,str(CODE))
        if request['operation']=='rebuild':
            from coordinator.index_rebuild import validate_source
            from cross_format.build import _build,build
            from coordinator.backup import copy_verified
            import tempfile,shutil
            catalog=validate_source(request['root'],request['seal'])
            source=Path(request['root'])
            inputs={'source_catalog_sha256':request['seal'],'parent_inputs':catalog['inputs']}
            # The parent owns the coordinator OS lock; Windows additionally uses
            # the preserved publisher's exclusive writer handle.
            builder=build if os.name=='nt' else _build
            work=within(request['workspace'],'work/r');work.mkdir(parents=True,exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='pinned_',dir=work) as tmp:
                selected=Path(tmp);excluded=[]
                for prefix,pins in catalog['backend_files'].items():
                    folder=source/prefix
                    excluded.extend(prefix+'/'+p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p.relative_to(folder).as_posix() not in pins)
                    for relative,pin in pins.items():
                        copy_verified(within(folder,relative),within(selected,prefix+'/'+relative),pin['sha256'],pin['size'])
                result=builder(request['workspace'],request['output'],request['base'],selected/'step7',selected/'tia',inputs)
                result['excluded_unpinned_files']=excluded
            validate_source(request['root'],request['seal'])
            return finish({'status':'OK','result':result},0)
        from cross_format.consumer import CrossFormatConsumer
        with CrossFormatConsumer(request['root'],request['seal'],request['base']) as consumer:
            operation=request['operation'];filters=request['filters']
            if operation=='verify':result={'status':'VERIFIED_PRESERVED_STAGING','assets':len(consumer.assets),
                'catalog_sha256':request['seal'],'production_activated':False,'native_calls':0}
            else:result=getattr(consumer,operation)(request['asset'],**filters)
        verify_code()
        return finish({'status':'OK','result':result},0)
    except Exception as e:
        return finish({'status':'DENIED','error':str(e)[:512]},2)


if __name__=='__main__':raise SystemExit(main())
