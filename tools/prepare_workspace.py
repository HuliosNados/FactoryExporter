"""Initialize only own workspace folders and preserve explicitly pinned inputs."""
import shutil
from pathlib import Path
from coordinator.files import atomic_json, digest, no_links, within


def prepare_workspace(workspace, inputs):
    root=no_links(workspace)
    verified=[];names={}
    for row in inputs:
        p=no_links(row['path'])
        if not p.is_file() or digest(p)!=row['sha256']:raise ValueError('INPUT_HASH_MISMATCH')
        if p.name in names and names[p.name]!=row['sha256']:raise ValueError('INPUT_NAME_CONFLICT')
        names[p.name]=row['sha256'];verified.append((p,row['sha256']))
    for folder in ['state/jobs','state/jobs/inbox','logs/jobs','work/jobs','releases','config']:
        within(root,folder).mkdir(parents=True,exist_ok=True)
    for source,pin in verified:
        target=within(root,'inputs/'+source.name)
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if digest(target)!=pin:raise ValueError('EXISTING_INPUT_CHANGED')
        else:
            from coordinator.files import publish_bytes
            publish_bytes(target,source.read_bytes(),immutable=True)
        if digest(source)!=pin or digest(target)!=pin:raise ValueError('INPUT_CHANGED_DURING_COPY')
    config=within(root,'config/settings.json')
    if not config.exists():atomic_json(config,{'schema':'factory-settings-v1','native_enabled':False},immutable=True)
    return {'status':'WORKSPACE_PREPARED','native_enabled':False,'inputs':[{'name':p.name,'sha256':h} for p,h in verified]}
