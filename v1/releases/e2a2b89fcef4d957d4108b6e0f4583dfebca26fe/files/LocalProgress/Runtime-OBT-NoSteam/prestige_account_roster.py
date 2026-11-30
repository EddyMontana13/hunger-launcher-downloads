"""Populate the engine-owned UserCharacter array; no per-menu debugger hook.

GetUserCharacter (55b1e90) reads UserAccount+70 as TArray<UserCharacter>,
40 scalar bytes per row. Use the game's FArrayProperty copy to own storage;
never leave a borrowed payload pointer in the account or write save files.
"""
import struct
from local_characters import HERO_IDS
from native_queue import operation
from profile_reflection import Reflection
from local_abilities import _function

LOOKUP = 0x55b1e90
SIGNATURE = bytes.fromhex('4c8b497048634178488d0c804d8d14c94d3bca')


def read_rows(r, account):
    header = r.read(account + 0x70, 16)
    address, count, capacity = struct.unpack('<Qii', header)
    if not (0 <= count <= 12 and count <= capacity <= 4096) or (count and not address):
        raise ValueError('Unexpected native account character array')
    raw = r.read(address, count * 40) if count else b''
    if r.read(account + 0x70, 16) != header:
        raise ValueError('Native account character array changed')
    return raw


def desired_rows(r, account, rows, names):
    """Keep native party/timestamp scalars; update only saved roster identity/XP."""
    old = read_rows(r, account)
    suffixes = {}
    for off in range(0, len(old), 40):
        tag = struct.unpack_from('<Q', old, off + 8)[0]
        if tag in suffixes:
            raise ValueError('Duplicate native account character')
        suffixes[tag] = old[off+24:off+40]
    result = bytearray(); seen = set()
    for row in rows:
        ident, hero, level, prestige = (row[k] for k in ('id','archetype','level','prestige'))
        if (HERO_IDS.get(hero) != ident or hero in seen or type(level) is not int or
                not 1 <= level <= 100 or type(prestige) is not int or not 0 <= prestige <= 0xffffffff):
            raise ValueError('Invalid owner roster')
        seen.add(hero); tag = names.get(hero)
        if not 0 < tag <= 0xffffffff:
            raise ValueError('Numbered character tags unsupported')
        result.extend(struct.pack('<QQII', ident, tag, level, prestige))
        result.extend(suffixes.get(tag, bytes(16)))
    if not 1 <= len(seen) <= 12:
        raise ValueError('Invalid owner roster size')
    return old, bytes(result)


def copy_operation(r, p, pc, account, raw):
    # The reflected RPC parameter and native account use exactly the same
    # UserCharacter value type. CopyValuesInternal owns destination allocation.
    if r.read(r.base + LOOKUP, len(SIGNATURE)) != SIGNATURE:
        raise ValueError('Native account lookup signature changed')
    f = Reflection(r)
    fn = _function(r, r.q(pc+16), 'ClientReceiveUserCharacters')
    fields = f.fields(fn)
    if len(fields) != 1:
        raise ValueError('User-character RPC parameter count changed')
    field = fields[0]
    if (field['name'], field['type'], field['offset'], field['size']) != ('Characters','ArrayProperty',0,16):
        raise ValueError('User-character RPC array layout changed')
    prop = field['pointer']; inner = r.q(prop+0x78)
    if (r.name(r.q(r.q(inner+8))) != 'StructProperty' or r.d(inner+0x34) != 40 or
            r.obj(r.q(inner+0x70)) != 'UserCharacter'):
        raise ValueError('UserCharacter element layout changed')
    count = len(raw)//40
    if len(raw)%40 or not 1 <= count <= 12:
        raise ValueError('Invalid user-character copy input')
    source = p.add(raw)
    header = p.add(struct.pack('<Qii',source,count,count))
    return operation(r.q(r.q(prop)+0xf0),prop,account+0x70,header,1)
