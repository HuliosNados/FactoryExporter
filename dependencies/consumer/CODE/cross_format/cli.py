import argparse,json,sqlite3,sys
from .consumer import CrossFormatConsumer

def main(argv=None):
 p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--seal',required=True);p.add_argument('--base',required=True);p.add_argument('--disable',action='append',default=[])
 p.add_argument('action',choices=['summary','controllers','coverage','blocks','block','hmi','objects','search','gaps','get','raw','compare','binding']);p.add_argument('asset');p.add_argument('identifier',nargs='?');p.add_argument('right',nargs='?')
 p.add_argument('--owner');p.add_argument('--software');p.add_argument('--occurrence');p.add_argument('--kind');p.add_argument('--name');p.add_argument('--content',action='store_true');p.add_argument('--after');p.add_argument('--limit',type=int,default=25)
 a=p.parse_args(argv)
 with CrossFormatConsumer(a.root,a.seal,a.base,a.disable) as c:
  if a.action=='summary':r=c.summary(a.asset)
  elif a.action=='coverage':r=c.coverage(a.asset)
  elif a.action=='controllers':r=c.controllers(a.asset)
  elif a.action=='raw':r=c.raw(a.asset,a.identifier,a.owner,a.occurrence)
  elif a.action=='get':r=c.get(a.asset,a.identifier,a.owner,a.occurrence,a.software,a.content)
  elif a.action=='block':r=c.block(a.asset,a.identifier,a.owner,a.software,a.occurrence,a.content)
  elif a.action=='compare':r=c.compare(a.asset,a.identifier,a.right,a.owner)
  elif a.action=='binding':r=c.binding(a.asset,a.identifier,a.right)
  else:r=c.page(a.asset,a.owner,a.software,a.occurrence,name=a.name,kind=a.kind,text=a.identifier if a.action=='search' else None,mode=a.action,after=a.after,limit=a.limit)
 print(json.dumps(r,ensure_ascii=True));return 0
if __name__=='__main__':
 try:raise SystemExit(main())
 except (ValueError,OSError,KeyError,sqlite3.Error) as e:print(json.dumps(dict(status='DENIED',error=str(e)),ensure_ascii=True));raise SystemExit(2)
