"""Candidate local vendor loader and transaction snapshots for the reviewed PE.

Preserve native trade prices, currency checks, inventory transfer and reputation.
Only replace the unavailable backend stock response. The worker must commit
vendor state with the complete character profile before acknowledging a trade.
No runtime writes occur merely by importing or calling read-only helpers.
"""
from copy import deepcopy
import hashlib
import math
import re
import struct
from inventory_file import FIELDS, STATE_SIZES, build as build_inventory, validate as validate_inventory
from native_queue import CONTROL, operation
from profile_payload import script_structs
from profile_reflection import Reflection

PAGE = 0x10000160000
MAGIC = 0x4c4f43414c56454e
LOAD = 1
TRADE = 2
CAPACITIES = dict(zip(('Neutral', 'Friendly', 'Honoured', 'Revered', 'Exalted'), (4, 6, 8, 10, 12)))
SITES = {0x56b58b0: '48895c2408574883ec30',
         0x56b1270: '4c894c24204889542410', 0x56b1751: 'c3',
         0x569ba80: '405556574883ec40', 0x569bc23: 'c3',
         0x56c6d30: '4c89442418555357', 0x11b10c0: 'c20000'}


def startup_commands():
    # +8 armed; +10 event; +18 vendor; +20 thread; +28 transaction entry RSP.
    # +30 active transaction vendor. Event capture never executes native calls.
    current = (f'.if (poi(0x{PAGE+8:x}) != 1) {{ g; }} '
               f'.elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
               '.elsif (poi(0x10000010020) == 0) { g; } '
               '.elsif (@rcx == 0) { g; } '
               '.elsif (poi(@rcx) != Hunger_Win64_Shipping+0x901b4c8) { g; } '
               '.elsif (poi(@rcx+0x378) != poi(poi(poi(0x10000010020)+0xa8)+0x328)) { g; } ')
    load = current + (f'.elsif (poi(0x{PAGE+0x10:x}) != 0) {{ .echo LOCAL_VENDOR_EVENT_COLLISION; }} '
        f'.else {{ eq 0x{PAGE+0x18:x} @rcx; eq 0x{PAGE+0x20:x} @$tid; '
        f'eq 0x{PAGE+0x10:x} 1; r @rip=Hunger_Win64_Shipping+0x11b10c0; '
        '.echo LOCAL_VENDOR_LOAD_PENDING; }')
    trade = current + (f'.else {{ eq 0x{PAGE+0x30:x} @rcx; eq 0x{PAGE+0x38:x} 0; '
        f'eq 0x{PAGE+0x40:x} 0; '
        f'eq 0x{PAGE+0x20:x} @$tid; eq 0x{PAGE+0x28:x} @rsp; g; }}')
    returned = (f'.if (poi(0x{PAGE+8:x}) != 1) {{ g; }} '
        f'.elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
        f'.elsif (@$tid != poi(0x{PAGE+0x20:x})) {{ g; }} '
        f'.elsif (@rsp != poi(0x{PAGE+0x28:x})) {{ g; }} '
        f'.elsif (poi(0x{PAGE+0x30:x}) == 0) {{ g; }} '
        f'.else {{ eq 0x{PAGE+0x18:x} poi(0x{PAGE+0x30:x}); '
        f'eq 0x{PAGE+0x30:x} 0; eq 0x{PAGE+0x10:x} 2; '
        'bd 150 151 152 153 154 155; '
        '.echo LOCAL_VENDOR_TRADE_COMMIT_PENDING; }')
    reputation = (f'.if (poi(0x{PAGE+8:x}) != 1) {{ g; }} '
        f'.elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
        f'.elsif (poi(0x{PAGE+0x30:x}) == 0) {{ g; }} '
        f'.elsif (@$tid != poi(0x{PAGE+0x20:x})) {{ g; }} '
        '.elsif (@r8 == 0) { g; } '
        f'.elsif (@rdx != poi(poi(poi(0x{PAGE+0x30:x})+0x378)+0x2d0)) {{ g; }} '
        f'.elsif (poi(@r8) != poi(poi(poi(poi(0x{PAGE+0x30:x})+0x2f8)+0x2c8)+0x30)) {{ g; }} '
        f'.else {{ eq 0x{PAGE+0x38:x} poi(0x{PAGE+0x38:x})+@r9d; '
        f'eq 0x{PAGE+0x40:x} poi(@r8); '
        'r @rip=Hunger_Win64_Shipping+0x11b10c0; g; }')
    return (f'.dvalloc /b 0x{PAGE:x} 0x1000\neq 0x{PAGE:x} 0x{MAGIC:x}\n'
        f'bu150 Hunger_Win64_Shipping+0x56b58b0 "{load}"\n'
        f'bu151 Hunger_Win64_Shipping+0x56b1270 "{trade}"\n'
        f'bu152 Hunger_Win64_Shipping+0x56b1751 "{returned}"\n'
        f'bu153 Hunger_Win64_Shipping+0x569ba80 "{trade}"\n'
        f'bu154 Hunger_Win64_Shipping+0x569bc23 "{returned}"\n'
        f'bu155 Hunger_Win64_Shipping+0x56c6d30 "{reputation}"\n'
        'bd 150 151 152 153 154 155\n')


