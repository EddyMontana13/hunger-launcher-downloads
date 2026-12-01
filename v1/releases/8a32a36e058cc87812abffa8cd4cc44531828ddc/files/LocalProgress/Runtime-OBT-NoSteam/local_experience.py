"""Observe native backend XP flushes; no per-hit/per-frame work or UI access."""
from native_queue import CONTROL,operation
from local_characters import CONTROL as CHARACTER_PAGE
import struct

PAGE=CHARACTER_PAGE+0x800
MAGIC=0x4c4f43414c585031
FLUSH_RETURN=0x571b43e

def startup_text():
    # Called after local_characters allocated its private 4KiB page. The native
    # getter has already cleared pending and selected its exact capped award.
    # Record only current local character, then resume the original native flow.
    body=(f'.if (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
          f'.elsif (@rbx != poi(0x{PAGE+0x18:x})) {{ g; }} '
          '.elsif (@eax == 0) { g; } '
          f'.else {{ eq 0x{PAGE+8:x} poi(0x{PAGE+8:x})+@eax; '
          f'eq 0x{PAGE+0x20:x} poi(0x{PAGE+0x20:x})+1; g; }}')
    return (f'eq 0x{PAGE:x} 0x{MAGIC:x}\n'
            f'eq 0x{PAGE+8:x} 0 0 0 0\n'
            f'bu122 Hunger_Win64_Shipping+0x{FLUSH_RETURN:x} "{body}"\n')

def after_restore_commands(r,rt):
    if r.q(PAGE)!=MAGIC:raise ValueError('Local XP observer is not installed')
    experience=r.q(rt['player']+0x4c8)
    return (f'eq 0x{PAGE+8:x} 0 0 0 0\n'
            f'eq 0x{PAGE+0x18:x} 0x{experience:x}\nbe 122\n')

def bootstrap_operations(r,p,rt):
    """Arm existing world XP service after previously-empty balance is installed."""
    result=p.add(struct.pack('<Q',0));experience=r.q(rt['player']+0x4c8)
    return [operation(r.base+0x57199c0,experience,result=result),
            operation(r.base+0x572dc40,result,0,deref=1,required_deref=1)]

def pending(r):
    """Cheap polling: five scalar reads, no reflection/object enumeration."""
    try:
        if r.q(PAGE)!=MAGIC:return None
    except OSError:return None
    total,ack,owner=struct.unpack('<QQQ',r.read(PAGE+8,24))
    if ack>total:raise ValueError('Local XP acknowledgement exceeds captured awards')
    if total==ack:return None
    if not owner or total-ack>0xffffffff:raise ValueError('Invalid captured native XP batch')
    return {'captured':total,'acknowledged':ack,'component':owner,'amount':total-ack}

def acknowledge_commands(until):
    if type(until) is not int or not 0<=until<=0xffffffffffffffff:
        raise ValueError('Invalid XP receipt counter')
    return f'eq 0x{PAGE+0x10:x} 0x{until:x}\n'

def counter_snapshot(r,rt):
    experience=r.q(rt['player']+0x4c8)
    captured=ack=0
    try:
        if r.q(PAGE)==MAGIC and r.q(PAGE+0x18)==experience:
            captured=r.q(PAGE+8);ack=r.q(PAGE+0x10)
    except OSError:pass
    pending_xp,total=struct.unpack('<II',r.read(experience+0x238,8))
    return {'nativePending':pending_xp,'nativeRunTotal':total,
            'flushedCaptured':captured,'flushedAcknowledged':ack,
            'unappliedTotal':pending_xp+captured-ack}

if __name__=='__main__':
    from pathlib import Path
    Path(__file__).with_name('local-experience-startup.txt').write_text(startup_text(),encoding='ascii')


def recorded_events(r, component):
    """Read native raid events, without inventing events from inventory or kills."""
    from profile_reflection import Reflection
    f=Reflection(r)
    field=next(x for x in f.fields(r.q(component+16)) if x['name']=='RecordedExperienceEvents')
    events=next(x for x in f.fields(r.q(field['pointer']+0x70)) if x['name']=='Events')
    inner=r.q(events['pointer']+0x78);stride=r.d(inner+0x34)
    fields={x['name']:x for x in f.fields(r.q(inner+0x70))}
    result=[]
    for raw in r.array(component+field['offset']+events['offset'],stride,16384):
        tag=r.name(struct.unpack_from('<Q',raw,fields['Tag']['offset'])[0])
        amount=struct.unpack_from('<I',raw,fields['Amount']['offset'])[0]
        result.append({'tag':tag,'amount':amount})
    return result
