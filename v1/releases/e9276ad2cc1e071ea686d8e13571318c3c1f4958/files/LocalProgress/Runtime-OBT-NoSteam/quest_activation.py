"""Bind newly accepted native objectives, without awarding quest progression."""
import json
import struct
import time
from pathlib import Path


def field(f, cls, name):
    return next(x for x in f.fields(cls, True) if x['name'] == name)


def map_entries(r, f, prop, address):
    assert r.name(r.q(r.q(prop+8))) == 'MapProperty'
    value = r.q(prop+0x78)
    off, _, _, stride = struct.unpack('<iiii', r.read(prop+0x80,16))
    if not 0 <= off < stride <= 4096:
        raise ValueError('Invalid quest map layout')
    return value, [p+off for p in f.sparse(address,stride)]


def snapshot(r, owner=None, *, objective_statuses=(1,), quest_statuses=(1,)):
    from local_profile import roots
    from profile_reflection import Reflection
    rt=roots(r) if owner is None else owner
    if owner is not None:
        if (r.q(rt['handler']+0xa8)!=rt['player'] or r.q(rt['player']+0x4e8)!=rt['handler']
            or r.q(rt['handler']+0x240)!=rt['manager']):
            raise ValueError('Quest initialization belongs to another owner')
    f=Reflection(r)
    active={x['quest']:x for x in r.quest_rows(rt['manager']) if x['status'] in quest_statuses}
    mf=field(f,r.q(rt['manager']+16),'ActiveQuests')
    _, entries=map_entries(r,f,mf['pointer'],rt['manager']+mf['offset'])
    result=[]
    for ptr in entries:
        obj=r.q(ptr)
        if not obj:continue
        cls=r.q(obj+16); qf=field(f,cls,'QuestId'); tag=r.q(obj+qf['offset'])
        name=r.name(tag)
        if name not in active:continue
        wanted={x['objective'] for x in active[name]['objectives'] if x['status'] in objective_statuses}
        sf=field(f,cls,'StageRuntimeEntries')
        sv,stages=map_entries(r,f,sf['pointer'],obj+sf['offset'])
        of=field(f,r.q(sv+0x70),'RuntimeObjectives')
        bindings=[]
        for stage in stages:
            ov,objectives=map_entries(r,f,of['pointer'],stage+of['offset'])
            oc=r.q(ov+0x70)
            inst=field(f,oc,'Instance'); status=field(f,oc,'ObjectiveStatus'); ident=field(f,oc,'ObjectiveId')
            for objective in objectives:
                oid=r.name(r.q(objective+ident['offset']))
                if oid not in wanted:continue
                p=r.q(objective+inst['offset'])
                if not p:continue
                pc=r.q(p+16)
                offsets={k:field(f,pc,k)['offset'] for k in ('ASC','QuestHandlerV2','QuestId')}
                bindings.append(dict(id=oid,instance=p,status=f.value(status['pointer'],objective+status['offset']),
                    asc=r.q(p+offsets['ASC']),handler=r.q(p+offsets['QuestHandlerV2']),quest=r.q(p+offsets['QuestId'])))
        result.append(dict(name=name,tag=tag,object=obj,bindings=bindings,
                           completeSet=len(bindings)==len(wanted) and bool(wanted)))
    return rt,result


def unbound(row):
    return row['completeSet'] and all(x['status']==0 and x['asc']==0 and x['handler']==0 and x['quest']==0 for x in row['bindings'])


def owner_operation(r,p,rt,row):
    """Native references belong to this player, never to the host scratch root."""
    from native_queue import operation
    if not unbound(row):raise ValueError('Quest objectives are already or partly bound')
    if r.q(rt['handler']+0xa8)!=rt['player'] or r.q(rt['player']+0x4e8)!=rt['handler']:
        raise ValueError('Quest operation owner changed')
    asc=r.q(rt['player']+0x418)
    if not asc or r.q(asc+0xa8)!=rt['player']:raise ValueError('Quest ability owner changed')
    handler_ref=p.add(struct.pack('<Q',rt['handler']))
    return operation(r.base+0x5734930,rt['handler']+0x240,row['tag'],rt['player']+0x418,handler_ref,
                     deref=1,required_deref=1)


