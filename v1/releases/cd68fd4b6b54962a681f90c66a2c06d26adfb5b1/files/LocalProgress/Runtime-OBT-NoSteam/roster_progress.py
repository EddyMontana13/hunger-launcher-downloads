"""Populate native character cards from verified independent save slots."""
from pathlib import Path
from character_store import CharacterStore
from local_characters import HEROES,HERO_IDS

def commands(store):
    from creator_progression import enabled, TARGET_LEVEL, TARGET_PRESTIGE
    creator=enabled(store)
    values={}
    for row in store.roster():
        if HERO_IDS.get(row['archetype'])!=row['id']:continue
        p=store.load(row)['payload']
        state=p['components']['experience']['ExperienceState']
        level=int(state['CurrentLevel']);prestige=int(state['PrestigeLevel'])
        if not 1<=level<=1000 or not 0<=prestige<=1000:raise ValueError('Invalid saved roster progression')
        values[row['archetype']]=(level,prestige)
    body='.if (@$t8 != 5) { g; } .else { eq @rsi+0x30 0; eq @rsi+0x38 poi(poi(@rbx+0x38)+0x28); eq @rsi+0x40 1; eq @rsi+0x48 0; eq @rsi+0x50 0; eb @rsi+0x58 1; '
    for i,name in enumerate(HEROES):
        level,prestige=values.get('Character.Hero.'+name,(1,0))
        if creator:level=TARGET_LEVEL;prestige=max(TARGET_PRESTIGE,prestige)
        body+=f'.if (poi(@rsi+0x38) == poi(Hunger_Win64_Shipping+0x{0xa703820+8*i:x})) {{ eq @rsi+0x30 0x{i+1:x}; eq @rsi+0x40 0x{(prestige<<32)|level:x}; }}; '
    body+='g; }'
    if len(body)>4000:raise ValueError('Roster command too long')
    return 'bu57 Hunger_Win64_Shipping+0x57b5382 "'+body+'"\n'

if __name__=='__main__':
    import sys
    print(commands(CharacterStore(Path(sys.argv[1]))),end='')
