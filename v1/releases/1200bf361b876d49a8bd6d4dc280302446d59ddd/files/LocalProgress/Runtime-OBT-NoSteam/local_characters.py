"""Local-only character selection retained across TutorialBackend replacement.
No game memory is written by importing or generating this module.
Hooks target reviewed instructions in BUILD; root launcher validates full executable hash.
"""
import struct
from pathlib import Path
CONTROL=0x10000140000
MAGIC=0x4c4f43414c484552
RECORD=CONTROL+0x40
HEROES=('Marie','Gabriel','Eva','Hugo','Otto','Serine','Ivan','Gerard','Delphine','Brico','Bijou','Iskandar')
HERO_IDS={f'Character.Hero.{name}':i+1 for i,name in enumerate(HEROES)}

def startup_text():
    # BP58 replaces the old logging-only setter breakpoint. Copy only plain scalar
    # UserCharacter data; no UObject/FString or transient heap ownership crosses maps.
    q=lambda x:f'poi(0x{x:x})'
    lines=[f'.dvalloc /b 0x{CONTROL:x} 0x1000',f'eq 0x{CONTROL:x} 0x{MAGIC:x}',f'eq 0x{CONTROL+8:x} 0']
    select=f'.if (@$t8 != 5) {{ g; }} .else {{ eq 0x{CONTROL+8:x} 0; '
    for i,_ in enumerate(HEROES):
        select+=f'.if (poi(@rdx+8) == poi(Hunger_Win64_Shipping+0x{0xa703820+8*i:x})) {{ eq @rdx 0x{i+1:x}; eq 0x{CONTROL+8:x} 1; }}; '
    select+=f'.if ({q(CONTROL+8)} == 1) {{ '
    for off in range(0,40,8):select+=f'eq 0x{RECORD+off:x} poi(@rdx+0x{off:x}); '
    select+=f'eq 0x{CONTROL+0x10:x} ({q(CONTROL+0x10)}+1); .echo LOCAL_HERO_SELECTED; }} .else {{ .echo LOCAL_HERO_UNSUPPORTED; }}; g; }}'
    lines.append(f'bu58 Hunger_Win64_Shipping+0x55ec1d0 "{select}"')
    restore=f'.if ((@$t8 == 6) & ({q(CONTROL+8)} == 1)) {{ '
    for off in range(0,40,8):restore+=f'eq @rbx+0x{0x40+off:x} {q(RECORD+off)}; '
    restore+=f'eq 0x{CONTROL+0x18:x} ({q(CONTROL+0x18)}+1); .echo LOCAL_HERO_RESTORED_BEFORE_PLAYER_INIT; }}; g'
    lines.append(f'bu120 Hunger_Win64_Shipping+0x55db042 "{restore}"')
    # Readback marker happens after real player-state field assignment, before its
    # native change handler; never write the PS directly here.
    verify=f'.if ((@$t8 == 6) & ({q(CONTROL+8)} == 1)) {{ eq 0x{CONTROL+0x20:x} @rbx; eq 0x{CONTROL+0x28:x} poi(@rbx+0x4b8); .if (poi(@rbx+0x4b8) != {q(RECORD+8)}) {{ .echo LOCAL_HERO_IDENTITY_MISMATCH; }}; }}; g'
    lines.append(f'bu121 Hunger_Win64_Shipping+0x56d838d "{verify}"')
    if any(len(line)>2048 for line in lines):raise ValueError('Debugger command length exceeded')
    return '\n'.join(lines)+'\n'

def selected_character(r):
    if r.q(CONTROL)!=MAGIC or r.q(CONTROL+8)!=1:raise ValueError('No validated local hero selection')
    ident,tag,level,prestige,party,updated=struct.unpack('<QQIIQq',r.read(RECORD,40))
    name=r.name(tag)
    if HERO_IDS.get(name)!=ident:raise ValueError('Local hero identity/index mismatch')
    return {'id':ident,'archetype':name,'level':level,'prestige':prestige}

