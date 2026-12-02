"""Native bounded calls in a separate control page, preserving autosave lifecycle."""
import ctypes as c,time,uuid
from ctypes import wintypes as w
from pathlib import Path
from debugger_input import send
import native_queue as nq
from profile_payload import Payload
class LiveQueue:
 def __init__(self,r,pid,debugger,handler,run,already_paused=False,restoring=False,defer_pause=False):
  self.r=r;self.debugger=debugger;self.handler=handler;self.run=Path(run).resolve();self.run.mkdir(exist_ok=True)
  if restoring:
   assert already_paused and r.q(0x10000070008)==3 and r.q(0x10000010008)==3,'Restore queue requires paused completed restoration'
  else:
   assert r.q(0x10000070008)==4,'Only attach during active autosave gameplay'
  self.control=0x100000e0000;self.data=self.control+0x1000
  try:self.allocated=r.q(self.control)==0x50524f46494c4531
  except OSError:self.allocated=False
  self.pid=pid;self.paused=already_paused
  if already_paused or defer_pause:return
  self.pause()
 def pause(self):
  if self.paused:return
  r=self.r;pid=self.pid
  k=r.k;k.CheckRemoteDebuggerPresent.argtypes=[w.HANDLE,c.POINTER(w.BOOL)];k.DebugBreakProcess.argtypes=[w.HANDLE]
  h=k.OpenProcess(0x43a,False,pid)
  if not h:raise c.WinError(c.get_last_error())
  try:
   present=w.BOOL();assert k.CheckRemoteDebuggerPresent(h,c.byref(present)) and present.value
   if not k.DebugBreakProcess(h):raise c.WinError(c.get_last_error())
   self.paused=True
  finally:k.CloseHandle(h)
 def script(self,name,txt):
  path=self.run/(Path(name).stem+'-'+uuid.uuid4().hex+'.txt');path.write_text(txt,encoding='ascii');send(self.debugger,'$$><'+str(path))
 def wait(self,phase):
  deadline=time.monotonic()+15.0
  while time.monotonic()<deadline:
   try:
    v=self.r.q(self.control+8)
    if v==phase:return
    if v==255:raise ValueError('A required native result pointer was null; stopped safely')
   except OSError:pass
   if not self.r.alive():raise RuntimeError('Game exited')
   time.sleep(.001)
  raise RuntimeError('Native queue timeout waiting for '+str(phase))
 def prepare(self,p,ops,name):
  """Stage immutable inputs on disk before requesting a gameplay pause."""
  queue=p.add(b''.join(ops));blob=bytes(p.data)
  txt=nq.commands(self.run/(name+'.bin'),blob,queue,len(ops),self.handler,allocate=not self.allocated,pause_at_end=True,control=self.control,data_address=self.data)
  path=self.run/(name+'-'+uuid.uuid4().hex+'.txt');path.write_text(txt,encoding='ascii')
  return path,blob,name
 def execute_prepared(self,prepared):
  if not self.paused:raise ValueError('Native input requires a paused transaction')
  path,blob,name=prepared
  send(self.debugger,'$$><'+str(path));self.wait(9);self.allocated=True
  if self.r.read(self.data,len(blob))!=blob:raise ValueError('Native input readback differs')
  self.script(name+'-arm.txt',f'eq 0x{self.control+8:x} 0\nbe 100 101\ng\n');self.wait(3)
 def execute(self,p,ops,name):
  self.execute_prepared(self.prepare(p,ops,name))
 def resume(self):
  self.script('resume.txt','bd 100 101\ng\n');self.paused=False
