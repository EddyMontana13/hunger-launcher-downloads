"""Read-only startup validation; fresh heroes come from native spawn, not a template."""
from pathlib import Path
from local_profile import read_profile
from character_store import CharacterStore
def source(path):
    path=Path(path)
    CharacterStore(path).roster()  # reject corrupt existing slots; never reset
    return read_profile(path) if path.exists() else None
if __name__=='__main__':
    import argparse
    ap=argparse.ArgumentParser();ap.add_argument('path',type=Path)
    doc=source(ap.parse_args().path)
    print('PROFILE_CHECKSUM_VALID' if doc else 'NEW_PLAYER_NATIVE_INITIALIZATION_READY')