def activation_changes(before,after,fetch_objectives):
    """Only newly evaluated owned fetch goals may become satisfied on binding."""
    if before==after:return []
    if len(before)!=len(after):raise ValueError('Quest binding changed quest rows')
    changes=[]
    for old,new in zip(before,after):
        if old==new:continue
        if old['status']!=1 or new['status'] not in (1,2):
            raise ValueError('Quest binding changed claim state')
        if {k:v for k,v in old.items() if k not in ('status','objectives')}!={k:v for k,v in new.items() if k not in ('status','objectives')}:
            raise ValueError('Quest binding changed quest metadata')
        if len(old['objectives'])!=len(new['objectives']):raise ValueError('Quest binding changed objective rows')
        changed=[]
        for a,b in zip(old['objectives'],new['objectives']):
            if a==b:continue
            if {k:v for k,v in a.items() if k!='status'}!={k:v for k,v in b.items() if k!='status'}:
                raise ValueError('Quest binding changed objective data')
            key=(old['quest'],a['objective'])
            if (a['status'],b['status'])!=(1,3) or key not in fetch_objectives:
                raise ValueError('Quest binding changed non-fetch progression')
            changed.append(a['objective'])
        if not changed:raise ValueError('Quest binding changed status without fetch evaluation')
        if new['status']==2 and not all(x['status']==3 for x in new['objectives']):
            raise ValueError('Quest binding completed unfinished objectives')
        changes.append(dict(quest=old['quest'],objectives=changed))
    return changes


def verify_owner_bindings(r,rt,expected,rows,before):
    # Default snapshots omit satisfied objectives. Re-read the exact instances
    # including satisfied ones, so native inventory evaluation is distinguishable
    # from a different player's goals or an arbitrary progression change.
    from local_profile import roots
    if roots(r)!=rt:raise ValueError('Quest binding owner changed')
    asc=r.q(rt['player']+0x418);verified_fetch=set()
    if not asc or r.q(asc+0xa8)!=rt['player']:raise ValueError('Quest ability owner changed')
    for candidate in expected:
        found=[row for row in rows if row['name']==candidate['name']]
        if len(found)!=1 or found[0]['object']!=candidate['object'] or found[0]['tag']!=candidate['tag']:
            raise ValueError('Native owner quest binding readback failed')
        for original in candidate['bindings']:
            bindings=[x for x in found[0]['bindings'] if x['id']==original['id'] and x['instance']==original['instance']]
            if len(bindings)!=1:raise ValueError('Native objective instance changed')
            b=bindings[0]
            if b['asc']!=asc or b['handler']!=rt['handler'] or b['quest']!=candidate['tag']:
                raise ValueError('Native objective owner changed')
            cls=r.q(b['instance']+16);seen=set()
            while cls and cls not in seen and len(seen)<64:
                seen.add(cls)
                if r.obj(cls)=='QuestObjectiveFetchBase':
                    verified_fetch.add((candidate['name'],b['id']));break
                cls=r.q(cls+0x40)
    return activation_changes(before,r.quest_rows(rt['manager']),verified_fetch)


