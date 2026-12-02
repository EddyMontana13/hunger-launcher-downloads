"""Permit the native local loot dispatch for reviewed loot subject classes only."""
from native_queue import CONTROL
from runtime_objects import find_loaded

def discovery_lifetime_hook():
 # SetDiscoveryProgress invokes a one-shot delegate even for partial progress.
 # Local authority has no later replicated callback to refresh the open model.
 # Retain the weak delegate until completion; native code still owns destruction.
 # This is an event site after notification, not a widget/tick breakpoint.
 body=(f'.if (@$t8 == 6) {{ .if (poi(0x{CONTROL+8:x}) == 4) {{ '
       '.if (dwo(@rbx-8) < 0x3f800000) { '
       'r @rip=Hunger_Win64_Shipping+0x56b2d42; }; }; }; g;')
 return 'bu161 Hunger_Win64_Shipping+0x56b2d16 "'+body+'"\n'

def class_slots(r):
 classes=find_loaded(r,{'LootableStaticMeshComponent':'Class','LootableSkeletalMeshComponent':'Class','LootNode':'Class','LootableStaticMeshBase':'Class','LootableItemBag':'Class'})
 return ''.join(f'eq 0x{CONTROL+off:x} 0x{classes[name]:x}\n' for off,name in
                [(0x90,'LootableStaticMeshComponent'),(0x98,'LootableSkeletalMeshComponent'),(0x108,'LootNode'),(0x120,'LootableStaticMeshBase'),(0x128,'LootableItemBag')])+discovery_notification_commands(r)

def discovery_notification_commands(r):
 # Only called by the validated local profile bootstrap. In the local process,
 # let SetDiscoveryProgress notify its existing UI delegates on raid maps too.
 # Preserve progress, timing, callbacks and their one-shot removal. No tick
 # breakpoint is added, and no installed executable bytes are changed on disk.
 cleanup=r.read(r.base+0x56b2d16,6)
 if cleanup not in (bytes.fromhex('44397b087426'),bytes.fromhex('cc397b087426')):
  raise ValueError('Discovery delegate cleanup build mismatch')
 address=r.base+0x56b2c8d
 expected=bytes.fromhex('0f84c5000000');patched=b'\x90'*6
 actual=r.read(address,6)
 if actual not in (expected,patched):raise ValueError('Discovery notification gate build mismatch')
 commands=f'eb 0x{address:x} 90 90 90 90 90 90\n' if actual==expected else ''
 # RequestItemDiscovery separately gates registration of the model delegate.
 # Local authority still starts the search below that gate, leaving a ticking
 # UI model with no completion listener. Permit the native registration path.
 registration=r.base+0x56b001e
 expected_registration=bytes.fromhex('0f844f010000')
 actual_registration=r.read(registration,6)
 if actual_registration not in (expected_registration,patched):
  raise ValueError('Discovery registration gate build mismatch')
 if actual_registration==expected_registration:
  commands+=f'eb 0x{registration:x} 90 90 90 90 90 90\n'
 return commands

def hook_text():
 flag=f'poi(0x{CONTROL+0xb8:x})'
 def mark_child(cls,expected,value):
  return (f'.if ({expected} != 0) {{ '
          f'.if (dwo({cls}+0x38) >= dwo({expected}+0x38)) {{ '
          f'.if (poi(poi({cls}+0x30)+8*dwo({expected}+0x38)) == {expected}+0x30) {{ '
          f'eq 0x{CONTROL+0xb8:x} {value}; }}; }}; }}; ')
 body=('r @$t18=poi(Hunger_Win64_Shipping+0xa6f4ba0); '
       '.if (@$t14 == 0) { g; } .elsif (@$tid != @$t19) { g; } '
       '.elsif (@rdi != @$t15) { g; } .elsif (@rbp != @$t16) { g; } '
       '.elsif (poi(@$t14+0x10) == 0) { g; } .else { '+
       f'eq 0x{CONTROL+0xb8:x} 0; '+mark_child('poi(@$t14+0x10)','@$t18',1)+
       f'.if (@$t8 == 6) {{ .if (poi(0x{CONTROL+8:x}) == 4) {{ '+
       mark_child('poi(@$t14+0x10)',f'poi(0x{CONTROL+0x90:x})',2)+
       mark_child('poi(@$t14+0x10)',f'poi(0x{CONTROL+0x98:x})',2)+
       mark_child('poi(@$t14+0x10)',f'poi(0x{CONTROL+0x108:x})',2)+
       mark_child('poi(@$t14+0x10)',f'poi(0x{CONTROL+0x120:x})',2)+
       mark_child('poi(@$t14+0x10)',f'poi(0x{CONTROL+0x128:x})',2)+'}; }; '+
       f'.if ({flag} == 2) {{ eq 0x{CONTROL+0xa0:x} poi(0x{CONTROL+0xa0:x})+1; '
       f'eq 0x{CONTROL+0xa8:x} @$t14; eq 0x{CONTROL+0xb0:x} poi(@rdi+0x10); }}; '+
       f'.if ({flag} != 0) {{ r @rip=Hunger_Win64_Shipping+0x569f734; g; }} .else {{ g; }} }}')
 return 'bu35 Hunger_Win64_Shipping+0x569f72e "'+body+'"\n'

if __name__=='__main__':
 from pathlib import Path
 Path(__file__).with_name('local-loot-startup.txt').write_text(hook_text(),encoding='ascii')
