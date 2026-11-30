"""Local singleton raid readiness; no online allocation and no per-frame hooks."""
import json,time
from pathlib import Path
from local_profile import roots
from local_party import PARTY_ID
from local_travel import ALLOWED,preflight_checkpoint,DeparturePreparationError
from live_native_queue import LiveQueue
from profile_payload import Payload
from native_queue import CONTROL,operation
from read_local_state import SCRATCH

def ready_party(r):
 handler=r.q(SCRATCH+0x20)
 if not handler:return None
 world=r.q(handler+0xb0)
 # The world may already be gone during quit or level teardown.
 if not world:return None
 world_name=r.obj(world)
 if not world_name or not world_name.lower().startswith('chateau'):return None
 rt=roots(r)
 party=r.q(r.q(rt['player']+0x4c0)+0x178)
 if not party or r.q(party+0x2f0)!=PARTY_ID:return None
 gs=r.q(world+0x1b0);queue=r.q(gs+0x340)
 if not queue or r.d(queue+0xd0)!=1:return None
 row=r.q(queue+0xc8)
 if r.read(row+4,1)!=b'\x01':return None
 if r.d(row+0x10)!=1 or r.d(row+0x20)!=1:return None
 if r.q(r.q(row+8))!=rt['player'] or r.q(r.q(row+0x18))!=rt['player']:return None
 asset=r.q(row+0x28)
 if not asset or r.name(r.q(asset+0x30)) not in ALLOWED:return None
 return (rt['handler'],rt['player'],queue,row,asset)

class Countdown:
 def __init__(self):self.key=None;self.deadline=0;self.blocked_until_unready=False
 def block_until_unready(self):
  self.key=None;self.deadline=0;self.blocked_until_unready=True
 def poll(self,r,pid,debugger,run,profile_path=None):
  try:key=ready_party(r)
  except (OSError,ValueError,KeyError):
   # Read-only sampling may race live component changes. Never let an optional
   # readiness sample stop the persistent save worker or initiate departure.
   self.key=None;return False
  target=Path(run)/'local-raid-countdown.json'
  def record(state,**extra):
   try:target.write_text(json.dumps(dict(state=state,seconds=10,**extra),indent=2),encoding='utf-8')
   except OSError:pass  # Diagnostics must not strand a completed queue paused.
  def recheck_after_pause(q):
   try:return ready_party(r)
   except (OSError,ValueError,KeyError) as exc:
    # The process is paused but no new native queue was armed yet.
    self.block_until_unready();recovered=False
    try:q.resume();recovered=True
    except Exception:pass
    try:record('READINESS_CHECK_FAILED',error=str(exc),recovered=recovered)
    except OSError:pass
    raise DeparturePreparationError(str(exc),recovered=recovered) from exc
  if key is None:
   if self.key:record('CANCELLED_OR_NO_LONGER_READY')
   self.key=None;self.blocked_until_unready=False;return False
  if self.blocked_until_unready:return False
  if key!=self.key:
   if profile_path is not None:
    try:preflight_checkpoint(profile_path)
    except (OSError,ValueError,KeyError) as exc:
     self.block_until_unready()
     record('PREPARATION_FAILED_GAME_RUNNING',error=str(exc))
     raise DeparturePreparationError(str(exc),recovered=True) from exc
   p=Payload(0x100000e1000,r)
   q=LiveQueue(r,pid,debugger,key[0],Path(run)/'raid-countdown')
   if recheck_after_pause(q)!=key:q.resume();return False
   # Native client notification starts the game's countdown UI/ability.
   q.execute(p,[operation(r.base+0x56cad30,key[1])],'notify')
   self.key=key;self.deadline=time.monotonic()+10
   record('COUNTING_DOWN',mapId=r.name(r.q(key[4]+0x30)))
   q.resume();return False
  if time.monotonic()<self.deadline:return False
  q=LiveQueue(r,pid,debugger,key[0],Path(run)/'raid-countdown')
  if recheck_after_pause(q)!=key:q.resume();self.key=None;record('CANCELLED');return False
  q.script('depart.txt',f'eq 0x{CONTROL+0x78:x} 0x{key[4]:x}\neq 0x{CONTROL+0x60:x} 1\n.echo LOCAL_READY_COUNTDOWN_COMPLETE\n')
  for _ in range(50):
   if r.q(CONTROL+0x60)==1:
    self.key=None;record('COMPLETE');return True
   time.sleep(.1)
  raise RuntimeError('Local countdown departure was not acknowledged')
