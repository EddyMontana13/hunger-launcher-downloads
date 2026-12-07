"""Durable local raid transaction, independent of native gameplay and UI.

An in-raid autosave is recoverable working state, not an extracted reward. This
module intentionally does not invent death penalties or classify a menu exit as
successful extraction. Settlement requires an explicit native outcome and a
semantic payload captured after the game's outcome processing.
"""
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from character_store import identity, validate_identity
from local_profile import canonical

MAPS = {'Raid.Location.Id.Map01', 'Raid.Location.Id.Map02', 'Raid.Location.Id.Map03'}
OUTCOMES = {'extracted', 'dead', 'abandoned'}

def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()

class RaidSession:
    def __init__(self, character_profile_path):
        self.directory = Path(character_profile_path).parent / 'raids'
        self.path = self.directory / 'active.json'

    def _write(self, body):
        self.directory.mkdir(parents=True, exist_ok=True)
        raw = canonical({'kind': 'hunger-local-raid', 'schemaVersion': 1,
                         'bodySha256': digest(body), 'body': body}) + b'\n'
        pending = self.path.with_suffix('.pending')
        with pending.open('wb') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.replace(pending, self.path)

    def load(self):
        if not self.path.exists():
            return None
        doc = json.loads(self.path.read_text(encoding='utf-8'))
        if doc.get('kind') != 'hunger-local-raid' or doc.get('schemaVersion') != 1:
            raise ValueError('Unsupported local raid journal')
        body = doc['body']
        if digest(body) != doc.get('bodySha256'):
            raise ValueError('Raid journal checksum mismatch')
        if body['mapId'] not in MAPS or body['state'] not in ('active', 'settling', 'settled', 'interrupted'):
            raise ValueError('Invalid local raid state')
        selected = identity(body['selectedCharacter'])
        validate_identity(body['baseline'], selected)
        validate_identity(body['working'], selected)
        if body['state'] in ('settling', 'settled'):
            if body['outcome'] not in OUTCOMES:
                raise ValueError('Unknown raid outcome')
            validate_identity(body['settledPayload'], selected)
        return body

    def begin(self, payload, map_id):
        selected = identity(payload['selectedCharacter'])
        validate_identity(payload, selected)
        if map_id not in MAPS:
            raise ValueError('Unreviewed raid map')
        old = self.load()
        if old and old['state'] not in ('settled', 'interrupted'):
            raise ValueError('A raid is unresolved; preserve or settle it before starting another')
        if old:
            archive = self.directory / (old['id'] + '.json')
            if archive.exists() and archive.read_bytes() != self.path.read_bytes():
                raise ValueError('Raid archive collision')
            if not archive.exists():
                archive.write_bytes(self.path.read_bytes())
        body = {'id': str(uuid.uuid4()), 'state': 'active', 'mapId': map_id,
                'selectedCharacter': selected, 'startedAt': datetime.now(timezone.utc).isoformat(),
                'baseline': payload, 'working': payload}
        self._write(body)
        return body

    def stage(self, payload):
        body = self.load()
        if not body or body['state'] != 'active':
            raise ValueError('No active raid accepts autosaves')
        validate_identity(payload, body['selectedCharacter'])
        if digest(body['working']) == digest(payload):
            return False
        body['working'] = payload
        self._write(body)
        return True

    def settle(self, outcome, payload, commit):
        """Commit exactly one native-processed outcome; retry after a crash safely.

        `commit(payload)` must be the idempotent, checksummed character-slot
        writer. The durable intent is written before calling it. A failed commit
        leaves state=settling; repeat this call or use recover_settlement().
        """
        if outcome not in OUTCOMES:
            raise ValueError('Explicit extraction/death/abandon outcome required')
        body = self.load()
        if not body:
            raise ValueError('No raid to settle')
        if body['state'] == 'interrupted':
            raise ValueError('Interrupted raid is recovery evidence, not a new outcome')
        validate_identity(payload, body['selectedCharacter'])
        if body['state'] in ('settling', 'settled'):
            if body['outcome'] != outcome or digest(body['settledPayload']) != digest(payload):
                raise ValueError('Conflicting raid settlement')
            if body['state'] == 'settled':
                return False
        else:
            body.update(state='settling', outcome=outcome, settledPayload=payload)
            self._write(body)
        return self.recover_settlement(commit)

    def interrupt(self, reason):
        """Retain both snapshots without inventing extraction or death."""
        if reason not in ('technical_interruption', 'menu_or_quit', 'departure_preparation_failed'):
            raise ValueError('Unknown interruption reason')
        body = self.load()
        if not body or body['state'] != 'active':
            return False
        body.update(state='interrupted', interruptionReason=reason,
                    interruptedAt=datetime.now(timezone.utc).isoformat())
        self._write(body)
        return True

    def recover_settlement(self, commit):
        body = self.load()
        if not body or body['state'] != 'settling':
            return False
        commit(body['settledPayload'])
        body['state'] = 'settled'
        body['settledAt'] = datetime.now(timezone.utc).isoformat()
        self._write(body)
        return True
