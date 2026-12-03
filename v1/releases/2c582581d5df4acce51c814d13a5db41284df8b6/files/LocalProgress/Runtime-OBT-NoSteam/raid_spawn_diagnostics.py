"""One read-only sample at the existing restore pause; no hooks or new pauses."""
import json
import struct
import sys
from pathlib import Path
from runtime_diagnostics import append

MAPS = frozenset(('map01_p_wp', 'map02_p_wp', 'map03_p_wp'))


def summarize(all_points, remaining):
    if len(all_points) != len(set(all_points)) or len(remaining) != len(set(remaining)):
        raise ValueError('Duplicate raid spawn entries')
    if not set(remaining).issubset(all_points):
        raise ValueError('Remaining raid spawns are not a subset')
    return dict(availableCount=len(all_points), remainingCount=len(remaining),
                removedCandidates=[x for x in all_points if x not in set(remaining)])


def sample(r, rt, world_name):
    from native_queue import CONTROL
    from profile_reflection import Reflection
    from restore_quest_readback import is_a
    if world_name.lower() not in MAPS:
        return None
    if r.q(CONTROL+8) != 3:
        raise ValueError('Spawn observation requires the existing restore pause')
    world = r.q(rt['handler']+0xb0)
    if r.obj(world) != world_name:
        raise ValueError('Raid observation world changed')
    f = Reflection(r)
    field = next(x for x in f.fields(r.q(world+16),True) if x['name']=='AuthorityGameMode')
    if field['type'] != 'ObjectProperty':
        raise ValueError('AuthorityGameMode property changed')
    mode = r.q(world+field['offset'])
    # Reviewed TutorialGameMode vtable and its native RaidSpawn arrays. Do not
    # reinterpret another game mode or silently scan the entire UObject pool.
    if not mode or r.q(mode) != r.base+0x900ab48 or not is_a(r,mode,'TutorialGameMode'):
        raise ValueError('Unreviewed raid game mode')
    headers = r.read(mode+0x350,32)
    all_points = [struct.unpack('<Q',v)[0] for v in r.array(mode+0x350,8,1024)]
    remaining = [struct.unpack('<Q',v)[0] for v in r.array(mode+0x360,8,1024)]
    info = summarize(all_points,remaining)
    names = {}
    for point in all_points:
        if not point or not is_a(r,point,'RaidSpawn'):
            raise ValueError('Raid spawn type changed')
        names[point] = f.object_path(point)
    if r.read(mode+0x350,32) != headers or r.q(rt['handler']+0xb0) != world:
        raise ValueError('Raid spawn arrays changed')
    info.update(map=world_name, points=[names[x] for x in all_points],
                removedCandidates=[names[x] for x in info['removedCandidates']],
                state='OBSERVED_AFTER_SPAWN', selectedPointConfirmed=False)
    return info


def record(r, world_name, run, cycle):
    if not world_name or world_name.lower() not in MAPS:
        return
    try:
        from local_profile import roots
        rt = roots(r)
        info = sample(r,rt,world_name)
    except Exception as exc:
        # Optional observation must never reject a restored character.
        info = dict(state='OBSERVATION_UNAVAILABLE',map=world_name,error=str(exc))
    info['cycle'] = cycle
    append(Path(run)/'raid-spawn.jsonl',info)
    compact = {k:v for k,v in info.items() if k != 'points'}
    if 'removedCandidates' in compact:
        compact['removedCandidates'] = compact['removedCandidates'][:16]
    try:
        print('RAID_SPAWN_DIAGNOSTIC '+json.dumps(compact,ensure_ascii=True),file=sys.stderr,flush=True)
    except OSError:
        pass