def arm_commands(r):
    if r.q(PAGE) != MAGIC:
        raise ValueError('Local vendor observer is not installed')
    for site, expected in SITES.items():
        if r.read(r.base+site, len(bytes.fromhex(expected))) != bytes.fromhex(expected):
            raise ValueError('Vendor native build mismatch at '+hex(site))
    return f'eq 0x{PAGE+0x10:x} 0\neq 0x{PAGE+0x30:x} 0\neq 0x{PAGE+8:x} 1\nbe 150 151 152 153 154 155\n'


def acknowledge_commands(resume=True):
    return (f'eq 0x{PAGE+0x10:x} 0\neq 0x{PAGE+0x18:x} 0\n'
            'be 150 151 152 153 154 155\n'+('g\n' if resume else ''))


def pending(r):
    try: magic = r.q(PAGE)
    except OSError: return None  # Already-running sessions without this observer.
    if magic != MAGIC:
        raise ValueError('Local vendor observer is not installed')
    event = r.q(PAGE+0x10)
    if event == 0:
        return None
    if event not in (LOAD, TRADE):
        raise ValueError('Unknown vendor event')
    vendor = r.q(PAGE+0x18)
    context(r, vendor)
    result = {'event': event, 'vendor': vendor}
    if event == TRADE:
        amount = r.q(PAGE+0x38)
        if amount > 0x7fffffff:
            raise ValueError('Native vendor reputation amount is invalid')
        result['reputation'] = amount
        if amount and r.name(r.q(PAGE+0x40)) != context(r, vendor)['key']:
            raise ValueError('Native trade reputation targets another NPC')
    return result


def context(r, vendor):
    handler = r.q(0x10000010020)
    if r.q(CONTROL+8) != 4 or not handler:
        raise ValueError('Vendor requires active local gameplay')
    world = r.q(handler+0xb0)
    if not r.obj(world).lower().startswith('chateau'):
        raise ValueError('Vendor loading is limited to the local castle')
    pawn = r.q(r.q(handler+0xa8)+0x328)
    if not pawn or r.q(vendor) != r.base+0x901b4c8 or r.q(vendor+0x378) != pawn:
        raise ValueError('Vendor customer does not match current local pawn')
    config, npc, inventory = (r.q(vendor+off) for off in (0x2f0, 0x2f8, 0x2e8))
    if not config or not npc or not inventory or r.obj(r.q(config+16)) != 'VendorData':
        raise ValueError('Incomplete vendor configuration')
    if r.obj(r.q(inventory+16)) != 'InventoryComponent3':
        raise ValueError('Unreviewed vendor inventory component')
    data = r.q(npc+0x2c8)
    npc_tag = r.name(r.q(data+0x30))
    return {'key': npc_tag, 'config': config, 'inventory': inventory,
            'configPath': Reflection(r).object_path(config), 'handler': handler}


def catalog(r, config):
    result = []
    for raw in r.array(config+0xd8, 56, 512):
        weight, item = struct.unpack_from('<f4xQ', raw)
        if any(raw[16:]):
            raise ValueError('Custom stock generator needs a reviewed native path')
        if not item or not math.isfinite(weight) or weight <= 0:
            continue
        count = r.d(item+0xd8)
        if not 1 <= count <= 100000:
            raise ValueError('Invalid vendor item stack limit')
        result.append({'assetId': r.obj(r.q(item+16))+':'+r.obj(item),
                       'maxStack': count, 'weight': weight, 'definition': item})
    return result


