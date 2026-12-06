"""Restore the gameplay abilities of already allocated mastery nodes."""
import struct

from native_queue import operation
from profile_reflection import Reflection
from runtime_objects import find_loaded


TREE_OFFSETS = {
    'PhysiologyTree': 0xe8, 'CunningTree': 0x230, 'MartialTree': 0x378,
    'SurvivalTree': 0x4c0, 'MeleeTree': 0x608,
}
APPLY_NODE = 0x551e9a0


def binding_state(r, rt):
    """Reject partial initialization and binding to a different player."""
    ps = rt['player']; mastery = r.q(ps+0x400); asc = r.q(ps+0x418)
    if (r.read(ps+0x170, 1) != b'\x03' or r.q(rt['handler']+0xa8) != ps or
            not mastery or not asc or r.q(mastery+0xa8) != ps or
            r.q(asc+0xa8) != ps or r.obj(r.q(mastery+16)) != 'MasteryTreeComponent'):
        raise ValueError('Mastery initialization does not belong to this authority player')
    expected_interface = ps+0x368
    if (r.q(r.q(expected_interface)+0x10) != r.base+0x241dd60 or
            r.read(r.base+0x241dd60, 8).hex() != '488b81b0000000c3' or
            r.q(expected_interface+0xb0) != asc):
        raise ValueError('Unsupported mastery ability-system interface')
    fields={x['name']:x for x in Reflection(r).fields(r.q(mastery+16), True)}
    for name, offset in TREE_OFFSETS.items():
        if (fields[name]['offset'], fields[name]['size'], fields[name]['type']) != (offset,0x148,'StructProperty'):
            raise ValueError('Mastery component layout changed')
    tags_at=r.q(r.base+0xa2e6450+0x60)
    if not tags_at:
        raise ValueError('Native mastery tree tags are not ready')
    tags=[r.q(tags_at+8*i) for i in range(5)]
    if len(set(tags)) != 5 or any(not t or r.name(t)=='None' for t in tags):
        raise ValueError('Invalid native mastery tree tags')
    tree_assets(r,set(tags))  # Definitions must already be loaded.
    rows=[]
    for (name,offset),tag in zip(TREE_OFFSETS.items(), tags):
        tree=mastery+offset
        rows.append((r.q(tree+0x128),r.q(tree+0x130),r.q(tree+0x138),r.q(tree+0x140)))
    count=r.d(mastery+0x758)
    if all(row==(0,0,0,0) for row in rows) and count==0:
        return False
    expected=[(tag,mastery,mastery+0xc0,expected_interface) for tag in tags]
    if rows != expected or count!=5:
        raise ValueError('Partial or foreign mastery tree initialization')
    # TArray reserves spare capacity. Its logical count was checked above;
    # the reader's limit also bounds capacity, not only the number of rows.
    pairs=r.array(mastery+0x750,16,64)
    for row,offset in zip(pairs,TREE_OFFSETS.values()):
        tree,obj=struct.unpack('<QQ',row)
        if tree!=mastery+offset or not obj:
            raise ValueError('Native mastery tree index did not verify')
    return True


def ensure_initialized(r, debugger, run):
    """Initialize native bindings once, then pause and verify before restoring saves."""
    import hashlib,json,time,uuid
    from pathlib import Path
    from local_profile import roots
    from native_queue import CONTROL,DATA,commands
    from debugger_input import send
    if r.q(CONTROL+8)!=1:
        raise ValueError('Mastery preparation requires the paused character-entry phase')
    rt=roots(r,require_ready=False)
    if binding_state(r,rt):return
    if hashlib.sha256(r.read(r.base+0x5521330,0x491)).hexdigest()!='d967d1fb283fd3dcd3cff48eff2c536004b30f8913777ec59e704b5122e2124a':
        raise ValueError('Native mastery initialization code changed')
    target=Path(run);target.mkdir(exist_ok=False)
    def script(label,text):
        path=target/(label+'-'+uuid.uuid4().hex+'.txt')
        path.write_text(text,encoding='ascii');send(debugger,'$$><'+str(path))
    def wait(phase):
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            if not r.alive():raise RuntimeError('Game closed during mastery preparation')
            value=r.q(CONTROL+8)
            if value==phase:return
            if value==255:raise ValueError('Native mastery preparation rejected its arguments')
            time.sleep(.01)
        raise TimeoutError('Native mastery preparation did not reach phase '+str(phase))
    blob=operation(r.base+0x5521330,r.q(rt['player']+0x400))
    script('input',commands(target/'input.bin',blob,DATA,1,rt['handler'],allocate=False,pause_at_end=True))
    wait(9)
    if r.read(DATA,len(blob))!=blob:raise ValueError('Mastery input byte verification failed')
    script('arm',f'eq 0x{CONTROL+8:x} 0\nbe 100 101\ng\n')
    wait(3)
    if roots(r,require_ready=False)!=rt or not binding_state(r,rt):
        raise ValueError('Native mastery initialization did not verify')
    (target/'verified.json').write_text(json.dumps({'initialized':True,'trees':5,
        'savedAllocationsApplied':False,'gamePid':r.pid if hasattr(r,'pid')else None},indent=2))
    script('verified',f'bd 100 101\neq 0x{CONTROL+8:x} 1\n.echo OBT_MASTERY_BINDINGS_VERIFIED\n')
    wait(1)


