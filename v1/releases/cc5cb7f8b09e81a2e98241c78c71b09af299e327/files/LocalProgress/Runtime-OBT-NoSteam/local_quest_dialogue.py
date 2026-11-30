"""Generalize the accepted local talk-objective bridge without bypassing predicates.
Generates commands only. Integration and runtime installation are root-owned.
"""
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def commands(source=None):
 text=(source if source is not None else (ROOT/'quiet-runtime.txt').read_text(encoding='utf-8'))
 rows=[x for x in text.splitlines() if x.startswith(('bu77 ','bu78 ','bu79 ','bu80 '))]
 if len(rows)!=4:raise ValueError('Expected the four reviewed dialogue hooks')
 result=[]
 for row in rows:
  if row.startswith('bu78 '):
   fixed='.elsif (poi(@rsi+0xe8) != poi(0x0000010000010140)) { g; } '
   if row.count(fixed)!=1:raise ValueError('Fixed-quest guard changed; review required')
   row=row.replace(fixed,'.elsif (poi(@rsi+0xe8) == 0) { g; } ')
   start='.else { eq 0x0000010000010428 poi(@rsi+0x40);'
   if row.count(start)!=1:raise ValueError('Callback entry changed; review required')
   row=row.replace(start,'.else { eq 0x0000010000010430 poi(@rsi+0xe8); eq 0x0000010000010428 poi(@rsi+0x40);')
  if row.startswith('bu80 '):
   old='@rbx != poi(0x0000010000010140)'
   if row.count(old)!=1:raise ValueError('UI quest guard changed; review required')
   row=row.replace(old,'@rbx != poi(0x0000010000010430)')
  if len(row)>=2048:raise ValueError('CDB command too long')
  result.append(row)
 # Define disabled legacy sites only for a clean verified handoff at restore.
 # Native fetch gates are installed and byte-verified before gameplay resumes.
 result.extend(fetch_commands().splitlines())
 result.append('bd 163 164')
 return '\n'.join(result)+'\n.echo LOCAL_ALL_TALK_OBJECTIVE_BRIDGE_ARMED\n'

def castle_scope_commands(world_name):
 castle=world_name.lower()=="chateau_p_wp"
 return f'eq 0x10000070148 {int(castle)}\n'

def fetch_commands():
 # The local Chateau uses BaseGameState, so IsChateau (58698d0) returns
 # false despite the Chateau world. Route only this player's castle fetch
 # objectives through the native stack planner AND native discard routine.
 # Keep native quantities, rarity matching, availability and completion checks.
 # CONTROL+148 is set from the verified world name at each restore.
 # CONTROL+60 is a travel request flag, NOT an indicator of raid/castle.
 gate=('.if (poi(0x10000070008) != 4) { g; } '
       '.elsif (poi(0x10000070148) != 1) { g; } '
       '.elsif (poi(0x10000070060) != 0) { g; } '
       '.elsif (poi(0x10000010020) == 0) { g; } '
       '.elsif (poi(@rdi+0xe0) != poi(0x10000010020)) { g; } '
       '.elsif (poi(@rdi+0xf8) != poi(poi(0x10000010020)+0xa8)) { g; } '
       '.else { r @al=1; g; }')
 return '\n'.join(f'bu{number} Hunger_Win64_Shipping+0x{offset:x} "{gate}"'
                  for number,offset in ((163,0x57249a4),(164,0x5713638)))+'\n'

if __name__=='__main__':
 text=commands();(ROOT/'local-quest-dialogue-generalized.txt').write_text(text,encoding='ascii')
 assert '!= poi(0x0000010000010140)' not in text
 assert 'poi(@rsi+0xe0) != poi(0x0000010000010020)' in text
 assert 'poi(@rsi+0xf8) != poi(0x0000010000010418)' in text
 assert 'poi(@rsi+0x100) != poi(0x0000010000010420)' in text
 print('PASS: four scoped hooks generated; runtime test pending')
