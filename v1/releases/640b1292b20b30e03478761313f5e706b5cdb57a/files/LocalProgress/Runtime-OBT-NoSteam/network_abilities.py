"""Authority ability primitives shared by guest import and earned level rewards.

These functions only inspect/build inputs. Call under a confirmed game-thread
pause after binding owner_key to the current connection/PlayerState stamps.
Actual activation, cooldowns and costs remain native GameplayAbilitySystem.
"""
from copy import deepcopy
import struct
from local_characters import HERO_IDS
from local_abilities import capture,reward_plan,restore_operations,verify,SLOTS


def validate_owner(r,rt,selected):
    hero=selected['archetype'];ps=rt['player']
    if HERO_IDS.get(hero)!=selected['id'] or r.name(r.q(ps+0x4b0))!=hero:
        raise ValueError('Progression identity is not this native character')
    if r.read(ps+0x170,1)!=b'\x03':
        raise ValueError('Only authority may grant gameplay abilities or XP')
    if r.q(rt['handler']+0xa8)!=ps:
        raise ValueError('Progression handler belongs to another player')
    asc=r.q(ps+0x418)
    if not asc or r.q(asc+0xa8)!=ps:
        raise ValueError('Gameplay ability system belongs to another player')
    return asc


def earned_slots(plan,hero,before_level,after_level,existing,*,roster=None):
    if after_level<before_level:raise ValueError('Level reward cannot lower level')
    result=deepcopy(existing);occupied=set()
    for row in result:
        slot=row['AbilitySlotType']['TagName']
        owner=row['AbilityOwner']['TagName']
        from local_prestige import eligible_source
        if (slot not in SLOTS or slot in occupied or
                (owner!=hero and (roster is None or not eligible_source(roster,hero,owner)))):
            raise ValueError('Invalid or foreign existing ability slot')
        occupied.add(slot)
    for reward in plan:
        if reward['owner']!=hero:raise ValueError('Foreign ability reward asset')
        if (before_level<reward['requiredLevel']<=after_level and
                reward['eligible'] and reward['automatic'] and reward['slot'] not in occupied):
            result.append({'AbilitySlotType':{'TagName':reward['slot']},'AbilityOwner':{'TagName':hero}})
            occupied.add(reward['slot'])
    return sorted(result,key=lambda row:SLOTS.index(row['AbilitySlotType']['TagName']))


def level_operations(r,p,rt,selected,before_level,after_level):
    validate_owner(r,rt,selected)
    if after_level==before_level:return [],None
    hero=selected['archetype'];plan=reward_plan(r,hero,after_level)
    from local_prestige import bound_roster
    rows=bound_roster(r,rt['player'],selected)
    slots=earned_slots(plan,hero,before_level,after_level,capture(r,rt),roster=rows)
    updated=dict(selected,level=after_level)
    return restore_operations(r,rt,p,hero,after_level,slots,network_identity=updated,roster=rows)


def activation_snapshot(r,rt):
    """Read native granted specs/activation counts; no simulated activation.

    Capture before/after a real user input on host and guest to distinguish
    replicated slot icons from an actual activated authority GAS spec.
    """
    from profile_reflection import Reflection
    f=Reflection(r);asc=r.q(rt['player']+0x418)
    outer=next(x for x in f.fields(r.q(asc+16),True) if x['name']=='ActivatableAbilities')
    items=next(x for x in f.fields(r.q(outer['pointer']+0x70)) if x['name']=='Items')
    inner=r.q(items['pointer']+0x78);stride=r.d(inner+0x34)
    fields={x['name']:x for x in f.fields(r.q(inner+0x70),True)}
    if not {'Handle','Ability','ActiveCount'}<=set(fields):
        raise ValueError('Native activation observation layout is unavailable')
    out=[]
    address=asc+outer['offset']+items['offset']
    for i in range(len(r.array(address,stride,4096))):
        at=r.q(address)+i*stride
        ability=r.q(at+fields['Ability']['offset'])
        if not ability:continue
        handle=fields['Handle'];handle_fields=f.fields(r.q(handle['pointer']+0x70),True)
        if len(handle_fields)!=1 or handle_fields[0]['type']!='IntProperty':
            raise ValueError('Native gameplay ability handle layout changed')
        count=f.value(fields['ActiveCount']['pointer'],at+fields['ActiveCount']['offset'])
        out.append(dict(handle=struct.unpack('<i',r.read(at+handle['offset']+handle_fields[0]['offset'],4))[0],
            abilityClass=f.object_path(r.q(ability+16)),activeCount=count))
    return dict(slots=capture(r,rt),specs=out)
