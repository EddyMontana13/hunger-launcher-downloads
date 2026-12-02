"""Worker-serialized prestige and owner-specific ability eligibility.

No hooks or game calls occur at import. Existing workers must opt in after a
verified restore. Live installation/restart is deliberately not performed by
the implementation task. One process may contain at most three owner bindings.
"""
import hashlib,json,struct,time,secrets
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
from local_profile import canonical,capture,preserve_unavailable,roots
from local_prestige import roster,plan,bind_roster,validate_history,seed_account,owner_stamp
from local_abilities import account_plan,restore_operations,verify
from local_balance import settings_location
from profile_payload import Payload,Names
from profile_reflection import Reflection
from native_queue import operation
import prestige_account_roster as account_roster
from local_characters import experience_refresh_operations
from network_progress_queue import ProgressQueue
from experience_coordinator import atomic

PAGE=0x10000380000
HEADER=0x0000000150525354
_services={}

def cosmetic_rewards(after,catalog):
    from local_cosmetic_progress import plan as cosmetic_plan
    result,_=cosmetic_plan(after,catalog)
    rank=after['selectedCharacter']['prestige']
    owned=result['cosmetics']['OwnedCosmetics']
    for reward in catalog['rewards']:
        if reward['kind']=='prestige' and reward['threshold']==rank and not reward['RequiredIngredients']:
            row={'CosmeticId':deepcopy(reward['CosmeticId'])}
            if row not in owned:owned.append(row)
    return result

def mailbox(ident):
    if ident not in (1,2,3):raise ValueError('Invalid prestige owner slot')
    return PAGE+0x100+(ident-1)*0x80


def pending_requests(r):
    try:
        header = r.q(PAGE)
    except OSError:
        return []  # Prestige has not been installed in this process yet.
    if header != HEADER:
        raise ValueError('Prestige mailbox address is occupied')
    requests = []
    for ident in (1, 2, 3):
        address = mailbox(ident)
        sequence = r.q(address)
        acknowledged = r.q(address + 8)
        if sequence == acknowledged:
            continue
        event = struct.unpack('<5Q', r.read(address + 16, 40))
        if sequence != acknowledged + 1 or event[0] != sequence:
            raise ValueError('Prestige event order changed')
        requests.append((ident, address, sequence, event))
    return requests

def check_code(r):
    # Exact reviewed call sites and prologues. A foreign breakpoint is rejected.
    for rva,hexbytes in ((0x552e630,'48895c241055'),(0x570d1f0,'405553574154'),
                         (0x55484fb,'498bcf'),(0x552fff8,'e8931e0800'),
                         (0x558b8ff,'488b03894868')):
        expected=bytes.fromhex(hexbytes)
        if r.read(r.base+rva,len(expected))!=expected:
            raise ValueError('Prestige native signature differs at '+hex(rva))


def service(r,pid,debugger,run):
    key=id(r)
    if key not in _services:_services[key]=PrestigeCoordinator(r,pid,debugger,run)
    return _services[key]


def native_operations(r,p,rt,before,after,pc):
    """Native success callback primitives, with an independently verified owner."""
    ps=rt['player'];xp=r.q(ps+0x4c0);mastery=r.q(ps+0x400)
    if (r.read(ps+0x170,1)!=b'\x03' or r.q(pc+0x2b8)!=ps or
        r.q(xp+0xa8)!=ps or r.q(mastery+0xa8)!=ps or r.q(rt['handler']+0xa8)!=ps):
        raise ValueError('Prestige native components have another owner')
    signature=r.read(r.base+0x5527da0,8)
    if signature not in (bytes.fromhex('40534883ec20488b'),bytes.fromhex('cc534883ec20488b')):
        raise ValueError('Native mastery reset implementation changed')
    ops=[operation(r.base+0x5527da0,mastery)]
    ability_ops,expected=restore_operations(r,rt,p,after['characterTag'],1,[],
        network_identity=after['selectedCharacter'],roster=roster(after),replace=True)
    ops.extend(ability_ops)
    field=next(x for x in p.ref.fields(r.q(xp+16),True) if x['name']=='ExperienceState')
    # RepIndex is initialized by network replication, not by solo profile identity.
    # Validate the persistent struct in every mode; validate RepIndex only online.
    if (field['offset'],field['size'],field['type'])!=(0xf0,16,'StructProperty'):
        raise ValueError('Prestige experience layout changed')
    from local_abilities import has_network_driver
    if has_network_driver(r,p.ref,rt):
        if (int.from_bytes(r.read(field['pointer']+0x40,2),'little')!=2 or
                not r.q(field['pointer']+0x38)&0x20):
            raise ValueError('Prestige experience replication layout changed')
    ops.append(operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],xp+field['offset'],
        p.property(field['pointer'],after['components']['experience']['ExperienceState']),1))
    ops.extend(experience_refresh_operations(r,rt,p))
    if rt.get('account'):
        account=rt['account'];selected=before['selectedCharacter']
        if r.q(account+0x40)!=selected['id'] or r.name(r.q(account+0x48))!=selected['archetype']:
            raise ValueError('Prestige local account selection changed')
        ops.append(operation(r.base+0x7ca20ba,account+0x50,
            p.add(struct.pack('<II',1,after['selectedCharacter']['prestige'])),8))
        ops.append(operation(r.base+0x7ca20ba,account+0x68,
            p.add(struct.pack('<I',seed_account(after))),4))
    from cosmetic_progress_coordinator import discovery_operations,array_operations
    ops.extend(discovery_operations(r,p,rt['skin'],before['cosmetics']['DiscoveredCosmetics'],
        after['cosmetics']['DiscoveredCosmetics']))
    ops.extend(array_operations(r,p,rt['skin'],'OwnedCosmetics',before['cosmetics']['OwnedCosmetics'],
        after['cosmetics']['OwnedCosmetics']))
    return ops,expected