def initial_state(selected, npc_tag, config_path, items, reputation_level='Reputation.NPC.Neutral', *, seed_epoch=''):
    """Stable weighted selection, with native reputation stock count 4/6/8/10/12.

    The rotation coordinator supplies a persisted epoch for timed rerolls.
    Opening a shop or restarting before its deadline cannot replenish it.
    """
    count = CAPACITIES.get(reputation_level.rsplit('.', 1)[-1])
    if count is None:
        raise ValueError('Unknown vendor reputation level')
    seed = str(selected['id'])+'|'+selected['archetype']+'|'+npc_tag
    if seed_epoch:seed+='|rotation:'+seed_epoch
    unique = {}
    for row in items:
        key=row['assetId']
        if key in unique:
            if unique[key]['maxStack']!=row['maxStack']:
                raise ValueError('Conflicting vendor stack limits')
            unique[key]['weight']+=row['weight']
        else:
            unique[key]=dict(row)
    def rank(row):
        n = int.from_bytes(hashlib.sha256((seed+'|'+row['assetId']).encode()).digest()[:8], 'big')
        return -math.log((n+1)/(2**64+1))/row['weight']
    chosen = sorted(unique.values(), key=lambda row: (rank(row), row['assetId']))[:count]
    return {'schemaVersion': 1, 'configPath': config_path, 'generation': 'initial',
            'selection': [row['assetId'] for row in chosen],
            'bidPriceModifier': 1.0, 'stock': [{'assetId': row['assetId'], 'count': row['maxStack'], 'state': None}
                                             for row in chosen], 'purchases': {}}


def expand_state(previous, selected, npc_tag, items, reputation_level):
    """Expose newly unlocked offers without replenishing any previous offer."""
    validate_state(previous)
    clock=previous.get('rotation',{})
    epoch=str(clock['startedAt']) if clock.get('cycle',0)>0 else ''
    desired = initial_state(selected, npc_tag, previous['configPath'], items, reputation_level,seed_epoch=epoch)
    capacity=CAPACITIES[reputation_level.rsplit('.',1)[-1]]
    result = deepcopy(previous)
    # Older local candidates did not retain exhausted offers explicitly.
    selection = list(result.get('selection') or dict.fromkeys(
        [row['assetId'] for row in result['stock']]+list(result['purchases'])))
    for row in desired['stock']:
        if len(selection)>=capacity:break
        asset = row['assetId']
        if asset in selection:
            continue
        selection.append(asset)
        remaining = row['count']-result['purchases'].get(asset, 0)
        if remaining > 0:
            result['stock'].append(dict(row, count=remaining))
    result['selection'] = selection
    validate_state(result)
    return result


def validate_state(state):
    from vendor_rotation import validate_clock
    validate_clock(state)
    if state.get('schemaVersion') != 1 or state.get('generation') != 'initial':
        raise ValueError('Unknown vendor stock version')
    if not isinstance(state.get('configPath'), str) or not state['configPath'].startswith('/Game/'):
        raise ValueError('Invalid vendor configuration identity')
    if not math.isfinite(state['bidPriceModifier']) or not 0 < state['bidPriceModifier'] <= 10:
        raise ValueError('Invalid vendor price modifier')
    doc = {'schemaVersion': 1, 'kind': 'native-inventory-export', 'wealth': 0, 'stashWealth': 0,
           'inventories': {name: [] for name in FIELDS}}
    doc['inventories']['ItemInventory'] = state['stock']
    validate_inventory(doc)
    selection = state.get('selection', [])
    if not isinstance(selection, list) or len(selection)>512 or len(set(selection))!=len(selection):
        raise ValueError('Invalid persisted vendor offer selection')
    if any(not isinstance(asset, str) or not re.fullmatch(r'[A-Za-z0-9_]+:[A-Za-z0-9_]+', asset) for asset in selection):
        raise ValueError('Invalid vendor offer identity')
    if len(state['purchases']) > 128:
        raise ValueError('Too many vendor purchase records')
    for asset, count in state['purchases'].items():
        if not re.fullmatch(r'[A-Za-z0-9_]+:[A-Za-z0-9_]+', asset) or type(count) is not int or not 0 <= count <= 100000:
            raise ValueError('Invalid vendor purchase count')
    return doc


