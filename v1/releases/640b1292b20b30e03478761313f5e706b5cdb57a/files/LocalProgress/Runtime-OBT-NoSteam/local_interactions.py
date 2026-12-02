"""Compact native local interaction dispatch for reviewed subject base classes."""
from native_queue import CONTROL
from runtime_objects import find_loaded
from local_loot import discovery_notification_commands,discovery_lifetime_hook
SUBJECTS=('ChateauDweller','LootableStaticMeshComponent','LootableSkeletalMeshComponent',
 'LootNode','LootableStaticMeshBase','LootableItemBag','CraftingStation','QuestItemBase','RaidExtractionPoint','DoorBase')
TABLE=CONTROL+0x200
CURSOR=CONTROL+0x1f8
DOOR_ABILITY=CONTROL+0x260

def class_slots(r):
 found=find_loaded(r,{n:'Class' for n in SUBJECTS})
 door=find_loaded(r,{'GameAbility_DoorInteractionActivation':'Class'})['GameAbility_DoorInteractionActivation']
 return ''.join(f'eq 0x{TABLE+8*i:x} 0x{found[n]:x}\n' for i,n in enumerate(SUBJECTS))+f'eq 0x{DOOR_ABILITY:x} 0x{door:x}\n'+discovery_notification_commands(r)

def door_timer_hook():
 # Timer completion has a separate raid-world gate from generic interaction.
 # The native context-validity test precedes this site; authority validation,
 # selected action execution, native cost/requirements and locks follow it.
 body=(f'.if (@$t8 != 6) {{ g; }} .elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
       f'.else {{ eq 0x{CONTROL+0x268:x} poi(0x{CONTROL+0x268:x})+1; '
       f'eq 0x{CONTROL+0x270:x} @rdi; r @rip=Hunger_Win64_Shipping+0x569954d; g; }}')
 return 'bu160 Hunger_Win64_Shipping+0x569954b "'+body+'"\n'

def hook_text():
 # This reviewed native function has already accepted CanActivateAbility.
 # Its current actor info and target are resolved again after the world gate.
 # t14 belonged to an earlier activation and can point to a destroyed object;
 # it must NOT decide subsequent local interactions (including extraction).
 # Bypass only the backend/world gate, only in our active local mode. Native
 # authority, target/action resolution, keys/costs and ability checks remain.
 local=(f'.if (@$t8 == 6) {{ .if (poi(0x{CONTROL+8:x}) == 4) {{ '
        f'eq 0x{CONTROL+0xa0:x} poi(0x{CONTROL+0xa0:x})+1; '
        'r @rip=Hunger_Win64_Shipping+0x569f734; }; }; g;')
 return 'bu35 Hunger_Win64_Shipping+0x569f72e "'+local+'"\n'+door_timer_hook()+discovery_lifetime_hook()

def legacy_subject_hook_text():
 flag=f'poi(0x{CONTROL+0xb8:x})'
 def mark(expected,value):
  cls='poi(@$t14+0x10)'
  return (f'.if ({expected} != 0) {{ '
   f'.if (dwo({cls}+0x38) >= dwo({expected}+0x38)) {{ '
   f'.if (poi(poi({cls}+0x30)+8*dwo({expected}+0x38)) == {expected}+0x30) {{ '
   f'eq 0x{CONTROL+0xb8:x} {value}; }}; }}; }}; ')
 body=('r @$t18=poi(Hunger_Win64_Shipping+0xa6f4ba0); '
  '.if (@$t14 == 0) { g; } .elsif (@$tid != @$t19) { g; } '
  '.elsif (@rdi != @$t15) { g; } .elsif (@rbp != @$t16) { g; } '
  '.elsif (poi(@$t14+0x10) == 0) { g; } .else { '
  f'eq 0x{CONTROL+0xb8:x} 0; '+mark('@$t18',1)+
  f'.if (@$t8 == 6) {{ .if (poi(0x{CONTROL+8:x}) == 4) {{ '
  f'.for (eq 0x{CURSOR:x} 0x{TABLE+8:x}; poi(0x{CURSOR:x}) < 0x{TABLE+8*len(SUBJECTS):x}; eq 0x{CURSOR:x} poi(0x{CURSOR:x})+8) {{ '
  +mark(f'poi(poi(0x{CURSOR:x}))',2)+'}; }; }; '
  f'.if ({flag} == 2) {{ eq 0x{CONTROL+0xa0:x} poi(0x{CONTROL+0xa0:x})+1; '
  f'eq 0x{CONTROL+0xa8:x} @$t14; eq 0x{CONTROL+0xb0:x} poi(@rdi+0x10); }}; '
  f'.if ({flag} != 0) {{ r @rip=Hunger_Win64_Shipping+0x569f734; g; }} .else {{ g; }} }}')
 line='bu35 Hunger_Win64_Shipping+0x569f72e "'+body+'"\n'
 if len(line)>=2048:raise ValueError('CDB dispatch command too long')
 return line+door_timer_hook()+discovery_lifetime_hook()

if __name__=='__main__':
 from pathlib import Path
 text=hook_text();Path(__file__).with_name('local-interactions-startup.txt').write_text(text,encoding='ascii')
 print('Generated compact interaction hook:',len(text),'bytes;',len(SUBJECTS),'subject base classes')
