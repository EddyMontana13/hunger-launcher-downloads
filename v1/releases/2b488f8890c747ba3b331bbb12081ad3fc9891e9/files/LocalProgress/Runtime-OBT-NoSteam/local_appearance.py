"""Rebuild a pawn's native cosmetic meshes after local profile restoration.

Empty EquippedCosmetics means the hero's actual DefaultCosmetics, not a missing
head and not a grant of every cosmetic. The native async asset loader owns the
load and recreates attachments, animation classes and materials. This module
only reads memory and builds queue operations; it never executes them.
"""
import struct
from collections import Counter
from native_queue import operation
from profile_reflection import Reflection

APPLY_COSMETIC_RVA = 0x5620a30


def primary_id_name(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid cosmetic primary asset ID')
    name = value.get('PrimaryAssetName')
    if not isinstance(name, str):
        raise ValueError('Cosmetic primary asset name missing')
    return name


def choose_variation(hero, default_name, available_names, equipped):
    """Choose only this hero's character slot; retain unrelated equipment."""
    short = hero.rsplit('.', 1)[-1]
    matches = []
    for row in equipped:
        owner = row.get('OwningCharacter', {}).get('TagName')
        slot = primary_id_name(row['Slot'])
        if owner == hero and slot != short and primary_id_name(row['CosmeticId']) in available_names:
            raise ValueError('Unreviewed character cosmetic slot identifier')
        if owner != hero or slot != short:
            continue
        matches.append(primary_id_name(row['CosmeticId']))
    if len(matches) > 1:
        raise ValueError('Duplicate equipped character cosmetic slot')
    selected = matches[0] if matches and matches[0] != 'None' else default_name
    if selected not in available_names:
        raise ValueError('Saved character cosmetic is absent from its native catalog')
    return selected


def _objects(r):
    chunks = r.q(r.base + 0xa4ee730)
    count = r.d(r.base + 0xa4ee744)
    if count > 2000000:
        raise ValueError('Invalid native object count')
    for first in range(0, count, 65536):
        raw = r.read(r.q(chunks + 8 * (first // 65536)), min(65536, count-first) * 24)
        for off in range(0, len(raw), 24):
            obj, flags = struct.unpack_from('<QI', raw, off)
            if obj and not flags & 0x10200000:
                yield obj


def _field(f, obj, name):
    return next(x for x in f.fields(f.r.q(obj+16), True) if x['name'] == name)


def _object_field(f, obj, name):
    field = _field(f, obj, name)
    if field['type'] != 'ObjectProperty':
        raise ValueError('Native appearance object layout changed')
    return f.r.q(obj + field['offset'])


def _soft_path(r, address):
    # FSoftObjectPtr: weak pointer at +0, FSoftObjectPath at +8. No raw pointer
    # from this layout is persisted or copied into the native game.
    package, asset = r.name(r.q(address+8)), r.name(r.q(address+16))
    if package == 'None' or asset == 'None':
        return None
    if not package.startswith('/'):
        raise ValueError('Invalid native cosmetic soft path')
    return package + '.' + asset


def _asset_id(r, obj):
    # Hunger's BaseDataAsset stores its native primary asset class at +0x28.
    native_class = r.q(obj+0x28)
    return {'PrimaryAssetType': {'Name': r.obj(native_class)}, 'PrimaryAssetName': r.obj(obj)}


def resolve(r, rt, saved_cosmetics=None):
    """Resolve the actual selected hero and its default or saved variation."""
    f = Reflection(r)
    hero = r.name(r.q(rt['player']+0x4b8))
    if hero != r.name(r.q(rt['pawn']+_field(f,rt['pawn'],'CharacterTag')['offset'])):
        raise ValueError('Appearance pawn and player identities differ')
    if hero != r.name(r.q(rt['account']+0x48)):
        raise ValueError('Appearance selected account and player identities differ')
    short = hero.rsplit('.', 1)[-1]
    masters = [o for o in _objects(r) if r.obj(o) == short and r.obj(r.q(o+16)) == 'MasterCharacterData']
    if len(masters) != 1:
        raise ValueError('Selected hero master data is not uniquely loaded')
    master = masters[0]
    general = _object_field(f, master, 'General')
    if f.selected(general, ['ArchetypeId'])['ArchetypeId']['TagName'] != hero:
        raise ValueError('Appearance master data identity mismatch')
    cosmetics = _object_field(f, master, 'Cosmetics')
    default = _object_field(f, cosmetics, 'DefaultCosmetics')
    if not default:
        raise ValueError('This character has no native default cosmetic')
    unlocked = _field(f, cosmetics, 'UnlockableCosmetics')
    if unlocked['type'] != 'ArrayProperty':
        raise ValueError('Native cosmetic catalog layout changed')
    catalog = [default] + [struct.unpack('<Q', row)[0] for row in r.array(cosmetics+unlocked['offset'], 8)]
    catalog = list(dict.fromkeys(o for o in catalog if o))
    if any(r.obj(r.q(o+16)) != 'CharacterCosmeticsVariation' for o in catalog):
        raise ValueError('Native character cosmetic catalog has unsupported entries')
    if saved_cosmetics is None:
        outer = _field(f, rt['skin'], 'EquippedCosmetics')
        inner = next(x for x in f.fields(r.q(outer['pointer']+0x70)) if x['name'] == 'EquippedCosmetics')
        rows = f.value(inner['pointer'], rt['skin']+outer['offset']+inner['offset'])
    else:
        rows = saved_cosmetics['EquippedCosmetics']
    chosen = choose_variation(hero, r.obj(default), {r.obj(o) for o in catalog}, rows)
    choices = [o for o in catalog if r.obj(o) == chosen]
    if len(choices) != 1:
        raise ValueError('Ambiguous native cosmetic variation')
    variation = choices[0]
    fields = {x['name']: x for x in f.fields(r.q(variation+16), True)}
    attachments = fields['Attachments']
    inner = r.q(attachments['pointer']+0x78)
    stride = r.d(inner+0x34)
    attachment_fields = {x['name']: x for x in f.fields(r.q(inner+0x70), True)}
    if stride != 248 or fields['Mesh3P']['size'] != 40:
        raise ValueError('Native cosmetic attachment layout changed')
    rows_raw = r.array(variation+attachments['offset'], stride)
    base = r.q(variation+attachments['offset'])
    expected = []
    for i in range(len(rows_raw)):
        address = base+i*stride
        expected.append({'mesh': _soft_path(r, address+attachment_fields['Mesh']['offset']),
                         'animationClass': _soft_path(r, address+attachment_fields['AnimClass']['offset'])})
    report = {'characterTag': hero, 'mode': 'default' if variation == default else 'saved',
              'cosmetic': f.object_path(variation), 'cosmeticId': _asset_id(r, variation),
              'mesh3P': _soft_path(r, variation+fields['Mesh3P']['offset']),
              'mesh1P': _soft_path(r, variation+fields['Mesh1P']['offset']),
              'attachments': expected, 'changesCosmeticOwnership': False}
    if not report['mesh3P']:
        raise ValueError('Native character cosmetic has no third-person mesh')
    return variation, report


def restore_operations(r, rt, p=None, saved_cosmetics=None):
    """Call once after profile restoration per new pawn, then wait for assets.

    Queue completion confirms scheduling only. Use verify() after game ticks;
    native callback55cbc30 rebuilds meshes and calls55ccf30 for head/hair.
    Persist the existing semantic cosmetics unchanged: no override is the
    native default. Do not save runtime component addresses or unlock defaults.
    """
    variation, report = resolve(r, rt, saved_cosmetics)
    return [operation(r.base+APPLY_COSMETIC_RVA, rt['pawn'], variation)], report


def _mesh(r, f, component):
    for name in ('SkinnedAsset', 'SkeletalMesh'):
        fields = [x for x in f.fields(r.q(component+16), True) if x['name'] == name]
        if fields:
            ptr = r.q(component+fields[0]['offset'])
            if ptr:
                return f.object_path(ptr)
    return None


def compare_report(expected, actual):
    need = Counter(x['mesh'] for x in expected['attachments'] if x['mesh'])
    have = Counter(actual['attachmentMeshes'])
    missing = list((need-have).elements())
    return {'ready': actual['mesh3P'] == expected['mesh3P'] and not missing,
            'missingAttachments': missing, 'expectedMesh3P': expected['mesh3P'], **actual}


def verify(r, rt, expected):
    """Read actual native attachment array after the async loading callback."""
    f = Reflection(r)
    hero = r.name(r.q(rt['pawn']+_field(f,rt['pawn'],'CharacterTag')['offset']))
    if hero != expected['characterTag']:
        raise ValueError('Pawn identity changed while verifying appearance')
    pawn = rt['pawn']
    components = [struct.unpack('<Q', x)[0] for x in r.array(pawn+_field(f,pawn,'ActiveAttachments')['offset'], 8, 128)]
    actual = {'mesh3P': _mesh(r, f, r.q(pawn+0x330)),
              'attachmentMeshes': [_mesh(r, f, obj) for obj in components],
              'attachmentCount': len(components)}
    return compare_report(expected, actual)
