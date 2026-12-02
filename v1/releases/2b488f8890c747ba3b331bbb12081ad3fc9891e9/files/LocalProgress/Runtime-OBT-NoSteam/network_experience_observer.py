"""Native XP flush capture for bound authority guests, alongside solo BP122.

Install only on the server while paused. This replaces BP122 at the SAME site;
adding a second breakpoint at that address is not safe. The host's existing
observer counters remain intact. Bindings are process-local and must be removed
on world/connection retirement; owner_key/epoch are kept by the root dispatcher.
"""
import struct
from native_queue import CONTROL
from local_experience import PAGE as SOLO_PAGE,FLUSH_RETURN
from network_abilities import validate_owner

PAGE=0x10000260000
MAGIC=0x4e455458504f4253
SLOT=0x100
STRIDE=0x40
LIMIT=8


def counter_snapshot(r,rt,*,index,binding):
    """Conserved native/flush totals for quest duplicate-award detection."""
    at=PAGE+SLOT+index*STRIDE
    # pending() validates the binding even when its amount is zero.
    pending(r,index,binding)
    component=r.q(rt['player']+0x4c0)
    if rt['player']!=binding['rt']['player']:raise ValueError('XP counter owner differs')
    captured,ack=struct.unpack('<QQ',r.read(at+0x18,16))
    native_pending,total=struct.unpack('<II',r.read(component+0x238,8))
    return dict(nativePending=native_pending,nativeRunTotal=total,
        flushedCaptured=captured,flushedAcknowledged=ack,
        unappliedTotal=native_pending+captured-ack)


def pending(r,index,binding):
    if not 0<=index<LIMIT:raise ValueError('XP observer index out of range')
    if r.q(PAGE)!=MAGIC:raise ValueError('Guest XP observer absent')
    at=PAGE+SLOT+index*STRIDE
    ps,component,handler,captured,ack,count,world,generation=struct.unpack('<8Q',r.read(at,STRIDE))
    rt=binding['rt']
    if (ps,component,handler,generation)!=(rt['player'],r.q(rt['player']+0x4c0),rt['handler'],binding['generation']):
        raise ValueError('XP capture belongs to a retired or different connection')
    if r.q(handler+0xb0)!=world:raise ValueError('XP capture belongs to another world')
    if ack>captured or captured-ack>0xffffffff:raise ValueError('Invalid authority XP counters')
    if ack==captured:return None
    return dict(ownerKey=binding['ownerKey'],epoch=binding['epoch'],component=component,
        captured=captured,acknowledged=ack,amount=captured-ack,events=count,index=index)


def acknowledge_commands(index,batch):
    if index!=batch['index'] or not 0<=index<LIMIT:raise ValueError('Wrong XP acknowledgement slot')
    until=batch['captured']
    if type(until) is not int or not 0<=until<=0xffffffffffffffff:raise ValueError('Bad XP acknowledgement')
    return f'eq 0x{PAGE+SLOT+index*STRIDE+0x20:x} 0x{until:x}\n'


def retire_commands(r,index,binding,persist_evidence):
    """Archive captured-but-unapplied XP, then make an old slot inert.

    Caller has confirmed disconnect/world retirement and holds the process
    paused. This reads ONLY our mailbox, never retired game objects. Callback
    must atomically persist and return the exact evidence. This does not award
    XP, acknowledge an award, or mutate any character profile; recovery needs
    the root's owner-bound last full snapshot and an explicit verified restore.
    """
    if not 0<=index<LIMIT or r.q(PAGE)!=MAGIC:raise ValueError('Unknown XP retirement slot')
    at=PAGE+SLOT+index*STRIDE
    ps,component,handler,captured,ack,count,world,generation=struct.unpack('<8Q',r.read(at,STRIDE))
    rt=binding['rt']
    if (ps,handler,generation)!=(rt['player'],rt['handler'],binding['generation']):
        raise ValueError('Cannot retire another owner generation')
    if ack>captured or captured-ack>0xffffffff:raise ValueError('Corrupt retired XP counters')
    evidence=dict(ownerKey=binding['ownerKey'],epoch=binding['epoch'],generation=generation,
        captured=captured,acknowledged=ack,pending=captured-ack,events=count,
        state='retired_native_capture_no_award')
    if persist_evidence(evidence)!=evidence:
        raise ValueError('Retired XP evidence was not durably verified')
    return evidence,f'eq 0x{at:x} 0 0 0 0 0 0 0 0\n'


