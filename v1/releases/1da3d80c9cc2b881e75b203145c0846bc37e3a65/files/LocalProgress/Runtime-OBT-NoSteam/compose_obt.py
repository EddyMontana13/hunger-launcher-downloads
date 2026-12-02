"""Compose the reviewed OBT solo runtime; no process or save mutation."""
from pathlib import Path
import argparse,json,re,os
from runtime_layout import validate
from character_store import CharacterStore
from roster_progress import commands as roster
from local_characters import startup_text as characters
from local_roster_entry import startup_text as roster_entry
from local_experience import startup_text as experience
from local_raid_outcomes import startup_commands as outcomes
from local_quest_rewards import startup_text as rewards
from local_vendor import startup_commands as vendors
from local_interactions import hook_text as interactions
from local_quest_dialogue import commands as dialogue
ROOT=Path(__file__).resolve().parent
def compose(save):
 parts=['.echo OBT_SOLO_CYCLE_CANDIDATE\n'+''.join(f'r @$t{i}=0\n'for i in range(20))]
 def add(name):
  text=(ROOT/name).read_text(encoding='utf-8')
  text=re.sub(r'(?m)^(?:g|bl)\s*$','',text)
  parts.append(text)
 add('bootstrap/npc-local-dispatch.txt');add('bootstrap/roster-probe.txt');add('bootstrap/roster-city-live.txt');add('main-menu-flow.txt');add('profile-startup.txt');add('local-raid-startup.txt')
 parts.extend([outcomes(),characters(),roster_entry(),experience(),dialogue(),rewards(),vendors()])
 # Retain current-subject capture and the empty native NPC requirement fix.
 # Interaction dispatch no longer assigns t18, so resolve the class at this site.
 text=(ROOT/'bootstrap/npc-local-dispatch.txt').read_text(encoding='utf-8')
 empty=next(line for line in text.splitlines()if line.startswith('bu46 '))
 empty=empty.replace('".if ', '"r @$t18=poi(Hunger_Win64_Shipping+0xa6f4ba0); .if ',1)
 parts.extend([empty,interactions(),roster(CharacterStore(save))])
 parts.append('\n.if ((dwo(Hunger_Win64_Shipping+0x55cb01c) == 0x90909090) & (wo(Hunger_Win64_Shipping+0x55cb020) == 0x9090)) { .echo LOCAL_REWIND_ALREADY_INITIALIZED; } .elsif ((dwo(Hunger_Win64_Shipping+0x55cb01c) != 0x00e9840f) | (wo(Hunger_Win64_Shipping+0x55cb020) != 0)) { .echo LOCAL_REWIND_BUILD_MISMATCH; q } .else { eb Hunger_Win64_Shipping+0x55cb01c 90 90 90 90 90 90; .echo LOCAL_STANDALONE_REWIND_INITIALIZATION_ENABLED; }\n')
 parts.append('bu190 steam_api64!SteamAPI_RestartAppIfNecessary ".echo NOSTEAM_AUTORESTART_BLOCKED_FOR_INSPECTION; k 8"\nbu191 steam_api64!SteamAPI_Init ".echo NOSTEAM_API_INIT_ATTEMPT_BLOCKED; k 4"\n')
 parts.append('bc 60 61\nsxd -c2 ".echo OBT_UNHANDLED_AV; .exr -1; .ecxr; k 16; gn" av\nsxe -c ".echo OBT_PROCESS_EXIT; .lastevent; q" epr\n.echo OBT_SOLO_STARTUP_ARMED\ng\n')
 text='\n'.join(parts)
 if os.environ.get('HUNGER_PROFILE_MENU')=='1':text=menu_timing(text)
 regions=validate(text)
 if 'native-russian' in text or '__HUNGER_ROOT__' in text:raise ValueError('Legacy dependency in OBT startup')
 if any(len(line)>4095 for line in text.splitlines()):raise ValueError('Debugger line too long')
 return text,regions
def menu_timing(text):
 # Opt-in diagnostics for one launch; no native return/branch changes.
 markers=('LOCAL_MAIN_MENU_PLAY_CLICKED','ROSTER_LOCAL_BOOTSTRAP_BEGIN',
          'ROSTER_PLATFORM_READY','ROSTER_LOCAL_PROVIDER_READY',
          'ROSTER_RESOURCES_READY','ROSTER_LOCAL_DATA_READY')
 for marker in markers:
  old='.echo '+marker+';'
  assert old in text,marker
  text=text.replace(old,old+' .echo PERF_'+marker+'; .time;')
 lines=[]
 for line in text.splitlines():
  if line.startswith('bu57 '):
   # Final definition is authoritative; measure both ends of card population.
   line=line.replace('"','".echo PERF_CARD_BEGIN; .time; ',1)
   pos=line.rfind('g; }')
   if pos>=0:line=line[:pos]+'.echo PERF_CARD_END; .time; '+line[pos:]
  if line=='.echo OBT_SOLO_STARTUP_ARMED':
   lines.append('bu60 Hunger_Win64_Shipping+0x57a6020 ".echo PERF_ROSTER_SCREEN; .time; g"')
  lines.append(line)
 return '\n'.join(lines)+'\n'

if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--save',type=Path,required=True);ap.add_argument('--output',type=Path,required=True);args=ap.parse_args()
 text,regions=compose(args.save);args.output.write_text(text,encoding='ascii');print(json.dumps({'script':str(args.output),'bytes':len(text),'regions':len(regions),'liveGameTested':False}))
