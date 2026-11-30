"""Owner-scoped progress primitives. No account, selection or party substitution.

Callers must bind the PlayerState to the native connection, serialize native
queues, and verify the complete readback before enabling durable saves.
"""
from copy import deepcopy
import struct
from local_profile import components, read_inventory, PROFILE_FIELDS
from profile_reflection import Reflection
from inventory_file import build, STATE_SIZES
from profile_payload import script_structs
from native_queue import operation


def owner_roots(a, context, ps):
    r=a.r; world,pc,states=context
    if ps not in states: raise ValueError('Player is absent from this session')
    pawn=a.ptr(ps,'PawnPrivate')
    if not pawn or a.ptr(pawn,'PlayerState')!=ps or r.q(r.q(pawn+0x20)+0x20)!=world:
        raise ValueError('Progress pawn is not owned by this player/world')
    if r.q(ps+0x4b0)!=r.q(pawn+0x9c8): raise ValueError('Progress hero mismatch')
    comp=components(r,a.f,pawn)
    rt=dict(player=ps,pawn=pawn,handler=r.q(ps+0x4e0),
            inventory=comp['PlayerInventory'],stash=comp['PlayerStash'],skin=comp['CharacterSkin'])
    for name in ('inventory','stash','skin'):
        if r.q(rt[name]+0xa8)!=pawn: raise ValueError('Foreign progress component')
    if r.q(rt['handler']+0xa8)!=ps or r.q(rt['handler']+0xb0)!=world:
        raise ValueError('Foreign quest handler')
    rt['manager']=r.q(rt['handler']+0x240)
    return rt


def capture_owned(r,rt):
    f=Reflection(r)
    from local_abilities import capture as capture_abilities
    return dict(inventory=read_inventory(r,rt['inventory'],rt['stash']),
        components={key:f.selected(r.q(rt['player']+off),names)
                    for key,(off,names) in PROFILE_FIELDS.items()},
        abilities=capture_abilities(r,rt))


def inventory_operations(r,rt,p,saved):
    # Import has to precede quest listeners, to avoid reporting saved possessions
    # as freshly acquired loot. Native import owns allocation and replication.
    if r.read(rt['pawn']+0x170,1)!=b'\x03': raise ValueError('Inventory import requires authority')
    if rt['manager']: raise ValueError('Guest quest listeners already initialized')
    before=read_inventory(r,rt['inventory'],rt['stash'])
    if any(before['inventories'].values()) or before['wealth'] or before['stashWealth']:
        raise ValueError('Refusing to replace an occupied guest inventory')
    if p.data: raise ValueError('Inventory must be first in the borrowed payload')
    types=script_structs(r,p.names,STATE_SIZES)
    if any(r.d(types[k]+0x58)!=v for k,v in STATE_SIZES.items()):
        raise ValueError('Saved item layout differs from the game')
    p.data.extend(build(saved['inventory'],p.base,types))
    return [operation(r.base+0x5680940,rt['inventory'],p.base,0),
            operation(r.base+0x56b5990,rt['stash'],p.base,0)]


