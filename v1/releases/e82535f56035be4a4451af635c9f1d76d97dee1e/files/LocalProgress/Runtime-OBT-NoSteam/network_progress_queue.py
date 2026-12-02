"""Separate diagnostic native queue for owner-scoped joined progress.

The worker serializes this queue with appearance and local transactions.
Uses the existing reviewed CALL/RET pair and IDs, with a separate mailbox.
"""
import re
import json
import ctypes
import struct
from ctypes import wintypes
from datetime import datetime,timezone
import time
import uuid
from pathlib import Path
from debugger_input import send, script_invocation
from native_debugger_interrupt import interrupt
import native_queue as nq

PAGE=0x10000200000
ACK_PAGE=0x100002a0000
ACK_SIZE=0x1000
ACK_MAGIC=0x50524741434b5631
ACK_VERSION=1
PAUSE_ACK_TIMEOUT=30


class _MemoryRegion(ctypes.Structure):
    _fields_=[('BaseAddress',ctypes.c_void_p),('AllocationBase',ctypes.c_void_p),
        ('AllocationProtect',wintypes.DWORD),('PartitionId',wintypes.WORD),
        ('RegionSize',ctypes.c_size_t),('State',wintypes.DWORD),
        ('Protect',wintypes.DWORD),('Type',wintypes.DWORD)]


def _ack_region(r):
    k=r.k;k.VirtualQueryEx.argtypes=[wintypes.HANDLE,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_size_t]
    k.VirtualQueryEx.restype=ctypes.c_size_t
    region=_MemoryRegion()
    if k.VirtualQueryEx(r.h,ACK_PAGE,ctypes.byref(region),ctypes.sizeof(region))!=ctypes.sizeof(region):
        raise ctypes.WinError(ctypes.get_last_error())
    if not region.BaseAddress or not region.BaseAddress<=ACK_PAGE<ACK_PAGE+ACK_SIZE<=region.BaseAddress+region.RegionSize:
        raise ValueError('Acknowledgement region does not cover the reserved page')
    return region


def _allocate_ack_page(r,pid):
    """Reserve only an exact free diagnostic page, without gameplay calls."""
    k=r.k;k.GetProcessId.argtypes=[wintypes.HANDLE];k.GetProcessId.restype=wintypes.DWORD
    if not r.alive() or k.GetProcessId(r.h)!=pid:raise ValueError('Acknowledgement target identity changed')
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
    k.VirtualAllocEx.argtypes=[wintypes.HANDLE,ctypes.c_void_p,ctypes.c_size_t,wintypes.DWORD,wintypes.DWORD]
    k.VirtualAllocEx.restype=ctypes.c_void_p
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=k.OpenProcess(0x408,False,pid)  # QUERY_INFORMATION | VM_OPERATION.
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    try:
        if k.GetProcessId(handle)!=pid or not r.alive():raise ValueError('Acknowledgement target exited')
        allocated=k.VirtualAllocEx(handle,ACK_PAGE,ACK_SIZE,0x3000,4)
        if not allocated:raise ctypes.WinError(ctypes.get_last_error())
        if allocated!=ACK_PAGE:raise ValueError('Acknowledgement allocation returned an unexpected address')
    finally:k.CloseHandle(handle)


def _ack_storage(r,pid):
    region=_ack_region(r)
    if region.State==0x10000:  # MEM_FREE. Exact reservation fails if another allocator wins.
        _allocate_ack_page(r,pid)
        if r.read(ACK_PAGE,32)!=bytes(32):raise ValueError('Fresh acknowledgement page is not zero initialized')
        return True
    if region.State!=0x1000 or region.AllocationBase!=ACK_PAGE:
        raise ValueError('Acknowledgement page is occupied by a foreign allocation')
    if r.read(ACK_PAGE,16)!=struct.pack('<QQ',ACK_MAGIC,ACK_VERSION):
        raise ValueError('Acknowledgement page has a foreign header')
    return False


