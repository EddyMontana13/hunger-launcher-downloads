"""Worker integration for local stock and atomic character/trade persistence.

read_payload() returns the current character's accepted semantic payload.
commit(payload) must atomically replace that character profile. No independent
vendor ledger is written, so money/items/purchases share the same commit.
"""
from copy import deepcopy
import json
import time
from pathlib import Path
from uuid import uuid4
from character_store import identity, validate_identity
from local_profile import capture as capture_profile, preserve_unavailable, roots
from live_native_queue import LiveQueue
from profile_payload import Payload
import local_vendor as native
from vendor_rotation import prepare as rotating_state, OpenShops, ticks, transaction_waiting, transaction_in_flight, confirm_pause


def acknowledge_vendor(r, send_script, name, queue_used):
    # The debugger consumes scripts asynchronously. Wait until it retires this
    # event before the worker polls again, even if the next event is identical.
    acknowledgement = native.PAGE + 0xf08
    token = int.from_bytes(uuid4().bytes[:8], 'little') or 1
    disarm_queue = 'bd 100 101\n' if queue_used else ''
    commands = native.acknowledge_commands(resume=False)
    send_script(name, disarm_queue + commands +
                f'eq 0x{acknowledgement:x} 0x{token:x}\ng\n')
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not r.alive() or r.q(acknowledgement) == token:
            return
        time.sleep(.005)
    raise RuntimeError('Merchant event acknowledgement was not confirmed')


class VendorCoordinator:
    def __init__(self, selected, read_payload, commit, run):
        self.selected = identity(selected)
        self.read_payload = read_payload
        self.commit = commit
        self.run = Path(run)
        self.open_shops=OpenShops()

    def record(self, **data):
        try:
            (self.run/'vendor-status.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass

    def after_restore_commands(self, r, world_name):
        if world_name.lower().startswith('chateau'):
            return native.arm_commands(r)
        return f'eq 0x{native.PAGE+8:x} 0\nbd 150 151 152 153 154 155\n'

    def payload_for_commit(self, r, latest, key, state):
        payload = preserve_unavailable(capture_profile(r), latest)
        validate_identity(payload, self.selected)
        vendors = deepcopy(latest.get('vendors', {}))
        vendors[key] = deepcopy(state)
        payload['vendors'] = vendors
        return payload

    def poll(self, r, pid, debugger, script):
        event = native.pending(r)
        if event is None:
            event=self.open_shops.due(r,native)
            if event is None:return None
            ctx=event['watched']['ctx']
            q=LiveQueue(r,pid,debugger,ctx['handler'],self.run/'vendor-refresh')
            confirm_pause(r,q)
            # Hand a racing real transaction back to the normal next poll.
            if transaction_waiting(r):return 'refresh_deferred'
            if transaction_in_flight(r):
                q.resume();return 'refresh_deferred'
            if not self.open_shops.matches(r,native,event):
                q.resume();return 'refresh_retired'
        started = time.perf_counter()
        latest = self.read_payload()
        validate_identity(latest, self.selected)
        vendor = event['vendor']
        ctx = native.context(r, vendor)
        state = deepcopy(latest.get('vendors', {}).get(ctx['key']))
        if event['event'] == native.TRADE:
            if state is None:
                raise ValueError('A native trade has no accepted local stock generation')
            key, state = native.capture(r, vendor, state)
            captured = time.perf_counter()
            q = None
            reputation_report = None
            if event.get('reputation', 0):
                from local_quest_reputation import gain_operations
                q = LiveQueue(r, pid, debugger, ctx['handler'], self.run/'vendor-reputation', already_paused=True)
                p = Payload(q.data, r)
                ops, reputation_report = gain_operations(r, p, roots(r), key, event['reputation'])
                q.execute(p, ops, 'trade-reputation')
            awarded = time.perf_counter()
            # The process is still paused at the original native return; no
            # later UI destruction can retire the vendor before this commit.
            payload = self.payload_for_commit(r, latest, key, state)
            if reputation_report and payload['npcReputation'] != reputation_report['after']:
                raise ValueError('Vendor reputation award did not verify')
            verified = time.perf_counter()
            self.commit(payload)
            committed = time.perf_counter()
            acknowledge_vendor(r, q.script if q else script,
                               'vendor-trade-committed.txt', queue_used=q is not None)
            self.record(state='TRADE_COMMITTED', npc=key, reputation=reputation_report,
                        timingMs={'stock':round((captured-started)*1000,2),
                                  'reputation':round((awarded-captured)*1000,2),
                                  'snapshot':round((verified-awarded)*1000,2),
                                  'diskCommit':round((committed-verified)*1000,2),
                                  'resume':round((time.perf_counter()-committed)*1000,2)})
            return 'trade_committed'

        level = 'Reputation.NPC.Neutral'
        for row in latest.get('npcReputation') or []:
            if row.get('NpcTag', {}).get('TagName') == ctx['key']:
                level = row['Level']['TagName']
                break
        items = native.catalog(r, ctx['config'])
        previous_state = deepcopy(state)
        state = rotating_state(native,state,self.selected,ctx['key'],ctx['configPath'],items,level)
        if state != previous_state:
            # Persist generation before exposing it, preventing reopen/crash
            # from becoming a free stock reroll. No money/item grant occurs.
            self.commit(self.payload_for_commit(r, latest, ctx['key'], state))
        p = Payload(0x100000e1000, r)
        ops = native.initialize_operations(r, p, vendor, state)
        q = LiveQueue(r, pid, debugger, ctx['handler'], self.run/'vendor-load', already_paused=True)
        prepared = time.perf_counter()
        q.execute(p, ops, 'initialize-stock')
        executed = time.perf_counter()
        key, actual = native.capture(r, vendor, state)
        expected = sorted((row['assetId'], row['count']) for row in state['stock'])
        observed = sorted((row['assetId'], row['count']) for row in actual['stock'])
        if observed != expected or actual['purchases'] != state['purchases']:
            raise ValueError('Native vendor stock import differs from accepted stock')
        if r.q(vendor+0x368)!=ticks(state):raise ValueError('Native vendor deadline differs')
        self.open_shops.remember(r,vendor,ctx,state)
        acknowledge_vendor(r, q.script, 'loaded-resume.txt', queue_used=True)
        self.record(state='STOCK_LOADED', npc=key, stacks=len(observed),
                    timingMs={'prepare':round((prepared-started)*1000,2),
                              'nativeQueue':round((executed-prepared)*1000,2),
                              'verifyAndResume':round((time.perf_counter()-executed)*1000,2)})
        return 'stock_loaded'