def component_operations(r,rt,p,saved,keys=('mastery','profession','maps')):
    ops=[];f=p.ref
    def copy(field,dest,value):
        if f.value(field,dest)==value:return
        if r.name(r.q(r.q(field+8)))=='StructProperty':
            fields={x['name']:x for x in f.fields(r.q(field+0x70),True)}
            if set(value)-set(fields):raise ValueError('Unknown component fields')
            if 'IDCounter' in fields:
                arrays=[x for x in fields.values() if x['type']=='ArrayProperty']
                if len(arrays)!=1 or set(value)!={arrays[0]['name']} or fields['IDCounter']['offset']!=0x50:
                    raise ValueError('Unreviewed guest fast array layout')
                sub=arrays[0];address=dest+sub['offset'];before=f.value(sub['pointer'],address)
                if before:raise ValueError('Refusing to overwrite populated guest progression array')
                element=r.q(sub['pointer']+0x78)
                rep={x['name']:x['offset'] for x in f.fields(r.q(element+0x70),True)}
                if any(rep.get(k)!=v for k,v in [('ReplicationID',0),('ReplicationKey',4),('MostRecentArrayReplicationKey',8)]):
                    raise ValueError('Unreviewed guest fast array element')
                serial=struct.unpack('<i',r.read(dest+0x50,4))[0]
                rows=deepcopy(value[sub['name']])
                if serial<-1 or serial+len(rows)>=2147483647:raise ValueError('Guest replication counter exhausted')
                for row in rows:
                    serial+=1;row.update(ReplicationID=serial,ReplicationKey=0,MostRecentArrayReplicationKey=-1)
                ops.extend([
                    operation(r.q(r.q(sub['pointer'])+0xf0),sub['pointer'],address,p.property(sub['pointer'],rows),1),
                    operation(r.base+0x7ca20ba,dest+0x50,p.add(struct.pack('<i',serial)),4),
                    operation(r.base+0x4da23f0,dest)])
                return
            for name,item in value.items():
                sub=fields[name];copy(sub['pointer'],dest+sub['offset'],item)
        else:
            ops.append(operation(r.q(r.q(field)+0xf0),field,dest,p.property(field,value),1))
    for key in keys:
        obj=r.q(rt['player']+PROFILE_FIELDS[key][0])
        fields={x['name']:x for x in f.fields(r.q(obj+16),True)}
        for name,value in saved['components'][key].items():
            field=fields[name];before_count=len(ops);copy(field['pointer'],obj+field['offset'],value)
            if len(ops)!=before_count:
                index=struct.unpack('<H',r.read(field['pointer']+0x40,2))[0]
                if not 2<=index<=7 or not r.q(field['pointer']+0x38)&0x20:
                    raise ValueError('Guest property is not reviewed replicated state')
                ops.append(operation(r.base+0x213a0e0,obj,r.q(obj+0x38),index))
    if 'profession' in keys:
        from local_professions import refresh_operations
        ops.extend(refresh_operations(r,rt))
    return ops


def quest_operations(r,rt,p,saved):
    if rt['manager'] or r.read(rt['handler']+0x180,1)!=b'\0':
        raise ValueError('Refusing to initialize guest quests twice')
    gi=r.q(r.q(rt['handler']+0xb0)+0x228)
    systems={r.obj(r.q(at)):r.q(at+8) for at in p.ref.sparse(gi+0x108,24)}
    if not systems.get('QuestSubsystem'):raise ValueError('Quest subsystem not ready')
    from restore_profile import quest_line_operation
    ops=[operation(r.base+0x56e9010,rt['handler'],p.quests(saved['quests']),p.add(b'\0'*16)),
         quest_line_operation(r,p,rt['handler'],saved['questLines'])]
    for row in saved['quests']:
        if row['status']==1:
            # Native activation takes a pointer to the ability-system member and
            # a pointer to this handler. Do not borrow the retired local root.
            import struct
            handler_pointer=p.add(struct.pack('<Q',rt['handler']))
            ops.append(operation(r.base+0x570f740,rt['handler']+0x240,p.names.get(row['quest']),
                                 rt['player']+0x418,handler_pointer,deref=1,required_deref=1))
    return ops