def verify_identity(r,rt):
    selected=selected_character(r)
    actual=r.name(r.q(rt['player']+0x4b8))
    if actual!=selected['archetype']:raise ValueError(f'Player identity {actual} differs from selection {selected["archetype"]}')
    if r.name(r.q(rt['account']+0x48))!=actual or r.q(rt['account']+0x40)!=selected['id']:
        raise ValueError('Local account and player identity differ')
    return selected

if __name__=='__main__':
    p=Path(__file__).with_name('local-characters-startup.txt');p.write_text(startup_text(),encoding='ascii');print(p)

def fresh_payload(r):
    """Capture a freshly spawned selected hero before any saved progress is copied.
    Quest initialization belongs to the caller; no completed quests are inherited.
    Zero XP threshold is kept explicitly until native/server balance is available.
    """
    from local_profile import roots,read_inventory,PROFILE_FIELDS
    from profile_reflection import Reflection
    rt=roots(r,require_ready=False);f=Reflection(r)
    if rt['manager']:raise ValueError('Fresh hero snapshot must precede quest initialization')
    selected=verify_identity(r,rt)
    selected.update(level=1,prestige=0)
    components={key:f.selected(r.q(rt['player']+off),names) for key,(off,names) in PROFILE_FIELDS.items()}
    components['experience']['ExperienceState'].update(CurrentExperience=0,CurrentLevel=1,PrestigeLevel=0)
    cosmetics={}
    for field in f.fields(r.q(rt['skin']+16))[:3]:
        sub=f.fields(r.q(field['pointer']+0x70))[0]
        cosmetics[field['name']]=f.value(sub['pointer'],rt['skin']+field['offset']+sub['offset'])
    return {'characterTag':selected['archetype'],'selectedCharacter':selected,
            'inventory':read_inventory(r,rt['inventory'],rt['stash']),
            'quests':[],'questLines':[],'components':components,'cosmetics':cosmetics}


def experience_refresh_operations(r,rt,p):
    """Native OnRep_Experience broadcasts existing UI listeners after local restore."""
    from native_queue import operation
    experience=r.q(rt['player']+0x4c8)
    return [operation(r.base+0x7cc647a,experience+0x100,experience+0xf0,16),
            operation(r.base+0x5736bf0,experience),
            operation(r.base+0x7cc647a,experience+0x115,p.add(b"\x01"),1),
            operation(r.base+0x572a120,experience)]

def normalize_payload_experience(r,rt,payload):
    """Predict native5712940 threshold refresh, using loaded game balance only.
    Mutates the supplied payload (caller should pass its own copy).
    Native prerequisites are exact: global multiplier positive, extraction >=0,
    three party multipliers, nonempty level and event arrays.
    """
    from profile_reflection import Reflection
    world=r.q(rt['handler']+0xb0);gs=r.q(world+0x1b0);component=r.q(gs+0x348)
    if not component:raise ValueError('Native experience settings component absent')
    f=Reflection(r);settings=f.selected(component,['ExperienceSettings'])['ExperienceSettings']
    if not (settings['GlobalMultiplier']>0 and settings['ExtractionMultiplier']>=0
            and len(settings['PartySizeMultiplier'])==3 and settings['Levels'] and settings['ExperienceEvents']):
        return {'balanceAvailable':False,'changed':False,'reason':'Native settings incomplete'}
    levels=settings['Levels'];xp=payload['components']['experience']['ExperienceState']['CurrentExperience']
    threshold=0
    if len(levels)>=2:
        if xp==0:threshold=levels[1]
        else:
            cap=settings['DevLevelCap'];n=min(len(levels),cap) if cap>0 else len(levels)
            for idx in range(n-2,-1,-1):
                if levels[idx]<=xp:
                    threshold=levels[idx+1]-xp;break
    state=payload['components']['experience']['ExperienceState'];changed=state['ExperienceToNextLevel']!=threshold
    state['ExperienceToNextLevel']=threshold
    return {'balanceAvailable':True,'changed':changed,'nextThreshold':threshold,'levelCount':len(levels)}

