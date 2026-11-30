"""Locate the existing shared multiplayer queue for solo and friends launchers."""
from pathlib import Path
import sys

def coordinator(*args,**kwargs):
    for parent in Path(__file__).resolve().parents:
        if (parent/'Hunger/Binaries/Win64/Hunger-Win64-Shipping.exe').is_file():
            shared=str(parent/'OfflineDiagnostics')
            if shared not in sys.path:sys.path.append(shared)
            break
    else:raise ValueError('Prestige runtime is outside its verified game installation')
    from prestige_coordinator import register_local
    from mastery_reset_coordinator import WithMasteryReset
    service=register_local(*args,**kwargs)
    if not hasattr(service,"_mastery_reset_bridge"):
        service._mastery_reset_bridge=WithMasteryReset(service)
    return service._mastery_reset_bridge
