"""Validate the local inventory export and build const native import data.

The image is session-specific, contains borrowed UScriptStruct pointers, and
must never be handed to a native destructor. It is not a persistent file format.
"""
import math
import re
import struct

FIELDS = ['Backpack','HipBag','WeaponBag','Lockbox','PrimaryWeaponSlot',
          'SecondaryWeaponSlot','HelmetSlot','ChestArmorSlot','LegArmorSlot',
          'MedicalSlot','GrenadeSlot','ToolSlot','ConsumableSlot','ItemInventory',
          'WeaponInventory','LockboxInventory','StashItems','StashWeapons','StashExpansions']
OFFSETS = list(range(8,0x108,16))+[0x110,0x120,0x130]
STATE_SIZES = {'ArmorStateStruct':12,'InventoryState_WeapFirearms':8,'KeyStateStruct':4}
# Reviewed build: these contents hold definitions/owners and transient spawned
# equipment only. Bag contents are preserved in the named inventory groups.
STATELESS_CONTENT = frozenset(('InventoryInst_Weapon','InventoryInst_ImmutableArmor',
    'InventoryInst_Ammo','InventoryItemInstance_Bag','InventoryItemInstance_Equipment'))

def validate(doc):
    if doc.get('schemaVersion') != 1 or doc.get('kind') != 'native-inventory-export':
        raise ValueError('Unsupported save schema')
    if set(doc['inventories']) != set(FIELDS):
        raise ValueError('Missing or unknown inventory groups')
    for key in ['wealth','stashWealth']:
        if type(doc[key]) is not int or not 0 <= doc[key] <= 99999999:
            raise ValueError('Invalid currency')
    total = 0
    for group in FIELDS:
        rows = doc['inventories'][group]
        if not isinstance(rows,list) or len(rows)>512:
            raise ValueError('Invalid inventory size')
        total += len(rows)
        for row in rows:
            if not re.fullmatch(r'[A-Za-z0-9_]+:[A-Za-z0-9_]+',row['assetId']):
                raise ValueError('Invalid primary asset id')
            if type(row['count']) is not int or not 1<=row['count']<=100000:
                raise ValueError('Invalid stack count')
            state = row['state']
            if state is not None:
                name = state['type']
                if name not in STATE_SIZES:
                    raise ValueError('Unsupported item state')
                raw = bytes.fromhex(state['bytesHex'])
                if len(raw) != STATE_SIZES[name]:
                    raise ValueError('Wrong state size')
                if name == 'ArmorStateStruct':
                    current,maximum=struct.unpack_from('<ff',raw)
                    if not all(math.isfinite(x) and x>=0 for x in [current,maximum]):
                        raise ValueError('Invalid armor state')
                elif name=='KeyStateStruct':
                    if struct.unpack('<i',raw)[0]<0: raise ValueError('Invalid key durability')
                elif any(x<0 for x in struct.unpack('<ii',raw)):
                    raise ValueError('Invalid weapon state')
    if total>1024:
        raise ValueError('Too many stacks')

def build(doc, base, types):
    validate(doc)
    blob=bytearray(0x150)  # FSerializedPlayerInventory plus combined test array.
    def alloc(data):
        blob.extend(b'\0'*(-len(blob)%8))
        address=base+len(blob);blob.extend(data)
        return address
    def array(at, rows):
        ptr=alloc(b''.join(rows)) if rows else 0
        struct.pack_into('<Qii',blob,at,ptr,len(rows),len(rows))
    combined=[]
    for group,off in zip(FIELDS,OFFSETS):
        rows=[]
        for item in doc['inventories'][group]:
            text=(item['assetId']+'\0').encode('utf-16-le')
            ptr=alloc(text);state=item['state'];type_ptr=state_ptr=0
            if state:
                type_ptr=types[state['type']]
                if type_ptr<0x10000: raise ValueError('Unresolved state type')
                state_ptr=alloc(bytes.fromhex(state['bytesHex']))
            rows.append(struct.pack('<Qiii4xQQ',ptr,len(text)//2,len(text)//2,item['count'],type_ptr,state_ptr))
        array(off,rows);combined.extend(rows)
    array(0x140,combined)
    struct.pack_into('<i',blob,0,doc['wealth'])
    struct.pack_into('<i',blob,0x108,doc['stashWealth'])
    return bytes(blob)