def commands(r,a,context,bindings):
    if a.phase!=4 or not a.thread or not 0<len(bindings)<=LIMIT:
        raise ValueError('Guest XP observer requires authority bindings')
    signature=r.read(r.base+FLUSH_RETURN,6)
    if signature not in (bytes.fromhex('48 83 c4 20 5b c3'),bytes.fromhex('cc 83 c4 20 5b c3')):
        raise ValueError('Native flush return changed')
    own=a.ptr(context[1],'PlayerState');seen=set();rows=[]
    for binding in bindings:
        rt=binding['rt'];ps=rt['player']
        if ps==own or ps not in context[2] or ps in seen:
            raise ValueError('Guest XP binding is duplicate, absent or the solo host')
        seen.add(ps);validate_owner(r,rt,binding['selected'])
        if r.q(rt['handler']+0xb0)!=context[0]:raise ValueError('XP owner world changed')
        if not isinstance(binding['ownerKey'],str) or len(binding['ownerKey'])!=64:
            raise ValueError('Opaque persistent owner key required')
        if not isinstance(binding['epoch'],str) or not binding['epoch']:
            raise ValueError('A fresh runtime epoch is required')
        generation=binding['generation']
        if type(generation) is not int or not 0<generation<1<<64:raise ValueError('Invalid binding generation')
        rows.append((ps,r.q(ps+0x4c0),rt['handler'],0,0,0,context[0],generation))
    try:allocated=r.q(PAGE)==MAGIC
    except OSError:allocated=False
    if allocated:
        previous=r.q(PAGE+8)
        if previous>LIMIT:raise ValueError('Guest XP observer header corrupted')
        old=[struct.unpack('<8Q',r.read(PAGE+SLOT+i*STRIDE,STRIDE)) for i in range(previous)]
        for oldrow in old:
            match=next((i for i,row in enumerate(rows) if row[:3]==oldrow[:3] and row[7]==oldrow[7]),None)
            if match is None and oldrow[3]!=oldrow[4]:
                raise ValueError('Cannot retire a guest with uncommitted captured XP')
            if match is not None:rows[match]=oldrow
    prefix='' if allocated else f'.dvalloc /b 0x{PAGE:x} 0x1000\n'
    prefix+=f'eq 0x{PAGE:x} 0x{MAGIC:x} 0x{len(rows):x} 0x{a.thread:x} 0x{context[0]:x} 0\n'
    for i,row in enumerate(rows):prefix+=f'eq 0x{PAGE+SLOT+i*STRIDE:x} '+' '.join(f'0x{x:x}' for x in row)+'\n'
    at=f'(0x{PAGE+SLOT:x}+poi(0x{PAGE+0x20:x})*0x40)'
    q=lambda off:f'poi({at}+0x{off:x})'
    body=(f'.if (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
        f'.elsif (@rbx == poi(0x{SOLO_PAGE+0x18:x})) {{ '
        f'eq 0x{SOLO_PAGE+8:x} poi(0x{SOLO_PAGE+8:x})+@eax; '
        f'.if (@eax != 0) {{ eq 0x{SOLO_PAGE+0x20:x} poi(0x{SOLO_PAGE+0x20:x})+1; }}; g; }} '
        f'.elsif ((@$tid != poi(0x{PAGE+0x10:x})) | (@eax == 0)) {{ g; }} .else {{ '
        f'.for (eq 0x{PAGE+0x20:x} 0; poi(0x{PAGE+0x20:x}) < poi(0x{PAGE+8:x}); '
        f'eq 0x{PAGE+0x20:x} poi(0x{PAGE+0x20:x})+1) {{ '
        f'.if (@rbx == {q(8)}) {{ .if ((poi(@rbx+0xa8)=={q(0)}) & '
        f'(poi({q(0)}+0x4c0)==@rbx) & (poi({q(0)}+0x4e0)=={q(0x10)}) & '
        f'(poi({q(0x10)}+0xb0)=={q(0x30)})) {{ '
        f'eq {at}+0x18 {q(0x18)}+@eax; eq {at}+0x28 {q(0x28)}+1; }}; }}; }}; g; }}')
    if len(body)+64>=2048:raise ValueError('Guest XP breakpoint exceeds debugger command limit')
    return prefix+f'bu122 Hunger_Win64_Shipping+0x{FLUSH_RETURN:x} "{body}"\n'
