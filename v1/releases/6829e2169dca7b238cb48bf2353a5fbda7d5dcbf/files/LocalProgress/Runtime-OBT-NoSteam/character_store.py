"""Independent character slots; never fall back to another hero's progress.

The legacy profile is an export of the last active slot, not a source for a new
character. Each slot uses the existing checksummed, atomic profile writer.
"""
import hashlib
import re
from pathlib import Path
from local_profile import canonical, read_profile, write_profile


def identity(selected):
    tag = selected.get('archetype')
    ident = selected.get('id')
    if not isinstance(tag, str) or not re.fullmatch(r'Character\.Hero\.[A-Za-z0-9_]+', tag):
        raise ValueError('Invalid character archetype')
    if type(ident) is not int or not 0 <= ident < 2**64:
        raise ValueError('Invalid character identifier')
    return {'id': ident, 'archetype': tag}


def slot_key(selected):
    selected = identity(selected)
    suffix = hashlib.sha256(canonical(selected)).hexdigest()[:24]
    return selected['archetype'].rsplit('.', 1)[1] + '-' + suffix


def validate_identity(payload, selected):
    selected = identity(selected)
    if identity(payload['selectedCharacter']) != selected:
        raise ValueError('Character slot does not match selected character')
    if payload['characterTag'] != selected['archetype']:
        raise ValueError('Pawn identity does not match selected character')


class CharacterStore:
    def __init__(self, legacy_path):
        self.legacy_path = Path(legacy_path)
        self.directory = self.legacy_path.parent / 'characters'

    def path(self, selected):
        return self.directory / slot_key(selected) / 'profile.json'

    def load(self, selected):
        path = self.path(selected)
        if not path.exists():
            return None
        doc = read_profile(path)
        validate_identity(doc['payload'], selected)
        return doc

    def save(self, selected, payload, *, export_legacy=True):
        validate_identity(payload, selected)
        changed = write_profile(self.path(selected), payload)
        if export_legacy:
            write_profile(self.legacy_path, payload)
        return changed

    def import_legacy(self):
        """Idempotent import; existing slot always outranks a stale legacy export."""
        doc = read_profile(self.legacy_path)
        selected = identity(doc['payload']['selectedCharacter'])
        validate_identity(doc['payload'], selected)
        current = self.load(selected)
        if current is None:
            self.save(selected, doc['payload'], export_legacy=False)
            current = self.load(selected)
        return current

    def roster(self):
        rows = []
        for path in sorted(self.directory.glob('*/profile.json')):
            doc = read_profile(path)
            selected = doc['payload']['selectedCharacter']
            validate_identity(doc['payload'], selected)
            if path != self.path(selected):
                raise ValueError('Character file is in the wrong slot')
            rows.append(dict(selected, savedAt=doc['savedAt']))
        return rows
