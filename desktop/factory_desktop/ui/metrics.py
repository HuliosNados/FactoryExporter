"""Russian labels for measured statistics, keeping units distinct."""
LABELS={
 'total_projects':'Проектные записи', 'reviewed_physical_machines':'Физические машины с reviewed-привязкой',
 'unknown_identity':'Проекты с UNKNOWN physical identity', 'projects_with_raw':'Проекты с доступными RAW',
 'projects_without_raw':'Проекты без RAW в подключённых источниках', 'accepted_projects':'Проекты с принятыми инженерными данными',
 'unique_raw_files':'Уникальные RAW (по SHA256)', 'total_raws':'RAW references (с учётом контекста)',
 'raw_size_bytes':'Объём уникальных RAW, байт', 'complete_projects':'Проекты с подтверждённым полным покрытием',
 'partial_projects':'Проекты с частичными данными', 'blocked_projects':'Заблокированные проекты',
 'discovered_only_projects':'Только обнаружены в инвентаре', 'not_attempted_projects':'Выгрузка не предпринималась',
 'closed_supported_queues':'Закрытые поддерживаемые очереди', 'total_objects':'Записи инженерных индексов',
 'direct_exports':'Direct native exports', 'legacy_source_records':'Принятые legacy source records',
 'parent_content_members':'Parent-content members', 'xml_structural_nodes':'Структурные узлы XML',
 'verified_raws':'RAW с текущим VERIFIED_MATCH', 'errors':'Записанные ошибки',
 'storage_used_bytes':'Занятый объём RAW, байт', 'last_successful_session':'Последняя успешная сессия',
 'common_failures':'Частые причины отказа', 'by_format':'Форматы', 'by_version':'Версии TIA / среды',
 'by_status':'Состояния проектов', 'source_states':'Состояния исходников', 'native_object_status':'Native object statuses',
 'accepted_bulk1_tia_occurrences':'TIA-записи в принятом Bulk-First', 'accepted_bulk1_with_direct_content':'TIA-записи с direct content (Bulk-First)', 'native_queue_statistics_scope':'Область статистики очереди', 'direct_exports_scope':'Область direct exports', 'parent_content_members_scope':'Область parent-content', 'accepted_bulk1_statuses':'Очереди Bulk-First', 'bulk1_summary':'Принятый Bulk-First', 'bulk1':'Принятый Bulk-First',
}
NOTES={'total_projects':'Distinct source occurrences; одинаковые имена не объединяются.',
 'unique_raw_files':'Совпадение SHA определяет байты, не физическую идентичность.',
 'total_objects':'Строки разных индексов; это не количество native exports.',
 'closed_supported_queues':'Закрытие очереди не равно полному охвату Siemens API.',
 'storage_used_bytes':'Только известные подключённые RAW; не весь диск.',
 'not_attempted_projects':'UNKNOWN, если отсутствие попытки не доказано.',
 'verified_raws':'Проверки по запросу; принятие пакета не равно текущей проверке исходника.'}

def rows(stats,overview=False):
    keys=['projects_with_raw','projects_without_raw','unknown_identity','total_objects','raw_size_bytes','partial_projects','errors'] if overview else list(LABELS)
    output=[]
    for key in keys:
        if key not in stats:continue
        value=stats[key]
        if isinstance(value,dict):
            for sub,number in value.items():
                if isinstance(number,(str,int,float,bool)) or number is None:
                    output.append({'label':LABELS[key]+' / '+str(sub),'value':number if number is not None else 'UNKNOWN','note':NOTES.get(key,'')})
        elif isinstance(value,(list,tuple)):
            output.append({'label':LABELS[key],'value':str(value),'note':NOTES.get(key,'')})
        else:output.append({'label':LABELS[key],'value':value,'note':NOTES.get(key,'')})
    return output
