"""Remove the playtest's one-prestige UI ceiling at a paused world boundary.

The member is NOT reflected: ExperienceSettings +0x30. Native menu code at
0x584870d loads it and at 0x5848723 compares it with ExperienceState.PrestigeLevel.
Never serialize this policy into a character profile or change an earned rank.
"""
import struct
from local_balance import settings_location
from profile_payload import Payload
from native_queue import operation

# Fits both signed and unsigned native consumers. This is a storage safety
# ceiling, not new progression/rewards. Existing receipt/overflow guards remain.
PRESTIGE_CEILING = 0x7fffffff
MENU_RVA = 0x584870d
MENU_SIGNATURE = bytes.fromhex(
    '448b48303bdf7563488b8e48050000488d963805000045398efc000000488b014c8b8038030000')


def targets(r, owners):
    """Read-only, build-specific validation; deduplicate a host's shared world."""
    if r.read(r.base + MENU_RVA, len(MENU_SIGNATURE)) != MENU_SIGNATURE:
        raise ValueError('Prestige ceiling menu signature differs')
    result = {}
    for rt in owners:
        component, field, _ = settings_location(r, rt)
        if (field['offset'], field['size'], field['type']) != (0xc0, 0xa8, 'StructProperty'):
            raise ValueError('Prestige ceiling settings layout differs')
        at = component + field['offset'] + 0x30
        before = r.d(at)
        if before not in (1, PRESTIGE_CEILING):
            raise ValueError('Unrecognized native prestige ceiling; preserve it')
        if at in result and result[at] != before:
            raise ValueError('Prestige settings changed during planning')
        result[at] = before
    return result


def install(q, r, owners):
    """Caller owns pause/resume and validates world/owner before entering."""
    before = targets(r, owners)
    pending = [at for at, value in before.items() if value != PRESTIGE_CEILING]
    if not pending:
        return False
    p = Payload(q.data, r)
    source = p.add(struct.pack('<I', PRESTIGE_CEILING))
    # Same reviewed native memcpy thunk used by account metadata restoration.
    q.execute(p, [operation(r.base + 0x7ca20ba, at, source, 4) for at in pending])
    if any(r.d(at) != PRESTIGE_CEILING for at in before):
        raise RuntimeError('Prestige ceiling readback differs')
    return True
