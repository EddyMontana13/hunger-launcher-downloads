"""Preserve zero durability rejected by the native inventory importer.

Called only while initial restoration is paused, before accepting readback.
Every group and item identity must already match the saved inventory.
"""
import struct
from inventory_file import FIELDS
from local_profile import read_inventory


def equipped_restore_state(want,got):
    """Only a saved equipped armor item reset by the OBT importer is eligible."""
    if want==got:return None
    if want['assetId']!=got['assetId'] or want['count']!=got['count']:
        raise ValueError('Restored item identity differs')
    a,b=want['state'],got['state']
    if not a or not b or a['type']!='ArmorStateStruct' or b['type']!=a['type']:return None
    before=bytes.fromhex(a['bytesHex']);after=bytes.fromhex(b['bytesHex'])
    if len(before)!=12 or len(after)!=12:raise ValueError('Invalid armor state size')
    if before[8:]!=b'\x01\x00\x00\x00' or after[8:]!=b'\0'*4:return None
    import math
    current,maximum=struct.unpack('<ff',before[:8])
    actual_current,actual_maximum=struct.unpack('<ff',after[:8])
    if (want['count']!=1 or before[4:8]!=after[4:8] or
            not all(math.isfinite(v) for v in (current,maximum,actual_current,actual_maximum)) or
            not 0<=current<=maximum or actual_current!=actual_maximum):
        raise ValueError('Unreviewed equipped armor import mismatch')
    # Deserialize the saved durability while unequipped, then let native equip
    # apply those values to GAS and establish the actual equipment binding.
    return before[:8]+b'\0'*4


