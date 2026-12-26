"""Explicit format dispatcher in the disposable staging copy only."""
import argparse,json,sys
from pathlib import Path
from tia_occurrence import RCBundle,ReviewedScope,validate_occurrence
from tia_projection import project_tia
from staging_pack import build_staging_pack

def main(argv=None):
    first=argparse.ArgumentParser(add_help=False);first.add_argument('--format',required=True,choices=['tia','step7'])
    select,remaining=first.parse_known_args(argv)
    if select.format=='step7':
        import BuildMachinePacks
        return BuildMachinePacks.main(remaining)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--rc-bundle',required=True);p.add_argument('--registry',required=True);p.add_argument('--bindings',required=True)
    p.add_argument('--workspace',required=True);p.add_argument('--out-root',required=True);p.add_argument('--label',action='append',required=True)
    p.add_argument('--report');args=p.parse_args(remaining)
    if args.report and Path(args.report).exists():raise ValueError('REPORT_ALREADY_EXISTS')
    if len(args.label)>6 or len(args.label)!=len(set(args.label)):raise ValueError('BOUNDED_SERIES_MAX_SIX_UNIQUE_ENVELOPES')
    scope=ReviewedScope(Path(args.registry).read_bytes(),Path(args.bindings).read_bytes());bundle=RCBundle(args.rc_bundle)
    try:
        projections=[]
        for label in args.label:
            path,envelope=bundle.envelope(label);verified=validate_occurrence(envelope,bundle,scope,path)
            projections.append(project_tia(verified))
        result=build_staging_pack(projections,scope,args.out_root,args.workspace)
        result['verification_cache_peak_bytes']=bundle.cache_peak
        if args.report:
            report=Path(args.report)
            report.write_text(json.dumps(result,ensure_ascii=True,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=True,indent=2));return 0
    finally:bundle.close()

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,KeyError,OSError) as exc:print('ERROR: '+str(exc));raise SystemExit(2)