class PrestigeCoordinator:
    def __init__(self,r,pid,debugger,run):
        self.r=r;self.pid=pid;self.debugger=debugger;self.run=Path(run)
        self.owners={};self.config_key=None;self.installed=False;self.next_refresh=0
        self.catalogs={};self.reward_cache={};self.next_id=1

    def register(self,key,resolve,snapshot,commit,*,authority,load=None,ready=lambda:True):
        if key not in self.owners:
            if len(self.owners)>=3:raise ValueError('Prestige owner limit exceeded')
            used={x['id'] for x in self.owners.values()}
            self.owners[key]=dict(id=next(x for x in (1,2,3) if x not in used),epoch=self.next_id)
            self.next_id+=1
        self.owners[key].update(resolve=resolve,snapshot=snapshot,commit=commit,authority=authority,load=load or snapshot,ready=ready)

    def unregister(self,key):
        if key in self.owners:del self.owners[key];self.config_key=None

    def queue(self,rt,phase):
        a=SimpleNamespace(r=self.r,pid=self.pid,run=self.run,phase=phase,thread=self.r.q(0x10000070020))
        return ProgressQueue(a,self.debugger,rt['handler'],self.run/'prestige')

    def refresh(self):
        if not self.owners:return
        r=self.r;now=time.monotonic()
        if now<self.next_refresh:return
        self.next_refresh=now+1
        configs=[];anchor=None;f=Reflection(r);names=Names(r);accounts=[]
        native_rosters = {}
        for key,entry in list(self.owners.items()):
            try:
                rt,pc,phase=entry['resolve']()
                world=r.q(rt['handler']+0xb0)
                if r.obj(world).casefold()!='chateau_p_wp':continue
                payload=entry['load']();rows=roster(payload)
                if 'prestigeAccount' not in payload:continue
                seed_account(payload)
                ps=rt['player'];asc=r.q(ps+0x418);xp=r.q(ps+0x4c0)
                if r.name(r.q(ps+0x4b0))!=payload['characterTag']:raise ValueError('Prestige snapshot owner changed')
                if r.d(xp+0xf8)!=payload['selectedCharacter']['level'] or r.d(xp+0xfc)!=payload['selectedCharacter']['prestige']:
                    continue # In-flight replication/save is not eligibility evidence.
                bind_roster(r,ps,payload)
                stamp=owner_stamp(r,ps)
                reward_key=canonical([world,stamp,payload['characterTag'],[(x['id'],x['prestige']) for x in rows]])
                if reward_key not in self.reward_cache:
                    pointers={};native=account_plan(r,payload['characterTag'],100,rows,_rewards=pointers)
                    self.reward_cache[reward_key]=[[names.get(x['slot']),names.get(x['owner']),x['requiredLevel'],pointers[x['reward']]] for x in native]
                rewards=self.reward_cache[reward_key]
                if any(v>0xffffffff for row in rewards for v in row[:2]):raise ValueError('Numbered ability tags are unsupported')
                account = rt.get('account')
                if account:
                    selected = payload['selectedCharacter']
                    if r.q(account+0x40)!=selected['id'] or r.name(r.q(account+0x48))!=selected['archetype']:
                        raise ValueError('Local prestige account differs from pawn')
                    accounts.append((account,selected,seed_account(payload)))
                    old_roster, wanted_roster = account_roster.desired_rows(r,account,rows,names)
                    if account in native_rosters and native_rosters[account][1] != wanted_roster:
                        raise ValueError('Local account is shared by conflicting owner rosters')
                    native_rosters[account]=(old_roster,wanted_roster,pc)
                configs.append(dict(id=entry['id'],epoch=entry['epoch'],base=r.base,ps=ps,pc=pc,asc=asc,xp=xp,handler=rt['handler'],
                    world=world,phase=phase,index=r.d(ps+12),nameLo=r.d(ps+24),nameHi=r.d(ps+28),
                    serial=stamp[3],thread=r.q(0x10000070020),hero=r.d(ps+0x4b0),authority=entry['authority'],rewards=rewards,
                    roster=[[x['id'],names.get(x['archetype']),x['level'],x['prestige']] for x in rows]))
                entry.update(rt=rt,pc=pc,phase=phase)
                anchor=anchor or (rt,phase)
            except (OSError,ValueError,KeyError,StopIteration):
                continue # Retiring world/connection; old native scope checks also reject it.
        new_key=canonical(configs)
        if not anchor:return
        try:
            account_pending=[(a,s,b) for a,s,b in accounts if (r.d(a+0x50),r.d(a+0x54),r.d(a+0x68))!=(s['level'],s['prestige'],b)]
        except OSError:return  # Owner retired after the read-only roster sample.
        roster_pending={a:v for a,v in native_rosters.items() if v[0]!=v[1]}
        if new_key==self.config_key and not account_pending and not roster_pending:return
        if not self.installed:check_code(r)
        q=self.queue(*anchor);q.pause()
        try:
            # Revalidate all owners at the stable boundary, not just the queue anchor.
            for x in configs:
                entry=next(e for e in self.owners.values() if e['id']==x['id'])
                rt,pc,phase=entry['resolve']()
                if (rt,pc,phase)!=(entry['rt'],x['pc'],x['phase']):raise ValueError('Prestige owner changed during installation')
            for account,selected,_ in accounts:
                if r.q(account+0x40)!=selected['id'] or r.name(r.q(account+0x48))!=selected['archetype']:
                    raise ValueError('Local account owner changed before roster refresh')
            if account_pending:
                p=Payload(q.data,r);ops=[]
                for account,selected,balance in account_pending:
                    if r.q(account+0x40)!=selected['id'] or r.name(r.q(account+0x48))!=selected['archetype']:
                        raise ValueError('Local account changed before currency refresh')
                    ops.extend([operation(r.base+0x7ca20ba,account+0x50,p.add(struct.pack('<II',selected['level'],selected['prestige'])),8),
                                operation(r.base+0x7ca20ba,account+0x68,p.add(struct.pack('<I',balance)),4)])
                q.execute(p,ops)
                if any((r.d(a+0x50),r.d(a+0x54),r.d(a+0x68))!=(s['level'],s['prestige'],b) for a,s,b in account_pending):
                    raise RuntimeError('Local prestige account readback differs')
            if roster_pending:
                p=Payload(q.data,r);ops=[]
                for account,(old,wanted,pc) in roster_pending.items():
                    if account_roster.read_rows(r,account)!=old:
                        raise ValueError('Local account roster changed before copy')
                    ops.append(account_roster.copy_operation(r,p,pc,account,wanted))
                q.execute(p,ops)
                if any(account_roster.read_rows(r,a)!=v[1] for a,v in roster_pending.items()):
                    raise RuntimeError('Local account roster readback differs')
            # Per-world policy for solo, host and guest. Runs only at this
            # existing paused installation boundary, never on each frame.
            from prestige_limit import install as install_prestige_limit
            install_prestige_limit(q,r,[entry['rt'] for entry in self.owners.values()
                if any(x['id']==entry['id'] for x in configs)])
            # Optional exploration access for this installation, both directions.
            if Path(__file__).with_name('gallery_access.py').is_file():
                from gallery_access import install as install_gallery_access
                install_gallery_access(q,r)
            prefix=''
            if not self.installed:
                try:header=r.q(PAGE)
                except OSError:header=None
                if header not in (None,HEADER):raise ValueError('Prestige mailbox address is occupied')
                if header is None:prefix=f'.dvalloc /b 0x{PAGE:x} 0x1000\neq 0x{PAGE:x} 0x{HEADER:x} 0 0\n'
                from native_script_assets import materialize
                path=materialize(self.run,'prestige_runtime')
                from debugger_input import file_argument
                from portable_paths import DEBUGGER
                provider=DEBUGGER.parent/'JsProvider.dll'
                if provider.is_file():prefix+='.load '+file_argument(provider)+'\n'
                else:prefix+='.load jsprovider\n'
                prefix+='.scriptload '+file_argument(path)+'\n'
            prefix+='dx @$scripts.prestige_runtime.Contents.prestigeReset()\n'
            for x in configs:
                text=json.dumps(json.dumps(x,separators=(',',':')))
                line='dx @$scripts.prestige_runtime.Contents.prestigeConfigure('+text+')\n'
                if len(line)>3900:raise ValueError('Prestige native configuration exceeds CDB command limit')
                prefix+=line
            prefix+=('bu280 Hunger_Win64_Shipping+0x552e630 "dx @$scripts.prestige_runtime.Contents.prestigeHook(0); g"\n'
                     'bu281 Hunger_Win64_Shipping+0x570d1f0 "dx @$scripts.prestige_runtime.Contents.prestigeHook(1); g"\n'
                     'bu282 Hunger_Win64_Shipping+0x55484fb "dx @$scripts.prestige_runtime.Contents.prestigeHook(2); g"\n')
            # Native GetUserCharacter now reads the owned account array.
            # No debugger stop for each hero/slot when the menu rebuilds.
            prefix+='bd 283\n'
            nonce=secrets.randbelow(0x7ffffffe)+1
            prefix+=f'eq 0x{PAGE+0x18:x} 0\n'
            prefix+=f'dx @$scripts.prestige_runtime.Contents.prestigeConfirm({nonce})\n'
            q.confirm_script('prestige-install',prefix)
            if r.q(PAGE+0x18)!=nonce:
                raise RuntimeError('Prestige JavaScript provider did not confirm installation')
            self.installed=True;self.config_key=new_key
        finally:q.resume()

    def poll(self):
        self.refresh()
        if not self.installed:return
        r = self.r
        for ident, at, sequence, event in pending_requests(r):
            _, epoch, pc, ps, prestige = event
            entry = next((x for x in self.owners.values() if x['id'] == ident and x['epoch'] == epoch), None)
            if entry is None:
                return self.retire_event(at, sequence)
            try:
                rt, current_pc, phase = entry['resolve']()
            except (OSError, ValueError, KeyError, StopIteration):
                return self.retire_event(at, sequence)
            if not entry['authority'] or pc != current_pc or ps != rt['player']:
                return self.retire_event(at, sequence)
            try:
                if entry['ready']():break
            except OSError:return  # No pause, mutation or acknowledgement yet.
        else:
            return
        # Catalog enumeration happens while the game runs, never during pause.
        from local_cosmetic_progress import native_catalog
        hero=entry['load']()['characterTag']
        if hero not in self.catalogs:
            try:self.catalogs[hero]=native_catalog(r,hero=hero)
            except OSError:return  # No native dispatch or receipt yet; retry later.
        q=self.queue(rt,phase);q.pause();changed=False
        try:
            if entry['resolve']()!=(rt,pc,phase):raise ValueError('Prestige owner changed before dispatch')
            if not entry['ready']():return
            before=entry['snapshot']();world=r.obj(r.q(rt['handler']+0xb0))
            request_id=hashlib.sha256((str(self.run)+':'+str(epoch)+':'+str(sequence)).encode()).hexdigest()
            _,_,settings=settings_location(r,rt)
            try:after,changed=plan(before,settings,request_id,prestige,world=world)
            except ValueError:
                after=before;changed=False
            succeeded=changed or any(x['requestId']==request_id for x in validate_history(before))
            if changed:
                after=cosmetic_rewards(after,self.catalogs[hero])
                receipt=self.run/'prestige'/(request_id+'.json')
                # Full preimage durable before any reset. A crash before commit
                # restores the preimage, never an incomplete level/mastery reset.
                entry['commit'](before)
                atomic(receipt,dict(state='prepared',before=before,after=after))
                p=Payload(q.data,r);ops,expected=native_operations(r,p,rt,before,after,pc)
                q.execute(p,ops)
                actual=entry['snapshot']()
                for key in ('abilityRoster','prestigeHistory','prestigeAccount'):actual[key]=deepcopy(after[key])
                if actual!=after:raise RuntimeError('Prestige native readback differs; prepared preimage retained')
                verify(r,rt,expected)
                if rt.get('account') and r.d(rt['account']+0x68)!=seed_account(after):
                    raise RuntimeError('Prestige currency readback differs')
                entry['commit'](after)
                atomic(receipt,dict(state='committed',afterSha256=hashlib.sha256(canonical(after)).hexdigest()))
                bind_roster(r,ps,after);self.config_key=None;self.next_refresh=0
            # Native RPC targets this PC, including a remote guest. Never invoke
            # the host's local UI implementation on behalf of another owner.
            p=Payload(q.data,r)
            q.execute(p,[operation(r.base+0x5475d00,pc,int(succeeded))])
            q.confirm_script('prestige-ack',f'eq 0x{at+8:x} 0x{sequence:x}\n')
            return 'committed' if changed else 'rejected'
        finally:q.resume()

    def retire_event(self,at,sequence):
        # Never operate on a stale PC. A remaining live owner supplies the queue
        # boundary; no native gameplay call is needed to discard the old event.
        for entry in list(self.owners.values()):
            try:rt,pc,phase=entry['resolve']()
            except (OSError,ValueError,KeyError,StopIteration):continue
            q=self.queue(rt,phase);q.pause()
            try:q.confirm_script('prestige-retired',f'eq 0x{at+8:x} 0x{sequence:x}\n')
            finally:q.resume()
            return 'retired'


