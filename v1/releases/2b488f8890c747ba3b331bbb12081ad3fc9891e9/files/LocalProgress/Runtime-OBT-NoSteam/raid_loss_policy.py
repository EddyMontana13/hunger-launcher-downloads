"""Native failed-raid inventory serialization for the reviewed local build.

PlayerInventory serializer RVA 687c70, called with loss=true, preserves only
component pointers +168 (Lockbox) and +1c8 (LockboxInventory), and writes carried
wealth zero. Stash serialization 56c0730 is separate. This adapter must only be
called for a confirmed failed raid: loss=true is also used by intermediate
quest persistence and is NOT itself evidence of death.
"""
from copy import deepcopy
from inventory_file import validate

PRESERVED = frozenset(('Lockbox', 'LockboxInventory', 'StashItems',
                       'StashWeapons', 'StashExpansions'))


def failed_raid_payload(payload, outcome):
    if outcome not in ('dead', 'abandoned'):
        raise ValueError('Confirmed death or abandonment required for inventory loss')
    validate(payload['inventory'])
    result = deepcopy(payload)
    inventory = result['inventory']
    inventory['wealth'] = 0
    for name in inventory['inventories']:
        if name not in PRESERVED:
            inventory['inventories'][name] = []
    validate(inventory)
    return result
