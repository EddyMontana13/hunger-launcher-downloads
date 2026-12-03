"""Explicit local relationship balance; quest award amounts remain native.

The original server returns complete relationship rows and does not ship its
tier thresholds. These thresholds are a versioned local policy, not recovered
official balance. Only the five verified, already-loaded native tags are used.
"""
from copy import deepcopy
import struct
from local_reputation import capture, restore_operations

POLICY_ID = 'local-npc-reputation-moderate-v1'
TIERS = ('Neutral', 'Friendly', 'Honoured', 'Revered', 'Exalted')
THRESHOLDS = (0, 5000, 12500, 25000, 50000)
TAGS = tuple('Reputation.NPC.'+x for x in TIERS)


def award(rows, npc, amount, known_names, *, normalized_names=False):
    if rows is None:
        raise ValueError('NPC relationship service is absent')
    if type(amount) is not int or not 0 <= amount <= 0x7fffffff:
        raise ValueError('Reputation award must be a nonnegative int32')
    # Payload.Names already owns a casefold-keyed index; do not copy the entire
    # game name pool while a trade has the game paused.
    known = known_names if normalized_names else {x.casefold() for x in known_names}
    if any(x.casefold() not in known for x in TAGS) or npc.casefold() not in known:
        raise ValueError('Required native relationship tags are not loaded')
    result = deepcopy(rows)
    matches = [x for x in result if x['NpcTag']['TagName'].casefold() == npc.casefold()]
    if len(matches) > 1:
        raise ValueError('Duplicate NPC relationship')
    if not amount:
        return result
    if matches:
        row = matches[0]
    else:
        row = dict(NpcTag={'TagName':npc}, Reputation=0, Level={'TagName':TAGS[0]},
                   NextLevelProgress=0.0, PastNextLevelProgress=0.0)
        result.append(row)
    old = row['Reputation']
    if type(old) is not int or not 0 <= old <= 0x7fffffff-amount:
        raise ValueError('NPC reputation would overflow or contains invalid points')
    tag = row['Level']['TagName'].casefold()
    if tag not in [x.casefold() for x in TAGS]:
        raise ValueError('Unknown native relationship tier; preserve without mutation')
    previous_tier = [x.casefold() for x in TAGS].index(tag)
    points = old + amount
    tier = max(previous_tier, max(i for i,v in enumerate(THRESHOLDS) if points >= v))
    def progress(value):
        if tier == len(TAGS)-1:return 1.0
        ratio = max(0.0, min(1.0, (value-THRESHOLDS[tier])/(THRESHOLDS[tier+1]-THRESHOLDS[tier])))
        return struct.unpack('<f',struct.pack('<f',ratio))[0]
    row.update(Reputation=points, Level={'TagName':TAGS[tier]},
               NextLevelProgress=progress(points), PastNextLevelProgress=progress(old))
    return result


def gain_operations(r,p,rt,npc,amount):
    before = capture(r,rt)
    after = award(before,npc,amount,p.names.by_text,normalized_names=True)
    return restore_operations(r,p,rt,after), dict(policyId=POLICY_ID,before=before,after=after,awarded=amount)
