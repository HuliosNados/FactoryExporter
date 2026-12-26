"""Typed RAW handling and bounded XML traversal; no AWL conversion."""
import hashlib,io,os
from pathlib import Path
import xml.etree.ElementTree as ET
from tia_occurrence import MAX_XML,child,stable

def media_type(path):return 'application/xml' if path.lower().endswith('.xml') else 'application/octet-stream'
def retain_raw(root,raw,expected,size):
    if len(raw)!=size or hashlib.sha256(raw).hexdigest()!=expected:raise ValueError('RAW_SHA_OR_SIZE_MISMATCH')
    locator='source_objects/'+expected[:2]+'/'+expected;target=child(root,locator);target.parent.mkdir(parents=True,exist_ok=True)
    if target.exists():
        with target.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=expected:raise ValueError('EXISTING_RAW_CORRUPTED')
    else:
        temp=target.with_suffix('.tmp')
        with temp.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        temp.replace(target)
    return locator
def local(tag):return tag.rsplit('}',1)[-1]
def is_block(kind):return kind.startswith(('SW.Blocks.','SW.Types.')) and kind not in ('SW.Blocks.CompileUnit',) or kind in ('SW.CodeBlock','SW.DataBlock')
def xml_nodes(data):
    if len(data)>MAX_XML:raise ValueError('XML_BOUND')
    if b'<!DOCTYPE' in data.replace(b'\x00',b'').upper():raise ValueError('XML_DTD_FORBIDDEN')
    stack=[];out=[]
    for event,e in ET.iterparse(io.BytesIO(data),events=('start','end')):
        kind=local(e.tag)
        if event=='start':
            if len(stack)>256:raise ValueError('XML_DEPTH_BOUND')
            indices=[] if not stack else stack[-1]['indices']+[stack[-1]['children']]
            if stack:stack[-1]['children']+=1
            stack.append(dict(element=e,kind=kind,indices=indices,children=0,fields={}))
        else:
            current=stack[-1]
            if len(stack)>=3 and stack[-2]['kind']=='AttributeList':
                stack[-3]['fields'].setdefault(kind,[]).append(e.text or '')
            selected=(is_block(kind) or kind.startswith('Hmi.') or kind in ('Member','Access','Component','Symbol','Link','Tag','PlcTag','HmiTag') or kind.startswith('SW.Tags.'))
            if selected:
                if len(out)>=50000:raise ValueError('XML_NODE_BOUND')
                fields=current['fields'];scalar=lambda key:fields[key][0] if len(fields.get(key,[]))==1 else None
                selector=dict(indices=current['indices'],element_type=kind,xml_local_id=e.attrib.get('ID'))
                out.append(dict(selector=selector,xml_type=kind,xml_local_id=e.attrib.get('ID'),native_attributes=dict(e.attrib),fields=fields,
                    name=scalar('Name') or e.attrib.get('Name'),number=scalar('Number'),language=scalar('ProgrammingLanguage'),
                    block_type=scalar('Type'),is_block=is_block(kind),physical_cpu_binding='UNKNOWN',semantic_body_validation=False))
            stack.pop()
            if stack:stack[-1]['element'].remove(e)
            e.clear()
    return out
def validate_selector(data,selector):
    if not isinstance(selector,dict) or not isinstance(selector.get('indices'),list):raise ValueError('XML_SELECTOR_INVALID')
    # Compare the same immutable-RAW structural selector, never a global native ordinal.
    matches=[r for r in xml_nodes(data) if r['selector']==selector]
    if len(matches)!=1:raise ValueError('XML_SELECTOR_MISSING_OR_AMBIGUOUS')
    return matches[0]
