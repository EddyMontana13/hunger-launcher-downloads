"""Restore native profession notifications after local semantic state loading."""
from native_queue import operation

def refresh_operations(r,rt):
    component=r.q(rt['player']+0x4d0)
    if not component or r.obj(r.q(component+16))!='ProfessionComponent':
        raise ValueError('Profession component layout changed')
    # Native execOnRep_Profession (54c3560) delegates to this no-argument method.
    # It refreshes profession tags, native recipe/UI listeners and loaded sounds.
    # Learning fees, recipe ownership and progression remain native checks.
    target=r.base+0x56e10c0
    if r.read(target,9)!=bytes.fromhex('40535741564883ec40'):
        raise ValueError('Profession notification code differs from reviewed build')
    return [operation(target,component)]
