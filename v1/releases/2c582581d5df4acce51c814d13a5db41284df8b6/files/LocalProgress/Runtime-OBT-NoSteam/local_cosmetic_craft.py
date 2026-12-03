"""Complete a local craft only after native material deposits paid its price.

No item or recipe is granted on selection. The original authority RPC reaches
the empty TutorialBackend method; the owning worker then validates deposited
ingredients, appends ownership with native allocation/replication, verifies the
result, saves it and sends the game's normal completion notification.
"""
from copy import deepcopy
import json
import struct
import time
from pathlib import Path
from native_queue import CONTROL, MOD, operation

PAGE=0x100001d0000
MAGIC=0x4c4f43414c435231


def asset_key(asset):
    return (asset['PrimaryAssetType']['Name'],asset['PrimaryAssetName'])


def craft_plan(payload,catalog,asset):
    hero=payload['characterTag']
    if catalog['hero']!=hero or payload['selectedCharacter']['archetype']!=hero:
        raise ValueError('Craft hero differs from selected profile')
    key=asset_key(asset)
    recipes=[x for x in catalog['rewards'] if asset_key(x['CosmeticId'])==key]
    if not recipes:return payload,'unknown_recipe'
    required=recipes[0]['RequiredIngredients']
    if any(x['RequiredIngredients']!=required for x in recipes):
        raise ValueError('Conflicting native crafting costs')
    cosmetics=payload['cosmetics']
    if any(asset_key(x['CosmeticId'])==key for x in cosmetics['OwnedCosmetics']):
        return payload,'already_owned'
    rows=[x for x in cosmetics['DiscoveredCosmetics'] if asset_key(x['CosmeticId'])==key]
    if not rows:return payload,'recipe_locked'
    if len(rows)!=1:raise ValueError('Duplicate discovered recipe')
    deposited={}
    for row in rows[0]['Ingredients']:
        item=asset_key(row['IngredientId']);amount=row['Amount']
        if item in deposited or type(amount)!=int or amount<0:
            raise ValueError('Invalid deposited material state')
        deposited[item]=amount
    for row in required:
        amount=row['Amount']
        if type(amount)!=int or amount<1:raise ValueError('Invalid native recipe price')
        if deposited.get(asset_key(row['IngredientId']),0)<amount:
            return payload,'materials_missing'
    result=deepcopy(payload)
    result['cosmetics']['OwnedCosmetics'].append({'CosmeticId':deepcopy(asset)})
    return result,'crafted'


def commands(r,rt):
    world=r.q(rt['handler']+0xb0)
    if r.obj(world)!='Chateau_p_WP':return 'bd 184 185\n'
    for off,raw in [(0x55eaa30,'4055415541564157'),(0x55ead64,'41ffd7'),(0x11b10c0,'c20000')]:
        if r.read(r.base+off,len(bytes.fromhex(raw))).hex()!=raw:
            raise ValueError('Native cosmetic crafting call site changed')
    thread=r.q(CONTROL+0x20)
    if not thread:raise ValueError('Craft bridge has no verified game thread')
    common=(f'(poi(0x{PAGE:x})==0x{MAGIC:x}) & (poi(0x{CONTROL+8:x})==4) & '
            f'(poi(0x{CONTROL+0x28:x})==0x{rt["handler"]:x}) & (@$tid==0x{thread:x})')
    entry=(f'.catch {{ .if ({common} & (poi(0x{PAGE+8:x})==0) & '
           f'(@rcx==0x{rt["skin"]:x}) & (poi(@rcx+0xa8)==0x{rt["pawn"]:x}) & '
           f'(by(0x{rt["pawn"]+0x170:x})==3)) {{ '
           f'eq 0x{PAGE+0x10:x} @rcx; eq 0x{PAGE+0x18:x} @rsp; eq 0x{PAGE+0x20:x} @$tid; '
           f'eq 0x{PAGE+0x30:x} poi(@rdx) poi(@rdx+8); eq 0x{PAGE+8:x} 1; }} }}; g')
    # Original prologue: four pushes and SUB RSP,78h; preserve the real call/ret.
    capture=(f'.if ({common} & (poi(0x{PAGE+8:x})==1) & '
             f'(@r13==poi(0x{PAGE+0x10:x})) & (@rsp+0x98==poi(0x{PAGE+0x18:x})) & '
             f'(@$tid==poi(0x{PAGE+0x20:x})) & (@r15=={MOD}+0x11b10c0) & '
             f'(poi(@rcx)=={MOD}+0x900a1e0)) {{ eq 0x{PAGE+8:x} 2; '
             '.echo LOCAL_CRAFT_AWAITING_VALIDATION; } .else { '
             f'eq 0x{PAGE+8:x} 0; g; }}')
    try:allocated=r.q(PAGE)==MAGIC
    except OSError:allocated=False
    prefix='' if allocated else f'.dvalloc /b 0x{PAGE:x} 0x1000\n'
    return (prefix+f'eq 0x{PAGE:x} 0x{MAGIC:x} 0 0 0 0 0 0 0\n'+
            f'bu184 {MOD}+0x55eaa30 "{entry}"\n'+f'bu185 {MOD}+0x55ead64 "{capture}"\n')


def poll(r,pid,debugger,run,progress,save,previous):
    try:
        if r.q(PAGE)!=MAGIC or r.q(PAGE+8)!=2:return
    except OSError:return
    from local_profile import roots,capture,preserve_unavailable
    from live_native_queue import LiveQueue
    from profile_payload import Payload
    from cosmetic_progress_coordinator import array_operations
    rt=roots(r)
    if rt['skin']!=r.q(PAGE+0x10):raise ValueError('Craft request owner changed')
    asset={'PrimaryAssetType':{'Name':r.name(r.q(PAGE+0x30))},'PrimaryAssetName':r.name(r.q(PAGE+0x38))}
    run=Path(run)
    deadline=run/'cosmetic-deadline.json'
    deadline.write_text(json.dumps({'pid':pid,'until':time.monotonic()+30}),encoding='ascii')
    before=preserve_unavailable(capture(r),previous())
    after,result=craft_plan(before,progress.catalog(r,before['characterTag']),asset)
    q=LiveQueue(r,pid,debugger,rt['handler'],run/'cosmetic-craft',already_paused=True)
    if result=='crafted':
        save(before)
        p=Payload(q.data,r)
        ops=array_operations(r,p,rt['skin'],'OwnedCosmetics',before['cosmetics']['OwnedCosmetics'],after['cosmetics']['OwnedCosmetics'])
        q.execute(p,ops,'craft-owned')
        actual=preserve_unavailable(capture(r),before)
        if actual!=after:raise ValueError('Craft readback differs; retained pre-craft save')
        save(actual)
    # Complete/reject using the game's existing owner RPC after durable readback.
    p=Payload(q.data,r)
    q.execute(p,[operation(r.base+0x5431320,rt['skin'],int(result in ('crafted','already_owned')))],'craft-confirm')
    q.script('craft-ack.txt',f'eq 0x{PAGE+8:x} 0\n')
    q.resume()
    from runtime_diagnostics import append as append_diagnostic
    append_diagnostic(run/'cosmetic-craft.jsonl',{'time':time.time(),'hero':before['characterTag'],'cosmetic':asset,'result':result})
    try:deadline.unlink()
    except OSError:pass  # Already resumed; deadline expires by itself.
    return result