def activate(r,pid,debugger,run,expected):
    from live_native_queue import LiveQueue
    from profile_payload import Payload, Names
    from local_profile import capture, roots
    started=time.monotonic()
    try:
        Names(r)
        rt,rows=snapshot(r)
        if expected not in rows or not unbound(expected):return False
        before=r.quest_rows(rt['manager'])
        tracker=tracker_for_owner(r,rt)
    except (OSError,ValueError,KeyError,StopIteration):return False
    paused=time.monotonic()
    q=LiveQueue(r,pid,debugger,rt['handler'],run)
    try:
        now,rows=snapshot(r)
        if now!=rt or expected not in rows or r.quest_rows(rt['manager'])!=before:
            q.resume();return False
        p=Payload(q.data,r)
        ops=[owner_operation(r,p,rt,expected)]
        gameplay_before=capture(r)
        if tracker is not None:
            pinned_before=r.array(tracker+0x520,8)
            ops.append(tracker_refresh_operation(r,rt,tracker))
    except (OSError,ValueError,KeyError,StopIteration):
        q.resume();return False
    # One native batch, still ordered binding then missing-entry HUD refresh.
    # Every input is verified before execution. Never retry a partly run batch.
    q.execute(p,ops,'quest-new-acceptance')
    after_rt,after_rows=snapshot(r,rt,objective_statuses=(1,3),quest_statuses=(1,2))
    if after_rt!=rt:raise ValueError('Quest binding owner changed')
    changes=verify_owner_bindings(r,rt,[expected],after_rows,before)
    after=next(x for x in after_rows if x['name']==expected['name'])
    gameplay_after=capture(r)
    # Binding may evaluate only the owned native fetch goals validated above.
    # Inventory, experience, quest metadata and all other state must be exact.
    expected_gameplay=dict(gameplay_before,quests=r.quest_rows(rt['manager']))
    if roots(r)!=rt or gameplay_after!=expected_gameplay:
        raise ValueError('Quest binding/HUD refresh changed gameplay state')
    if tracker is not None and r.array(tracker+0x520,8)!=pinned_before:
        raise ValueError('Quest HUD refresh changed user pins')
    q.resume()
    finished=time.monotonic()
    with (Path(run)/'quest-activation.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps(dict(state='BOUND_WITH_NATIVE_FETCH_EVALUATION' if changes else 'BOUND_WITHOUT_PROGRESSION',quest=expected['name'],before=expected,after=after,changes=changes,hudRefreshed=tracker is not None,queueBatches=1,pauseCommandMs=round((finished-paused)*1000,2),totalMs=round((finished-started)*1000,2)))+'\n')
    return True


class Activation:
    def __init__(self,run):
        self.run=Path(run);self.pending=None;self.since=0;self.next_poll=0;self.problem=None

    def poll(self,r,pid,debugger):
        now=time.monotonic()
        if now<self.next_poll:return
        self.next_poll=now+0.5
        try:
            if r.q(0x10000070008)!=4 or r.q(0x10000070060)!=0 or r.q(0x10000010400)!=0:
                self.pending=None;return
            rt,rows=snapshot(r)
        except (OSError,ValueError,KeyError,StopIteration) as error:
            # This is an optimistic running-world read, before any native
            # call or save. A changing sparse component/map must be resampled.
            self.pending=None
            if self.problem!=str(error):
                self.problem=str(error)
                try:
                    with (self.run/'quest-activation.jsonl').open('a',encoding='utf8') as out:
                        out.write(json.dumps(dict(state='READ_DEFERRED',reason=str(error)))+'\n')
                except OSError:pass
            return
        self.problem=None
        candidate=next((x for x in rows if unbound(x)),None)
        token=(rt,candidate)
        if candidate is None or token!=self.pending:
            self.pending=token;self.since=now;return
        if now-self.since<0.5:return
        activate(r,pid,debugger,self.run,candidate)
        self.pending=None


def integrate(source):
    """Small checked patch used by the clean builder and the live-copy installer."""
    old="        self.journal=rewards.Journal(self.path.parent/'quest-receipts')"
    new=old+"\n        from quest_activation import Activation\n        self.activation=Activation(self.run)"
    gate="        if r.q(rewards.CONTROL+8)==0:return None"
    replacement="        if r.q(rewards.CONTROL+8)==0:\n            self.activation.poll(r,pid,debugger)\n            return None"
    if source.count(old)!=1 or source.count(gate)!=1 or 'self.activation' in source:
        raise ValueError('Unexpected QuestCoordinator source; no patch applied')
    return source.replace(old,new,1).replace(gate,replacement,1)


def tracker_for_owner(r,rt):
    """Locate the constructed HUD for this player; never a template or old hero."""
    from profile_payload import Names
    cached=getattr(r,'_quest_tracker_cache',None)
    if cached is not None:
        owner,pawn,obj,index,serial=cached
        try:
            count=r.d(r.base+0xa4ee744)
            if owner==rt['handler'] and pawn==rt['pawn'] and 0<=index<count:
                chunks=r.q(r.base+0xa4ee730)
                item=r.q(chunks+8*(index//65536))+24*(index%65536)
                data=r.read(item,24)
                ptr,flags=struct.unpack_from('<QI',data)
                if (ptr==obj and struct.unpack_from('<i',data,16)[0]==serial
                    and not flags&0x10200000 and r.obj(r.q(obj+16))=='WBP_QuestTracker_C'
                    and r.q(obj+0x4c8)==owner and r.q(obj+0x4c0)):
                    return obj
        except (OSError,ValueError):pass
        r._quest_tracker_cache=None
    names=Names(r)
    wanted=names.by_text.get('wbp_questtracker_c')
    if wanted is None:return None
    chunks=r.q(r.base+0xa4ee730);count=r.d(r.base+0xa4ee744)
    if not 0<=count<=2000000:raise ValueError('Invalid object count for quest HUD')
    candidates=[];classes={}
    for first in range(0,count,65536):
        data=r.read(r.q(chunks+8*(first//65536)),min(65536,count-first)*24)
        for offset in range(0,len(data),24):
            obj,flags=struct.unpack_from('<QI',data,offset)
            if not obj or flags&0x10200000:continue
            try:
                cls=r.q(obj+16)
                if cls not in classes:classes[cls]=r.q(cls+0x18)
                if classes[cls]!=wanted:continue
                if r.q(obj+0x4c8)==rt['handler'] and r.q(obj+0x4c0):candidates.append(obj)
            except OSError:continue  # running-world scan may race destruction
    if len(candidates)>1:raise ValueError('Ambiguous quest HUD owner')
    if candidates:
        obj=candidates[0];index=r.d(obj+0xc)
        if not 0<=index<count:raise ValueError('Invalid quest HUD object index')
        item=r.q(chunks+8*(index//65536))+24*(index%65536)
        data=r.read(item,24)
        if struct.unpack_from('<Q',data)[0]!=obj:raise ValueError('Quest HUD object retired')
        r._quest_tracker_cache=(rt['handler'],rt['pawn'],obj,index,struct.unpack_from('<i',data,16)[0])
        return obj
    return None


def tracker_refresh_operation(r,rt,tracker):
    """Use the native missing-entry refresh, preserving the user's pinned list."""
    import hashlib
    from native_queue import operation
    from profile_reflection import Reflection
    from local_profile import roots
    if roots(r)!=rt:raise ValueError('Quest HUD owner changed')
    if r.obj(r.q(tracker+16))!='WBP_QuestTracker_C':raise ValueError('Quest HUD class changed')
    fields={x['name']:x for x in Reflection(r).fields(r.q(tracker+16),True)}
    expected={'QuestContainer':(0x4c0,'ObjectProperty'),'QuestHandler':(0x4c8,'ObjectProperty'),
              'TrackedQuests':(0x4d0,'MapProperty'),'PinnedQuests':(0x520,'ArrayProperty')}
    if any(name not in fields or (fields[name]['offset'],fields[name]['type'])!=contract
           for name,contract in expected.items()):raise ValueError('Quest HUD layout changed')
    if r.q(tracker+0x4c8)!=rt['handler'] or not r.q(tracker+0x4c0):
        raise ValueError('Quest HUD is not constructed for the active player')
    if hashlib.sha256(r.read(r.base+0x5770900,0x2bd)).hexdigest()!='b8e4218b4472fb088a6d58719cff9b9b6e384299cdf2a58064ffd27e856ec7ea':
        raise ValueError('Native quest HUD refresh changed')
    return operation(r.base+0x5770900,tracker)
