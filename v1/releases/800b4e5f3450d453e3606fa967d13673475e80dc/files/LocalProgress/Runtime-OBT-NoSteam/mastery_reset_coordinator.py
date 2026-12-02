"""Serialize solo talent resets with the existing character worker.

No game API runs on import. Install only after the normal verified restore.
A prepared durable preimage precedes any mutation; mismatched readback raises
and leaves the preimage for the existing worker guard, never saves partial work.
"""
import hashlib
import json
import math
import secrets
import struct
import time
from pathlib import Path
from mastery_reset import PAGE,MAGIC,HOOK,BP,SETTINGS,PRICE,COMPLETE,plan,read_request,check_native,success_operation,verify_readback


def stamp(r,obj):
    index=r.d(obj+12)
    if index>=r.d(r.base+0xa4b8e44):raise ValueError('Retired mastery reset object')
    entry=r.q(r.q(r.base+0xa4b8e30)+8*(index//65536))+24*(index%65536)
    if r.q(entry)!=obj or r.d(entry+8)&0x10200000:raise ValueError('Retired mastery reset object')
    return [obj,index,r.d(entry+16)]


def binding(service):
    from profile_reflection import Reflection
    entry=service.owners.get('local')
    if not entry or not entry['authority']:return None
    r=service.r;rt,pc,phase=entry['resolve']()
    world=r.q(rt['handler']+0xb0)
    if phase!=4 or r.obj(world).casefold()!='chateau_p_wp':return None
    f=Reflection(r)
    driver=next(x for x in f.fields(r.q(world+16),True) if x['name']=='NetDriver')
    if (driver['type'],driver['size'])!=('ObjectProperty',8):raise ValueError('Unexpected NetDriver layout')
    driver=world+driver['offset']
    if r.q(driver):return None  # This patch is deliberately scoped to solo.
    ps=rt['player'];pawn=rt['pawn'];mastery=r.q(ps+0x400);stash=rt['stash']
    if (r.obj(r.q(mastery+16))!='MasteryTreeComponent' or r.q(mastery+0xa8)!=ps or
        r.q(mastery+0xb0) not in (0,world) or r.q(pc+0x2b8)!=ps or r.q(ps+0x328)!=pawn or
        r.q(ps+0x4e0)!=rt['handler'] or r.q(rt['handler']+0xa8)!=ps or
        r.q(pawn+0xbd8)!=stash or r.q(stash+0xa8)!=pawn or
        r.read(ps+0x170,1)!=b'\x03' or r.read(pawn+0x170,1)!=b'\x03'):
        raise ValueError('Mastery reset ownership differs')
    # Native per-tree Clear uses these providers; never clear detached trees.
    for off in (0xe8,0x230,0x378,0x4c0,0x608):
        if r.q(mastery+off+0x130)!=mastery or r.q(mastery+off+0x140)!=ps+0x368:
            raise ValueError('Mastery tree is not bound to the current character')
    thread=r.q(0x10000070020)
    if not thread:raise ValueError('No verified mastery game thread')
    config=dict(base=r.base,thread=thread,ps=ps,pawn=pawn,mastery=mastery,stash=stash,
                handler=rt['handler'],world=world,pc=pc,driver=driver,
                stamps=[stamp(r,x) for x in (ps,pawn,mastery,stash,rt['handler'],pc,world)])
    return entry,rt,pc,phase,config


def native_price(q,r,count):
    from profile_payload import Payload
    from native_queue import operation
    if type(count) is not int or not 0<=count<=100000:
        raise ValueError('Reset counter exceeds bounded native price evaluation')
    p=Payload(q.data,r);out=p.add(bytes(8))
    q.execute(p,[operation(r.base+SETTINGS,result=out)])
    cls=r.q(out);cdo=r.q(cls+0x110)
    if r.obj(cls)!='MasterySettings' or not cdo or r.q(cdo+16)!=cls:
        raise ValueError('Native mastery price settings are unavailable')
    free,base,factor,cap=struct.unpack('<iifi',r.read(cdo+0x38,16))
    if not (0<=free<=100000 and 0<=base<=cap<=100000000 and math.isfinite(factor) and factor>=0):
        raise ValueError('Native mastery price settings are invalid')
    p=Payload(q.data,r);out=p.add(bytes(8))
    q.execute(p,[operation(r.base+PRICE,cdo,count,result=out)])
    price=struct.unpack('<i',r.read(out,4))[0]
    if not 0<=price<=cap:raise ValueError('Native mastery reset price is invalid')
    return price


def native_points(q,r,mastery):
    from profile_payload import Payload
    from native_queue import operation
    interface=mastery+0xc0
    if r.q(interface)!=r.base+0x8f0b448:
        raise ValueError('Mastery points provider differs')
    p=Payload(q.data,r);outputs=[p.add(bytes(8)) for _ in range(3)]
    q.execute(p,[operation(r.base+fn,interface,result=out)
                 for fn,out in zip((0x5535ae0,0x5535530,0x5530500),outputs)])
    total,spent,available=[struct.unpack('<i',r.read(out,4))[0] for out in outputs]
    if min(total,spent,available)<0 or available!=max(total-spent,0):
        raise ValueError('Native mastery points accounting differs')
    return total,spent,available


def verify_refund(before,after):
    if after!=(before[0],0,before[0]):
        raise RuntimeError('Native mastery points were not refunded; pre-reset save retained')


class MasteryResetCoordinator:
    def __init__(self,service):
        self.service=service;self.installed=False;self.key=None;self.epoch=0;self.next_refresh=0

    def note(self,event,**details):
        from experience_coordinator import atomic
        try:atomic(Path(self.service.run)/'mastery-reset-status.json',dict(event=event,**details))
        except OSError:pass  # Status only, not the reset's durable receipt.

    def refresh(self):
        from local_profile import canonical
        now=time.monotonic()
        if now<self.next_refresh:return
        self.next_refresh=now+1
        try:bound=binding(self.service)
        except (OSError,ValueError,KeyError,StopIteration):return
        if bound is None:return
        entry,rt,pc,phase,cfg=bound
        key=canonical(cfg)
        if self.installed and key==self.key:return
        r=self.service.r
        check_native(r,self.installed)
        q=self.service.queue(rt,phase);q.pause()
        try:
            if binding(self.service)!=bound:return
            if not self.installed:
                try:header=r.q(PAGE)
                except OSError:header=None
                if header not in (None,MAGIC):raise ValueError('Mastery mailbox address is occupied')
                prefix='' if header==MAGIC else f'.dvalloc /b 0x{PAGE:x} 0x1000\neq 0x{PAGE:x} 0x{MAGIC:x} 0 0\n'
                from native_script_assets import materialize
                path=materialize(self.service.run,'mastery_reset_runtime')
                from debugger_input import file_argument
                from portable_paths import DEBUGGER
                provider=DEBUGGER.parent/'JsProvider.dll'
                prefix+=('.load '+file_argument(provider)+'\n' if provider.is_file() else '.load jsprovider\n')
                prefix+='.scriptload '+file_argument(path)+'\n' 
            else:prefix=''
            previous_epoch=r.q(PAGE+64) if self.installed or header==MAGIC else 0
            if previous_epoch>=0x1ffffffffffffe:raise ValueError('Mastery reset epoch exhausted')
            self.epoch=previous_epoch+1
            prefix+=f'eq 0x{PAGE+64:x} 0x{self.epoch:x}\n'
            cfg=dict(cfg,epoch=self.epoch)
            prefix+='dx @$scripts.mastery_reset_runtime.Contents.masteryResetConfigure('+json.dumps(json.dumps(cfg,separators=(',',':')))+')\n'
            nonce=secrets.randbelow(0x7ffffffe)+1
            prefix+=f'eq 0x{PAGE+72:x} 0\n'
            prefix+=f'dx @$scripts.mastery_reset_runtime.Contents.masteryResetConfirm({nonce},{self.epoch})\n'
            q.confirm_script('mastery-reset-load',prefix)
            if r.q(PAGE+72)!=nonce:
                self.note('installation-failed',reason='JavaScript provider/configuration did not acknowledge')
                raise RuntimeError('Mastery reset JavaScript installation was not confirmed')
            # A CDB command ACK alone is not evidence that JavaScript loaded.
            # Arm the actual request hook only after its own fresh nonce.
            q.confirm_script('mastery-reset-arm',f'bu{BP} Hunger_Win64_Shipping+0x{HOOK:x} "dx @$scripts.mastery_reset_runtime.Contents.masteryResetHook(); g"\n')
            self.key=key;self.installed=True
            self.note('installed',epoch=self.epoch)
        finally:q.resume()

    def poll(self):
        self.refresh()
        if not self.installed:return
        r=self.service.r;event=read_request(r)
        if event is None:return
        seq,epoch,ps,mastery,count=event
        try:bound=binding(self.service)
        except (OSError,ValueError,KeyError,StopIteration):return
        if bound is None:return  # Do not bind a retiring world to a new pawn.
        entry,rt,pc,phase,cfg=bound
        try:
            if not entry['ready']():return
        except OSError:return  # Read-only readiness can race a world transition.
        q=self.service.queue(rt,phase);q.pause()
        try:
            if binding(self.service)!=bound or read_request(r)!=event:
                raise ValueError('Mastery request changed at pause boundary')
            if not entry['ready']():return
            if epoch!=self.epoch or (ps,mastery)!=(rt['player'],cfg['mastery']):
                q.confirm_script('mastery-reset-retired',f'eq 0x{PAGE+16:x} 0x{seq:x}\n')
                return 'retired'
            return self.transact(q,bound,event)
        finally:q.resume()

    def transact(self,q,bound,event):
        from local_profile import canonical
        from profile_payload import Payload
        from native_queue import operation
        from experience_coordinator import atomic
        entry,rt,pc,phase,cfg=bound
        r=self.service.r;seq,epoch,ps,mastery,count=event
        price=native_price(q,r,count)
        # Price calls may advance to a game tick; validate identity again before
        # the authoritative snapshot and before executing any mutation.
        if binding(self.service)!=bound:raise ValueError('Mastery owner changed during price query')
        points_before=native_points(q,r,mastery)
        before=entry['snapshot']()
        after,result=plan(before,price,count,world=r.obj(cfg['world']))
        if after is None:
            p=Payload(q.data,r)
            q.execute(p,[operation(r.base+COMPLETE,mastery,0)])
        else:
            # Verify native account/control and exact code immediately before use.
            check_native(r,True)
            request=hashlib.sha256((str(self.service.run)+':mastery:'+str(epoch)+':'+str(seq)).encode()).hexdigest()
            receipt=Path(self.service.run)/'mastery-reset'/(request+'.json')
            receipt.parent.mkdir(parents=True,exist_ok=True)
            entry['commit'](before)
            prepared=dict(state='prepared',beforeSha256=hashlib.sha256(canonical(before)).hexdigest(),
                          expectedSha256=hashlib.sha256(canonical(after)).hexdigest(),price=price)
            atomic(receipt,prepared)
            p=Payload(q.data,r)
            q.execute(p,[success_operation(r,p,mastery,price)])
            if binding(self.service)!=bound:raise RuntimeError('Mastery owner changed during reset; preimage retained')
            points_after=native_points(q,r,mastery)
            verify_refund(points_before,points_after)
            actual=entry['snapshot']()
            pending=r.read(mastery+0x7c8,1)[0]
            try:
                relocation=verify_readback(before,after,actual)
                if pending:raise ValueError('Native reset completion is still pending')
            except ValueError as error:
                atomic(receipt,dict(prepared,rejected=str(error),pendingFlag=pending,
                    changedSections=[k for k in sorted(set(actual)|set(after)) if actual.get(k)!=after.get(k)],
                    actualSha256=hashlib.sha256(canonical(actual)).hexdigest()))
                raise RuntimeError('Mastery reset readback differs; pre-reset save retained: '+str(error)) from error
            entry['commit'](actual)
            atomic(receipt,dict(state='committed',afterSha256=hashlib.sha256(canonical(actual)).hexdigest(),price=price,pointsBefore=points_before,pointsAfter=points_after,equipmentMove=relocation))
        q.confirm_script('mastery-reset-ack',f'eq 0x{PAGE+16:x} 0x{seq:x}\n')
        self.note(result,sequence=seq,price=price,resetCount=count)
        return result


class WithMasteryReset:
    """Keep the prior prestige service intact, including its installed fixes."""
    def __init__(self,service):
        self.service=service;self.mastery=MasteryResetCoordinator(service)
    def __getattr__(self,name):return getattr(self.service,name)
    def poll(self):
        result=self.mastery.poll()
        return result or self.service.poll()
