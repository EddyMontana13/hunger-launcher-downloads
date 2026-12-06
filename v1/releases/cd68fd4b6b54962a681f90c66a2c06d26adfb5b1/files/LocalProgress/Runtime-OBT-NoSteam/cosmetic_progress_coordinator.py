"""Earned cosmetic discovery, serialized by the existing profile worker.

Only authority changes discovery. Native FastArray IDs and deposited materials
survive an append; the native dirty routines notify the replication system.
No ownership, equipment, experience or inventory is granted here.
"""
import json
import struct
import time
from copy import deepcopy
from pathlib import Path

from local_cosmetic_progress import native_catalog, plan
from local_profile import roots, capture, preserve_unavailable
from profile_reflection import Reflection
from profile_payload import Payload, Names
from native_queue import operation, CONTROL
from live_native_queue import LiveQueue
from runtime_diagnostics import append as append_diagnostic


def discovery_operations(r, p, skin, before, after):
    return array_operations(r,p,skin,'DiscoveredCosmetics',before,after)


def array_operations(r, p, skin, name, before, after):
    """Caller must hold the game paused and have verified the pawn owner."""
    if after == before:
        return []
    if after[:len(before)] != before:
        raise ValueError('Cosmetic discovery must only append earned recipes')
    f = p.ref
    outer = next(x for x in f.fields(r.q(skin+16), True) if x['name']==name)
    fields = {x['name']: x for x in f.fields(r.q(outer['pointer']+0x70), True)}
    inner = next(x for x in fields.values() if x['type']=='ArrayProperty')
    counter = fields['IDCounter']
    array = skin+outer['offset']; destination = array+inner['offset']
    element = r.q(inner['pointer']+0x78)
    layout={'DiscoveredCosmetics':(0x420,0x140,0x50,48,4),
            'OwnedCosmetics':(0x298,0x128,0x50,28,3),
            'EquippedCosmetics':(0x170,0x110,0x50,56,2)}[name]
    rep_index=layout[4]
    stride=layout[3]
    if (outer['offset'], inner['offset'], counter['offset'], r.d(element+0x34),rep_index) != layout:
        raise ValueError('Unsupported discovery replication layout')
    if f.value(inner['pointer'], destination) != before:
        raise ValueError('Cosmetic state changed before append')
    if (r.read(r.base+0x4d967a0,16).hex() != '48895c2408574883ec308b410833ff48' or
            r.read(r.base+0x212dfb0,16).hex() != '4c8bd2458bd8498bc2488bd148c1e820'):
        raise ValueError('Native cosmetic dirty function changed')
    encoded = deepcopy(after)
    serial = struct.unpack('<i', r.read(array+counter['offset'],4))[0]
    used = set()
    for i,row in enumerate(encoded):
        rep = struct.unpack('<iii',r.read(r.q(destination)+i*stride,12)) if i<len(before) else (-1,-1,-1)
        if rep[0] == -1:
            if not -1 <= serial < 2147483646:
                raise ValueError('Cosmetic replication counter exhausted')
            serial += 1
            rep = (serial,0,-1)
        if rep[0] in used:
            raise ValueError('Duplicate cosmetic replication ID')
        used.add(rep[0])
        row.update(zip(('ReplicationID','ReplicationKey','MostRecentArrayReplicationKey'),rep))
    source = p.property(inner['pointer'], encoded)
    return [
        operation(r.q(r.q(inner['pointer'])+0xf0), inner['pointer'], destination, source, 1),
        operation(r.base+0x7cc647a, array+counter['offset'], p.add(struct.pack('<i',serial)), 4),
        operation(r.base+0x4d967a0, array),
        operation(r.base+0x212dfb0, skin, r.q(skin+0x38), rep_index),
    ]


