"""Small selection metadata and exact identity resolution; no payload parsing."""
def selection_catalog(catalog,packs,project_ids,system_ids=()):
    wanted=set(project_ids);projects={p['project_pack_id']:dict(p,documents=[]) for p in packs if p['project_pack_id'] in wanted}
    if catalog is None:
        if system_ids:raise ValueError('Сначала выберите существующую библиотеку для документации системы.')
        return list(projects.values())
    systems={sid:dict(catalog.get_system(sid),versions=[],documents=[]) for sid in dict.fromkeys(system_ids)}
    from coordinator.pack_documents import Documents
    documents=Documents(catalog)
    for document in documents.list_documents():
        links=[link for link in documents.list_links(document['document_id']) if link['project_pack_id'] in projects]
        system_links=[link for link in documents.list_system_links(document['document_id']) if link['system_id'] in systems] if systems else []
        if not links and not system_links:continue
        revisions=documents.list_revisions(document['document_id'])
        for link in links:projects[link['project_pack_id']]['documents'].append(dict(document,revisions=revisions,primary_revision_id=link['primary_revision_id']))
        for link in system_links:systems[link['system_id']]['documents'].append(dict(document,revisions=revisions,primary_revision_id=link['primary_revision_id']))
    return [*projects.values(),*systems.values()]

def resolve_index_choices(catalog,choices):
    result=[]
    for choice in choices:
        from coordinator.pack_index import _owner_key,_owner_fields
        key=_owner_key(choice);owner=_owner_fields(key);pid=choice.get('project_pack_id');sid=choice.get('system_id')
        if choice.get('receipt_sha256'):
            if sid is not None:raise ValueError('RAW-версия должна принадлежать конкретному Project Pack.')
            matches=[v for v in catalog.list_versions(pid) if v['receipt_sha256']==choice['receipt_sha256']]
            if len(matches)!=1:raise ValueError('Выбранная версия RAW отсутствует в библиотеке.')
            result.append(dict(project_pack_id=pid,version_id=matches[0]['version_id']))
        else:
            from coordinator.pack_documents import Documents
            docs=Documents(catalog);revision=docs.get_revision(choice['revision_id'])
            if sid is not None:
                catalog.get_system(sid)
                linked=any(link['system_id']==sid for link in docs.list_system_links(revision['document_id']))
            else:
                catalog.get_project(pid)
                linked=any(link['project_pack_id']==pid for link in docs.list_links(revision['document_id']))
            if not linked:raise ValueError('Документ больше не привязан к выбранному проекту или системе.')
            item=dict(owner,revision_id=choice['revision_id'])
            if 'pages' in choice:item['pages']=list(choice['pages'])
            result.append(item)
    return result
