"""Local semantic ability slots; use native eligibility and gameplay grant code.
Only builds owned native-copy operations; never writes runtime memory on import.
"""
import struct
from native_queue import operation
from profile_reflection import Reflection
from local_characters import verify_identity
SLOTS=('Ability.Type.Passive','Ability.Type.Tactical','Ability.Type.Ultimate')

def desired_slots(plan,hero,saved_slots=None,autoequip=True,*,roster=None):
    from local_prestige import eligible_source
    eligible={(x['slot'],x['owner']):x for x in plan if x['eligible']}
    desired=[];seen=set()
    if saved_slots is None:
        return [{'AbilitySlotType':{'TagName':x['slot']},'AbilityOwner':{'TagName':hero}}
                for x in plan if x['owner']==hero and x['eligible'] and x['automatic'] and autoequip]
    for row in saved_slots:
        slot=row['AbilitySlotType']['TagName'];owner=row['AbilityOwner']['TagName']
        if slot not in SLOTS or slot in seen:raise ValueError('Invalid or duplicate ability slot')
        seen.add(slot)
        if owner in (None,'None',''):continue
        if (slot,owner) not in eligible or (owner!=hero and (roster is None or not eligible_source(roster,hero,owner))):
            raise ValueError('Saved ability is not earned by this character account')
        desired.append({'AbilitySlotType':{'TagName':slot},'AbilityOwner':{'TagName':owner}})
    return sorted(desired,key=lambda x:SLOTS.index(x['AbilitySlotType']['TagName']))

def normalize_profile_abilities(r,rt,payload):
    hero=payload['characterTag'];level=payload['components']['experience']['ExperienceState']['CurrentLevel']
    if verify_identity(r,rt)['archetype']!=hero:raise ValueError('Ability profile and active hero differ')
    from local_prestige import roster
    rows=roster(payload);plan=account_plan(r,hero,level,rows)
    payload['abilities']=desired_slots(plan,hero,payload.get('abilities'),roster=rows)
    return {'plan':plan,'expectedSlots':payload['abilities']}

def capture(r,rt):
    asc=r.q(rt['player']+0x418)
    rows=Reflection(r).selected(asc,['AbilitySlotsState'])['AbilitySlotsState']['Slots']
    rows=[x for x in rows if x['AbilityOwner']['TagName'] not in (None,'None','')]
    return sorted(rows,key=lambda x:SLOTS.index(x['AbilitySlotType']['TagName']))

