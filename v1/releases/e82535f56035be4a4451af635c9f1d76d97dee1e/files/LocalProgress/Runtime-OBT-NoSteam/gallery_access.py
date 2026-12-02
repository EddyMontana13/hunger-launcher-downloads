"""Optional, reversible access to the two unfinished Hector quest gates only.

No profile mutation, quest fabrication, reward grants, or asset-file edits.
Installing this optional module explicitly enables access in this game copy.
"""
import struct
import warnings
from profile_reflection import Reflection
from profile_payload import Payload
from native_queue import operation

GATES = {'DA_Gate_A02_A03': 'Quest.Hector.Q04',
         'DA_Gate_A03_A02': 'Quest.Hector.Q02'}


def enabled():
    return True  # Explicitly installed optional exploration module.


def find_gates(r):
    found = {}
    chunks = r.q(r.base + 0xa4b8e30)
    count = r.d(r.base + 0xa4b8e44)
    if not 0 < count < 2000000:
        raise ValueError('Unexpected object array size')
    for start in range(0, count, 65536):
        data = r.read(r.q(chunks + start//65536*8), min(65536,count-start)*24)
        for offset in range(0,len(data),24):
            obj,flags = struct.unpack_from('<QI',data,offset)
            if not obj or flags & 0x10200000:
                continue
            name = r.obj(obj)
            if name not in GATES or r.obj(r.q(obj+16)) != 'AreaGateConfig':
                continue
            if name in found:
                raise ValueError('Ambiguous gallery gate')
            found[name] = obj
    return found


def targets(r):
    f = Reflection(r)
    found = find_gates(r)
    if set(found) != set(GATES):
        raise ValueError('Gallery gate assets are not both loaded')
    result = {}
    for name,obj in found.items():
        field = next(x for x in f.fields(r.q(obj+16),True) if x['name']=='Requirement')
        if (field['offset'],field['size'],field['type']) != (0x40,16,'StructProperty'):
            raise ValueError('Gallery gate requirement layout differs')
        at = obj + field['offset']
        data,num,capacity = struct.unpack('<Qii',r.read(at,16))
        # Inspect the retained tag even when a previous installation set Num=0.
        if not data or num not in (0,1) or not 1 <= capacity <= 4:
            raise ValueError('Unexpected gallery quest array')
        if r.name(r.q(data)) != GATES[name]:
            raise ValueError('Gallery gate has a different requirement; preserve it')
        result[at+8] = num
    return result


def install(q,r):
    """Use the existing paused Chateau installation, once per owner/world change."""
    if not enabled():
        return False
    try:
        before = targets(r)
    except (ValueError,OSError,StopIteration) as error:
        # Optional exploration access must never prevent ordinary game startup.
        warnings.warn('Optional gallery access skipped: '+str(error))
        return False
    pending = [at for at,num in before.items() if num]
    if not pending:
        return False
    p = Payload(q.data,r)
    source = p.add(bytes(4))
    q.execute(p,[operation(r.base+0x7ca20ba,at,source,4) for at in pending])
    if any(r.d(at) != 0 for at in before):
        raise RuntimeError('Optional gallery access readback differs')
    return True
