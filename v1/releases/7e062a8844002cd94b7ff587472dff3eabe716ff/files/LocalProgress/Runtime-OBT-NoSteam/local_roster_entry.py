"""Local roster readiness at the native EnterChateau button update.
Only our pre-Chateau roster phase and its validated selected living card qualify.
The native button setter, character checks and local travel handler remain active.
The CreateCharacter button and online session/account state are untouched.
"""
from local_characters import CONTROL as HERO_PAGE,MAGIC,HEROES
from native_queue import CONTROL,MOD
SITE=0x57befb1
SITE_BYTES='488bbe380500004584f6740a45386f587404b301eb0232db'
def startup_text():
 checks=[f'(@$t8==5)',f'(@$tid==@$t11)',f'(@$t9!=0)',f'(poi(0x{CONTROL+8:x})==0xa)',f'(poi(0x{HERO_PAGE:x})==0x{MAGIC:x})',f'(poi(0x{HERO_PAGE+8:x})==1)','(@rsi!=0)','(@r15!=0)','(by(@r15+0x58)==1)',f'(poi(@r15+0x30)==poi(0x{HERO_PAGE+0x40:x}))',f'(poi(@r15+0x38)==poi(0x{HERO_PAGE+0x48:x}))','(poi(@rsi+0x538)!=0)']
 valid=' | '.join(f'((poi(@r15+0x30)==0x{i+1:x}) & (poi(@r15+0x38)==poi({MOD}+0x{0xa703820+8*i:x})))'for i in range(len(HEROES)))
 scope=' & '.join(checks)+f' & ({valid})'
 return f'bu186 {MOD}+0x{SITE:x} ".catch {{ .if ({scope}) {{ r @r14b=1; .echo LOCAL_ROSTER_ENTRY_AVAILABLE; }} }}; g"\n'