def capture(r, vendor, previous):
    ctx = context(r, vendor)
    validate_state(previous)
    if previous['configPath'] != ctx['configPath']:
        raise ValueError('Vendor catalog changed within a transaction')
    stock = []
    for raw in r.array(ctx['inventory']+0x100, 8, 512):
        item = struct.unpack('<Q', raw)[0]
        if not item:
            continue
        definition = r.q(item+0x48)
        stock.append({'assetId': r.obj(r.q(definition+16))+':'+r.obj(definition),
                      'count': r.d(item+0x50), 'state': None})
    purchases = {}
    for at in Reflection(r).sparse(vendor+0x310, 24):
        definition = r.q(at)
        if not definition:
            raise ValueError('Null vendor purchase definition')
        purchases[r.obj(r.q(definition+16))+':'+r.obj(definition)] = r.d(at+8)
    state = dict(deepcopy(previous), stock=stock, purchases=purchases,
                 bidPriceModifier=struct.unpack('<f', r.read(vendor+0x370, 4))[0])
    validate_state(state)
    return ctx['key'], state


def inventory_state_types(r, names, doc):
    required = {item['state']['type'] for rows in doc['inventories'].values()
                for item in rows if item['state'] is not None}
    return script_structs(r, names, required) if required else {}


def initialize_operations(r, p, vendor, state):
    """Build safe-tick operations only; caller owns queue execution and commit.

    p must be empty because the inventory image uses its exact base. Every
    destination array/map is copied by native code into engine-owned storage.
    """
    ctx = context(r, vendor)
    doc = validate_state(state)
    if p.data or ctx['configPath'] != state['configPath']:
        raise ValueError('Vendor input must be first payload and match current catalog')
    items = catalog(r, ctx['config'])
    definitions = {row['assetId']: row['definition'] for row in items}
    if any(row['assetId'] not in definitions for row in state['stock']) or set(state['purchases'])-set(definitions):
        raise ValueError('Saved vendor state contains items outside its catalog')
    types = inventory_state_types(r, p.names, doc)
    p.data.extend(build_inventory(doc, p.base, types))
    fields = {row['name']: row for row in p.ref.fields(r.q(vendor+16), True)}
    field = fields['CustomerPurchases']['pointer']
    if r.d(field+0x34) != 80 or r.read(field+0x98, 1) != b'\0':
        raise ValueError('Unreviewed vendor purchase map')
    key, value = r.q(field+0x70), r.q(field+0x78)
    if r.name(r.q(r.q(key+8))) != 'ObjectProperty' or r.name(r.q(r.q(value+8))) != 'IntProperty':
        raise ValueError('Vendor purchase map types changed')
    value_offset, _, _, stride = struct.unpack('<4i', r.read(field+0x80, 16))
    if (value_offset, stride) != (8, 24):
        raise ValueError('Vendor purchase map layout changed')
    rows = sorted(state['purchases'].items())
    header = p.reserve(80)
    data = p.reserve(24*len(rows))
    p.pack('Qii', header, p.base+data if rows else 0, len(rows), len(rows))
    p.data[header+0x10:header+0x20] = ((1 << len(rows))-1).to_bytes(16, 'little')
    p.pack('IIii', header+0x28, len(rows), 128, -1, 0)
    for i, (asset, count) in enumerate(rows):
        p.pack('Qi', data+i*24, definitions[asset], count)
    ops = [operation(r.q(r.q(field)+0xf0), field, vendor+0x310, p.base+header, 1),
           operation(r.base+0x56aa960, ctx['inventory'], p.base+0x140, 0)]
    from vendor_rotation import ticks
    timer=fields['NextRerollTime']
    if timer['offset']!=0x368 or timer['size']!=8 or timer['type']!='StructProperty':
        raise ValueError('Unreviewed merchant timer layout')
    timer_fields=p.ref.fields(r.q(timer['pointer']+0x70))
    if len(timer_fields)!=1 or timer_fields[0]['name']!='Ticks' or timer_fields[0]['offset']!=0 or timer_fields[0]['size']!=8:
        raise ValueError('Unreviewed merchant DateTime layout')
    deadline=p.add(struct.pack('<q',ticks(state)))
    ops.append(operation(r.base+0x7cc647a,vendor+timer['offset'],deadline,8))
    modifier = p.add(struct.pack('<f', state['bidPriceModifier']))
    ops.append(operation(r.base+0x7cc647a, vendor+0x370, modifier, 4))
    # Actual remaining stock already reflects persisted purchases. Do not call
    # ApplyPurchases again during import; native transactions update it later.
    ops.extend([operation(r.base+0x56ae530, ctx['inventory']),
                operation(r.base+0x11fed00, vendor+0x2b0),
                operation(r.base+0x11fed00, vendor+0x2c8)])
    return ops
