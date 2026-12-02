"""Keep the native recap visible until the player confirms its last page.

The journal is committed before presentation. Waiting here must never autosave
the retired raid pawn over the settled character. No fabricated CALL/RET pairs.
"""
import math
import struct
import time
import uuid
import json
from pathlib import Path
from local_appearance import _objects
from local_profile import components
from profile_reflection import Reflection
from runtime_objects import find_loaded
from native_queue import CONTROL, operation
from local_raid_outcomes import PAGE
from raid_result_report import render_text, reason_text
from runtime_language import current_language

PROCEED = 0x55c69c0
PROCEED_BYTES = bytes.fromhex('488b01ffa010050000')
WIDGET = PAGE+0x38
CLICK = PAGE+0x40


def hook_commands(r):
    actual=r.read(r.base+PROCEED,len(PROCEED_BYTES))
    if actual not in (PROCEED_BYTES,b'\xcc'+PROCEED_BYTES[1:]):
        raise ValueError('Post-match proceed callback build mismatch')
    if r.read(r.base+0x11b10c0,3)!=bytes.fromhex('c20000'):
        raise ValueError('Reviewed native return instruction differs')
    # This callback is itself a tail-jump wrapper. A real RET preserves CET.
    body=(f'.if (poi(0x{WIDGET:x}) != 0) {{ '
          f'.if (@rcx == poi(0x{WIDGET:x})) {{ '
          f'eq 0x{CLICK:x} 1; r @rip=Hunger_Win64_Shipping+0x11b10c0; }}; }}; g;')
    return f'bu162 Hunger_Win64_Shipping+0x{PROCEED:x} "{body}"\n'+'bd 162\n'


def timeout_from_native_clock(last_stage, deadline, now):
    return (last_stage and all(math.isfinite(x) for x in (deadline,now))
            and deadline>0 and 0<=now-deadline<=2.0)


def outcome_reason(r, outcome, handler):
    if outcome!='dead':return outcome
    try:
        world=r.q(handler+0xb0);gm=r.q(world+0x1a8);f=Reflection(r)
        field=next(p for p in f.fields(r.q(gm+16),True) if p['name']=='GameState')
        gs=r.q(gm+field['offset'])
        for component in components(r,f,gs).values():
            if r.obj(r.q(component+16))!='RaidExtractionGameStateComponent':continue
            active=bool(r.read(component+0xc0,1)[0]&1)
            deadline=struct.unpack('<f',r.read(component+0xc4,4))[0]
            now=struct.unpack('<d',r.read(world+0x798,8))[0]
            if timeout_from_native_clock(active,deadline,now):return 'timed_out'
    except (OSError,ValueError,StopIteration,KeyError,struct.error):pass
    return 'dead'


def active_recap(r, *, player=None, handler=None):
    try:
        base=find_loaded(r,{'PostMatchRecapCommon':'Class'})['PostMatchRecapCommon']
    except (OSError,ValueError):
        return None  # The recap assets may still be loading after extraction.
    classes={0:False,base:True}
    candidates = None
    if player is not None and handler is not None:
        from raid_recap_recovery import stack_widgets
        try:
            candidates = stack_widgets(r, player, handler)
        except (OSError, ValueError, KeyError, struct.error):
            pass  # Retain compatibility if a different UI stack is in use.
    for obj in (_objects(r) if candidates is None else candidates):
        try:
            cls=r.q(obj+16)
            lineage=[]
            while cls not in classes:
                if cls in lineage or len(lineage)>=64:
                    raise ValueError('Invalid recap class hierarchy')
                lineage.append(cls)
                cls=r.q(cls+0x40)
            is_recap=classes[cls]
            for parent in lineage:classes[parent]=is_recap
            if is_recap and not r.obj(obj).startswith('Default__') and r.read(obj+0x3e0,1)==b'\x01':
                if r.q(obj+0x4b0) and r.q(obj+0x4e0):return obj
        except (OSError,ValueError):
            # Other objects can be destroyed while the result screen loads.
            continue
    return None


