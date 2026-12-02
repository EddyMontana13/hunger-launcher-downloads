"""Build-specific fetch checks without debugger stops on inventory changes.

Only the two already-reviewed result checks are redirected in process memory.
Original IsChateau calls, inventory planning, quantities and discard remain.
No executable on disk is changed. The previous debugger route is the fallback.
"""
import ctypes as c
from ctypes import wintypes as w
import struct,time,json
from pathlib import Path

SITES={0x57249a4:bytes.fromhex('84c0740c4883c420'),
       0x5713638:bytes.fromhex('84c00f84f5040000')}
CONTROL=0x10000070000
SCRATCH=0x10000010000

def guard(control=CONTROL,scratch=SCRATCH):
    # rdi is the native fetch objective at both reviewed sites. Preserve r10;
    # all other GPRs are untouched except AL under the original scoped predicate.
    b=bytearray(b'\x41\x52')
    fix=[]
    def emit(h):b.extend(bytes.fromhex(h))
    def reject():
        emit('0f85');fix.append(len(b));b.extend(b'\0'*4)
    emit('49ba');b.extend(struct.pack('<Q',control))
    emit('49837a0804');reject()             # active local profile
    emit('4983ba4801000001');reject()       # verified Chateau world
    emit('49837a6000');reject()             # no raid transition
    emit('49ba');b.extend(struct.pack('<Q',scratch))
    emit('4d8b52204d85d2')
    emit('0f84');fix.append(len(b));b.extend(b'\0'*4)
    emit('4c3997e0000000');reject()         # objective handler ownership
    emit('4d8b92a8000000')
    emit('4c3997f8000000');reject()         # objective player ownership
    emit('b001')
    end=len(b);emit('415a')
    for at in fix:struct.pack_into('<i',b,at,end-(at+4))
    return bytes(b)

def absolute_jump(address):return b'\xff\x25\0\0\0\0'+struct.pack('<Q',address)

def build(base,address):
    blob=bytearray();patches={}
    for site,original in SITES.items():
        blob.extend(b'\xcc'*(-len(blob)%256));entry=address+len(blob)
        blob.extend(guard());blob.extend(b'\x84\xc0')
        true=(b'\x48\x83\xc4\x20'+absolute_jump(base+0x57249ac)
              if site==0x57249a4 else absolute_jump(base+0x5713640))
        false=base+(0x57249b4 if site==0x57249a4 else 0x5713b35)
        blob.extend(b'\x0f\x84'+struct.pack('<i',len(true)))
        blob.extend(true);blob.extend(absolute_jump(false))
        patches[site]=b'\xe9'+struct.pack('<i',entry-(base+site+5))+b'\x90'*(len(original)-5)
    return bytes(blob),patches

class MBI(c.Structure):
    _fields_=[('BaseAddress',c.c_void_p),('AllocationBase',c.c_void_p),
              ('AllocationProtect',w.DWORD),('PartitionId',w.WORD),
              ('RegionSize',c.c_size_t),('State',w.DWORD),
              ('Protect',w.DWORD),('Type',w.DWORD)]

def free_address(r):
    r.k.VirtualQueryEx.argtypes=[w.HANDLE,c.c_void_p,c.POINTER(MBI),c.c_size_t]
    r.k.VirtualQueryEx.restype=c.c_size_t
    at=(r.base+0x10000000+0xffff)&~0xffff
    while at<r.base+0x70000000:
        info=MBI()
        if not r.k.VirtualQueryEx(r.h,at,c.byref(info),c.sizeof(info)):
            raise c.WinError(c.get_last_error())
        if info.State==0x10000 and info.BaseAddress+info.RegionSize-at>=0x10000:return at
        at=(info.BaseAddress+info.RegionSize+0xffff)&~0xffff
    raise ValueError('No nearby free allocation for fetch gate')

def install(r,pid,debugger,run,*,already_paused=False):
    from live_native_queue import LiveQueue
    from local_profile import roots
    from debugger_input import file_argument
    target=Path(run)/'native-fetch-gate';target.mkdir(exist_ok=True)
    record=target/'installed.json'
    if record.exists():
        doc=json.loads(record.read_text())
        if doc['pid']!=pid or doc['base']!=r.base:raise ValueError('Fetch gate process mismatch')
        blob,patches=build(r.base,doc['address'])
        if r.read(doc['address'],len(blob))!=blob or any(r.read(r.base+site,len(v))!=v for site,v in patches.items()):
            raise ValueError('Installed fetch gate changed')
        return doc
    # Original int3 at the start is allowed only for the reviewed legacy hook.
    for site,original in SITES.items():
        actual=r.read(r.base+site,len(original))
        if actual not in (original,b'\xcc'+original[1:]):raise ValueError('Fetch call site changed')
    address=free_address(r);blob,patches=build(r.base,address)
    path=target/'gate.bin';path.write_bytes(blob)
    q=LiveQueue(r,pid,debugger,roots(r)['handler'],target,already_paused=already_paused,restoring=already_paused)
    # Keep both legacy hooks enabled until all prepared bytes are verified.
    q.script('prepare.txt',f'.dvalloc /b 0x{address:x} 0x1000\n.readmem {file_argument(path)} 0x{address:x} 0x{address+len(blob)-1:x}\nbd 163 164\n.echo FETCH_GATE_PREPARED\n')
    deadline=time.monotonic()+5
    while True:
        try:
            ready=r.read(address,len(blob))==blob and all(r.read(r.base+s,len(v))==v for s,v in SITES.items())
        except OSError:ready=False
        if ready:break
        if time.monotonic()>deadline:raise TimeoutError('Fetch gate preparation failed; game kept paused')
        time.sleep(.002)
    command='bc 163 164\n'+''.join(f'eb 0x{r.base+s:x} '+v.hex(' ')+'\n' for s,v in patches.items())+'.echo FETCH_GATE_PATCHED\n'
    q.script('install.txt',command)
    deadline=time.monotonic()+5
    while not all(r.read(r.base+s,len(v))==v for s,v in patches.items()):
        if time.monotonic()>deadline:raise TimeoutError('Fetch gate patch readback failed; game kept paused')
        time.sleep(.002)
    r.k.FlushInstructionCache.argtypes=[w.HANDLE,c.c_void_p,c.c_size_t]
    if not r.k.FlushInstructionCache(r.h,None,0):raise c.WinError(c.get_last_error())
    doc={'pid':pid,'base':r.base,'address':address,'bytes':len(blob),'installedAt':time.time(),
         'sites':{hex(s):{'original':SITES[s].hex(),'patched':v.hex()} for s,v in patches.items()}}
    record.write_text(json.dumps(doc,indent=2),encoding='utf8')
    if not already_paused:q.resume()
    return doc
