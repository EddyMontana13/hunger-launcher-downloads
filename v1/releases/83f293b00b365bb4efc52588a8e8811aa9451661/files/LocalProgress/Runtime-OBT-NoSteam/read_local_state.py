"""Read-only, build-specific local session inspection; never writes game memory."""
import ctypes as c
from ctypes import wintypes as w
import argparse, json, struct, time
from pathlib import Path

from portable_paths import GAME as EXPECTED
SCRATCH = 0x10000010000

def wait_for_module(enumerate_base, alive, timeout=30.0, clock=time.monotonic, sleep=time.sleep):
    """A newly created Windows process may not yet have a readable loader list."""
    deadline = clock() + timeout
    while True:
        if not alive():
            raise RuntimeError('Game exited before module initialization')
        try:
            base = enumerate_base()
            if base:
                return base
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 299:
                raise
        if clock() >= deadline:
            raise TimeoutError('Game module initialization did not finish within 30 seconds')
        sleep(0.1)

class Reader:
    def __init__(self, pid):
        from obt_build import verify_game
        verify_game()
        self.k = c.WinDLL('kernel32', use_last_error=True)
        self.k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]; self.k.OpenProcess.restype=w.HANDLE
        self.k.ReadProcessMemory.argtypes=[w.HANDLE,c.c_void_p,c.c_void_p,c.c_size_t,c.POINTER(c.c_size_t)]
        self.k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)]
        self.k.CloseHandle.argtypes=[w.HANDLE]
        self.h=self.k.OpenProcess(0x410,False,pid)
        if not self.h: raise c.WinError(c.get_last_error())
        try:
            path=c.create_unicode_buffer(32768); size=w.DWORD(len(path))
            if not self.k.QueryFullProcessImageNameW(self.h,0,path,c.byref(size)): raise c.WinError(c.get_last_error())
            if not Path(path.value).samefile(EXPECTED): raise ValueError(f'Unexpected target process: {path.value!r}')
            ps=c.WinDLL('psapi',use_last_error=True)
            ps.EnumProcessModules.argtypes=[w.HANDLE,c.POINTER(c.c_void_p),w.DWORD,c.POINTER(w.DWORD)]
            mods=(c.c_void_p*2048)(); used=w.DWORD()
            def enumerate_base():
                if not ps.EnumProcessModules(self.h,mods,c.sizeof(mods),c.byref(used)):
                    raise c.WinError(c.get_last_error())
                return mods[0] if used.value >= c.sizeof(c.c_void_p) else None
            self.base=wait_for_module(enumerate_base, self.alive)
            if self.read(self.base,2)!=b'MZ': raise ValueError('Module mismatch')
        except BaseException:
            self.close()
            raise
        self.names={}
    def close(self): self.k.CloseHandle(self.h)
    def alive(self):
        code=w.DWORD()
        self.k.GetExitCodeProcess.argtypes=[w.HANDLE,c.POINTER(w.DWORD)]
        return bool(self.k.GetExitCodeProcess(self.h,c.byref(code))) and code.value==259
    def read(self, addr, size):
        if not 0<=size<=0x200000 or addr<0x10000: raise ValueError('Invalid read bounds')
        buf=c.create_string_buffer(size); got=c.c_size_t()
        if not self.k.ReadProcessMemory(self.h,addr,buf,size,c.byref(got)) or got.value!=size:
            raise OSError(f'Read failed at {addr:x}, size {size:x}: {c.get_last_error()}')
        return buf.raw
    def q(self,a): return struct.unpack('<Q',self.read(a,8))[0]
    def d(self,a): return struct.unpack('<I',self.read(a,4))[0]
    def name(self,value):
        index=value&0xffffffff; number=value>>32
        if index not in self.names:
            block=self.q(self.base+0xa40afc0+0x10+8*(index>>16))
            entry=block+2*(index&0xffff)
            header=struct.unpack('<H',self.read(entry,2))[0]
            length=header>>6
            if not 0<length<1024: raise ValueError(f'Invalid name header {header:x}')
            self.names[index]=self.read(entry+2,length*(2 if header&1 else 1)).decode('utf-16-le' if header&1 else 'ascii')
        text=self.names[index]
        return f'{text}_{number-1}' if number else text
    def obj(self,p): return self.name(self.q(p+0x18)) if p else None
    def array(self,a,stride,limit=1024):
        header=self.read(a,16); ptr,count,capacity=struct.unpack('<Qii',header)
        if not 0<=count<=capacity<=limit: raise ValueError('Invalid array counts')
        data=self.read(ptr,count*stride) if count else b''
        if self.read(a,16)!=header: raise ValueError('Array changed during read')
        return [data[i*stride:(i+1)*stride] for i in range(count)]
    def quest_rows(self,manager):
        result=[]
        for row in self.array(manager+0x88,48):
            tag,xp,status,kind=struct.unpack_from('<QIBB',row)
            if status>3: raise ValueError('Unknown quest status')
            result.append(dict(quest=self.name(tag),characterExperience=xp,status=status,questType=kind,
                expiresAt=struct.unpack_from('<q',row,16)[0] if row[24] else None,
                objectives=[self.objective(v) for v in self.array_from_bytes(row[32:48],24)]))
        return result
    def objective(self,row):
        # FQuestObjectiveInfo reflected layout; skip padding at bytes 9..11.
        tag,status,progress,target,stage=struct.unpack('<QB3xIIi',row)
        return dict(objective=self.name(tag),status=status,currentProgression=progress,
                    target=target,stageIndex=stage)
    def array_from_bytes(self,header,stride):
        ptr,count,capacity=struct.unpack('<Qii',header)
        if not 0<=count<=capacity<=1024: raise ValueError('Invalid nested array')
        data=self.read(ptr,count*stride) if count else b''
        return [data[i*stride:(i+1)*stride] for i in range(count)]
    def snapshot(self):
        if self.q(SCRATCH)!=0x5155455354505242: raise ValueError('No local quest probe')
        handler=self.q(SCRATCH+0x20)
        if not handler: return dict(phase=self.q(SCRATCH+8),ready=False)
        services={name:self.q(handler+off) for name,off in [('subsystem',0x1c0),('interaction',0x218),('reward',0x228),('init',0x230),('timed',0x238),('progression',0x240)]}
        result=dict(phase=self.q(SCRATCH+8),handler=hex(handler),handlerName=self.obj(handler),
            ready=list(self.read(handler+0x180,2)),services={k:hex(v) for k,v in services.items()},
            seed=self.name(self.q(SCRATCH+0x140)))
        if services['progression']: result['quests']=self.quest_rows(services['progression'])
        if services['subsystem']:
            config=self.q(services['subsystem']+0x90)
            result['catalog']=dict(pointer=hex(config),questSlots=self.d(config+0x30),lineSlots=self.d(config+0x80)) if config else None
            if config:
                # TMap entries: stable tag and UClass pointer; null slots are diagnostic only.
                ptr=self.q(config+0x28); count=self.d(config+0x30)
                if count>1024: raise ValueError('Invalid catalog size')
                result['catalog']['quests']=[]
                for i in range(count):
                    row=self.read(ptr+i*24,24); tag,cls=struct.unpack_from('<QQ',row)
                    if cls and tag:
                        result['catalog']['quests'].append(dict(tag=self.name(tag),cls=self.obj(cls)))
        return result

if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('pid',type=int); ap.add_argument('--output',type=Path); args=ap.parse_args()
    r=Reader(args.pid)
    try: result=r.snapshot()
    finally: r.close()
    content=json.dumps(result,indent=2,ensure_ascii=False)
    if args.output: args.output.write_text(content+'\n',encoding='utf-8')
    print(content)