def _process_alive(pid):
    """Best-effort PID observation for telemetry only; never controls recovery."""
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    k.OpenProcess.restype=wintypes.HANDLE
    k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    k.WaitForSingleObject.restype=wintypes.DWORD
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=k.OpenProcess(0x100000,False,pid)  # SYNCHRONIZE only, no target writes.
    if not handle:
        error=ctypes.get_last_error()
        if error==87:return False
        raise OSError(error,'Cannot observe debugger process')
    try:
        state=k.WaitForSingleObject(handle,0)
        if state==258:return True
        if state==0:return False
        raise OSError('Unexpected debugger wait state '+str(state))
    finally:k.CloseHandle(handle)


class ProgressQueue:
    def __init__(self,a,debugger,handler,directory,*,pause_telemetry=True):
        self.a=a;self.r=a.r;self.debugger=debugger;self.handler=handler
        self.directory=Path(directory);self.directory.mkdir(parents=True,exist_ok=True)
        self.control=PAGE;self.data=PAGE+0x1000;self.paused=False
        self.native_started=False
        self.pause_telemetry=pause_telemetry

    def _pause_note(self,event,log,offset,marker,*,lifecycle=False,tail=False,error=None):
        """Diagnostics must never replace a queue exception or issue commands."""
        if not self.pause_telemetry:return
        try:
            record=dict(event=event,utc=datetime.now(timezone.utc).isoformat(),monotonic=time.monotonic(),
                gamePid=self.a.pid,debuggerPid=self.debugger,marker=marker.decode('ascii'),
                logOffset=offset,logSize=log.stat().st_size,phase=self.a.phase,
                nativeStarted=self.native_started,pauseRequested=self.paused)
            if error is not None:record['error']=repr(error)
            if lifecycle:
                for name,read in (('gameAlive',self.r.alive),('debuggerAlive',lambda:_process_alive(self.debugger))):
                    try:record[name]=bool(read())
                    except Exception as problem:
                        record[name]=None;record[name+'Error']=repr(problem)
            if tail:
                # At most 8KiB of newly appended bytes; no prior session dump.
                start=max(offset,record['logSize']-8192)
                with log.open('rb') as source:
                    source.seek(start);raw=source.read(8192)
                record.update(tailOffset=start,tailBytes=len(raw),tail=raw.decode('utf8',errors='replace'))
            with (self.directory/'pause-telemetry.jsonl').open('a',encoding='utf8') as out:
                out.write(json.dumps(record,ensure_ascii=False)+'\n')
        except Exception:
            pass

    def script(self,name,text):
        import uuid
        path=self.directory/(name+'-'+uuid.uuid4().hex+'.txt')
        path.write_text(text,encoding='ascii')
        send(self.debugger,script_invocation(path))

    def _acknowledgement(self,marker):
        fresh=_ack_storage(self.r,self.a.pid)
        lo,hi=struct.unpack('<QQ',uuid.uuid4().bytes)
        expected=struct.pack('<4Q',ACK_MAGIC,ACK_VERSION,lo,hi)
        checks=(f'(poi(0x{ACK_PAGE:x})==0) & (poi(0x{ACK_PAGE+8:x})==0) & '
                f'(poi(0x{ACK_PAGE+16:x})==0) & (poi(0x{ACK_PAGE+24:x})==0)' if fresh else
                f'(poi(0x{ACK_PAGE:x})==0x{ACK_MAGIC:x}) & (poi(0x{ACK_PAGE+8:x})=={ACK_VERSION})')
        text=(f'.if ({checks}) {{ eq 0x{ACK_PAGE:x} 0x{ACK_MAGIC:x} {ACK_VERSION} 0x{lo:x} 0x{hi:x}; '
              f'.echo {marker.decode("ascii")}; }} .else {{ .echo PROGRESS_ACK_HEADER_REJECTED; }}\n')
        return expected,text

    def _wait_acknowledgement(self,expected,kind='command'):
        # The debugger log is buffered. A fresh 128-bit nonce, written by CDB
        # after processing the script at a stop, is the completion evidence.
        # A running debugger may take longer to service DebugBreakProcess
        # than a command already submitted at a confirmed stop. Waiting here
        # runs no native operation and never treats elapsed time as an ACK.
        deadline=time.monotonic()+(PAUSE_ACK_TIMEOUT if kind=='pause' else 5)
        while self.r.alive() and time.monotonic()<deadline:
            if self.r.read(ACK_PAGE,len(expected))==expected:return
            time.sleep(.01)
        raise RuntimeError('Debugger did not confirm a stable progress '+kind)

    def confirm_script(self,name,text):
        """Wait for a script processed at a confirmed debugger stop."""
        if not self.paused:raise ValueError('Script confirmation requires a paused target')
        if any(re.match(r'^\s*g(?:h|n)?(?:\s|;|$)',line) for line in text.splitlines()):
            raise ValueError('Confirmed scripts must not resume the target')
        marker=('PROGRESS_SCRIPT_'+uuid.uuid4().hex).encode('ascii')
        expected,ack=self._acknowledgement(marker)
        self.script(name,text+'\n'+ack)
        self._wait_acknowledgement(expected)

    def pause(self):
        if self.r.q(nq.CONTROL+8)!=self.a.phase:raise ValueError('Progress phase changed')
        log=self.a.run/'cdb.log'
        offset=log.stat().st_size
        marker=('PROGRESS_PAUSED_'+uuid.uuid4().hex).encode('ascii')
        self._pause_note('request',log,offset,marker,lifecycle=True)
        expected,ack=self._acknowledgement(marker)
        try:interrupt(self.r,self.a.pid)
        except Exception as error:
            self._pause_note('interrupt-error',log,offset,marker,error=error);raise
        self.paused=True
        self._pause_note('interrupt-returned',log,offset,marker)
        # DebugBreakProcess is asynchronous; only CDB's fresh memory nonce
        # confirms processing. Buffered stdout is retained as diagnostics.
        try:self.script('pause-confirm',ack)
        except Exception as error:
            self._pause_note('send-error',log,offset,marker,error=error);raise
        self._pause_note('send-returned',log,offset,marker)
        try:self._wait_acknowledgement(expected,'pause')
        except Exception:
            self._pause_note('unconfirmed',log,offset,marker,lifecycle=True,tail=True)
            raise
        self._pause_note('confirmed',log,offset,marker)

    def wait(self,phase):
        deadline=time.monotonic()+15
        while self.r.alive() and time.monotonic()<deadline:
            try:
                value=self.r.q(PAGE+8)
                if value==phase:return
                if value==255:raise ValueError('Progress queue null native argument')
            except OSError:pass
            time.sleep(.002)
        raise RuntimeError('Progress native operation did not finish')

    def execute(self,p,ops):
        if not self.paused:raise ValueError('Progress queue must be paused and revalidated')
        if not ops:return
        try:allocated=self.r.q(PAGE)==0x50524f46494c4531
        except OSError:allocated=False
        queue=p.add(b''.join(ops));blob=bytes(p.data)
        text=nq.commands(self.directory/'native-input.bin',blob,queue,len(ops),self.handler,
                         allocate=not allocated,pause_at_end=True,control=PAGE,data_address=self.data)
        # The local queue already owns these two instruction addresses. CDB
        # reuses its existing IDs (100/101) when bu190/bu191 target the same
        # addresses. Renaming only the text leaves the real breakpoints active
        # on every game tick, including while idle. Both queues are serialized
        # by one worker, so arm/disarm the actual shared pair consistently.
        guard=(f'.if (poi(0x{nq.CONTROL+8:x}) != {self.a.phase}) {{ g; }} '
               f'.elsif (@$tid != 0x{self.a.thread:x}) {{ g; }} .elsif ')
        text=text.replace(f'.if (poi(0x{PAGE+8:x}) != 0)',guard+f'(poi(0x{PAGE+8:x}) != 0)',1)
        self.script('input',text);self.wait(9)
        if self.r.read(self.data,len(blob))!=blob:raise ValueError('Progress input readback mismatch')
        self.native_started=True
        self.script('execute',f'eq 0x{PAGE+8:x} 0\nbe 100 101\ng\n')
        self.wait(3)
        self.native_started=False

    def resume(self):
        if self.paused:
            # A timeout/AV during a call is not a safe completion boundary.
            # Leave failure handling to the existing owning-process guard.
            if self.native_started:return
            if self.r.alive():self.script('resume','bd 100 101\ng\n')
            self.paused=False
