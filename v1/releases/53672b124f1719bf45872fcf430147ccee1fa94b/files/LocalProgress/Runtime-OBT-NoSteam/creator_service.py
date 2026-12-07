"""Opt-in creator control, serialized with autosave and disabled for normal saves."""
import json, os, time, uuid
from pathlib import Path
from character_store import slot_key
from creator_protocol import atomic, validate, receipt, preflight, verify_delivery, CAPACITY
from local_profile import capture, preserve_unavailable, roots, write_profile
from profile_payload import Payload
from live_native_queue import LiveQueue
import creator_native as native
import creator_story as story

def create(reader,pid,debugger,run,save,selected,load,commit,complete_quest=None,*,world_name=None):
    if os.environ.get('HUNGER_CREATOR_MODE')!='1':return None
    if Path(save).resolve().parent.name!='Saves-Creator':
        raise ValueError('Creator mode requires its own save directory')
    # Creator mutations are Chateau-only. Do not enumerate raid UObjects or
    # retain pointers across world transitions for an unavailable panel.
    if world_name is not None and not world_name.lower().startswith('chateau'):
        return None
    # Caller holds the native restore/debugger pause until construction ends.
    return Service(reader,pid,debugger,run,selected,load,commit,complete_quest)

class Service:
    stash_limits = None
    def __init__(self,r,pid,debugger,run,selected,load,commit,complete_quest=None):
        self.r=r;self.pid=pid;self.debugger=debugger;self.run=Path(run)
        self.complete_quest=complete_quest
        self.load=load;self.commit=commit;self.character=slot_key(selected)
        self.hero=selected['archetype'].rsplit('.',1)[-1]
        self.directory=Path(__file__).resolve().parents[1]/'Creator'
        self.requests=self.directory/'requests';self.receipts=self.directory/'receipts'
        self.requests.mkdir(parents=True,exist_ok=True);self.receipts.mkdir(exist_ok=True)
        self.session=uuid.uuid4().hex;self.next_status=0;self.prepared=False;self.pending=None
        self.rt=roots(r);self.world=r.obj(r.q(self.rt['handler']+0xb0))
        self.catalog=json.loads((Path(__file__).parent/'creator_catalog.txt').read_text(encoding='utf-8'))
        self.items,self.classes=native.loaded(r,self.catalog)
        self.quests={x['id']:x for x in self.catalog['quests']}
        self.last_message='';self.publish(False)

    def publish(self,ready):
        now=time.monotonic()
        if now<self.next_status:return
        self.next_status=now+1
        try:
            atomic(self.directory/'state.json',dict(schemaVersion=1,session=self.session,
              character=self.character,hero=self.hero,world=self.world,updatedAt=time.time(),
              ready=ready and self.pending is None,busy=self.pending is not None,capacity=min(self.stash_limits.values()) if self.stash_limits else CAPACITY,
              stashCapacities=self.stash_limits,
              itemCount=len(self.items),questCount=len(self.quests),message=self.last_message,storyChain=True))
        except OSError as exc:
            # UI heartbeat is advisory; failure must never terminate autosave.
            # The panel expires stale state and disables actions after 8 seconds.
            if getattr(self, 'status_error', None)!=str(exc):
                print('Creator status publication deferred: '+str(exc), flush=True)
            self.status_error=str(exc)
        else:
            self.status_error=None

    def execute(self,rt,p,ops,label):
        q=LiveQueue(self.r,self.pid,self.debugger,rt['handler'],self.run/'creator',defer_pause=True)
        prepared=q.prepare(p,ops,label)
        q.pause()
        # Any error after native entry propagates to the existing guard. It must
        # retain the last committed creator profile, not autosave a partial grant.
        if roots(self.r)!=rt:raise ValueError('Creator owner changed before native call')
        q.execute_prepared(prepared)
        return q

    def reject(self,request,message):
        atomic(receipt(self.receipts,request['id']),dict(id=request['id'],status='rejected',message=message))
        self.last_message=message;self.next_status=0

    def failed(self):
        if self.pending:
            request=self.pending['request']
            atomic(receipt(self.receipts,request['id']),dict(id=request['id'],status='failed',
                message='Operation interrupted. Check the stash after restarting before requesting again.'))
        self.pending=None;self.next_status=0;self.publish(False)

    def poll(self):
        r=self.r;rt=self.rt;castle=self.world.lower().startswith('chateau')
        # A world/hero transition may start between the worker's phase read and
        # this poll. Do not traverse changing sparse actor-component arrays on
        # every tick. Mutations still take a fresh paused snapshot below.
        try:
            same=(r.q(0x10000070008)==4 and r.q(0x10000070060)==0
                  and r.q(0x10000010020)==rt['handler']
                  and r.q(rt['handler']+0xa8)==rt['player']
                  and r.q(rt['player']+0x328)==rt['pawn'])
        except OSError:
            same=False
        if not same:
            self.publish(False);return False
        self.publish(self.prepared and castle)
        if not castle:return False
        if not self.prepared:
            p=Payload(0x100000e1000,r);ops,(expected,limits)=native.capacity_operations(r,p,rt)
            if ops:
                q=self.execute(rt,p,ops,'creator-capacity')
                if any(r.d(at)!=target for at,target in expected.items()):raise ValueError('Creator stash capacity readback failed')
                q.resume()
            self.stash_limits=limits
            self.prepared=True;self.next_status=0;return True
        if self.pending:return self.advance(rt)
        for path in sorted(self.requests.glob('*.json'))[:8]:
            if len(path.stem)!=32:continue
            try:
                if path.stat().st_size>4096:raise ValueError('Request too large')
                request=json.loads(path.read_text(encoding='utf-8'))
                if request.get('id')!=path.stem:raise ValueError('Request filename differs')
                if receipt(self.receipts,request['id']).exists():
                    try:path.unlink()
                    except OSError:pass  # Receipt prevents replay even if cleanup is locked.
                    continue
                validate(request,self.session,self.character,self.items,self.quests)
                before=preserve_unavailable(capture(r),self.load())
                chain_plan=None
                if request['kind']=='quest_chain':
                    chain_plan=story.next_quest(before['quests'])
                    if chain_plan['action']!='start':
                        message,message_ru=story.message(chain_plan,self.quests)
                        atomic(receipt(self.receipts,request['id']),dict(id=request['id'],status='complete',
                            message=message,messageRu=message_ru))
                        self.last_message=message;self.next_status=0
                        try:path.unlink()
                        except OSError:pass
                        continue
                    request=dict(request,kind='quest',quest=chain_plan['quest'],stage=0)
                if request['kind'] in ('quest','quest_finish'):
                    story.require_previous(before['quests'],request['quest'],self.quests)
                item=self.items.get(request.get('asset'))
                if item and not item['supported']:raise ValueError('This item has an unsupported save-state type')
                preflight(before['inventory'],request,item,self.stash_limits)
                if request['kind']=='quest_finish':
                    current=next((x for x in before['quests'] if x['quest']==request['quest']),None)
                    if not current or current['status'] not in (1,2):
                        raise ValueError('Select an active quest to complete')
                if request['kind']=='quest':
                    current=next((x for x in before['quests'] if x['quest']==request['quest']),None)
                    if request['quest'] not in self.classes:raise ValueError('Quest definition not loaded')
                    if current and current['status']!=1:raise ValueError('This quest is already completed. Use a fresh creator character.')
                    if current and any(x['status']==3 and x['stageIndex']>=request['stage'] for x in current['objectives']):
                        raise ValueError('An earlier stage requires a fresh creator character')
            except (ValueError,KeyError,OSError) as exc:
                # Valid filename is sufficient to return a rejected receipt; no
                # request-provided path is ever used for filesystem operations.
                try:self.reject({'id':path.stem},str(exc))
                except (ValueError,OSError):
                    return False  # No mutation; retain request until rejection is durable.
                try:path.unlink(missing_ok=True)
                except OSError:pass
                continue
            self.commit(before)
            write_profile(self.receipts/(request['id']+'.before.json'),before)
            atomic(receipt(self.receipts,request['id']),dict(id=request['id'],status='started',message='Applying'))
            path.unlink()
            self.pending=dict(request=request,before=before,deadline=time.monotonic()+25,steps=0,chain_plan=chain_plan)
            p=Payload(0x100000e1000,r)
            if request['kind'] in ('item','gold'):
                ops=native.delivery_operations(r,p,rt,request,item)
                q=self.execute(rt,p,ops,'creator-delivery')
                actual=preserve_unavailable(capture(r),before)
                verify_delivery(before['inventory'],actual['inventory'],
                    request.get('asset') if request['kind']=='item' else None,
                    request['quantity'] if request['kind']=='item' else 0,
                    request['quantity']*10000 if request['kind']=='gold' else 0)
                self.finish(actual,'Delivered to stash');q.resume()
            elif request['kind']=='quest' and not any(x['quest']==request['quest'] for x in before['quests']):
                xp=before['components']['experience']['ExperienceState']['CurrentExperience']
                q=self.execute(rt,p,native.quest_start(r,p,rt,request['quest'],self.classes[request['quest']],xp),'creator-quest-start');q.resume()
            return True
        return False

    def finish(self,actual,message):
        request=self.pending['request'];self.commit(actual)
        result=dict(id=request['id'],status='complete',message=message)
        plan=self.pending.get('chain_plan')
        if plan:
            row=next(x for x in actual['quests'] if x['quest']==plan['quest'])
            plan=dict(plan,action='hand_in' if row['status']==2 else 'continue')
            result['message'],result['messageRu']=story.message(plan,self.quests)
            message=result['message']
        atomic(receipt(self.receipts,request['id']),result)
        self.pending=None;self.last_message=message;self.next_status=0

    def advance(self,rt):
        pending=self.pending;request=pending['request'];rows=self.r.quest_rows(rt['manager'])
        row=next((x for x in rows if x['quest']==request['quest']),None)
        if pending.get('chain_plan'):
            # Start only. Never complete an objective or auto-claim a reward.
            if row and row['status'] in (1,2) and row['objectives']:
                actual=preserve_unavailable(capture(self.r),pending['before'])
                self.finish(actual,'Story quest accepted');return True
            if time.monotonic()<=pending['deadline']:return False
            if row is None:
                self.reject(request,'The native game did not accept the story quest; retry from its NPC.')
                self.pending=None;return True
            raise ValueError('Story acceptance was not confirmed; last checkpoint retained')
        if request['kind']=='quest_finish':
            if row and row['status']==3:
                actual=preserve_unavailable(capture(self.r),pending['before'])
                self.finish(actual,'Quest completed and rewards saved');return True
            if row and row['status'] in (1,2) and pending['steps']<64:
                p=Payload(0x100000e1000,self.r)
                if row['status']==2:
                    if self.complete_quest is None:raise ValueError('Quest reward service unavailable')
                    self.complete_quest(request['quest'])
                    actual=preserve_unavailable(capture(self.r),self.load())
                    self.finish(actual,'Quest completed and rewards saved');return True
                else:
                    ops=native.quest_advance(self.r,p,rt,request['quest'],len(self.quests[request['quest']]['stages']),finish=True)
                if ops:
                    pending['steps']+=1
                    q=self.execute(rt,p,ops,'creator-quest-finish');q.resume();return True
            if time.monotonic()>pending['deadline']:
                raise ValueError('Quest completion was not confirmed; checkpoint retained')
            return False
        if row and row['objectives']:
            active=[x for x in row['objectives'] if x['status'] in (1,2)]
            if active and min(x['stageIndex'] for x in active)==request['stage']:
                actual=preserve_unavailable(capture(self.r),pending['before'])
                self.finish(actual,'Quest stage selected');return True
            p=Payload(0x100000e1000,self.r)
            ops=native.quest_advance(self.r,p,rt,request['quest'],request['stage'])
            if ops and pending['steps']<32:
                pending['steps']+=1
                q=self.execute(rt,p,ops,'creator-quest-stage');q.resume();return True
        if time.monotonic()>pending['deadline']:
            actual=preserve_unavailable(capture(self.r),pending['before'])
            old=next((x for x in pending['before']['quests'] if x['quest']==request['quest']),None)
            if row==old:
                self.commit(actual)
                self.reject(request,'The native game did not accept this quest');self.pending=None;return True
            raise ValueError('Creator quest did not reach requested stage; last creator checkpoint retained')
        return False
