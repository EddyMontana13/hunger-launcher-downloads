"""Explicit, user-approved local XP policy plus engine-owned native inputs.

This curve/rate table is a local design, not recovered server balance. Native
event names, extraction multipliers and asset-defined unlock levels are retained.
No runtime writes or calls occur here: callers own safe queue execution/commit.
"""
from bisect import bisect_right
from copy import deepcopy
import math
import struct
from native_queue import operation
from profile_reflection import Reflection

POLICY_ID = 'moderate-local-v1'
MAX_LEVEL = 100


def level_thresholds():
    # Level1 = 0. Each next level needs 500 + 100*(current level-1) XP.
    result = [0]
    for level in range(1, MAX_LEVEL):
        result.append(result[-1] + 500 + 100*(level-1))
    return result


def event_amounts():
    prefix = 'Experience.Event.'
    rates = {
        'DownPlayer': 0, 'KillPlayer': 100, 'RevivePlayer': 50,
        'KillDreg': 20, 'KillIronDreg': 35, 'KillBrute': 100,
        'KillShambler': 20, 'KillIronShambler': 35, 'KillDrooler': 40,
        'KillHowler': 40, 'KillStalker': 60, 'KillSleeper': 30,
        'KillThrasher': 100, 'KillWaif': 30, 'KillBloat': 50,
        'LivingTimer': 0, 'SuccessfulExtraction': 100,
        'ExtractArtifact': 100, 'ExtractLegendary': 50, 'ExtractEpic': 25,
        'ExtractRare': 10, 'ExtractUncommon': 3, 'ExtractCommon': 1,
        'QuestStarted': 0,
    }
    for difficulty, amount in zip(('VeryEasy','Easy','Medium','Hard','VeryHard'),
                                  (50,100,150,250,400)):
        rates['Quest.'+difficulty] = amount
        for category in ('Discover','Study','Location'):
            rates[category+'.'+difficulty] = max(10, amount//2)
    # Cosmetic events describe notifications, not additional progression awards.
    for suffix in ('ExtractionPointOpen','ExpeditionStart','TeammateKilled',
                   'TeammateRevived','TeammateDowned','PlayerDamaged'):
        rates['Cosmetic.'+suffix] = 0
    return {prefix+k:v for k,v in rates.items()}


def validate_settings(settings):
    levels = settings['Levels']
    cap = settings['DevLevelCap']
    if not 2 <= len(levels) <= 1000 or levels[0] != 0:
        raise ValueError('XP curve must start at zero and contain multiple levels')
    if any(type(x) is not int or not 0 <= x <= 0xffffffff for x in levels):
        raise ValueError('XP thresholds must be uint32')
    if any(b <= a for a,b in zip(levels,levels[1:])):
        raise ValueError('XP thresholds must increase strictly')
    if type(cap) is not int or cap < 0 or cap == 1:
        raise ValueError('Invalid native level cap')
    multipliers = settings['PartySizeMultiplier']
    if len(multipliers) != 3 or any(not math.isfinite(x) or x <= 0 for x in multipliers):
        raise ValueError('Three positive party multipliers are required')
    for key in ('GlobalMultiplier','ExtractionMultiplier','FailedExtractionMultiplier'):
        value = settings[key]
        if not math.isfinite(value) or value < 0 or (key == 'GlobalMultiplier' and value == 0):
            raise ValueError('Invalid XP multiplier')
    events = settings['ExperienceEvents']
    tags = [x['Tag']['TagName'] for x in events]
    if not events or len(set(tags)) != len(tags):
        raise ValueError('Unique native XP event rows are required')
    if any(type(x['Amount']) is not int or not 0 <= x['Amount'] <= 0xffffffff for x in events):
        raise ValueError('XP event amounts must be uint32')
    return settings


def build_settings(original, known_names):
    """Install only into the absent server tables; do not replace other balance."""
    known = {x.casefold() for x in known_names}
    rates = event_amounts()
    missing = sorted(set(x.casefold() for x in rates)-known)
    if missing:
        raise ValueError('Native XP event tags are missing: '+str(missing))
    result = deepcopy(original)
    if any(result[x] for x in ('Levels','PartySizeMultiplier','ExperienceEvents')):
        validate_settings(result)
        return result, False
    result['Levels'] = level_thresholds()
    result['PartySizeMultiplier'] = [1.0,1.0,1.0]
    result['DevLevelCap'] = MAX_LEVEL
    result['ExperienceEvents'] = [
        {'Tag':{'TagName':tag}, 'Amount':amount, 'AffectedByTeamSize':False}
        for tag,amount in rates.items()]
    return validate_settings(result), True


def settings_location(r,rt):
    world = r.q(rt['handler']+0xb0)
    state = r.q(world+0x1b0)
    component = r.q(state+0x348) if state else 0
    if not component:
        raise ValueError('Native ExperienceSettings component is absent')
    f = Reflection(r)
    field = next(x for x in f.fields(r.q(component+16),True)
                 if x['name']=='ExperienceSettings')
    return component, field, f.value(field['pointer'],component+field['offset'])


def restore_operations(r,p,rt):
    component,field,original = settings_location(r,rt)
    settings,changed = build_settings(original,p.names.by_text)
    ops=[]
    if changed:
        # Copy only reflected policy leaves. Preserve native internal caches and
        # existing multipliers, including unreflected members inside this struct.
        fields={x['name']:x for x in p.ref.fields(r.q(field['pointer']+0x70),True)}
        for name in ('Levels','PartySizeMultiplier','ExperienceEvents','DevLevelCap'):
            leaf=fields[name];ptr=leaf['pointer'];source=p.property(ptr,settings[name])
            ops.append(operation(r.q(r.q(ptr)+0xf0),ptr,
                                 component+field['offset']+leaf['offset'],source,1))
    return ops,{'policyId':POLICY_ID if changed or settings['Levels']==level_thresholds() else 'existing-native',
                'installed':changed,'settings':settings,
                'notice':'Locally designed XP values; native ability unlock rewards are unchanged.'}


def planned_settings(r,rt,names=None):
    """Read-only plan for normalizing a save before restore inputs are built."""
    from profile_payload import Names
    _,_,original=settings_location(r,rt)
    if names is None:names=Names(r)
    settings,_=build_settings(original,names.by_text)
    return settings


def state_for_xp(settings,xp,prestige):
    validate_settings(settings)
    if type(xp) is not int or not 0 <= xp <= 0xffffffff:
        raise ValueError('XP must be uint32')
    if type(prestige) is not int or not 0 <= prestige <= 0xffffffff:
        raise ValueError('Prestige must be uint32')
    levels=settings['Levels']
    cap=settings['DevLevelCap']
    if cap>0:levels=levels[:cap]
    xp=min(xp,levels[-1])
    level=bisect_right(levels,xp)
    remaining=levels[level]-xp if level<len(levels) else 0
    return {'ExperienceToNextLevel':remaining,'CurrentExperience':xp,
            'CurrentLevel':level,'PrestigeLevel':prestige}


def normalize_payload(payload,settings):
    """Predict full XP state before strict restore comparison; never add XP."""
    before=payload['components']['experience']['ExperienceState']
    after=state_for_xp(settings,before['CurrentExperience'],before['PrestigeLevel'])
    payload['components']['experience']['ExperienceState']=after
    payload['selectedCharacter']['level']=after['CurrentLevel']
    payload['selectedCharacter']['prestige']=after['PrestigeLevel']
    from local_prestige import update_current
    update_current(payload)
    return {'before':before,'after':after,'changed':before!=after}


def apply_gain_payload(payload,settings,delta_xp):
    """Semantic counterpart used only before atomic raid outcome settlement."""
    if type(delta_xp) is not int or not 0<=delta_xp<=0xffffffff:
        raise ValueError('XP award must be uint32')
    before=payload['components']['experience']['ExperienceState']
    total=before['CurrentExperience']+delta_xp
    if total>0xffffffff:raise ValueError('XP award overflows uint32')
    after=state_for_xp(settings,total,before['PrestigeLevel'])
    if after['CurrentLevel']<before['CurrentLevel']:raise ValueError('XP award would lower level')
    payload['components']['experience']['ExperienceState']=after
    payload['selectedCharacter']['level']=after['CurrentLevel']
    payload['selectedCharacter']['prestige']=after['PrestigeLevel']
    from local_prestige import update_current
    update_current(payload)
    return {'before':before,'after':after,'requestedXp':delta_xp,
            'awardedXp':after['CurrentExperience']-before['CurrentExperience'],
            'levelsGained':after['CurrentLevel']-before['CurrentLevel']}


def gain_operations(r,p,rt,delta_xp):
    """Prepare one coordinator-owned XP transaction, using installed settings.

    Caller must hold its transaction lock and compare live state to report before
    dispatch. This API does not make duplicate external awards safe on its own.
    """
    if type(delta_xp) is not int or not 0 <= delta_xp <= 0xffffffff:
        raise ValueError('XP award must be uint32')
    _,_,settings=settings_location(r,rt)
    validate_settings(settings)
    experience=r.q(rt['player']+0x4c8)
    field=next(x for x in p.ref.fields(r.q(experience+16),True)
               if x['name']=='ExperienceState')
    before=p.ref.value(field['pointer'],experience+field['offset'])
    if before['CurrentExperience']+delta_xp>0xffffffff:
        raise ValueError('XP award overflows uint32')
    after=state_for_xp(settings,before['CurrentExperience']+delta_xp,before['PrestigeLevel'])
    if after['CurrentLevel']<before['CurrentLevel']:
        raise ValueError('XP gain would lower the existing level; migrate balance first')
    source=p.property(field['pointer'],after)
    ops=[operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],
                   experience+field['offset'],source,1)]
    from local_characters import experience_refresh_operations
    ops.extend(experience_refresh_operations(r,rt,p))
    # Keep menu/roster metadata aligned with the component, without changing id.
    summary=p.add(struct.pack('<II',after['CurrentLevel'],after['PrestigeLevel']))
    ops.append(operation(r.base+0x7cc647a,rt['account']+0x50,summary,8))
    ability_report=None
    if after['CurrentLevel']>before['CurrentLevel']:
        from local_abilities import capture, reward_plan, restore_operations as ability_operations
        hero=r.name(r.q(rt['player']+0x4b8));slots=capture(r,rt)
        occupied={row['AbilitySlotType']['TagName'] for row in slots}
        for reward in reward_plan(r,hero,after['CurrentLevel']):
            if (before['CurrentLevel']<reward['requiredLevel']<=after['CurrentLevel']
                    and reward['automatic'] and reward['slot'] not in occupied):
                slots.append({'AbilitySlotType':{'TagName':reward['slot']},
                              'AbilityOwner':{'TagName':hero}})
        extra,ability_report=ability_operations(r,rt,p,hero,after['CurrentLevel'],slots)
        ops.extend(extra)
    return ops,{'before':before,'after':after,'requestedXp':delta_xp,
                'awardedXp':after['CurrentExperience']-before['CurrentExperience'],
                'levelsGained':after['CurrentLevel']-before['CurrentLevel'],
                'abilities':ability_report}
