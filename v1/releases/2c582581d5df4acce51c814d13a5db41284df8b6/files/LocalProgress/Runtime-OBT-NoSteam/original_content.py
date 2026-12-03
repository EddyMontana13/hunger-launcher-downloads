"""Read-only original package integrity check, with metadata-keyed successful cache."""
import hashlib,json,time
from pathlib import Path
from creator_protocol import atomic

def check(root, manifest, cache=None):
    root=Path(root);cache=cache or {};out=[]
    for row in manifest:
        name=row['name']
        if Path(name).name!=name or '/' in name or '\\' in name:raise ValueError('Invalid original package name')
        p=root/name;result=dict(name=name,status='MISSING')
        try:
            before=p.stat();key=[before.st_size,before.st_mtime_ns,row['sha256']]
            if before.st_size!=row['size']:result['status']='SIZE_DIFFERS'
            elif cache.get(name)==key:result.update(status='MATCH',key=key,cached=True)
            else:
                with p.open('rb') as source:digest=hashlib.file_digest(source,'sha256').hexdigest()
                after=p.stat()
                if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):result['status']='CHANGED_DURING_CHECK'
                elif digest!=row['sha256']:result['status']='HASH_DIFFERS'
                else:result.update(status='MATCH',key=key,cached=False)
        except FileNotFoundError:pass
        except OSError as exc:result.update(status='READ_ERROR',error=str(exc))
        out.append(result)
    return out

def main():
    from portable_paths import ROOT,INSTALL
    manifest=json.loads((ROOT/'original_packages.txt').read_text(encoding='utf-8'))
    folder=INSTALL/'LocalProgress/Diagnostics';cache_path=folder/'original-content-cache.json'
    try:cache=json.loads(cache_path.read_text(encoding='utf-8'))
    except (OSError,ValueError):cache={}
    rows=check(INSTALL/'Hunger/Content/Paks',manifest,cache)
    failed=[x for x in rows if x['status']!='MATCH']
    atomic(folder/'original-content.json',dict(checkedAt=time.time(),ok=not failed,files=rows))
    atomic(cache_path,{x['name']:x['key'] for x in rows if x['status']=='MATCH'})
    if failed:
        print('Original game files differ: '+', '.join(x['name']+' ('+x['status']+')' for x in failed))
        return 2
    print('ORIGINAL_CONTENT_OK:',len(rows),'packages');return 0

if __name__=='__main__':raise SystemExit(main())
