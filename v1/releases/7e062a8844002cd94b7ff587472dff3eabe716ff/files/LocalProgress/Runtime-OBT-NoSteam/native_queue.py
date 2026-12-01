"""Run bounded native calls at the reviewed local player-tick epilogue.

Uses existing CALL/RET instructions and the game's shadow space. No injected
machine code or fabricated return addresses. Inputs are borrowed and immutable.
"""
import struct
from pathlib import Path
from debugger_input import file_argument

CONTROL=0x10000070000
DATA=CONTROL+0x1000
SIZE=0x40000
TICK=0x56e2379
CALL=0x531bbb8
RETURN=0x531bbba
MOD='Hunger_Win64_Shipping'

def operation(fn,*args,deref=0,offsets=(0,0,0,0),result=0,required_deref=0):
    args=list(args)+[0]*(4-len(args))
    if required_deref & ~deref:raise ValueError('Required pointer must be dereferenced')
    return struct.pack('<7Q4iQ',fn,*args,deref,result,*offsets,required_deref)

def commands(payload_path,payload,queue_address,count,handler,allocate=True,pause_at_end=False,control=None,data_address=None):
    assert 0<count<=256 and len(payload)<SIZE-0x1000
    s=CONTROL if control is None else control
    data=DATA if data_address is None else data_address
    def q(off):return f'poi(0x{s+off:x})'
    def put(off,value):return f'eq 0x{s+off:x} {value}; '
    def dispatch():
        body=f'r @r10={q(0x40)}+{q(0x48)}*0x50; '
        for i in range(4):
            body+=f'.if ((poi(@r10+0x48) & {1<<i}) != 0) {{ .if (poi(poi(@r10+0x{8+i*8:x})) == 0) {{ '+put(8,'0xff')+'}; }; '
        body+=f'.if ({q(8)} == 0xff) {{ .echo PROFILE_NULL_NATIVE_ARGUMENT; }} .else {{ '
        for i,reg in enumerate(['rcx','rdx','r8','r9']):
            body+=f'r @{reg}=poi(@r10+0x{8+i*8:x}); '
            body+=f'.if ((poi(@r10+0x28) & {1<<i}) != 0) {{ r @{reg}=poi(@{reg}); }}; '
            body+=f'r @{reg}=@{reg}+dwo(@r10+0x{56+i*4:x}); '
        return body+f'r @rax=poi(@r10); r @rip={MOD}+0x{CALL:x}; g; }}'
    Path(payload_path).write_bytes(payload)
    lines=([f'.dvalloc /b 0x{s:x} 0x{SIZE:x}'] if allocate else [])
    lines+=[f'.readmem {file_argument(payload_path)} 0x{data:x} 0x{data+len(payload)-1:x}',
            put(0,'0x50524f46494c4531'),put(8,9),put(0x28,hex(handler)),
            put(0x40,hex(queue_address)),put(0x48,0),put(0x50,hex(count))]
    begin=(f'.if ({q(8)} != 0) {{ g; }} .elsif (poi(@rdi) != {MOD}+0x8ec5490) {{ g; }} '
           f'.elsif (poi(poi(@rdi+0x2b8)+0x4e8) != {q(0x28)}) {{ g; }} '
           f'.elsif ((@rsp & 0xf) != 0) {{ .echo PROFILE_STACK_MISMATCH; }} .else {{ '+
           put(8,2)+put(0x18,'@rsp')+put(0x20,'@$tid')+'bd 100; .echo PROFILE_NATIVE_BEGIN; '+dispatch()+' }')
    lines.append(f'bu100 {MOD}+0x{TICK:x} "{begin}"')
    end=f'r @rip={MOD}+0x{TICK:x}; '+('' if pause_at_end else 'g;')
    body=(f'.if ({q(8)} != 2) {{ g; }} .elsif (@$tid != {q(0x20)}) {{ g; }} '
          f'.elsif (@rsp != {q(0x18)}) {{ g; }} .else {{ '
          f'r @r10={q(0x40)}+{q(0x48)}*0x50; '
          '.if (poi(@r10+0x30) != 0) { eq poi(@r10+0x30) @rax; }; '+
          put(0x48,q(0x48)+'+1')+f'.if ({q(0x48)} == {q(0x50)}) {{ '+put(8,3)+
          'bd 101; .echo PROFILE_NATIVE_DONE; '+end+' } .else { '+dispatch()+' } }')
    lines.append(f'bu101 {MOD}+0x{RETURN:x} "{body}"')
    # Remain paused and DISARMED until external byte-for-byte input readback.
    lines+=['bd 100 101','.echo PROFILE_INPUT_READY_FOR_VERIFICATION']
    return '\n'.join(lines)+'\n'