def restore_equipped(r,pid,debugger,run,saved):
    import hashlib,json
    from pathlib import Path
    from local_profile import roots
    from profile_payload import Payload,script_structs
    from live_native_queue import LiveQueue
    from native_queue import CONTROL,operation
    if r.q(CONTROL+8)!=3:raise ValueError('Armor recovery requires paused restore readback')
    rt=roots(r);actual=read_inventory(r,rt['inventory'],rt['stash']);fixes=[]
    offsets={'HelmetSlot':0x180,'ChestArmorSlot':0x188,'LegArmorSlot':0x190}
    for name,offset in offsets.items():
        wanted=saved['inventories'][name];found=actual['inventories'][name]
        if len(wanted)!=len(found):raise ValueError('Restored armor group size differs')
        container=r.q(rt['inventory']+offset)
        pointers=r.array(container+0x100,8) if container else []
        if len(pointers)!=len(found):raise ValueError('Restored armor pointers differ')
        for want,got,raw in zip(wanted,found,pointers):
            state=equipped_restore_state(want,got)
            if state is None:continue
            item=struct.unpack('<Q',raw)[0];content=r.q(item+0x58)
            if not content or r.obj(r.q(content+16))!='InventoryInst_DurableArmor':raise ValueError('Armor class mismatch')
            owner=r.q(content+0x40)
            if r.read(rt['pawn']+0x170,1)!=b'\x03':raise ValueError('Armor pawn has no local authority')
            unbound=not owner and r.q(content+0x48)==0
            if unbound:
                if (r.q(content+0x20)!=container or r.q(container+0x20)!=rt['inventory'] or
                        r.q(rt['inventory']+0xa8)!=rt['pawn'] or r.q(rt['inventory'])!=r.base+0x8f60438):
                    raise ValueError('Unbound armor is outside the active equipment slot')
            elif not owner or r.q(owner+0xa8)!=rt['pawn']:
                raise ValueError('Armor does not belong to this authority pawn')
            if (r.q(content)!=r.base+0x8ef4950 or r.q(content+0x58)!=r.base+0x8ef4ca8 or
                    r.read(content+0x88,1)!=b'\0' or r.d(content+0x8c)!=0xffffffff):
                raise ValueError('Armor is already bound or its native interface changed')
            fixes.append((content,state,name,want['assetId'],unbound))
    if not fixes:return
    if len({x[4] for x in fixes})!=1:raise ValueError('Mixed equipment initialization requires review')
    for fn,size,digest in [(0x5674580,0xf7,'ecd19fcc32257063b1552e7a2cb20f7e7497995aab7d8dd0b3f7722bbc87387f'),
            (0x5671a80,0x9a2,'19ae6f859b9c85d3926ff2457704e166cad054455d2524d1fe63e09110648769')]:
        if hashlib.sha256(r.read(r.base+fn,size)).hexdigest()!=digest:raise ValueError('Native armor recovery code changed')
    if fixes[0][4] and (r.read(r.base+0x56ae4c0,5).hex()!='e92bc8feff' or
            hashlib.sha256(r.read(r.base+0x569acf0,0x9ef)).hexdigest()!='bc3049f1a3805a2d8ff1f3fff5cf5bd5ada59b29da6eb39c8fa5fa75af023240'):
        raise ValueError('Native equipment-slot initialization changed')
    q=LiveQueue(r,pid,debugger,rt['handler'],run,already_paused=True,restoring=True)
    p=Payload(q.data,r);typ=script_structs(r,p.names,['ArmorStateStruct'])['ArmorStateStruct']
    if r.d(typ+0x58)!=12:raise ValueError('Native armor state layout changed')
    ops=[]
    for content,state,name,asset,unbound in fixes:
        data=p.add(state);instance=p.add(struct.pack('<QQ',typ,data))
        ops.append(operation(r.base+0x5674580,content+0x58,instance))
        if not unbound:ops.append(operation(r.base+0x5671a80,content))
    if fixes[0][4]:ops.append(operation(r.base+0x56ae4c0,rt['inventory']))
    q.execute(p,ops,'restore-equipped-armor')
    if roots(r)!=rt:raise ValueError('Armor owner changed during restoration')
    after=read_inventory(r,rt['inventory'],rt['stash'])
    for _,_,name,_,_ in fixes:
        if after['inventories'][name]!=saved['inventories'][name]:raise ValueError('Equipped armor state did not verify')
    for content,_,_,_,_ in fixes:
        if r.q(content+0x40)!=rt['inventory']:raise ValueError('Native armor inventory ownership did not verify')
    (Path(run)/'verified.json').write_text(json.dumps({'restored': [{'slot':name,'assetId':asset}for _,_,name,asset,_ in fixes],
        'nativeEquipUsed':True,'savedDurabilityPreserved':True},indent=2))

def commands(r,rt,saved):
    actual=read_inventory(r,rt['inventory'],rt['stash'])
    result=[]
    slots=list(zip(FIELDS[:16],range(rt['inventory']+0x150,rt['inventory']+0x1d0,8)))+list(zip(FIELDS[16:],range(rt['stash']+0x120,rt['stash']+0x138,8)))
    for name,address in slots:
        wanted=saved['inventories'][name];found=actual['inventories'][name]
        if len(wanted)!=len(found):raise ValueError('Restored inventory group size differs')
        container=r.q(address)
        pointers=r.array(container+0x100,8) if container else []
        for want,got,ptr in zip(wanted,found,pointers):
            if want==got:continue
            if want['assetId']!=got['assetId'] or want['count']!=got['count']:
                raise ValueError('Restored item identity differs')
            a,b=want['state'],got['state']
            if not a or not b or a['type']!='ArmorStateStruct' or b['type']!=a['type']:continue
            before=bytes.fromhex(a['bytesHex']);after=bytes.fromhex(b['bytesHex'])
            if before[4:]!=after[4:]:continue
            item=struct.unpack('<Q',ptr)[0];content=r.q(item+0x58)
            if r.obj(r.q(content+16))!='InventoryInst_DurableArmor':raise ValueError('Armor class mismatch')
            result.append(f'ed 0x{content+0x80:x} 0x{int.from_bytes(before[:4], "little"):08x}')
    return '\n'.join(result)+'\n' if result else ''
