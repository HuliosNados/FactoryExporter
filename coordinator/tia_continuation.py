"""Pure, fail-closed planning for one bounded TOTAL_TIMEOUT software retry.

This module cannot launch a worker or attest files. The caller must validate the
source and exact attempt's pinned operation/journal evidence before using it.
Current non-V13 regular Walk does not consume campaign.skip_export_ids. A topic
replay with an exported prefix is therefore blocked, never called a resume.
"""
import re

MAX_OBSERVATIONS=12000
SOFTWARE_TOPICS=('HMI_TAGS','HMI_SCREENS','HMI_CONNECTIONS','HMI_ALARMS',
                 'HMI_TEXT_LISTS','HMI_SCRIPTS','HMI_RECIPES','PLC_BLOCKS','PLC_TAGS')
_NAVIGATORS={
    'HMI_TAGS':{'TagFolder'},
    'HMI_SCREENS':{'ScreenFolder','ScreenTemplateFolder','Screens','ScreenTemplates',
                   'ScreenItems','GlobalScreen','PermanentArea','PopUpScreens','SlideInScreens'},
    'HMI_CONNECTIONS':{'Connections','ConnectionFolder'},
    'HMI_ALARMS':{'DiscreteAlarms','AnalogAlarms','AlarmClasses','AlarmGroups','AlarmFolder'},
    'HMI_TEXT_LISTS':{'TextListFolder','TextLists','TextListEntries'},
    'HMI_SCRIPTS':{'VBScriptFolder','VBScripts','ScriptFolder','Scripts'},
    'HMI_RECIPES':{'RecipeFolder','Recipes','RecipeElements','RecipeDataRecords'},
    'PLC_BLOCKS':{'BlockGroup','SystemBlockGroup','SystemBlockGroups','Blocks','TypeGroup','Types'},
    'PLC_TAGS':{'TagTableGroup'},
}


def _topic(record):
    path=record.get('native_path') or ''
    if not isinstance(path,str) or len(path)>4096:return None
    tokens={re.sub(r'\[\d+\]$','',part) for part in path.split('/') if part and not part.startswith('@')}
    found={topic for topic,names in _NAVIGATORS.items() if tokens & names}
    if len(found)==1:return next(iter(found))
    if not found and tokens & {'Tags','TagTables'}:
        native_type=record.get('native_type') or (record.get('object_record') or {}).get('native_type') or ''
        if isinstance(native_type,str):
            if '.Hmi.' in native_type:return 'HMI_TAGS'
            if '.SW.Tags.' in native_type:return 'PLC_TAGS'
    return None


