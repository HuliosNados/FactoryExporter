#!/usr/bin/env python3
"""Reproducible consumer contract benchmark against explicit golden cases, never canned answers."""
import argparse,json,sqlite3
from pathlib import Path
from pack_core import load_json,write_json
import QueryMachinePack as query


def benchmark(packs,cases):
    results=[]
    for case in cases:
        try:
            _,revision,root,scope=query.active_scope(packs,case['asset_id'],case.get('revision_id'))
            c=query.dbro(root/'index.sqlite')
            try:
                kind=case['kind'];cid=query.component(c,case.get('component'));program=case.get('program')
                if kind=='search':
                    found=query.search(c,case['query'],cid,program,case.get('limit',20))
                    ids={x.get('entity_id') for x in found};passed=case['expected_entity'] in ids
                    if case.get('forbidden_component'):passed=passed and all(r.get('component_id')!=case['forbidden_component'] for r in found)
                    details=dict(hits=len(found),ids=sorted(x for x in ids if x))
                elif kind=='trace':
                    found=query.trace(c,case['reference'],cid,program,case.get('depth',5),case.get('cross_cpu',False))
                    relations={e['rel'] for e in found.get('edges',[])}
                    passed=found['status']=='ok' and set(case['expected_relations'])<=relations
                    if case.get('forbidden_component'):
                        passed=passed and all(case['forbidden_component'] not in (e['component_id'],e['target_component_id']) for e in found.get('edges',[]))
                    details=dict(status=found['status'],relations=sorted(relations))
                elif kind=='evidence':
                    found=query.read_source(c,packs,case['evidence_id'],scope);passed=case['expected_text'] in found['text']
                    details=dict(sha256=found['source_sha256'],source_key=found['source_key'])
                elif kind=='saved':
                    found=query.engineering(c,'runtime',cid,program)
                    hits=[r for r in found if r['entity_id']==case['expected_entity']]
                    passed=len(hits)==1 and hits[0]['mode']=='SAVED' and hits[0]['payload']['captured_at']==case['expected_captured_at']
                    details=dict(mode='SAVED',hits=len(hits))
                elif kind=='counts':
                    tables={'plc_blocks','engineering_entities','engineering_links','cross_cpu_links','plc_programs'}
                    if case['table'] not in tables:raise ValueError('BENCHMARK_TABLE_NOT_ALLOWED')
                    count=c.execute('SELECT count(*) FROM '+case['table']).fetchone()[0]
                    passed=count==case['expected'];details=dict(actual=count,expected=case['expected'])
                else:raise ValueError('UNKNOWN_BENCHMARK_KIND')
            finally:c.close()
            results.append(dict(name=case['name'],passed=passed,asset_id=case['asset_id'],revision_id=revision,details=details))
        except (ValueError,OSError,KeyError,sqlite3.Error) as error:
            results.append(dict(name=case.get('name','unnamed'),passed=False,error=str(error)))
    return dict(mode='OFFLINE_CONSUMER_BENCHMARK',cases=len(results),passed=sum(r['passed'] for r in results),
                failed=sum(not r['passed'] for r in results),full_step7_exports=0,results=results)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--packs-root',required=True);p.add_argument('--cases',required=True);p.add_argument('--report');a=p.parse_args()
    cases=load_json(Path(a.cases));result=benchmark(Path(a.packs_root).resolve(),cases)
    if a.report:write_json(Path(a.report),result)
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['cases'] and not result['failed'] else 2
if __name__=='__main__':raise SystemExit(main())
