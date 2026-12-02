"""Versioned semantic local profile. Never persist runtime addresses or replication IDs."""
import argparse
import hashlib
import json
import os
import struct
import time
from datetime import datetime, timezone
from pathlib import Path
from read_local_state import Reader, SCRATCH
from profile_reflection import Reflection
from inventory_file import FIELDS, STATELESS_CONTENT, validate as validate_inventory

BUILD='30365fc571b985535e448f73c3daa5d15b31c486d9cd43b870820a3b15d3cd87'
PROFILE_FIELDS={
 'experience':(0x4c8,['ExperienceState']),
 'mastery':(0x400,['ResetCount','PhysiologyTree','CunningTree','MartialTree','SurvivalTree','MeleeTree']),
 'profession':(0x4d0,['Slot1','Slot2','OwnedRecipes']),
 'maps':(0x4d8,['DiscoveredMaps','DiscoveredLores'])}

def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')

def components(r,f,actor):
    return {r.obj(r.q(p)):r.q(p) for p in f.sparse(actor+0x238,16) if r.q(p)}

def roots(r,require_ready=True):
    if r.q(SCRATCH)!=0x5155455354505242: raise ValueError('Local session not initialized')
    handler=r.q(SCRATCH+0x20)
    if not handler or (require_ready and r.q(SCRATCH+8)!=3): raise ValueError('Quest initialization in progress')
    ps=r.q(handler+0xa8);pawn=r.q(ps+0x328);manager=r.q(handler+0x240)
    f=Reflection(r); comp=components(r,f,pawn)
    inv=comp['PlayerInventory'];stash=comp['PlayerStash']
    if r.q(inv+0xa8)!=pawn or r.q(stash+0xa8)!=pawn: raise ValueError('Player inventory owner mismatch')
    gi=r.q(r.q(handler+0xb0)+0x228)
    backends={r.obj(r.q(p)):r.q(p+8) for p in f.sparse(gi+0x108,24)}
    backend=backends['TutorialBackendSubsystem']
    account=r.q(backend+0x438)
    return dict(handler=handler,player=ps,pawn=pawn,manager=manager,inventory=inv,stash=stash,
                skin=comp['CharacterSkin'],account=account)

def read_inventory(r,inv,stash):
    groups={}
    for name,at in list(zip(FIELDS[:16],range(inv+0x150,inv+0x1d0,8)))+list(zip(FIELDS[16:],range(stash+0x120,stash+0x138,8))):
        obj=r.q(at); items=[]
        if obj:
            for raw in r.array(obj+0x100,8):
                item=struct.unpack('<Q',raw)[0]
                if not item: continue
                definition=r.q(item+0x48);content=r.q(item+0x58);state=None
                if content:
                    cls=r.obj(r.q(content+0x10))
                    if cls=='InventoryInst_DurableArmor':
                        raw=r.read(content+0x80,9)+b'\0'*3
                        state={'type':'ArmorStateStruct','bytesHex':raw.hex()}
                    elif cls=='InventoryInst_WeapFirearms':
                        state={'type':'InventoryState_WeapFirearms','bytesHex':r.read(content+0xa8,8).hex()}
                    elif cls=='InventoryItemInstance_Key':
                        state={'type':'KeyStateStruct','bytesHex':r.read(content+0x80,4).hex()}
                    elif cls not in STATELESS_CONTENT:
                        raise ValueError('Unreviewed inventory content type '+cls)
                items.append({'assetId':r.obj(r.q(definition+16))+':'+r.obj(definition),
                              'count':r.d(item+0x50),'state':state})
        groups[name]=items
    result={'schemaVersion':1,'kind':'native-inventory-export','wealth':r.d(inv+0x1d0),
            'stashWealth':r.d(stash+0x138),'inventories':groups}
    validate_inventory(result)
    return result

