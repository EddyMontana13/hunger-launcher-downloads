from pathlib import Path
import hashlib
from portable_paths import GAME
EXPECTED='30365fc571b985535e448f73c3daa5d15b31c486d9cd43b870820a3b15d3cd87'
_verified=None
def verify_game():
    global _verified
    stat=GAME.stat();key=(str(GAME),stat.st_size,stat.st_mtime_ns)
    if key!=_verified:
        if hashlib.sha256(GAME.read_bytes()).hexdigest()!=EXPECTED:
            raise ValueError('OBT build changed; migration must be reviewed again')
        _verified=key