def plan_timeout_continuation(request,cleanup,*,observations=(),verified_object_ids=None,
                              attempted_topics=(),evidence_verified=False,source_unchanged=False):
    """Return a data-only one-shot plan or a concrete ``blocker``.

    Inputs are exact-attempt verified data, not arbitrary historical rows.
    ``observations`` may supplement the active operation with TIMEOUT objects;
    ordinary failed/unsupported/inventoried objects never schedule more topics.
    ``verified_object_ids`` must explicitly supply the audited successful prefix.
    ``attempted_topics`` records already attempted supplementary topics so the
    caller cannot turn this policy into a retry loop. Existing exported objects
    block non-V13 resumption because identity skipping is not implemented on the
    regular worker path. V13 campaign resumption is outside this policy.

    A ready plan is possible only with an explicitly empty successful prefix.
    It retries one evidenced software topic once for 300 seconds; it does not
    promise discovery completeness or native progress. Memory policy is untouched.
    """
    plan=dict(schema='factory-tia-timeout-continuation-plan-v1',ready=False,blocker=None,
              topics=[],steps=[],identity_skip_supported=False,max_extra_native_calls=1,
              primary_timeout_seconds=3600,max_extra_timeout_seconds=300)
    def blocked(code):
        plan['blocker']=code
        return plan
    if evidence_verified is not True:return blocked('TIA_CONTINUATION_EVIDENCE_UNVERIFIED')
    if source_unchanged is not True:return blocked('TIA_CONTINUATION_SOURCE_UNPROVEN')
    source=request.get('source') or {}
    if request.get('execution_kind')!='NATIVE' or source.get('format')!='TIA_PORTAL':
        return blocked('TIA_CONTINUATION_NATIVE_TIA_REQUEST_REQUIRED')
    generation=source.get('exact_version')
    if generation=='13':return blocked('TIA_CONTINUATION_V13_TOPIC_RESUME_UNSUPPORTED')
    if generation not in ('14','15','15.1','16','17'):
        return blocked('TIA_CONTINUATION_GENERATION_UNSUPPORTED')
    if cleanup.get('stopped') is True:return blocked('TIA_CONTINUATION_USER_STOPPED')
    if cleanup.get('timed_out') is not True or cleanup.get('timeout_reason')!='TOTAL_TIMEOUT':
        return blocked('TIA_CONTINUATION_TOTAL_TIMEOUT_REQUIRED')
    if (cleanup.get('assigned_processes_terminated') is not True
            or cleanup.get('job_process_ids_after')!=[]
            or cleanup.get('pre_registration_portal_cleanup_unknown') is not False
            or cleanup.get('portal_cleanup_proven') is not True):
        return blocked('TIA_CONTINUATION_CLEANUP_UNPROVEN')
    active=cleanup.get('active_operation') or {}
    if active.get('phase') in ('LOAD_API','VALIDATE_API_CONTRACT','PORTAL_START','PORTAL_REGISTRATION','OPEN','RETRIEVE'):
        return blocked('TIA_CONTINUATION_SOFTWARE_OPERATION_REQUIRED')
    topics=set();unknown=False;observed_exports=False
    if active.get('native_path') not in (None,'','/'):
        topic=_topic(active)
        if topic:topics.add(topic)
        else:unknown=True
    for index,row in enumerate(observations):
        if index>=MAX_OBSERVATIONS:return blocked('TIA_CONTINUATION_JOURNAL_BOUND_EXCEEDED')
        if row.get('status')=='EXPORTED':observed_exports=True
        if row.get('status')!='TIMEOUT':continue
        topic=_topic(row)
        if topic:topics.add(topic)
        else:unknown=True
    plan['topics']=[topic for topic in SOFTWARE_TOPICS if topic in topics]
    if unknown or not topics:return blocked('TIA_CONTINUATION_INTERRUPTED_TOPIC_UNSUPPORTED')
    if len(topics)!=1:return blocked('TIA_CONTINUATION_MULTIPLE_INTERRUPTED_TOPICS')
    topic=plan['topics'][0]
    if topic in attempted_topics:return blocked('TIA_CONTINUATION_TOPIC_ALREADY_ATTEMPTED')
    if attempted_topics:return blocked('TIA_CONTINUATION_CALL_BUDGET_EXHAUSTED')
    if verified_object_ids is None:return blocked('TIA_CONTINUATION_VERIFIED_PREFIX_UNKNOWN')
    if not isinstance(verified_object_ids,(list,tuple,set,frozenset)) or not all(
            isinstance(oid,str) and oid for oid in verified_object_ids):
        return blocked('TIA_CONTINUATION_VERIFIED_PREFIX_INVALID')
    if verified_object_ids or observed_exports:
        return blocked('TIA_CONTINUATION_NONV13_IDENTITY_SKIP_UNSUPPORTED')
    plan['steps']=[dict(traversal_scope='SOFTWARE',software_topic=topic,
                        worker_total_timeout_seconds=300,worker_open_timeout_seconds=180,
                        worker_operation_timeout_seconds=60,cleanup_timeout_seconds=12,
                        max_native_objects=12000,max_navigation_depth=96)]
    plan['ready']=True
    return plan