def allocated(masteries):
    nodes = {}
    for tree in TREE_OFFSETS:
        for row in masteries[tree]['AllocatedPerks']:
            identity = row['PerkId']
            name = identity['PrimaryAssetName']
            rank = row['AllocatedPoints']
            if (identity['PrimaryAssetType']['Name'] != 'MasteryTreeNode' or
                    not isinstance(name, str) or not name or type(rank) is not int or rank < 0):
                raise ValueError('Invalid saved mastery allocation')
            if rank:
                if name in nodes:
                    raise ValueError('Duplicate saved mastery node')
                nodes[name] = (tree, rank)
    return nodes


def tree_assets(r, tags):
    """Locate the loaded definitions used by the native tree-node resolver."""
    cls = find_loaded(r, {'MasteryTree': 'Class'})['MasteryTree']
    chunks = r.q(r.base + 0xa4ee730)
    count = r.d(r.base + 0xa4ee744)
    found = {}
    for first in range(0, count, 65536):
        chunk = r.q(chunks + 8 * (first // 65536))
        entries = r.read(chunk, min(65536, count - first) * 24)
        for offset in range(0, len(entries), 24):
            obj, flags = struct.unpack_from('<QI', entries, offset)
            if not obj or flags & 0x10200000:
                continue
            try:
                if r.q(obj + 16) != cls:
                    continue
                tag = r.q(obj + 0x6c)
            except OSError:
                continue
            if tag in tags:
                if tag in found:
                    raise ValueError('Ambiguous loaded mastery tree')
                found[tag] = obj
    if set(found) != tags:
        raise ValueError('Mastery tree definitions are not loaded')
    return found


def resolve_nodes(r, definitions, wanted):
    found = {}
    for tree, definition in definitions.items():
        tiers = definition + 0x78
        tier_data = r.q(tiers)
        for index in range(len(r.array(tiers, 0x48, 128))):
            nodes = tier_data + index * 0x48 + 0x38
            for raw in r.array(nodes, 8, 256):
                node = struct.unpack('<Q', raw)[0]
                if not node:
                    continue
                name = r.obj(node)
                if name not in wanted or wanted[name][0] != tree:
                    continue
                if name in found or r.obj(r.q(node + 16)) != 'MasteryTreeNode':
                    raise ValueError('Invalid loaded mastery node: ' + name)
                if not 0 < wanted[name][1] <= r.d(node + 0x40):
                    raise ValueError('Saved mastery rank exceeds native cap: ' + name)
                found[name] = node
    if set(found) != set(wanted):
        raise ValueError('Saved mastery node is missing from its native tree')
    return found


def restore_operations(r, rt, payload, masteries):
    """Queue the native apply step after the saved tree rows have been copied."""
    wanted = allocated(masteries)
    if not wanted:
        return [], {}
    ps = rt['player']
    mastery = r.q(ps + 0x400)
    asc = r.q(ps + 0x418)
    if (r.read(ps + 0x170, 1) != b'\x03' or r.q(rt['handler'] + 0xa8) != ps or
            r.q(mastery + 0xa8) != ps or r.q(asc + 0xa8) != ps or
            r.obj(r.q(mastery + 16)) != 'MasteryTreeComponent'):
        raise ValueError('Mastery restore does not belong to this authority player')
    if r.read(r.base + APPLY_NODE, 11) != bytes.fromhex('405356574881ec40010000'):
        raise ValueError('Native mastery apply code changed')
    trees = {name: mastery + TREE_OFFSETS[name] for name, _ in wanted.values()}
    tags = {}
    for name, tree in trees.items():
        interface = r.q(tree + 0x140)
        if (interface != ps + 0x368 or r.q(tree + 0x130) != mastery or
                r.q(r.q(interface) + 0x10) != r.base + 0x241dd60):
            raise ValueError('Native mastery tree is not bound to this player')
        tags[name] = r.q(tree + 0x128)
    definitions = tree_assets(r, set(tags.values()))
    nodes = resolve_nodes(r, {name: definitions[tag] for name, tag in tags.items()}, wanted)
    expected = {}
    ops = []
    for name, (tree, rank) in wanted.items():
        node = nodes[name]
        ability = r.q(node + 0x90)
        if not ability:
            continue  # A native WIP node has no ability to apply.
        path = payload.ref.object_path(ability)
        if path in expected:
            raise ValueError('Multiple saved mastery nodes use the same ability')
        expected[path] = rank
        node_ref = payload.add(struct.pack('<Q', node))
        # Native allocation calls this exact routine after it updates the rank.
        # It reads that rank from the tree and gives or updates the GAS spec.
        ops.append(operation(r.base + APPLY_NODE, trees[tree], node_ref))
    return ops, expected


def verify(r, rt, expected):
    if not expected:
        return
    asc = r.q(rt['player'] + 0x418)
    ref = Reflection(r)
    abilities = next(f for f in ref.fields(r.q(asc + 16), True) if f['name'] == 'ActivatableAbilities')
    items = next(f for f in ref.fields(r.q(abilities['pointer'] + 0x70)) if f['name'] == 'Items')
    element = r.q(items['pointer'] + 0x78)
    stride = r.d(element + 0x34)
    fields = {f['name']: f['offset'] for f in ref.fields(r.q(element + 0x70))}
    ranks = {path: [] for path in expected}
    for entry in r.array(asc + abilities['offset'] + items['offset'], stride):
        ability = struct.unpack_from('<Q', entry, fields['Ability'])[0]
        if ability:
            path = ref.object_path(r.q(ability + 16))
            if path in ranks:
                ranks[path].append(struct.unpack_from('<i', entry, fields['Level'])[0])
    if any(ranks[path] != [rank] for path, rank in expected.items()):
        raise ValueError('Native mastery ability ranks did not verify')
