"""A launcher-owned save/load companion. Never saves an unverified fresh profile."""
import argparse
import json
import time
import os
import uuid
from copy import deepcopy
from pathlib import Path
from datetime import datetime,timezone
from read_local_state import Reader, SCRATCH
from local_profile import read_profile,write_profile,stable_capture,canonical,roots,capture,preserve_unavailable
from character_store import CharacterStore
from profile_startup import source as startup_source
from local_characters import verify_identity
from local_balance import planned_settings,normalize_payload
from initial_character import create as create_character
from local_quests import validate_initial_readback
import hashlib
from native_queue import CONTROL,DATA
from restore_profile import prepare
from debugger_input import send
from local_raid_queue import Countdown
from local_travel import DeparturePreparationError
from raid_coordinator import RaidCoordinator
from quest_coordinator import QuestCoordinator
from vendor_coordinator import VendorCoordinator
from experience_coordinator import ExperienceCoordinator
import local_experience
from local_quest_dialogue import castle_scope_commands

AUTOSAVE_INTERVAL=2.0

def wait_for_activity(reader):
    """Wake promptly for paused vendor transactions without busy-polling services."""
    from local_vendor import PAGE
    from local_cosmetic_craft import PAGE as CRAFT_PAGE, MAGIC as CRAFT_MAGIC
    deadline=time.monotonic()+.05
    while time.monotonic()<deadline:
        time.sleep(.005)
        if not reader.alive():return
        if reader.q(CONTROL+8)!=4:return
        try:
            if reader.q(PAGE+0x10):return
        except OSError:return  # Older sessions may not own the vendor page.
        try:
            if reader.q(CRAFT_PAGE)==CRAFT_MAGIC and reader.q(CRAFT_PAGE+8)==2:return
        except OSError:pass  # No crafting page before castle hooks are installed.

def wait_for_restore_resume(reader, timeout=15.0):
    """Wait for the submitted resume script to finish configuring the world."""
    deadline = time.monotonic() + timeout
    while reader.alive():
        try:
            phase = reader.q(CONTROL + 8)
        except OSError:
            if not reader.alive():
                return False
            raise
        if phase in (4, 5, 7, 8, 10, 1):
            return True  # Gameplay, or a lifecycle event immediately after resume.
        if phase != 3:
            raise ValueError(f'Unexpected phase {phase} while waiting for restore resume')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Restore resume not confirmed: lifecycle phase stayed at 3')
        time.sleep(min(0.025, remaining))
    return False


def autosave_due(phase,now,next_save):
    """Lifecycle exit/menu snapshots are immediate; normal gameplay is throttled."""
    return phase in (5,7) or now>=next_save

