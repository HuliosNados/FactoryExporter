"""Validate inbox files. Malformed requests are rejected individually."""
from .files import within, read_json, atomic_json


def ingest(store):
    batches=within(store.workspace,'state/jobs/batch_inbox');batches.mkdir(parents=True,exist_ok=True)
    for path in sorted(batches.glob('*.json')):
        if path.name.startswith('.'):continue
        try:
            doc=read_json(path,8*1024*1024)
            if path.stem!=doc.get('batch_id'):raise ValueError('BATCH_FILENAME_ID_MISMATCH')
            store.accept_batch(doc)
        except (ValueError,KeyError,OSError,TypeError) as error:
            atomic_json(within(store.workspace,'state/jobs/rejected/batch_'+path.name),{'status':'REJECTED','error':str(error)[:256]})
    folder=within(store.workspace,'state/jobs/inbox');folder.mkdir(parents=True,exist_ok=True)
    results=[]
    for path in sorted(folder.glob('*.json')):
        if path.name.startswith('.'):continue
        try:
            doc=read_json(path,256*1024)
            if path.stem!=doc.get('request_id'):raise ValueError('REQUEST_FILENAME_ID_MISMATCH')
            # Already accepted requests are still checked for conflicting bytes.
            results.append(store.accept(doc))
        except (ValueError,KeyError,OSError,TypeError) as error:
            record={'status':'REJECTED','error':str(error)[:256],'request_file':path.name}
            atomic_json(within(store.workspace,'state/jobs/rejected/'+path.name),record)
    return results