class CosmeticProgress:
    def __init__(self, run):
        self.run = Path(run)
        self.catalogs = {}
        self.next_poll = 0
        self.snapshot_read_failures = 0
        self.appearance_key = None
        self.appearance_expected = None

    def catalog(self, r, hero):
        if hero not in self.catalogs:
            self.catalogs[hero] = native_catalog(r, hero=hero)
        return self.catalogs[hero]

    def normalize(self, r, payload):
        return plan(payload, self.catalog(r, payload['characterTag']))

    def poll(self, r, pid, debugger, save, previous):
        now = time.monotonic()
        if now < self.next_poll or r.q(CONTROL+8)!=4 or r.q(CONTROL+0x60)!=0:
            return
        self.next_poll = now+1
        # Live actor components and item arrays may change while sampled. Retry only this
        # read-only preflight; paused transactions and readback still fail hard.
        try:
            rt = roots(r)
            if r.read(rt['pawn']+0x170,1) != b'\x03':
                return  # Never manufacture authority in the joined client.
            before = capture(r)
        except (OSError, ValueError) as exc:
            # A native removal can expose the emptied stack before the item
            # pointer leaves its array. This is only an optimistic preflight:
            # never normalize, pause, grant or save this incomplete snapshot.
            # Other validation failures, and every paused readback, stay fatal.
            if isinstance(exc, ValueError) and str(exc) not in ('Invalid stack count', 'Invalid read bounds', 'Array changed during read'):
                raise
            # Re-read lifecycle after a running snapshot raced character exit.
            # No incomplete state is ever normalized or saved.
            if r.q(CONTROL+8)!=4 or r.q(CONTROL+0x60)!=0:
                self.snapshot_read_failures = 0
                return
            self.snapshot_read_failures += 1
            append_diagnostic(self.run/'cosmetic-progress.jsonl',{'event':'snapshot-read-retry','attempt':self.snapshot_read_failures,'error':str(exc),'time':time.time()})
            if self.snapshot_read_failures >= 5:
                raise
            return
        self.snapshot_read_failures = 0
        after, added = self.normalize(r,before)
        if not added:
            self.refresh_appearance(r,pid,debugger,rt,before)
            return
        # Warm the append-only name pool while audio/game threads still run.
        Names(r)
        q = LiveQueue(r,pid,debugger,rt['handler'],self.run/'cosmetic-progress')
        # Paused snapshot is authoritative; all pointers are reacquired.
        paused = roots(r)
        if paused != rt:
            q.resume()
            return
        before = preserve_unavailable(capture(r),previous())
        after, added = self.normalize(r,before)
        if not added:
            q.resume()
            return
        save(before)
        p = Payload(q.data,r)
        ops = discovery_operations(r,p,rt['skin'],before['cosmetics']['DiscoveredCosmetics'],after['cosmetics']['DiscoveredCosmetics'])
        q.execute(p,ops,'earned-cosmetics')
        actual = preserve_unavailable(capture(r),before)
        if actual != after:
            raise ValueError('Earned cosmetic readback differs; retained pre-transaction save')
        save(actual)
        q.resume()
        append_diagnostic(self.run/'cosmetic-progress.jsonl',{'hero':after['characterTag'],'earned':added,'time':time.time()})
        return added

    def refresh_appearance(self,r,pid,debugger,rt,before):
        try:prepared_appearance=self._prepare_appearance(r,pid,debugger,rt,before)
        except OSError:return  # Read-only live sampling; no native call yet.
        if prepared_appearance is None:return
        q,prepared,key,expected=prepared_appearance
        q.pause()
        if roots(r)!=rt or capture(r)['cosmetics']!=before['cosmetics']:
            q.resume();return
        q.execute_prepared(prepared)
        self.appearance_key,self.appearance_expected=key,expected
        q.resume()

    def _prepare_appearance(self,r,pid,debugger,rt,before):
        world=r.q(rt['handler']+0xb0)
        f=Reflection(r)
        driver=next(x for x in f.fields(r.q(world+16),True) if x['name']=='NetDriver')
        if r.q(world+driver['offset']):return  # NetworkAppearance owns network pawns.
        key=(rt['pawn'],json.dumps(before['cosmetics']['EquippedCosmetics'],sort_keys=True))
        if self.appearance_key is None:
            self.appearance_key=key
            return  # Fresh restore already scheduled its native async appearance.
        from local_appearance import restore_operations,verify
        if key==self.appearance_key:
            if self.appearance_expected and verify(r,rt,self.appearance_expected)['ready']:
                append_diagnostic(self.run/'cosmetic-progress.jsonl',{'event':'equipped-mesh-verified','hero':before['characterTag']})
                self.appearance_expected=None
            return
        ops,expected=restore_operations(r,rt,saved_cosmetics=before['cosmetics'])
        if not ops:return
        p=Payload(0x100000e1000,r)
        q=LiveQueue(r,pid,debugger,rt['handler'],self.run/'cosmetic-appearance',defer_pause=True)
        prepared=q.prepare(p,ops,'equipped-appearance')
        return q,prepared,key,expected