class StatusPublisher:
    """Advisory status cannot abort persistence; failed publications retry.

    Keep the previous complete JSON on sharing violations. Never sleep on the
    worker thread. This does not wrap or suppress actual profile write errors.
    """
    def __init__(self,path):
        self.path=Path(path)
        self.last_value=None
        self.last_error=None

    def publish(self,value):
        if value==self.last_value:return True
        raw=json.dumps(dict(value,at=datetime.now(timezone.utc).isoformat()),ensure_ascii=False,indent=2)
        try:
            pending=self.path.with_suffix('.pending')
            pending.write_text(raw,encoding='utf-8')
            os.replace(pending,self.path)
        except OSError as exc:
            error=str(exc)
            if error!=self.last_error:
                import sys
                try:print('Persistence status publication deferred: '+error,file=sys.stderr,flush=True)
                except OSError:pass
            self.last_error=error
            return False
        self.last_value=value.copy()
        self.last_error=None
        return True


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--debugger',type=int,required=True)
    ap.add_argument('--run',type=Path,required=True);ap.add_argument('--save',type=Path,required=True)
    ap.add_argument('--resume-restored',action='store_true')
    ap.add_argument('--attach-menu',action='store_true')
    ap.add_argument('--attach-active',action='store_true')
    ap.add_argument('--hold-readback',action='store_true')
    args=ap.parse_args()
    if os.environ.get('HUNGER_CREATOR_MODE')=='1' and args.save.resolve().parent.name!='Saves-Creator':
        raise ValueError('Creator mode cannot use normal saves')
    run=args.run.resolve();source=startup_source(args.save)
    store=CharacterStore(args.save);selected=None;active_save=None;fresh=False
    if source is not None:store.import_legacy()
    raid=None;quests=None;vendors=None;experience=None;world_name=None;creator=None
    status=run/'persistence-status.json';pid=None;reader=None;stage='WAITING_FOR_CHARACTER'
    publisher=StatusPublisher(status)
    def report(state,**extra):
        value={'state':state,'gamePid':pid,'sourceSha256':source['payloadSha256'] if source else None,**extra}
        return publisher.publish(value)
    def script(name,content):
        target=run/(Path(name).stem+'-'+uuid.uuid4().hex+'.txt')
        target.write_text(content,encoding='ascii');send(args.debugger,'$$><'+str(target))
    report(stage)
    try:
        # Discover only the game process launched by this debugger.
        import ctypes as c
        from ctypes import wintypes as w
        k=c.WinDLL('kernel32',use_last_error=True)
        class PROCESSENTRY32(c.Structure):
            _fields_=[('dwSize',w.DWORD),('cntUsage',w.DWORD),('th32ProcessID',w.DWORD),
                ('th32DefaultHeapID',c.c_size_t),('th32ModuleID',w.DWORD),('cntThreads',w.DWORD),
                ('th32ParentProcessID',w.DWORD),('pcPriClassBase',w.LONG),('dwFlags',w.DWORD),('szExeFile',w.WCHAR*260)]
        k.CreateToolhelp32Snapshot.restype=w.HANDLE;k.Process32FirstW.argtypes=[w.HANDLE,c.POINTER(PROCESSENTRY32)]
        k.Process32NextW.argtypes=k.Process32FirstW.argtypes;k.CloseHandle.argtypes=[w.HANDLE]
        for _ in range(120):
            snap=k.CreateToolhelp32Snapshot(2,0);entry=PROCESSENTRY32();entry.dwSize=c.sizeof(entry)
            ok=k.Process32FirstW(snap,c.byref(entry))
            while ok:
                if entry.th32ParentProcessID==args.debugger and entry.szExeFile=='Hunger-Win64-Shipping.exe':pid=entry.th32ProcessID;break
                ok=k.Process32NextW(snap,c.byref(entry))
            k.CloseHandle(snap)
            if pid:break
            time.sleep(.5)
        if not pid:raise RuntimeError('Game child process did not start')
        reader=Reader(pid)
        (run/'game.pid').write_text(str(pid),encoding='ascii')
        if args.attach_menu and reader.q(CONTROL+8) not in (8,10):
            raise ValueError('Menu attachment requires an idle menu state')
        cycle=0
        while True:
            count=0
            attached_active=False
            quest_restore_baseline=None
            stage='WAITING_FOR_CHARACTER'
            try:
                if reader.q(CONTROL+0x60)==2:stage='WAITING_FOR_TRAVEL'
            except OSError:pass
            report(stage,cycle=cycle)
            if args.attach_active:
                if reader.q(CONTROL+8)!=4 or reader.q(SCRATCH+8)!=3:
                    raise ValueError('Active attachment requires a verified loaded character')
                args.attach_active=False;attached_active=True;cycle+=1
            elif args.resume_restored:
                if reader.q(CONTROL+8)!=3 or reader.q(SCRATCH+8)!=3:
                    raise ValueError('Resume requires a paused completed restoration')
                args.resume_restored=False
                selected=verify_identity(reader,roots(reader))
                active_save=store.path(selected)
                raid=RaidCoordinator(active_save,selected,lambda payload,who=selected:store.save(who,payload),run)
                world_name=reader.obj(reader.q(roots(reader)['handler']+0xb0))
                source=store.load(selected)
                if source is None:raise ValueError('No saved character to resume')
                source=raid.source_for_world(world_name,source)
                experience=ExperienceCoordinator(active_save,selected,raid,run)
                source=experience.recover_source(source,world_name)
                quest_restore_baseline=deepcopy(source['payload'])
            else:
                while True:
                    if not reader.alive():
                        report('GAME_CLOSED_LAST_GOOD_SAVE_RETAINED');return
                    try:phase=reader.q(CONTROL+8)
                    except OSError:
                        time.sleep(.5);continue
                    if phase==1:break
                    time.sleep(.2)
                selected=verify_identity(reader,roots(reader,require_ready=False))
                stage='BUILDING_RESTORE';report(stage,cycle=cycle)
                from local_mastery import ensure_initialized
                ensure_initialized(reader,args.debugger,run/('mastery-initialization-'+str(cycle+1)))
                from restore_lookup_cache import paused_object_names
                prepare_started=time.monotonic()
                with paused_object_names(reader):
                    active_save=store.path(selected)
                    next_source=store.load(selected)
                    fresh=next_source is None
                    if fresh:
                        payload=create_character(reader)
                        source={'payload':payload,'payloadSha256':hashlib.sha256(canonical(payload)).hexdigest()}
                    else:
                        source=next_source
                    raid=RaidCoordinator(active_save,selected,lambda payload,who=selected:store.save(who,payload),run)
                    world_name=reader.obj(reader.q(roots(reader,require_ready=False)['handler']+0xb0))
                    source=raid.source_for_world(world_name,source)
                    experience=ExperienceCoordinator(active_save,selected,raid,run)
                    source=experience.recover_source(source,world_name)
                    quest_restore_baseline=deepcopy(source['payload'])
                    if source['payload'].get('migrationNeedsNativeCosmetics'):
                        payload=source['payload'].copy()
                        payload.pop('migrationNeedsNativeCosmetics')
                        payload['cosmetics']=capture(reader,initializing=True)['cosmetics']
                        source={'payload':payload,'payloadSha256':hashlib.sha256(canonical(payload)).hexdigest()}
                    if 'npcReputation' not in source['payload']:
                        from local_reputation import capture as capture_reputation
                        source['payload']['npcReputation']=capture_reputation(reader,roots(reader,require_ready=False))
                    planned=planned_settings(reader,roots(reader,require_ready=False))
                    balance={'settings':planned,'normalization':normalize_payload(source['payload'],planned)}
                    from creator_progression import promote, unlock_level_rewards, unlock_creator_roster
                    balance['creatorProgression']=promote(store,source['payload'],planned)
                    from local_prestige import prepare_account,bind_roster
                    prestige_rt=roots(reader,require_ready=False)
                    source['payload']=prepare_account(store,source['payload'],reader.d(prestige_rt['account']+0x68))
                    unlock_creator_roster(store,source['payload'])
                    bind_roster(reader,prestige_rt['player'],source['payload'])
                    from local_abilities import normalize_profile_abilities
                    balance['abilities']=normalize_profile_abilities(reader,roots(reader,require_ready=False),source['payload'])
                    unlock_level_rewards(source['payload'],balance['abilities'],balance['creatorProgression'])
                    source['payload'],balance['cosmeticRecipes']=experience.cosmetics.normalize(reader,source['payload'])
                    source['payloadSha256']=hashlib.sha256(canonical(source['payload'])).hexdigest()
                    (run/'experience-balance-status.json').write_text(json.dumps(balance,indent=2),encoding='utf-8')
                    cycle+=1
                    stage='BUILDING_RESTORE';report(stage,cycle=cycle)
                    blob,rt,count=prepare(reader,source,run)
                with (run/'restore-timings.jsonl').open('a',encoding='utf8') as timing:
                    timing.write(json.dumps({'cycle':cycle,'world':world_name,'prepareMs':round((time.monotonic()-prepare_started)*1000,2),'calls':count})+'\n')
                send(args.debugger,'$$><'+str(run/'restore-input.txt'))
                for _ in range(100):
                    if reader.q(CONTROL+8)==9:break
                    time.sleep(.1)
                else:raise RuntimeError('Debugger did not accept restore input')
                if reader.read(DATA,len(blob))!=blob:raise RuntimeError('Restore input byte verification failed')
                for i in range(count):
                    fn=reader.q(reader.q(CONTROL+0x40)+80*i)
                    if not (reader.base<fn<reader.base+0x7800000 or fn==reader.base+0x7cc647a):
                        raise RuntimeError('Invalid native call target '+hex(fn-reader.base))
                script('restore-arm.txt','eq 0x10000010008 2\neq 0x10000070008 0\nbe 100 101\ng\n')
                stage='RESTORING';report(stage,calls=count,cycle=cycle)
                for _ in range(600):
                    if reader.q(CONTROL+8)==3:break
                    time.sleep(.1)
                else:raise RuntimeError('Native restoration did not finish')
                script('restore-ready.txt','eq 0x10000010008 3\neq 0x10000010300 1\n.echo PROFILE_READY_FOR_READBACK\n')
                for _ in range(100):
                    if reader.q(SCRATCH+8)==3:break
                    time.sleep(.1)
            if not attached_active and not fresh:
                if args.hold_readback:
                    args.hold_readback=False
                    report('RESTORING',cycle=cycle,diagnostic='Paused before inventory readback; no save accepted')
                    (run/'readback-inspection.ready.json').write_text(json.dumps({'gamePid':pid,'roots':roots(reader),'selected':selected},indent=2))
                    deadline=time.monotonic()+600
                    while not (run/'continue-readback').exists():
                        if not reader.alive():report('GAME_CLOSED_LAST_GOOD_SAVE_RETAINED');return
                        if time.monotonic()>deadline:raise TimeoutError('Readback diagnostic pause expired')
                        time.sleep(.25)
                    manifest=json.loads((Path(__file__).parent/'obt-manifest.json').read_text())
                    for row in manifest['runtimeFiles']:
                        if hashlib.sha256((Path(__file__).parent/row['name']).read_bytes()).hexdigest()!=row['sha256']:
                            raise ValueError('Reviewed runtime manifest differs before diagnostic resume')
                from restore_armor import restore_equipped
                restore_equipped(reader,pid,args.debugger,run/('armor-restoration-'+str(cycle)),source['payload']['inventory'])
                from restore_armor import commands as restore_armor_commands
                armor_commands=restore_armor_commands(reader,roots(reader),source['payload']['inventory'])
                if armor_commands:
                    script('restore-zero-armor.txt',armor_commands)
                    for _ in range(100):
                        if not restore_armor_commands(reader,roots(reader),source['payload']['inventory']):break
                        time.sleep(.01)
                    else:raise RuntimeError('Saved zero armor durability was not restored')
            if not attached_active:
                from local_nickname import nickname
                from profile_reflection import Reflection
                expected_name=nickname()
                actual_name=Reflection(reader).selected(roots(reader)['player'],['PlayerNamePrivate'])['PlayerNamePrivate']
                (run/'nickname-status.json').write_text(json.dumps({'expected':expected_name,'actual':actual_name,'matches':actual_name==expected_name}),encoding='utf-8')
                if actual_name!=expected_name:raise ValueError('In-game nickname did not match the launcher name')
            if not attached_active and not fresh and os.environ.get('HUNGER_CREATOR_MODE')=='1':
                from creator_restore import restore_missing
                restore_missing(reader,pid,args.debugger,run/('creator-restoration-'+str(cycle)),source['payload']['quests'])
            actual=stable_capture(pid)
            if not attached_active and not fresh and os.environ.get('HUNGER_CREATOR_MODE')=='1':
                from creator_restore import ordered_readback
                actual['quests']=ordered_readback(source['payload']['quests'],actual['quests'])
            if not attached_active:actual=preserve_unavailable(actual,source['payload'])
            (run/('active-attachment-profile.json' if attached_active else 'restored-profile.json')).write_text(json.dumps(actual,ensure_ascii=False,indent=2),encoding='utf-8')
            if attached_active:
                selected=verify_identity(reader,roots(reader))
                active_save=store.path(selected)
                raid=RaidCoordinator(active_save,selected,lambda payload,who=selected:store.save(who,payload),run)
                world_name=reader.obj(reader.q(roots(reader)['handler']+0xb0))
                accepted=store.load(selected)
                if accepted:actual=preserve_unavailable(actual,accepted['payload'])
                experience=ExperienceCoordinator(active_save,selected,raid,run)
            elif fresh:
                validate_initial_readback(actual)
                diff=[key for key in actual if key not in ('quests','questLines') and actual[key]!=source['payload'].get(key)]
                if diff: raise RuntimeError('Fresh character initialization mismatch: '+', '.join(diff))
            elif actual!=source['payload']:
                from restore_quest_readback import reconcile, native_fetch_objectives
                reevaluated=reconcile(source['payload'],actual)
                if not reevaluated:
                    reevaluated=reconcile(source['payload'],actual,
                        fetch_objectives=native_fetch_objectives(reader))
                if reevaluated:
                    report('RESTORE_NATIVE_QUESTS_READY',quests=reevaluated,cycle=cycle)
                else:
                    diff=[key for key in actual if actual[key]!=source['payload'].get(key)]
                    from restore_quest_readback import mismatch_details
                    details=mismatch_details(source['payload'],actual)
                    raise RuntimeError('Restoration mismatch: '+', '.join(diff)+'; quest differences: '+json.dumps(details,ensure_ascii=True))
            ability_expected=run/'abilities-expected.json'
            if not attached_active and ability_expected.exists():
                from local_abilities import verify as verify_abilities
                verify_abilities(reader,roots(reader),json.loads(ability_expected.read_text(encoding='utf-8')))
            if not attached_active:
                from raid_spawn_diagnostics import record as record_raid_spawn
                record_raid_spawn(reader,world_name,run,cycle)
            raid.save(actual,world_name)
            source=store.load(selected)
            quests=QuestCoordinator(active_save,selected,
                lambda payload,who=selected:store.save(who,payload),run)
            vendors=VendorCoordinator(selected,
                lambda who=selected:store.load(who)['payload'],
                lambda payload,who=selected:store.save(who,payload),run)
            if not attached_active and world_name.lower().startswith('chateau'):
                # Only a verified fresh native restore and durable castle save
                # may reconcile an interrupted reward. Active attachment must
                # never reinterpret live partial mutations as a rollback.
                from restore_quest_readback import native_fetch_objectives
                quests.restored(actual,baseline=quest_restore_baseline,
                    fetch_objectives=lambda:native_fetch_objectives(reader))
            from native_fetch_gate import install as install_fetch_gate
            install_fetch_gate(reader,pid,args.debugger,run,already_paused=not attached_active)
            from creator_service import create as creator_service
            def prepare_creator():
                return creator_service(reader,pid,args.debugger,run,args.save,selected,
                    lambda:experience.durable(world_name),lambda payload:experience.save(payload,world_name),
                    lambda quest:quests.complete_creator(reader,pid,args.debugger,quest),world_name=world_name)
            if not attached_active:
                # Enumerate immutable creator definitions while the existing
                # restore pause still protects the UObject array from GC.
                creator=prepare_creator()
                report('RESTORE_VERIFIED',calls=count,cycle=cycle)
                stage = 'WAITING_FOR_RESTORE_RESUME'
                # Send only once. Phase 3 is still valid until the debugger
                # finishes this script and publishes phase 4 just before g.
                resume_commands = (
                    castle_scope_commands(world_name)
                    + 'eq 0x10000070060 0\n'
                    + raid.after_restore_commands(reader,world_name)
                    + vendors.after_restore_commands(reader,world_name)
                    + local_experience.after_restore_commands(reader,roots(reader))
                    + 'eq 0x10000070008 4\ng\n'
                )
                script('restore-resume.txt', resume_commands)
                if not wait_for_restore_resume(reader):
                    report('GAME_CLOSED_LAST_GOOD_SAVE_RETAINED')
                    return
            if attached_active:
                from live_native_queue import LiveQueue
                q=LiveQueue(reader,pid,args.debugger,roots(reader)['handler'],run)
                creator=prepare_creator()
                q.script('castle-fetch-scope.txt',castle_scope_commands(world_name)+'g\n')
            # Warm immutable name lookup before the next paused NPC transaction.
            from profile_payload import Names
            Names(reader)
            # Graphics and input settings belong to the user; never auto-apply a benchmark.
            from prestige_entry import coordinator as prestige_coordinator
            prestige=prestige_coordinator(reader,pid,args.debugger,run,
                lambda:experience.durable(world_name),lambda payload:experience.save(payload,world_name))
            stage='AUTOSAVE_ACTIVE';report(stage,cycle=cycle)
            raid_countdown=Countdown()
            next_autosave=0.0
            next_names_warm=0.0
            while True:
                wait_for_activity(reader)
                if not reader.alive():
                    report('GAME_CLOSED_LAST_GOOD_SAVE_RETAINED');return
                phase=reader.q(CONTROL+8)
                if phase in (8,10,1):break
                if phase not in (4,5,7):
                    raise ValueError('Unexpected autosave lifecycle phase '+str(phase))
                if phase==4:
                    from local_cosmetic_craft import poll as craft_poll
                    crafted=craft_poll(reader,pid,args.debugger,run,experience.cosmetics,
                        lambda payload:experience.save(payload,world_name),lambda:experience.durable(world_name))
                    if crafted:
                        report('LOCAL_COSMETIC_'+crafted.upper(),cycle=cycle)
                        continue
                    vendor_result=vendors.poll(reader,pid,args.debugger,script)
                    if vendor_result:
                        report('LOCAL_VENDOR_'+vendor_result.upper(),cycle=cycle)
                        continue
                    quest_result=quests.poll(reader,pid,args.debugger)
                    if quest_result:
                        report('LOCAL_QUEST_REWARD_'+quest_result.upper(),cycle=cycle)
                        continue
                    outcome=raid.poll_outcome(reader,pid,args.debugger,script,experience=experience)
                    if outcome:
                        report({'return_requested':'LOCAL_RAID_RETURN_REQUESTED',
                                'waiting_result':'LOCAL_RAID_RESULT_AWAITING_CONFIRMATION',
                                'unconfirmed':'LOCAL_RAID_RESULT_UNCONFIRMED'}[outcome],cycle=cycle)
                        continue
                    xp_result=experience.poll(reader,pid,args.debugger) if reader.q(CONTROL+0x60)==0 else None
                    if xp_result:
                        report('LOCAL_EXPERIENCE_'+xp_result.upper(),cycle=cycle)
                        continue
                if phase==4 and reader.q(CONTROL+0x60)==0:
                    if creator and creator.poll():
                        continue
                    if prestige.poll():
                        report('LOCAL_PRESTIGE_TRANSACTION',cycle=cycle)
                        continue
                    earned=experience.cosmetics.poll(reader,pid,args.debugger,
                        lambda payload:experience.save(payload,world_name),
                        lambda:experience.durable(world_name))
                    if earned:
                        report('LOCAL_COSMETIC_RECIPES_EARNED',recipes=earned,cycle=cycle)
                        continue
                try:
                    if phase==4 and reader.q(CONTROL+0x60)==0:
                        raid_countdown.poll(reader,pid,args.debugger,run,profile_path=active_save)
                    if phase==4 and reader.q(CONTROL+0x60)==1:
                        from local_travel import depart
                        report('SAVING_BEFORE_LOCAL_RAID',cycle=cycle)
                        depart(reader,pid,args.debugger,active_save,run,on_prepare=raid.before_departure,on_abort=raid.abort_departure)
                        report('LOCAL_RAID_TRAVEL_REQUESTED',cycle=cycle)
                        continue
                except DeparturePreparationError as exc:
                    if not exc.recovered:raise
                    raid_countdown.block_until_unready()
                    report('RAID_DEPARTURE_REJECTED',error=str(exc),cycle=cycle)
                now=time.monotonic()
                if phase==4 and now>=next_names_warm:
                    # Refresh append-only names during gameplay, not while a
                    # sale has stopped the audio and game threads.
                    Names(reader)
                    next_names_warm=now+1.0
                if creator and creator.pending:
                    if phase in (5,7):raise ValueError('Creator transaction interrupted; saved checkpoint retained')
                    continue
                if not autosave_due(phase,now,next_autosave):continue
                next_autosave=now+AUTOSAVE_INTERVAL
                error=None
                try:
                    payload=preserve_unavailable(stable_capture(pid),store.load(selected)['payload'])
                    lifecycle_xp=None
                    if phase in (5,7):
                        # Menu/quit already paused natively. Preserve earned XP
                        # semantically; never resume a retiring pawn for a queue.
                        payload,lifecycle_xp=experience.transform_outcome(reader,payload,include_native_pending=True)
                    changed=raid.save(payload,world_name)
                    if lifecycle_xp and lifecycle_xp['ackCommands']:
                        script('experience-lifecycle-ack.txt',lifecycle_xp['ackCommands'])
                    if changed or stage=='SAVE_READ_UNAVAILABLE':
                        report('AUTOSAVE_ACTIVE',lastSaveSha256=read_profile(active_save)['payloadSha256'],character=selected,cycle=cycle)
                        stage='AUTOSAVE_ACTIVE'
                except (OSError,ValueError,KeyError) as exc:
                    error=str(exc)
                    stage='SAVE_READ_UNAVAILABLE'
                    report('SAVE_READ_UNAVAILABLE',error=error,cycle=cycle)
                if phase in (5,7):
                    if reader.q(CONTROL+0x60)==0:
                        raid.interrupt('game_exit' if phase==5 else 'main_menu')
                    saved=read_profile(active_save)
                    state=('EXIT_' if phase==5 else 'MENU_')+('LAST_GOOD_SAVE_RETAINED' if error else 'SAVE_COMPLETE')
                    report(state,lastSaveSha256=saved['payloadSha256'],error=error,cycle=cycle)
                    if phase==5:
                        script('exit-resume.txt','eq 0x10000070008 6\ng\n');return
                    travelling=reader.q(CONTROL+0x60)==2
                    from roster_progress import commands as roster_progress_commands
                    script('roster-progress-refresh.txt',roster_progress_commands(store))
                    destination_phase='0xa' if travelling else '8'
                    script('menu-resume.txt',f'eq 0x10000070008 {destination_phase}\neq 0x10000010008 0\neq 0x10000010020 0\neq 0x10000010300 0\neq 0x10000010400 0\n'+('be 103\n' if travelling else '')+'g\n')
                    break
    except Exception as exc:
        if creator:
            try:creator.failed()
            except Exception:pass
        report('FAILED',stage=stage,error=repr(exc))
        # Never autosave a partial restore. The launcher-owned runtime guard
        # closes only this failed session and explains how to relaunch it.
        raise
    finally:
        if reader:reader.close()

if __name__=='__main__':main()
