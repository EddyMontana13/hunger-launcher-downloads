"""Worker-facing local raid transactions; only future departures create journals.

Unjournalled legacy raids retain their existing save behavior. An interrupted
journal never becomes a fabricated death or successful extraction: its working
snapshot remains recoverable while the last castle baseline is loaded.
"""
from copy import deepcopy
import json
from pathlib import Path
import time
from character_store import identity, validate_identity
from local_profile import capture, preserve_unavailable, read_profile
from read_local_state import SCRATCH
from raid_session import RaidSession, digest
from raid_loss_policy import failed_raid_payload
import local_raid_outcomes as outcomes
from local_raid_return import return_to_castle
from raid_result_report import build_report, write_report
from local_raid_results import Presentation, outcome_reason, hook_commands, WIDGET, CLICK

WORLD_MAPS = {'map01_p_wp': 'Raid.Location.Id.Map01',
              'map02_p_wp': 'Raid.Location.Id.Map02',
              'map03_p_wp': 'Raid.Location.Id.Map03'}


class RaidCoordinator:
    def __init__(self, slot_path, selected, commit, run):
        self.path = Path(slot_path)
        self.selected = identity(selected)
        self.commit = commit
        self.run = Path(run)
        self.journal = RaidSession(slot_path)
        self.departing_id = None
        self.presentation = None

    def record(self, state, **extra):
        try:
            (self.run / 'raid-lifecycle-status.json').write_text(json.dumps(
                dict(state=state, character=self.selected, **extra), ensure_ascii=False, indent=2),
                encoding='utf-8')
        except OSError:
            pass

    def body(self):
        body = self.journal.load()
        if body and identity(body['selectedCharacter']) != self.selected:
            raise ValueError('Raid journal belongs to another character')
        return body

    def source_for_world(self, world_name, committed_doc):
        validate_identity(committed_doc['payload'], self.selected)
        body = self.body()
        if body and body['state'] == 'settling':
            self.journal.recover_settlement(self.commit)
            committed_doc = read_profile(self.path)
            body = self.body()
        if not body or body['state'] != 'active':
            return committed_doc
        map_id = WORLD_MAPS.get(world_name.lower())
        if map_id:
            if body['mapId'] != map_id:
                raise ValueError('Active raid map differs from restore destination')
            payload = body['working']
            self.record('RESTORING_RAID_WORKING_STATE', raidId=body['id'], mapId=map_id)
        elif world_name.lower().startswith('chateau'):
            # No earned-loot commit on a crash/menu return. Keep the entire
            # working snapshot in the interrupted journal for recovery.
            payload = body['baseline']
            self.journal.interrupt('technical_interruption')
            self.record('INTERRUPTED_RAID_BASELINE_RESTORED', raidId=body['id'],
                        workingSnapshot=str(self.journal.path))
        else:
            raise ValueError('Unknown local restore world')
        return dict(committed_doc, payload=deepcopy(payload), payloadSha256=digest(payload))

    def before_departure(self, payload, map_id):
        validate_identity(payload, self.selected)
        body = self.journal.begin(payload, map_id)
        self.departing_id = body['id']
        self.record('RAID_PREPARED', raidId=body['id'], mapId=map_id)

    def abort_departure(self):
        body = self.body()
        if body and body['id'] == self.departing_id and body['state'] == 'active':
            self.journal.interrupt('departure_preparation_failed')
            self.record('RAID_PREPARATION_ABORTED', raidId=body['id'])
        self.departing_id = None

    def save(self, payload, world_name):
        validate_identity(payload, self.selected)
        body = self.body()
        map_id = WORLD_MAPS.get(world_name.lower())
        if body and body['state']=='settled' and map_id==body['mapId']:
            # A result screen can outlive its pawn. Never overwrite the durable
            # settlement with that retired pawn on autosave/menu/exit.
            return False
        if body and body['state'] == 'active':
            if map_id != body['mapId']:
                raise ValueError('An active raid cannot commit a castle autosave')
            return self.journal.stage(preserve_unavailable(payload, body['working']))
        # Explicitly preserve accepted pre-journal runs. Never retroactively
        # strip the user's loot or create an imaginary departure baseline.
        return self.commit(payload)

    def after_restore_commands(self, r, world_name):
        """Append these commands BEFORE g in the worker's paused restore-resume."""
        self.departing_id = None
        body = self.body()
        if not body or body['state'] != 'active':
            try:return outcomes.clear_commands() if r.q(outcomes.PAGE) == outcomes.MAGIC else ''
            except OSError:return ''  # Legacy sessions did not install outcome observers.
        if WORLD_MAPS.get(world_name.lower()) != body['mapId']:
            raise ValueError('Cannot arm raid outcomes outside the active raid')
        player = r.q(r.q(SCRATCH+0x20)+0xa8)
        self.record('RAID_OUTCOMES_ARMED', raidId=body['id'])
        return outcomes.arm_commands(r, player)+hook_commands(r)+f'eq 0x{WIDGET:x} 0\neq 0x{CLICK:x} 0\n'

    def interrupt(self, reason='menu_or_quit'):
        journal_reason = 'menu_or_quit' if reason in ('game_exit', 'main_menu') else reason
        if self.journal.interrupt(journal_reason):
            body = self.body()
            self.record('RAID_INTERRUPTED_WITHOUT_PENALTY', raidId=body['id'], reason=reason,
                        workingSnapshot=str(self.journal.path))
            return True
        return False

    def poll_outcome(self, r, pid, debugger, script, *, experience=None):
        """Called before autosave while phase4; native hooks pause themselves.

        Returns None, 'unconfirmed', or 'return_requested'. script(name,text)
        writes/sends debugger input just like profile_worker.script.
        """
        if self.presentation is not None:
            try:
                result=self.presentation.poll(r,pid,debugger,script,self.run)
            except (OSError,ValueError,RuntimeError) as exc:
                # Presentation is not part of the save transaction. Its failure
                # must not terminate the saver after an already committed raid.
                self.record('RESULT_PRESENTATION_FAILED',error=str(exc),
                            raidId=self.presentation.report['raidId'])
                result='confirmed'
            if result!='confirmed':return result
            presentation=self.presentation
            # The click hook returned through the engine's real RET. Suspend
            # at the normal queue boundary, never inside the button delegate.
            return_to_castle(r,pid,debugger,presentation.handler,presentation.player,
                             self.path,self.journal,self.run,already_paused=False)
            self.presentation=None
            return 'return_requested'
        body = self.body()
        if not body or body['state'] != 'active':
            return None
        event = outcomes.pending(r)
        if event is None:
            return None
        result_hooks=hook_commands(r)
        if event['outcome'] == 'unconfirmed':
            script('raid-outcome-unconfirmed.txt', outcomes.clear_commands()+
                   outcomes.arm_commands(r, event['playerState'])+'g\n')
            self.record('RESULT_EVENT_NOT_DEATH', raidId=body['id'])
            return 'unconfirmed'
        fallback = None
        try:
            payload = preserve_unavailable(capture(r), body['working'])
        except (OSError, ValueError, KeyError) as exc:
            if event['outcome'] != 'dead':
                raise  # Success requires the actual extraction snapshot.
            payload = body['working']
            fallback = str(exc)  # Dead pawn can have been unpossessed already.
        xp_report=None
        if experience is not None:
            payload,xp_report=experience.transform_outcome(r,payload,include_native_pending=True,outcome=event['outcome'])
        before=deepcopy(payload)
        handler = r.q(SCRATCH+0x20)
        reason=outcome_reason(r,event['outcome'],handler)
        if event['outcome'] == 'dead':
            payload = failed_raid_payload(payload, 'dead')
        report=build_report(body,before,payload,reason)
        report['experience']=xp_report
        report['experienceGained']=max(0,payload['components']['experience']['ExperienceState']['CurrentExperience']-body['baseline']['components']['experience']['ExperienceState']['CurrentExperience']) if experience is not None else 0
        report_path=write_report(self.journal.directory/'results',report)
        self.journal.settle(event['outcome'], payload, self.commit)
        self.record('RAID_OUTCOME_COMMITTED', raidId=body['id'], outcome=event['outcome'],
                    snapshotFallback=fallback,experience=xp_report,resultReport=str(report_path),reason=reason)
        self.presentation=Presentation(report,event['playerState'],handler)
        script('raid-outcome-cleared.txt', (xp_report['ackCommands'] if xp_report else '')+outcomes.clear_commands()+result_hooks+'g\n')
        for _ in range(50):
            if r.q(outcomes.PAGE+0x18) == 0:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Raid outcome acknowledgement was not accepted')
        return 'waiting_result'
