"""Build a singleton native party for the existing local world; never changes saved identity."""
import struct
from local_profile import roots,components
from profile_reflection import Reflection
from profile_payload import script_structs
from native_queue import operation
from local_nickname import nickname
PARTY_ID=0x4c4f43414c000001

def context(r):
 rt=roots(r,require_ready=False); f=Reflection(r)
 world=r.q(rt['handler']+0xb0);gs=r.q(world+0x1b0)
 comp=components(r,f,gs);manager=comp['GameStatePartyManagerComponent'];pc=r.q(rt['player']+0x4c0)
 if r.q(pc+0x178):raise ValueError('Player already has a party')
 if r.d(manager+0xc8):raise ValueError('Refusing to replace existing world parties')
 return rt,manager,pc

def member_input(r,p,rt,party_cls,saved_character=None):
 f=p.ref;fields={x['name']:x for x in f.fields(party_cls)};field=fields['PartyMembers']
 selected=rt['account']+0x40
 selected=saved_character or dict(id=r.q(selected),archetype=r.name(r.q(selected+8)),level=r.d(selected+16),prestige=r.d(selected+20))
 world=r.q(rt['handler']+0xb0);in_raid=r.obj(world).lower().startswith('map')
 value={'OnlineName':nickname(),
        'UniqueNetId':'','PlayerCharacter':{'ID':selected['id'],'Archetype':{'TagName':selected['archetype']},
        'Level':selected['level'],'PrestigeLevel':selected['prestige'],'PartyId':PARTY_ID,'LastUpdatedAt':0},
        'bIsPartyLeader':True,'bIsInRaid':in_raid,'bIsInGame':True}
 source=p.property(field['pointer'],[value]);row=struct.unpack_from('<Q',p.data,source-p.base)[0]
 p.pack('Q',row-p.base+0x50,rt['player'])
 return field,source,row

def owned_tags(r,ps):
 asc=r.q(ps+0x418);f=Reflection(r)
 return {r.name(r.q(x)):r.d(x+8) for x in f.sparse(asc+0xf90,20) if r.d(x+8)>0}

def restore_operations(r,p,rt,saved_character=None):
 """Recreate transient party membership after loading a character's saved profile."""
 _,manager,pc=context(r)
 field=next(x for x in p.ref.fields(r.q(manager+16),True) if x['name']=='Parties')
 inner=r.q(field['pointer']+0x78);party_cls=r.q(inner+0x70)
 if r.obj(party_cls)!='PartyState':raise ValueError('Unexpected party actor type')
 member,source,row=member_input(r,p,rt,party_cls,saved_character)
 result=p.add(b'\0'*8)
 return [operation(r.base+0x56d20b0,manager,PARTY_ID,result=result),
         operation(r.q(r.q(member['pointer'])+0xf0),member['pointer'],result,source,1,
                   deref=2,required_deref=2,offsets=(0,member['offset'],0,0)),
         operation(r.base+0x56d89f0,result,rt['player'],row,deref=1,required_deref=1)]