def register_local(r,pid,debugger,run,load,save):
    coordinator=service(r,pid,debugger,run)
    def resolve():
        rt=roots(r);pc=r.q(0x10000070088)
        if r.q(pc+0x2b8)!=rt['player']:raise ValueError('Local prestige controller changed')
        return rt,pc,4
    def snapshot():return preserve_unavailable(capture(r),load())
    def ready():
        from local_experience import counter_snapshot
        rt,_,_=resolve()
        return counter_snapshot(r,rt)['unappliedTotal']==0
    coordinator.register('local',resolve,snapshot,save,authority=True,load=load,ready=ready)
    return coordinator


def register_guest(progress,context,ticket,debugger):
    a=progress.a;r=a.r;binding,_=progress.bound[ticket];ps=progress.players[ticket]
    coordinator=service(r,a.pid,debugger,a.run)
    for key in list(coordinator.owners):
        if key!='local' and (key not in progress.bound or key in progress.retired):coordinator.unregister(key)
    def resolve():
        current=a.world()
        if current is None:raise ValueError('Prestige guest world is not ready')
        rt,identity=progress.identity(current,ps,progress.logins[ps])
        if ticket in progress.retired or identity!=binding:raise ValueError('Retired prestige guest')
        return rt,int(progress.logins[ps]['pc'],16),4
    def ready():
        from network_experience_observer import counter_snapshot
        for index,b in enumerate(progress.runtime.bindings):
            if b['epoch']==ticket:
                return counter_snapshot(r,b['rt'],index=index,binding=b)['unappliedTotal']==0
        return False
    coordinator.register(ticket,resolve,lambda:progress.snapshot_owner(a.world(),ticket),
        lambda payload:progress.commit_owner(ticket,payload),authority=True,load=lambda:progress.bound[ticket][1],ready=ready)


def register_client(progress,context,rt,authoritative,debugger):
    a=progress.a;r=a.r;coordinator=service(r,a.pid,debugger,a.run)
    from network_profile_native import owner_roots
    ps=rt['player'];pc=context[1]
    def resolve():
        current=a.world()
        if current is None:raise ValueError('Prestige client world is not ready')
        actual=owner_roots(a,current,ps)
        if current[1]!=pc:raise ValueError('Client prestige controller changed')
        gi=r.q(current[0]+0x228)
        backends={r.obj(r.q(p)):r.q(p+8) for p in a.f.sparse(gi+0x108,24)}
        account=r.q(backends['TutorialBackendSubsystem']+0x410)
        selected=authoritative['selectedCharacter']
        if r.q(account+0x40)!=selected['id'] or r.name(r.q(account+0x48))!=selected['archetype']:
            raise ValueError('Client account differs from authenticated owner profile')
        actual['account']=account
        return actual,pc,8
    coordinator.register('local',resolve,lambda:deepcopy(authoritative),None,authority=False)
    coordinator.refresh()
