"""Return a settled local raid to the castle at the existing safe player tick.

Unlike departure, this must not recapture a pawn that extraction may already
have unpossessed. The worker captures/settles at the outcome breakpoint first;
this helper uses only the still-owned PlayerState and quest-handler context.
"""
import json
from pathlib import Path
from datetime import datetime, timezone
from character_store import validate_identity
from local_profile import read_profile
from local_travel import travel_operations
from live_native_queue import LiveQueue
from native_queue import CONTROL
from profile_payload import Payload

CASTLE = '/Game/Levels/Chateau/Chateau_p_WP'
OPTIONS = 'DL_Lighting_NoonClear?game=/Game/Blueprints/Core/BP_LocalChateauGameMode.BP_LocalChateauGameMode_C'

def return_to_castle(r, pid, debugger, handler, player_state, profile_path, journal, run, *, already_paused=True):
    body = journal.load()
    if not body or body['state'] != 'settled':
        raise ValueError('Local return requires a committed raid outcome')
    committed = read_profile(profile_path)
    validate_identity(committed['payload'], body['selectedCharacter'])
    if committed['payload'] != body['settledPayload']:
        raise ValueError('Committed character differs from settled raid outcome')
    if r.q(CONTROL+8) != 4 or r.q(CONTROL+0x60) != 0:
        raise ValueError('Another local transition is already active')
    if r.q(0x10000010020) != handler or r.q(handler+0xa8) != player_state:
        raise ValueError('Return context is no longer the current local player')
    if r.name(r.q(player_state+0x4b8)) != body['selectedCharacter']['archetype']:
        raise ValueError('Return player differs from the settled character')
    world = r.q(handler+0xb0)
    expected_map = {'Raid.Location.Id.Map01': 'map01_p_WP',
                    'Raid.Location.Id.Map02': 'map02_p_WP',
                    'Raid.Location.Id.Map03': 'map03_p_WP'}[body['mapId']]
    if r.obj(world).lower() != expected_map.lower():
        raise ValueError('Return world differs from the settled raid map')
    destination = Path(run).resolve()
    target = destination/'local-raid-return.json'
    info = {'raidId': body['id'], 'outcome': body['outcome'],
            'character': body['selectedCharacter'], 'payloadSha256': committed['payloadSha256'],
            'mapPath': CASTLE, 'options': OPTIONS,
            'at': datetime.now(timezone.utc).isoformat(), 'state': 'RETURN_PREPARED'}
    def record(state):
        info['state'] = state
        try:target.write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf-8')
        except OSError:pass
    record('RETURN_PREPARED')
    p = Payload(0x100000e1000, r)
    ops = travel_operations(r, p, player_state, CASTLE, OPTIONS)
    q = LiveQueue(r, pid, debugger, handler, destination/('raid-return-'+body['id']), already_paused=already_paused)
    # execute arms the tick queue and resumes the original extraction stack.
    # OpenLevel therefore runs on a later normal PC tick, not in that stack.
    q.execute(p, ops, 'return-to-castle')
    record('NATIVE_OPEN_LEVEL_RETURNED')
    q.script('return-resume.txt', f'eq 0x{CONTROL+0x60:x} 2\neq 0x{CONTROL+8:x} 0xa\n'
             'eq 0x10000010008 0\neq 0x10000010020 0\neq 0x10000010300 0\neq 0x10000010400 0\n'
             'bd 100 101 162\nbe 103\ng\n')
    record('CASTLE_RESTORE_ARMED')
    return info
