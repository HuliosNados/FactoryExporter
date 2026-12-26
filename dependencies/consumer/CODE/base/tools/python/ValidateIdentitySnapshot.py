import argparse,json
from IdentitySnapshot import validate_snapshot

def metric_counts(result):
    programs=result['programs'];blocks=result['blocks']
    identity_owners={p.get('ControllerId','') for p in programs if p.get('ControllerId')}
    block_bearing_owners={b.get('ControllerId','') for b in blocks if b.get('ControllerId')}
    block_inventory_owners={p.get('ControllerId','') for p in programs
                            if p.get('ControllerId') and p.get('BlockInventoryScope')=='REQUIRED'} | block_bearing_owners
    return dict(
        programs=len(programs),
        blocks=len(blocks),
        identity_owners=len(identity_owners),
        block_inventory_owners=len(block_inventory_owners),
        block_bearing_owners=len(block_bearing_owners),
    )

def main():
    p=argparse.ArgumentParser();p.add_argument('--identity-dir',required=True);p.add_argument('--run-id',required=True);p.add_argument('--project-path',default='');a=p.parse_args()
    try:
        result=validate_snapshot(a.identity_dir,a.run_id,a.project_path)
        counts=metric_counts(result)
        # `controllers` is preserved only for compatibility with older wrappers.
        # Its historical meaning is identity-owner count, not physical PLC count.
        print(json.dumps(dict(
            allowed=True,run_id=a.run_id,programs=counts['programs'],blocks=counts['blocks'],
            identity_owners=counts['identity_owners'],
            block_inventory_owners=counts['block_inventory_owners'],
            block_bearing_owners=counts['block_bearing_owners'],
            controllers=counts['identity_owners'],
            controllers_semantics='IDENTITY_OWNER_COUNT_LEGACY',
            full_step7_exports=0,generate_source_calls=0)))
        return 0
    except (OSError,ValueError,KeyError,TypeError) as e:
        print(json.dumps(dict(allowed=False,reason=str(e))));return 20
if __name__=='__main__':raise SystemExit(main())