def pages(report, item_names=None, language=None):
    return [render_text(report,item_names,language)]



def localized_item_names(r,report):
    wanted={row['assetId'] for key in ('lostItems','retainedCarriedItems','securedItems') for row in report[key]}
    names={}
    for obj in _objects(r):
        try:
            asset=r.obj(r.q(obj+16))+':'+r.obj(obj)
            if asset not in wanted:continue
            data=r.q(obj+0x48)
            if not data or r.q(r.q(data)+0x28)!=r.base+0x1280240:continue
            shared=r.q(data+0x30);header=shared+8 if shared else data+0x20
            text=b''.join(r.array(header,2,4096)).decode('utf-16-le').rstrip('\0')
            if text:names[asset]=text
        except (OSError,ValueError,UnicodeError):continue
        if len(names)==len(wanted):break
    return names


class Presentation:
    def __init__(self, report, player, handler):
        self.report=report;self.player=player;self.handler=handler
        self.language=current_language()
        self.widget=None;self.page=0;self.pages=pages(report,language=self.language)
        self.next_scan=0.0;self.started=time.monotonic()
        self.names_loaded=False
        self.recovery_attempted=False
        self.recovery_error=None
        self.recovery_deadline=None

    def record(self,run,state,**extra):
        # Per-raid events survive later returns and include no profile contents.
        try:
            with (Path(run)/'raid-recap-events.jsonl').open('a',encoding='utf-8') as f:
                f.write(json.dumps(dict(raidId=self.report.get('raidId'),state=state,
                    elapsedSeconds=round(time.monotonic()-self.started,3),**extra))+'\n')
        except OSError:
            pass

    def poll(self,r,pid,debugger,script,run):
        if self.widget and r.q(CLICK):
            if self.page+1==len(self.pages):
                return 'confirmed'
            self.page+=1
            self.show(r,pid,debugger,run)
            return 'waiting_result'
        if not self.widget and time.monotonic()>=self.next_scan:
            self.next_scan=time.monotonic()+1.0
            self.widget=active_recap(r,player=self.player,handler=self.handler)
            if self.widget:
                self.show(r,pid,debugger,run)
                self.record(run,'RECAP_VISIBLE',recoveryAttempted=self.recovery_attempted)
        if not self.widget and time.monotonic()-self.started>=5 and not self.recovery_attempted:
            self.recovery_attempted=True
            from raid_recap_recovery import request
            try:
                result=request(r,pid,debugger,self.player,self.handler,run)
                self.record(run,'RECAP_RECOVERY',result=result)
            except (OSError,ValueError,RuntimeError,AssertionError) as exc:
                self.recovery_error=str(exc)
                self.record(run,'RECAP_RECOVERY_FAILED',error=str(exc))
            # Give asynchronous native asset loading a full grace period even
            # if the worker's first poll or native queue was delayed.
            self.recovery_deadline=time.monotonic()+7
        if not self.widget and self.recovery_deadline is not None and time.monotonic()>=self.recovery_deadline:
            self.record(run,'RECAP_UNAVAILABLE_RETURNING',error=self.recovery_error)
            raise RuntimeError('Native recap unavailable after bounded recovery; raid already saved')
        return 'waiting_result'

    def show(self,r,pid,debugger,run):
        # Filled by the reviewed native text adapter; no borrowed FString may
        # be passed to the engine's move-taking FText overload.
        from raid_result_native_text import show_page
        if not self.names_loaded:
            self.pages=pages(self.report,localized_item_names(r,self.report),self.language);self.names_loaded=True
        show_page(r,pid,debugger,self.handler,self.widget,
                  reason_text(self.report['reason'],self.language)[0],self.pages[self.page],
                  self.page+1,len(self.pages),run,language=self.language)
