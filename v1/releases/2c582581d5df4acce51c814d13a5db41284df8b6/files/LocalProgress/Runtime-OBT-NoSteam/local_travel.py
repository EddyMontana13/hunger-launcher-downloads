"""Convert an explicit native raid-menu departure into local travel after saving."""
import json,struct,time
from datetime import datetime,timezone
from pathlib import Path
from read_local_state import SCRATCH
from local_profile import roots,stable_capture,write_profile,read_profile,preserve_unavailable
from profile_payload import Payload
from live_native_queue import LiveQueue
from native_queue import CONTROL,operation
from debugger_input import send
ALLOWED={'Raid.Location.Id.Map01':'/Game/Levels/Map01/map01_p_WP',
         'Raid.Location.Id.Map02':'/Game/Levels/Map02/map02_p_WP',
         'Raid.Location.Id.Map03':'/Game/Levels/Map03/map03_p_WP'}

def travel_operations(r,p,context,path,options):
 # OpenLevel takes FString BY VALUE. Its native implementation may reuse and
 # finally frees the buffer. Never pass borrowed VirtualAlloc storage as its
 # Data pointer. The wchar constructor copies the source into the UE allocator.
 source=p.add((options+'\0').encode('utf-16-le'))
 owned=p.add(b'\0'*16)
 return [operation(r.base+0x11d2060,owned,source),
         operation(r.base+0x3cc3740,context,p.names.get(path),1,owned)]

class DeparturePreparationError(RuntimeError):
 def __init__(self,message,*,recovered):
  super().__init__(message);self.recovered=recovered

def preflight_checkpoint(save):
 """Validate the active slot and create its checkpoint folder before pausing."""
 save=Path(save)
 document=read_profile(save)
 folder=save.parent/'checkpoints'
 folder.mkdir(parents=True,exist_ok=True)
 return document,folder

def write_departure_checkpoint(save,payload):
 _,folder=preflight_checkpoint(save)
 write_profile(save,payload)
 document=read_profile(save)
 checkpoint=folder/('depart-raid-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.json')
 checkpoint.write_bytes(Path(save).read_bytes())
 if read_profile(checkpoint)['payload']!=payload:
  raise ValueError('Departure checkpoint verification failed')
 return document,checkpoint

def prepare_departure(r,pid,save,on_prepare=None):
 rt=roots(r);asset=r.q(CONTROL+0x78)
 if r.obj(r.q(asset+16))!='RaidLocationData':raise ValueError('Invalid selected location asset')
 tag=r.name(r.q(asset+0x30));path=ALLOWED[tag]
 p=Payload(0x100000e1000,r)
 weather=p.names.get('Raid.Location.Weather.Clear');tod=p.names.get('Raid.Location.TimeOfDay.Noon')
 variant=next(v for v in r.array(asset+0x50,64) if struct.unpack_from('<QQ',v,40)==(weather,tod))
 if r.name(struct.unpack_from('<Q',variant,8)[0])!=path:raise ValueError('Selected local map path mismatch')
 lighting=r.obj(struct.unpack_from('<Q',variant,56)[0])
 if lighting!='DL_Lighting_NoonClear':raise ValueError('Unreviewed lighting variant '+str(lighting))
 payload=preserve_unavailable(stable_capture(pid),read_profile(save)['payload'])
 document,checkpoint=write_departure_checkpoint(save,payload)
 options=lighting+'?game=/Game/Blueprints/Core/BP_TutorialGameMode.BP_TutorialGameMode_C'
 ops=travel_operations(r,p,rt['player'],path,options)
 info={'state':'TRAVEL_PREPARED','mapId':tag,'mapPath':path,'options':options,'checkpoint':str(checkpoint),
       'payloadSha256':document['payloadSha256'],'at':datetime.now(timezone.utc).isoformat()}
 if on_prepare is not None:on_prepare(payload,tag)
 return rt,p,ops,info

def recover_preparation(r,debugger,run):
 """Resume only the known pre-travel pause. Never use after queue execution."""
 if r.q(CONTROL+8)!=4 or r.q(CONTROL+0x60)!=1:
  return False
 target=Path(run)/'raid-preparation-recover.txt'
 target.write_text(f'.if ((poi(0x{CONTROL+8:x}) == 4) & (poi(0x{CONTROL+0x60:x}) == 1)) {{ '
                   f'eq 0x{CONTROL+0x60:x} 0; eq 0x{CONTROL+0x78:x} 0; '
                   'bd 100 101; .echo LOCAL_RAID_PREPARATION_CANCELLED; g; '
                   '} .else { .echo LOCAL_RAID_RECOVERY_STATE_MISMATCH; }\n',encoding='ascii')
 send(debugger,'$$><'+str(target))
 for _ in range(50):
  if r.q(CONTROL+0x60)==0:return True
  time.sleep(.1)
 return False

def depart(r,pid,debugger,save,run,*,on_prepare=None,on_abort=None):
 target=Path(run)/'local-raid-departure.json'
 try:
  rt,p,ops,info=prepare_departure(r,pid,save,on_prepare=on_prepare)
  target.write_text(json.dumps(info,indent=2),encoding='utf-8')
  q=LiveQueue(r,pid,debugger,rt['handler'],Path(run)/'raid-travel',already_paused=True)
 except Exception as exc:
  # Countdown paused at DebugBreakPoint, before any OpenLevel call. Cancel this
  # departure and let the worker suppress retries until the ready party drops.
  recovered=False
  if on_abort is not None:
   try:on_abort()
   except Exception:pass  # Keep the original error and recover the known pause.
  try:recovered=recover_preparation(r,debugger,run)
  except Exception:pass
  try:target.write_text(json.dumps({'state':'PREPARATION_FAILED_RESUMED' if recovered else 'PREPARATION_FAILED_HELD',
                                  'error':repr(exc),'recovered':recovered},indent=2),encoding='utf-8')
  except OSError:pass
  raise DeparturePreparationError(str(exc),recovered=recovered) from exc
 # From here an exception may mean OpenLevel has already run. Never blindly
 # resume or retry: preserve the worker's fail-closed native-call handling.
 q.execute(p,ops,'open-level')
 info['state']='NATIVE_OPEN_LEVEL_RETURNED'
 try:target.write_text(json.dumps(info,indent=2),encoding='utf-8')
 except OSError:pass  # Logging must not prevent the required travel resume.
 # The checkpoint was verified before OpenLevel. Arm the next-world capture
 # before releasing travel: EndPlay can run after the old PlayerState is gone.
 q.script('travel-resume.txt',f'eq 0x{CONTROL+0x60:x} 2\neq 0x{CONTROL+8:x} 0xa\n'
          'eq 0x10000010008 0\neq 0x10000010020 0\neq 0x10000010300 0\neq 0x10000010400 0\n'
          'bd 100 101\nbe 103\ng\n')