def reward_plan(r,hero,level,*,_classes=None,_rewards=None):
    """Read unlock levels and slot tags from this build's loaded native rewards."""
    f=Reflection(r);short=hero.rsplit('.',1)[-1];master=0
    chunks=r.q(r.base+0xa4ee730);count=r.d(r.base+0xa4ee744)
    for first in range(0,count,65536):
        raw=r.read(r.q(chunks+8*(first//65536)),min(65536,count-first)*24)
        for off in range(0,len(raw),24):
            o,flags=struct.unpack_from('<QI',raw,off)
            if not o or flags&0x10200000:continue
            if r.obj(o)==short and r.obj(r.q(o+16))=='MasterCharacterData':master=o;break
        if master:break
    if not master:raise ValueError('Selected hero reward data is not loaded')
    fields={x['name']:x for x in f.fields(r.q(master+16),True)}
    general=r.q(master+fields['General']['offset']) if 'General' in fields else 0
    if general and f.selected(general,['ArchetypeId'])['ArchetypeId']['TagName']!=hero:
        raise ValueError('Hero reward source identity mismatch')
    rewards=r.q(master+fields['Rewards']['offset'])
    if not rewards:raise ValueError('Hero rewards missing')
    fld=next(x for x in f.fields(r.q(rewards+16),True) if x['name']=='LevelRewards')
    fp=fld['pointer'];value_offset,_,_,stride=struct.unpack('<4i',r.read(fp+0x80,16))
    out=[]
    for row in f.sparse(rewards+fld['offset'],stride):
        required=r.d(row)
        for raw in r.array(row+value_offset,8):
            reward=struct.unpack('<Q',raw)[0]
            if not reward or r.obj(r.q(reward+16))!='AbilityReward':continue
            ability_class=r.q(reward+0x80);cdo=r.q(ability_class+0x110) if ability_class else 0
            if not cdo:raise ValueError('Reward ability class is not initialized')
            tags=f.selected(cdo,['AbilityTags'])['AbilityTags']['GameplayTags']
            slots=[x['TagName'] for x in tags if x['TagName'] in SLOTS]
            if len(slots)!=1:raise ValueError('Ambiguous native ability slot')
            ability_path=f.object_path(ability_class)
            if _rewards is not None:_rewards[f.object_path(reward)]=reward
            if _classes is not None:
                # The reward already owns the exact loaded class. Do not enumerate
                # every UObject and build thousands of unrelated class paths while
                # the game thread is paused for this owner's import.
                if r.obj(r.q(ability_class+16)) not in ('Class','BlueprintGeneratedClass'):
                    raise ValueError('Reward ability is not a loaded class')
                previous=_classes.setdefault(ability_path,ability_class)
                if previous!=ability_class:raise ValueError('Ambiguous loaded reward class')
            out.append({'slot':slots[0],'owner':hero,'requiredLevel':required,
                'reward':f.object_path(reward),'abilityClass':ability_path,
                'automatic':bool(r.read(reward+0x88,1)[0]),'eligible':required<=level})
    if len({x['slot'] for x in out})!=len(out):raise ValueError('Duplicate ability reward slot')
    return sorted(out,key=lambda x:x['requiredLevel'])

def account_plan(r,hero,level,roster,*,_classes=None,_rewards=None):
    from local_prestige import validate_roster,eligible_source
    validate_roster(roster)
    if not any(x['archetype']==hero for x in roster):raise ValueError('Account roster misses selected hero')
    result=[]
    for row in roster:
        owner=row['archetype']
        if eligible_source(roster,hero,owner):
            result.extend(reward_plan(r,owner,level,_classes=_classes,_rewards=_rewards))
    return result


def restore_operations(r,rt,p,character,level,saved_slots=None,*,autoequip=True,network_identity=None,roster=None,replace=False):
    """Restore this hero's available tags and equipped slots after XP restore.
    Parent supplies only this owner's validated roster, never the party roster.
    Replacement is restricted to a deliberate transaction in Chateau.
    Caller queues this after coherent XP restore. Native menu slot setter cannot
    restore a living raid pawn, so restore uses the same GAS grant+handle binding
    primitives, gated by the actual selected hero's native reward assets here.
    """
    if network_identity is None:
        selected=verify_identity(r,rt)
    else:
        from local_characters import HERO_IDS
        selected=network_identity
        if (HERO_IDS.get(selected['archetype'])!=selected['id'] or
                r.name(r.q(rt['player']+0x4b8))!=selected['archetype'] or
                r.q(rt['handler']+0xa8)!=rt['player']):
            raise ValueError('Guest ability owner differs from login identity')
    hero=selected['archetype']
    if character!=hero:raise ValueError('Ability profile and active hero differ')
    if type(level) is not int or not 1<=level<=100:raise ValueError('Invalid level')
    asc=r.q(rt['player']+0x418);f=p.ref
    field=next(x for x in f.fields(r.q(asc+16),True) if x['name']=='UserCharactersTags')
    if roster is None:
        from local_prestige import bound_roster
        roster=bound_roster(r,rt['player'],dict(selected,level=level,prestige=r.d(r.q(rt['player']+0x4c8)+0xfc)))
    from local_prestige import validate_roster
    validate_roster(roster)
    source=p.property(field['pointer'],[{'TagName':row['archetype']} for row in roster])
    ops=[operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],asc+field['offset'],source,1)]
    classes={}
    plan=account_plan(r,hero,level,roster,_classes=classes)
    desired=desired_slots(plan,hero,saved_slots,autoequip,roster=roster)
    existing=capture(r,rt)
    # Removing/replacing active abilities needs the menu's native cancellation
    # route. Restore only permits adding missing slots or rebinding the same hero.
    if not replace and any(x not in desired and x['AbilityOwner']['TagName'] not in (None,'None','') for x in existing):
        raise ValueError('Active ability removal is not a profile restore operation')
    specs=_ability_specs(r,asc)
    fn=_function(r,r.q(asc+16),'K2_GiveAbility')
    process=r.q(r.q(asc)+0x260)
    if process!=r.base+0x15a4640:raise ValueError('Unreviewed native ProcessEvent implementation')
    fields={x['name']:x for x in f.fields(fn)}
    expected={'AbilityClass':(0,8),'Level':(8,4),'InputID':(12,4),'ReturnValue':(16,4)}
    if {n:(v['offset'],v['size']) for n,v in fields.items()}!=expected:
        raise ValueError('Native GiveAbility parameters changed')
    if r.read(rt['player']+0x170,1)!=b'\x03':raise ValueError('Native ability restore requires local authority')
    if replace:
        world=r.q(rt['handler']+0xb0)
        if r.obj(world).casefold()!='chateau_p_wp':raise ValueError('Ability replacement requires Chateau')
        handles={r.name(r.q(row)):r.d(row+8) for row in f.sparse(asc+0x1550,20)}
        keep={classes[next(x for x in plan if (x['slot'],x['owner'])==
            (row['AbilitySlotType']['TagName'],row['AbilityOwner']['TagName']))['abilityClass']] for row in desired}
        removed=set()
        for row in existing:
            if row in desired:continue
            slot=row['AbilitySlotType']['TagName'];handle=handles.get(slot)
            matches=[x for x in specs if x['handle']==handle]
            if len(matches)!=1:raise ValueError('Replaced slot lacks a unique native handle')
            if matches[0]['class'] not in keep and handle not in removed:
                ops.append(operation(r.base+0x4d837f0,asc,p.add(struct.pack('<i',handle))))
                removed.add(handle)
            slot_ptr=p.add(struct.pack('<Q',p.names.get(slot)))
            ops.extend([operation(r.base+0x5544c40,asc+0x1540,slot_ptr,p.add(b'\0'*8)),
                        operation(r.base+0x5544d00,asc+0x1540,slot_ptr,p.add(struct.pack('<i',-1)))])
        specs=[x for x in specs if x['handle'] not in removed]
    grants=[]
    for row in desired:
        slot=row['AbilitySlotType']['TagName'];owner=row['AbilityOwner']['TagName']
        reward=next(x for x in plan if x['slot']==slot and x['owner']==owner)
        ability_class=classes.get(reward['abilityClass'])
        if not ability_class:raise ValueError('Earned ability class is not loaded')
        matches=[x for x in specs if x['class']==ability_class]
        if len(matches)>1:raise ValueError('Duplicate existing native gameplay ability')
        slot_ptr=p.add(struct.pack('<Q',p.names.get(slot)))
        owner_ptr=p.add(struct.pack('<Q',p.names.get(owner)))
        ops.append(operation(r.base+0x5544c40,asc+0x1540,slot_ptr,owner_ptr))
        if matches:
            handle_ptr=p.add(struct.pack('<i',matches[0]['handle']))
        else:
            params=p.add(struct.pack('<Qiii4x',ability_class,1,-1,-1))
            ops.append(operation(process,asc,fn,params))
            handle_ptr=params+16
        ops.append(operation(r.base+0x5544d00,asc+0x1540,slot_ptr,handle_ptr))
        grants.append({'slot':slot,'abilityClass':reward['abilityClass'],'alreadyGranted':bool(matches)})
    ops.append(operation(r.base+0x5539f20,asc))
    if network_identity is not None:
        ops.extend(replication_operations(r, f, rt, asc))
    return ops,{'plan':plan,'expectedSlots':desired,'grants':grants}

def has_network_driver(r, reflection, rt):
    world=r.q(rt['handler']+0xb0)
    if not world:raise ValueError('Ability world is no longer available')
    fields={x['name']:x for x in reflection.fields(r.q(world+16),True)}
    driver=fields.get('NetDriver')
    if not driver or driver['type']!='ObjectProperty' or driver['size']!=8:
        raise ValueError('Ability world NetDriver layout changed')
    return bool(r.q(world+driver['offset']))


def replication_operations(r, reflection, rt, asc):
    """Explicit owner identity also serves solo prestige; it is not a net mode.

    Standalone worlds have no replication driver and need no dirty notifications.
    Keep the exact reviewed replication checks for actual network worlds.
    """
    if not has_network_driver(r, reflection, rt):return []
    replicated={x['name']:x for x in reflection.fields(r.q(asc+16),True)}
    ops=[]
    for name,index in (('AbilitySlotsState',18),('UserCharactersTags',19)):
        prop=replicated[name]['pointer']
        actual=int.from_bytes(r.read(prop+0x40,2),'little')
        if actual!=index or not r.q(prop+0x38)&0x20:
            raise ValueError('Guest ability replication layout changed: '+name+' index='+str(actual))
        ops.append(operation(r.base+0x212dfb0,asc,r.q(asc+0x38),index))
    return ops

def _function(r,cls,name):
    while cls:
        fn=r.q(cls+0x48)
        while fn:
            if r.obj(fn)==name:return fn
            fn=r.q(fn+0x28)
        cls=r.q(cls+0x40)
    raise ValueError('Required native function absent: '+name)

def _loaded_classes(r):
    from local_appearance import _objects
    for obj in _objects(r):
        if r.obj(r.q(obj+16)) in ('Class','BlueprintGeneratedClass'):yield obj

def _ability_specs(r,asc):
    f=Reflection(r)
    field=next(x for x in f.fields(r.q(asc+16),True) if x['name']=='ActivatableAbilities')
    items=next(x for x in f.fields(r.q(field['pointer']+0x70)) if x['name']=='Items')
    inner=r.q(items['pointer']+0x78);stride=r.d(inner+0x34)
    props={x['name']:x['offset'] for x in f.fields(r.q(inner+0x70))}
    out=[]
    for raw in r.array(asc+field['offset']+items['offset'],stride):
        ability=struct.unpack_from('<Q',raw,props['Ability'])[0]
        if ability:out.append({'class':r.q(ability+16),
                              'handle':struct.unpack_from('<i',raw,props['Handle'])[0]})
    return out

def verify(r,rt,expected):
    actual=capture(r,rt);asc=r.q(rt['player']+0x418);f=Reflection(r)
    specs=_ability_specs(r,asc)
    paths={f.object_path(x['class']) for x in specs if x['handle']>=0}
    if actual!=expected['expectedSlots']:raise ValueError('Native ability slot readback differs')
    for grant in expected.get('grants',[]):
        if grant['abilityClass'] not in paths:raise ValueError('Native gameplay ability was not granted')
        handles={r.name(r.q(row)):r.d(row+8) for row in f.sparse(asc+0x1550,20)}
        wanted=[x['handle'] for x in specs if f.object_path(x['class'])==grant['abilityClass']]
        if handles.get(grant['slot']) not in wanted:raise ValueError('Ability slot handle was not bound')
    if expected.get('masteries'):
        from local_mastery import verify as verify_masteries
        verify_masteries(r, rt, expected['masteries'])
    return {'slots':actual,'nativeGrantsVerified':len(expected.get('grants',[]))}
