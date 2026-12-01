"""Restore creator-selected story quests without granting prerequisite rewards.

The normal importer omits later story quests unless earlier quests are claimed.
Use the same native object hydration/map insertion as that importer, only for
saved rows it omitted. Do not replay acceptance, completion or reward events.
"""
import hashlib, json, os, struct
from pathlib import Path

SIGNATURES = {
    0x56fd990: 'c83cd4f53b65c5caafcfe0ee8b20d4c412ef85cad25558f65e847415dd030cc2',
    0x5724c30: '01f36c7738b9c5fbe4145457655132040424b3bab858b62ce41c1a3b92009f37',
    0x5727190: '1950f94fed200450564eac1ed880d03f7e94fcee3d8178319bbfcaaed640927d',
    0x56f3030: 'edc9d2bf157fe1294de2874bf08b4dd75fa8201b217b2b777b99a21f49dde08f',
    0x5734930: 'bcd6b756e5d53d500d1906124ff238b759af87e4f21a36e3add78dc6cb6ddbf8',
}

def indexed(rows):
    result = {q['quest']: q for q in rows}
    if len(result) != len(rows):
        raise ValueError('Duplicate quest identity')
    return result

def missing_rows(saved, actual):
    expected, found = indexed(saved), indexed(actual)
    if found.keys() - expected.keys():
        raise ValueError('Unexpected restored quest')
    return [q for q in saved if q['quest'] not in found]

def ordered_readback(saved, actual):
    """Ordering is not progression; retain every actual field for strict checks."""
    expected, found = indexed(saved), indexed(actual)
    if expected.keys() != found.keys():
        raise ValueError('Creator restored quest identities differ')
    return [found[q['quest']] for q in saved]

def restore_missing(r, pid, debugger, run, saved):
    if os.environ.get('HUNGER_CREATOR_MODE') != '1':
        raise ValueError('Creator quest restoration is disabled')
    from local_profile import roots
    from local_appearance import _objects
    from profile_reflection import Reflection
    from profile_payload import Payload
    from live_native_queue import LiveQueue
    from native_queue import CONTROL, operation
    if r.q(CONTROL+8) != 3:
        raise ValueError('Creator quest restoration requires paused readback')
    rt = roots(r)
    before = r.quest_rows(rt['manager'])
    missing = missing_rows(saved, before)
    if not missing:
        return []
    catalog = json.loads((Path(__file__).parent/'creator_catalog.txt').read_text(encoding='utf-8'))
    names = {x['id']: x['className'] for x in catalog['quests']}
    needed = {names[q['quest']]: q['quest'] for q in missing}
    classes = {}
    for obj in _objects(r):
        name = r.obj(obj)
        if name in needed and r.obj(r.q(obj+16)) == 'BlueprintGeneratedClass':
            if needed[name] in classes:
                raise ValueError('Ambiguous quest class')
            classes[needed[name]] = obj
    if set(classes) != {q['quest'] for q in missing}:
        raise ValueError('Saved creator quest class is not loaded')
    for fn, digest in SIGNATURES.items():
        if hashlib.sha256(r.read(r.base+fn,32)).hexdigest() != digest:
            raise ValueError('Native quest restoration code changed')
    fields = {x['name']: x for x in Reflection(r).fields(r.q(rt['manager']+16),True)}
    if fields['ActiveQuests']['offset'] != 0x98 or fields['ActiveQuests']['type'] != 'MapProperty':
        raise ValueError('Active quest map layout changed')
    run = Path(run); run.mkdir(exist_ok=True)
    (run/'missing.json').write_text(json.dumps(missing,indent=2),encoding='utf-8')
    for i, row in enumerate(missing):
        if row['status'] not in (1,2,3):
            raise ValueError('Unsupported saved creator quest status')
        q = LiveQueue(r,pid,debugger,rt['handler'],run,already_paused=True,restoring=True)
        p = Payload(q.data,r)
        header = p.quests([row])
        data = struct.unpack_from('<Q',p.data,header-p.base)[0]
        objref = p.add(b'\0'*8)
        classref = p.add(struct.pack('<Q',classes[row['quest']]))
        # Native importer: construct -> class/stages -> exact saved hydration.
        ops = [operation(r.base+0x56fd990,rt['manager'],result=objref),
               operation(r.base+0x5724c30,objref,classref,deref=1,required_deref=1),
               operation(r.base+0x5727190,objref,data,rt['manager']+0x38,deref=1,required_deref=1)]
        if row['status'] in (1,2):
            ops.append(operation(r.base+0x56f3030,rt['manager']+0x98,data,objref))
        if row['status'] == 1:
            ops.append(operation(r.base+0x5734930,rt['manager'],p.names.get(row['quest']),
                                 rt['player']+0x418,0x10000010020))
        q.execute(p,ops,'restore-creator-quest-'+str(i))
        after = indexed(r.quest_rows(rt['manager']))
        if after.get(row['quest']) != row:
            raise ValueError('Saved creator quest did not restore exactly')
        if any(after.get(x['quest']) != x for x in before):
            raise ValueError('Creator restoration changed another quest')
        if roots(r) != rt:
            raise ValueError('Creator restoration owner changed')
        before = list(after.values())
    result = [q['quest'] for q in missing]
    (run/'verified.json').write_text(json.dumps({'restored':result,'rewardsReplayed':False},indent=2),encoding='utf-8')
    return result