def capture(r, *, initializing=False):
    f=Reflection(r); rt=roots(r,require_ready=not initializing); ps=rt['player'];account=rt['account']
    if initializing and rt['manager']:
        raise ValueError('Initial profile capture requires a fresh quest manager')
    result={'characterTag':r.name(r.q(ps+0x4b8)),
        'selectedCharacter':dict(id=r.q(account+0x40),archetype=r.name(r.q(account+0x48)),
                                 level=r.d(account+0x50),prestige=r.d(account+0x54)),
        'inventory':read_inventory(r,rt['inventory'],rt['stash']),
        'quests':r.quest_rows(rt['manager']) if rt['manager'] else []}
    quest=f.selected(rt['manager'],['LocalQuestProgression'])['LocalQuestProgression'] if rt['manager'] else {'QuestLinesStatus':[]}
    result['questLines']=[{'line':x['key']['TagName'],'quest':x['value']['TagName']} for x in quest['QuestLinesStatus']]
    result['components']={name:f.selected(r.q(ps+off),names) for name,(off,names) in PROFILE_FIELDS.items()}
    skin=rt['skin'];cosmetics={}
    for field in f.fields(r.q(skin+16))[:3]:
        sub=f.fields(r.q(field['pointer']+0x70))[0]
        cosmetics[field['name']]=f.value(sub['pointer'],skin+field['offset']+sub['offset'])
    result['cosmetics']=cosmetics
    from local_abilities import capture as capture_abilities
    result['abilities']=capture_abilities(r,rt)
    from local_reputation import capture as capture_reputation
    result['npcReputation']=capture_reputation(r,rt)
    canonical(result)
    return result

def preserve_unavailable(payload,previous):
    """A service absent on a raid map cannot erase its saved castle state."""
    if payload['characterTag']!=previous['characterTag'] or payload['selectedCharacter']['id']!=previous['selectedCharacter']['id']:
        raise ValueError('Cannot carry state between different characters')
    if payload.get('npcReputation') is None and previous.get('npcReputation') is not None:
        payload=dict(payload,npcReputation=previous['npcReputation'])
    # Local vendor stock and quotas have no always-present native service.
    # A reward, raid snapshot or ordinary autosave must retain this slot state.
    if 'vendors' not in payload and 'vendors' in previous:
        from copy import deepcopy
        payload=dict(payload,vendors=deepcopy(previous['vendors']))
    from copy import deepcopy
    for key in ('abilityRoster','prestigeHistory','prestigeAccount'):
        if key not in payload and key in previous:payload=dict(payload,**{key:deepcopy(previous[key])})
    from local_prestige import update_current
    update_current(payload)
    return payload

def stable_capture(pid):
    r=Reader(pid)
    try:
        first=capture(r); second=capture(r)
        if first!=second: raise ValueError('Player state changed during snapshot; retry')
        return second
    finally:r.close()

def write_profile(path,payload):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256(canonical(payload)).hexdigest()
    if path.exists() and read_profile(path)['payloadSha256']==digest: return False
    doc={'schemaVersion':1,'kind':'hunger-local-profile','gameBuildSha256':BUILD,
         'savedAt':datetime.now(timezone.utc).isoformat(),'payloadSha256':digest,'payload':payload}
    raw=json.dumps(doc,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')+b'\n'
    temp=path.with_suffix('.pending')
    with temp.open('wb') as stream:
        stream.write(raw);stream.flush();os.fsync(stream.fileno())
    assert read_profile(temp)==doc
    if path.exists():
        old=read_profile(path)
        history=path.parent/'history';history.mkdir(exist_ok=True)
        backup=history/(old['payloadSha256']+'.json')
        if not backup.exists():
            with backup.open('xb') as stream:stream.write(path.read_bytes());stream.flush();os.fsync(stream.fileno())
    os.replace(temp,path)
    return True

def read_profile(path):
    doc=json.loads(Path(path).read_text(encoding='utf-8'))
    if doc.get('schemaVersion')!=1 or doc.get('kind')!='hunger-local-profile' or doc.get('gameBuildSha256')!=BUILD:
        raise ValueError('Profile schema or game build mismatch')
    if hashlib.sha256(canonical(doc['payload'])).hexdigest()!=doc['payloadSha256']:
        raise ValueError('Profile checksum mismatch')
    validate_inventory(doc['payload']['inventory'])
    return doc

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--pid',type=int,required=True);ap.add_argument('--output',type=Path,required=True)
    args=ap.parse_args();payload=stable_capture(args.pid);write_profile(args.output,payload)
    print(json.dumps({'saved':str(args.output),'stacks':sum(map(len,payload['inventory']['inventories'].values())),
                      'quests':len(payload['quests']),'character':payload['characterTag']}))
