"""Durable native XP batches routed through RaidCoordinator.save.

Game calls are performed only by the root worker at its normal queue boundary.
Captured native flushes are acknowledged only after the full profile or raid
working snapshot is durable. Prepared receipts retain the intended earned XP
for recovery after native reload; they never convert raid loot into castle loot.
"""
from copy import deepcopy
import hashlib,json,os,time,uuid
from pathlib import Path
from local_profile import capture,canonical,roots,read_profile,preserve_unavailable
from character_store import identity,validate_identity
from live_native_queue import LiveQueue
from profile_payload import Payload
import local_balance
import local_experience as events

def digest(payload):return hashlib.sha256(canonical(payload)).hexdigest()

def atomic(path,body):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp');raw=canonical(body)
    with tmp.open('wb') as stream:
        stream.write(raw);stream.flush();os.fsync(stream.fileno())
    os.replace(tmp,path)

class ExperienceCoordinator:
    def __init__(self,slot_path,selected,raid,run):
        self.path=Path(slot_path);self.selected=identity(selected)
        self.raid=raid;self.run=Path(run)
        from cosmetic_progress_coordinator import CosmeticProgress
        self.cosmetics=CosmeticProgress(run)
        self.epoch=uuid.uuid4().hex
        self.receipts=self.path.parent/'experience-receipts'

    def scope(self,world):
        if not world.replace('_','').isalnum():raise ValueError('Invalid local world name')
        body=self.raid.body()
        raid_id=body['id'] if body and body['state']=='active' and not world.lower().startswith('chateau') else None
        return {'world':world.lower(),'raidId':raid_id,'selectedCharacter':self.selected}

    def receipt_path(self,scope):
        key=hashlib.sha256(canonical(scope)).hexdigest()[:24]
        return self.receipts/(key+'.json')

    def durable(self,world):
        body=self.raid.body()
        if body and body['state']=='active' and not world.lower().startswith('chateau'):
            return body['working']
        return read_profile(self.path)['payload']

    def save(self,payload,world):
        self.raid.save(payload,world)
        actual=self.durable(world)
        expected=preserve_unavailable(payload,actual)
        if digest(actual)!=digest(expected):raise ValueError('XP durable save did not verify')

    def recover_source(self,document,world):
        """Call after raid.source_for_world, before normalizing/restoring source.

        Recovery applies only to the same castle or same active raid journal.
        Interrupted raids retain their separate receipt and are not awarded to
        the castle baseline or a new raid. No runtime pointers enter the save.
        """
        scope=self.scope(world);path=self.receipt_path(scope)
        if not path.exists():return document
        receipt=json.loads(path.read_text(encoding='utf8'))
        if receipt['scope']!=scope:raise ValueError('XP receipt scope mismatch')
        if receipt['state']=='complete':return document
        before_hash=receipt['beforeHash'];after=receipt['intendedAfter']
        validate_identity(after,self.selected)
        current=digest(document['payload'])
        if current not in (before_hash,digest(after)):
            raise ValueError('XP recovery source differs from both transaction states')
        self.save(after,world)
        receipt['state']='complete';receipt['recovered']=True
        atomic(path,receipt)
        return dict(document,payload=deepcopy(after),payloadSha256=digest(after))

    def poll(self,r,pid,debugger,*,already_paused=False,resume=True):
        batch=events.pending(r)
        if batch is None:return None
        try:
            rt=roots(r);experience=r.q(rt['player']+0x4c8)
            world=r.obj(r.q(rt['handler']+0xb0))
        except OSError:
            if already_paused:raise
            return None  # Read-only live preflight; leave XP unacknowledged.
        if batch['component']!=experience:raise ValueError('Captured XP belongs to another character instance')
        scope=self.scope(world)
        path=self.receipt_path(scope)
        q=LiveQueue(r,pid,debugger,rt['handler'],self.run/'experience',already_paused=already_paused)
        if roots(r)!=rt:
            if resume:q.resume()
            return None  # Nothing executed/committed/acknowledged yet.
        self.cosmetics.catalog(r,self.selected['archetype'])
        before=preserve_unavailable(capture(r),self.durable(world));validate_identity(before,self.selected)
        if path.exists():
            old=json.loads(path.read_text(encoding='utf8'))
            if old['state']!='complete':raise ValueError('Unresolved XP transaction requires verified native reload')
            if (old.get('epoch')==self.epoch and old.get('pid')==pid
                    and old.get('component')==experience):
                until=old['capturedUntil']
                if batch['acknowledged']<until<=batch['captured']:
                    q.script('experience-recovered-ack.txt',events.acknowledge_commands(until))
                    if resume:q.resume()
                    return 'acknowledged_previous_commit'
        # Persist an exact pre-transaction snapshot; raid.save keeps raid loot in
        # the working journal, never the main character save.
        self.save(before,world)
        p=Payload(q.data,r);ops,report=local_balance.gain_operations(r,p,rt,batch['amount'])
        intended=deepcopy(before)
        intended['components']['experience']['ExperienceState']=report['after']
        intended['selectedCharacter']['level']=report['after']['CurrentLevel']
        intended['selectedCharacter']['prestige']=report['after']['PrestigeLevel']
        from local_prestige import update_current
        update_current(intended)
        if report.get('abilities'):intended['abilities']=report['abilities']['expectedSlots']
        intended,report['cosmeticRecipes']=self.cosmetics.normalize(r,intended)
        from cosmetic_progress_coordinator import discovery_operations
        ops.extend(discovery_operations(r,p,rt['skin'],before['cosmetics']['DiscoveredCosmetics'],
                                        intended['cosmetics']['DiscoveredCosmetics']))
        receipt={'schemaVersion':1,'scope':scope,'pid':pid,'component':experience,'epoch':self.epoch,
                 'state':'prepared','capturedUntil':batch['captured'],'amount':batch['amount'],
                 'beforeHash':digest(before),'intendedAfter':intended,'report':report}
        atomic(path,receipt)
        q.execute(p,ops,'experience-award')
        after=preserve_unavailable(capture(r),before)
        if after['components']['experience']['ExperienceState']!=report['after']:
            raise ValueError('Native XP batch readback differs from its receipt')
        if after['cosmetics']!=intended['cosmetics']:
            raise ValueError('Earned cosmetic readback differs from XP receipt')
        if report.get('abilities'):
            from local_abilities import verify
            verify(r,rt,report['abilities'])
        receipt['state']='applied';receipt['intendedAfter']=after;atomic(path,receipt)
        self.save(after,world)
        receipt['state']='complete';atomic(path,receipt)
        q.script('experience-ack.txt',events.acknowledge_commands(batch['captured']))
        deadline=time.monotonic()+5.0
        while time.monotonic()<deadline:
            if r.q(events.PAGE+0x10)==batch['captured']:break
            time.sleep(.01)
        else:raise RuntimeError('XP receipt acknowledgement was not accepted')
        if resume:q.resume()
        return 'committed'

    def transform_outcome(self,r,payload,*,include_native_pending=False,outcome=None):
        """Pure semantic finalization at paused death/extraction, before teardown.

        No LiveQueue and no native calls. The caller settles the transformed
        payload durably, then sends report.ackCommands before castle return.
        """
        batch=events.pending(r)
        if batch is None and not include_native_pending and outcome is None:return payload,None
        # Death may have already unpossessed the pawn. XP belongs to PlayerState
        # and needs no inventory/actor component enumeration at this stage.
        handler=r.q(0x10000010020)
        rt={'handler':handler,'player':r.q(handler+0xa8)}
        component=r.q(rt['player']+0x4c8)
        if batch is not None and batch['component']!=component:raise ValueError('Outcome XP belongs to another player')
        amount=batch['amount'] if batch is not None else 0
        if include_native_pending:amount+=r.d(component+0x238)
        extraction_bonus=0
        recorded=[]
        if outcome is not None:
            recorded=events.recorded_events(r,component)
            if outcome=='extracted':
                native_success=sum(row['amount'] for row in recorded if row['tag']=='Experience.Event.SuccessfulExtraction')
                extraction_bonus=max(0,local_balance.event_amounts()['Experience.Event.SuccessfulExtraction']-native_success)
                amount+=extraction_bonus
        if amount==0:return payload,None
        validate_identity(payload,self.selected)
        _,_,settings=local_balance.settings_location(r,rt)
        result=deepcopy(payload)
        report=local_balance.apply_gain_payload(result,settings,amount)
        if report['levelsGained']:
            from local_abilities import account_plan,desired_slots
            from local_prestige import roster
            hero=result['characterTag'];rows=roster(result)
            plan=account_plan(r,hero,report['after']['CurrentLevel'],rows)
            slots=deepcopy(result.get('abilities',[]))
            occupied={row['AbilitySlotType']['TagName'] for row in slots}
            for reward in plan:
                if (reward['owner']==hero and report['before']['CurrentLevel']<reward['requiredLevel']<=report['after']['CurrentLevel']
                        and reward['automatic'] and reward['slot'] not in occupied):
                    slots.append({'AbilitySlotType':{'TagName':reward['slot']},'AbilityOwner':{'TagName':hero}})
            result['abilities']=desired_slots(plan,hero,slots,roster=rows)
        result,report['cosmeticRecipes']=self.cosmetics.normalize(r,result)
        report['extractionBonus']=extraction_bonus
        report['recordedEvents']=recorded
        report['capturedUntil']=batch['captured'] if batch is not None else 0
        report['ackCommands']=events.acknowledge_commands(batch['captured']) if batch is not None else ''
        return result,report
