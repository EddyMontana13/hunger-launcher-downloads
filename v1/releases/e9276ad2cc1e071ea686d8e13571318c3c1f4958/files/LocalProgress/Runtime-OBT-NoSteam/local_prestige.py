"""Native prestige semantics. Pure planners; importing this module changes nothing.

Contract recovered from PrestigeConfirmationScreen and native success callback
RVA 0x56dd260 in BUILD: level 1, XP 0, prestige +1, clear five mastery trees
and three ability slots; retain quests, professions, discoveries and possessions.
Cross-hero eligibility at 0x5529e40 requires the source hero's prestige > 0 and
the receiving hero's reward unlock level. There is no cosmetic-derived cap.
"""
from copy import deepcopy
import hashlib
import re
from local_characters import HERO_IDS
from local_profile import canonical
from local_balance import state_for_xp

TREES=('PhysiologyTree','CunningTree','MartialTree','SurvivalTree','MeleeTree')
TOKEN=re.compile(r'[0-9a-f]{64}')
_runtime_rosters={}

def owner_stamp(reader,player):
    index=reader.d(player+12)
    if index>=reader.d(reader.base+0xa4ee744):raise ValueError('Retired ability owner')
    item=reader.q(reader.q(reader.base+0xa4ee730)+8*(index//65536))+24*(index%65536)
    if reader.q(item)!=player or reader.d(item+8)&0x10200000:raise ValueError('Retired ability owner')
    return (id(reader),player,index,reader.d(item+16),reader.q(player+24),reader.q(player+0x4b8))


def bind_roster(reader,player,payload):
    """Worker-owned cache, scoped to the exact Reader and PlayerState instance."""
    rows=roster(payload)
    key=owner_stamp(reader,player)
    _runtime_rosters[key]=rows


def bound_roster(reader,player,selected):
    key=owner_stamp(reader,player)
    rows=deepcopy(_runtime_rosters.get(key,[selected]))
    for i,row in enumerate(rows):
        if row['archetype']==selected['archetype']:rows[i]=deepcopy(selected)
    validate_roster(rows,selected)
    return rows


def validate_roster(rows,selected=None):
    if not isinstance(rows,list) or len(rows)>len(HERO_IDS):
        raise ValueError('Invalid account ability roster')
    seen=set()
    for row in rows:
        if not isinstance(row,dict) or set(row)!={'id','archetype','level','prestige'}:
            raise ValueError('Invalid roster fields')
        hero=row['archetype']
        if hero in seen or HERO_IDS.get(hero)!=row['id'] or type(row['id']) is not int:
            raise ValueError('Unknown or duplicate roster hero')
        if type(row['level']) is not int or not 1<=row['level']<=100:
            raise ValueError('Invalid roster level')
        if type(row['prestige']) is not int or not 0<=row['prestige']<=0xffffffff:
            raise ValueError('Invalid roster prestige')
        seen.add(hero)
    if selected is not None:
        found=[x for x in rows if x['archetype']==selected['archetype']]
        if found!=[selected]:raise ValueError('Current hero differs from its account roster')
    return rows


def roster(payload):
    selected=payload['selectedCharacter']
    rows=payload.get('abilityRoster',[selected])
    validate_roster(rows,selected)
    return deepcopy(rows)


def update_current(payload):
    """Refresh only this profile's row; never merge another connected player's roster."""
    if 'abilityRoster' not in payload:return payload
    rows=payload['abilityRoster'];validate_roster(rows)
    hero=payload['characterTag']
    payload['abilityRoster']=[deepcopy(payload['selectedCharacter']) if x['archetype']==hero else x for x in rows]
    validate_roster(payload['abilityRoster'],payload['selectedCharacter'])
    return payload


def from_store(store,payload):
    """Read independent slots from ONE local account store; never write them."""
    rows=[]
    for selected in store.roster():
        saved=store.load(selected)['payload'];s=saved['selectedCharacter']
        xp=saved['components']['experience']['ExperienceState']
        if (s['level'],s['prestige'])!=(xp['CurrentLevel'],xp['PrestigeLevel']):
            raise ValueError('Stored roster progression differs from experience')
        if s['archetype']!=payload['characterTag']:rows.append(deepcopy(s))
    rows.append(deepcopy(payload['selectedCharacter']))
    validate_roster(rows,payload['selectedCharacter'])
    return sorted(rows,key=lambda x:x['id'])


def validate_history(payload):
    history=payload.get('prestigeHistory',[])
    if not isinstance(history,list) or len(history)>4096:raise ValueError('Invalid prestige receipt history')
    ranks=set();requests=set()
    for row in history:
        if not isinstance(row,dict) or set(row)!={'rank','requestId','beforeSha256','psycheSeeds'}:
            raise ValueError('Invalid prestige receipt')
        rank=row['rank']
        if type(rank) is not int or not 1<=rank<=payload['selectedCharacter']['prestige'] or rank in ranks:
            raise ValueError('Invalid or duplicate earned prestige')
        if row['psycheSeeds']!=1 or type(row['psycheSeeds']) is not int:
            raise ValueError('Prestige awards exactly one Psyche Seed')
        for key in ('requestId','beforeSha256'):
            if not isinstance(row[key],str) or not TOKEN.fullmatch(row[key]):raise ValueError('Invalid prestige receipt hash')
        if row['requestId'] in requests:raise ValueError('Duplicate prestige request')
        ranks.add(rank);requests.add(row['requestId'])
    return history


def eligible_source(rows,hero,owner):
    validate_roster(rows)
    source=next((x for x in rows if x['archetype']==owner),None)
    return source is not None and (owner==hero or source['prestige']>0)


def seed_account(payload):
    """Account-scoped earned currency; older prestige is never retroactively granted."""
    value=payload.get('prestigeAccount')
    if not isinstance(value,dict) or set(value)!={'basePsycheSeeds','earned'}:
        raise ValueError('Prestige account balance is unavailable')
    base=value['basePsycheSeeds'];earned=value['earned']
    if type(base) is not int or not 0<=base<=0x7fffffff or not isinstance(earned,dict):
        raise ValueError('Invalid Psyche Seed balance')
    rows={x['archetype']:x for x in roster(payload)}
    for hero,count in earned.items():
        if hero not in rows or type(count) is not int or not 0<=count<=rows[hero]['prestige']:
            raise ValueError('Unearned prestige currency')
    if earned.get(payload['characterTag'],0)!=len(validate_history(payload)):
        raise ValueError('Prestige currency differs from receipts')
    total=base+sum(earned.values())
    if total>0x7fffffff:raise ValueError('Psyche Seed counter exhausted')
    return total


def prepare_account(store,payload,native_seeds):
    """Read account slots only; callers persist through their normal owned transaction."""
    result=deepcopy(payload);result['abilityRoster']=from_store(store,payload)
    sources=[store.load(s)['payload'] for s in store.roster() if s['archetype']!=payload['characterTag']]+[payload]
    accounts=[s['prestigeAccount'] for s in sources if 'prestigeAccount' in s]
    bases={a['basePsycheSeeds'] for a in accounts}
    if len(bases)>1:raise ValueError('Conflicting account currency origins')
    base=next(iter(bases)) if bases else native_seeds
    earned={}
    for s in sources:
        validate_history(s)
        if 'prestigeAccount' in s:seed_account(s)
        earned[s['characterTag']]=len(s.get('prestigeHistory',[]))
    result['prestigeAccount']=dict(basePsycheSeeds=base,earned=earned)
    seed_account(result)
    return result


def plan(payload,settings,request_id,expected_prestige,*,world):
    """One explicit confirmed request; no XP-overflow or automatic prestige.

    A durable caller must compare/commit this full snapshot atomically and keep
    the same request id when retrying. This function cannot dispatch game calls.
    """
    if world.casefold()!='chateau_p_wp':raise ValueError('Prestige requires Chateau')
    if not isinstance(request_id,str) or not TOKEN.fullmatch(request_id):raise ValueError('Invalid prestige request id')
    history=validate_history(payload)
    if any(x['requestId']==request_id for x in history):return deepcopy(payload),False
    selected=payload['selectedCharacter'];hero=payload['characterTag']
    seed_account(payload)
    if hero!=selected['archetype'] or HERO_IDS.get(hero)!=selected['id']:raise ValueError('Prestige hero mismatch')
    before=payload['components']['experience']['ExperienceState']
    if type(expected_prestige) is not int or expected_prestige!=before['PrestigeLevel']:
        raise ValueError('Stale prestige confirmation')
    if before!=state_for_xp(settings,before['CurrentExperience'],before['PrestigeLevel']):
        raise ValueError('Prestige experience is not coherent')
    cap=state_for_xp(settings,0xffffffff,before['PrestigeLevel'])
    if before['CurrentLevel']!=cap['CurrentLevel']:raise ValueError('Maximum level required')
    if (selected['level'],selected['prestige'])!=(before['CurrentLevel'],before['PrestigeLevel']):
        raise ValueError('Prestige profile metadata differs')
    if before['PrestigeLevel']==0xffffffff:raise ValueError('Prestige counter exhausted')
    if len(history)==4096:raise ValueError('Prestige receipt history requires archival')
    result=deepcopy(payload);result['abilityRoster']=roster(payload)
    after=state_for_xp(settings,0,before['PrestigeLevel']+1)
    result['components']['experience']['ExperienceState']=after
    result['selectedCharacter'].update(level=after['CurrentLevel'],prestige=after['PrestigeLevel'])
    mastery=result['components']['mastery']
    if set(mastery)!=set(TREES)|{'ResetCount'}:raise ValueError('Unreviewed mastery layout')
    for tree in TREES:
        if set(mastery[tree])!={'AllocatedPerks'}:raise ValueError('Unreviewed mastery tree')
        mastery[tree]['AllocatedPerks']=[]
    result['abilities']=[]
    result['prestigeHistory']=deepcopy(history)+[dict(rank=after['PrestigeLevel'],requestId=request_id,
        beforeSha256=hashlib.sha256(canonical(payload)).hexdigest(),psycheSeeds=1)]
    update_current(result)
    result['prestigeAccount']['earned'][hero]=len(result['prestigeHistory'])
    validate_history(result)
    seed_account(result)
    return result,True