def quest_account_guard(a,rt,selected):
    """Registration needs the hero id, although the retired account is absent.

    At 5733fed only the id at account+40 is used. For our validated queue's
    initialization call, take that id from the selected guest and continue at
    the native handler registration. No fake account or global owner is set.
    """
    from local_characters import HERO_IDS
    from network_progress_queue import PAGE
    r=a.r;ps=rt['player'];handler=rt['handler'];hero=r.name(r.q(ps+0x4b0))
    if selected['archetype']!=hero or HERO_IDS.get(hero)!=selected['id'] or a.phase!=8:
        raise ValueError('Quest account guard requires the selected network owner')
    signature=r.read(r.base+0x5733fed,4)
    if signature not in (bytes.fromhex('488b4040'),bytes.fromhex('cc8b4040')):
        raise ValueError('Quest account read instruction changed')
    gi=r.q(r.q(handler+0xb0)+0x228)
    systems={r.obj(r.q(at)):r.q(at+8) for at in a.f.sparse(gi+0x108,24)}
    subsystem=systems['QuestSubsystem']
    if r.read(r.base+0x57340b5,7)!=bytes.fromhex('488b87a0000000'):
        raise ValueError('Quest handler registration changed')
    gate=(f'(@rax == 0) & (@rsi == 0x{ps:x}) & (@rdi == 0x{subsystem:x}) & '
          f'(poi(@r14) == 0x{handler:x}) & (@$tid == 0x{a.thread:x}) & '
          f'(poi(0x10000070008) == 8) & (poi(0x{PAGE+8:x}) == 2) & '
          f'(poi(0x{PAGE+0x28:x}) == 0x{handler:x}) & (poi(0x{handler+0xa8:x}) == 0x{ps:x})')
    return (f'bu192 Hunger_Win64_Shipping+0x5733fed ".catch {{ .if ({gate}) {{ '
            f'eq @rdi+0xa8 0x{selected["id"]:x}; r rip=Hunger_Win64_Shipping+0x57340b5; '
            '.echo GUEST_QUEST_SELECTED_ID_WITHOUT_ACCOUNT; } }; g"\n')


def authority_quest_guard(a,rt):
    """Create the guest's quest services without replacing the host's UI owner.

    The native initializer registers one local handler in QuestSubsystem. That
    step belongs only to the host's local player. Its per-component managers,
    saved rows and native objective activation still run for the remote guest.
    """
    from network_progress_queue import PAGE
    r=a.r;handler=rt['handler'];ps=rt['player']
    if a.phase!=4 or r.read(ps+0x170,1)!=b'\x03' or r.q(handler+0xa8)!=ps:
        raise ValueError('Remote quest initializer requires the authority owner')
    context=a.world()
    if not context or a.ptr(context[1],'PlayerState')==ps:
        raise ValueError('Remote quest guard must not target the host')
    signature=r.read(r.base+0x56e909f,5)
    if signature not in (bytes.fromhex('e86cae0400'),bytes.fromhex('cc6cae0400')):
        raise ValueError('Quest local registration call changed')
    gi=r.q(r.q(handler+0xb0)+0x228)
    systems={r.obj(r.q(at)):r.q(at+8) for at in a.f.sparse(gi+0x108,24)}
    subsystem=systems['QuestSubsystem']
    gate=(f'(@rbx == 0x{handler:x}) & (@rcx == 0x{subsystem:x}) & (poi(@rdx) == 0x{handler:x}) & '
          f'(@$tid == 0x{a.thread:x}) & (poi(0x10000070008) == 4) & '
          f'(poi(0x{PAGE+8:x}) == 2) & (poi(0x{handler+0xa8:x}) == 0x{ps:x})')
    text=(f'bu193 Hunger_Win64_Shipping+0x56e909f ".catch {{ .if ({gate}) {{ '
          'r rip=Hunger_Win64_Shipping+0x56e90a4; .echo GUEST_QUEST_PRESERVING_HOST_UI_OWNER; } }; g"\n')
    return text,subsystem


def capture_quests(r,rt):
    manager=r.q(rt['handler']+0x240)
    if not manager or r.read(rt['handler']+0x180,1)!=b'\x01':
        raise ValueError('Guest quest restoration incomplete')
    value=Reflection(r).selected(manager,['LocalQuestProgression'])['LocalQuestProgression']
    return dict(quests=r.quest_rows(manager),
        questLines=[{'line':x['key']['TagName'],'quest':x['value']['TagName']}
                    for x in value['QuestLinesStatus']])


def merge_owned(previous,owned,quests=None):
    result=deepcopy(previous)
    for name in ('inventory','components','abilities'):
        result[name]=deepcopy(owned[name])
    if quests is not None:
        result.update(deepcopy(quests))
    xp=result['components']['experience']['ExperienceState']
    result['selectedCharacter'].update(level=xp['CurrentLevel'],prestige=xp['PrestigeLevel'])
    from local_prestige import update_current
    update_current(result)
    return result
