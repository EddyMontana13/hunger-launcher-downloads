"""First-run native graphics benchmark for the portable copy only."""
import ctypes,hashlib,json,math,os,platform,struct,time
from pathlib import Path


def hardware_key():
    class Display(ctypes.Structure):
        _fields_=[('cb',ctypes.c_ulong),('name',ctypes.c_wchar*32),('description',ctypes.c_wchar*128),
                  ('flags',ctypes.c_ulong),('id',ctypes.c_wchar*128),('key',ctypes.c_wchar*128)]
    adapters=[];i=0
    while True:
        d=Display();d.cb=ctypes.sizeof(d)
        if not ctypes.windll.user32.EnumDisplayDevicesW(None,i,ctypes.byref(d),0):break
        if not d.flags&8:adapters.append((d.description,d.id))
        i+=1
    value=[platform.node(),os.environ.get('PROCESSOR_IDENTIFIER',''),adapters]
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def plan(r,p):
    from local_appearance import _objects
    from profile_reflection import Reflection
    from native_queue import operation
    f=Reflection(r);settings=[];functions={}
    for o in _objects(r):
        cls=r.obj(r.q(o+16));name=r.obj(o)
        if cls=='RLHGameUserSettings' and not name.startswith('Default'):settings.append(o)
        if cls=='Function' and name in ('RunHardwareBenchmark','ApplyHardwareBenchmarkResults') and r.obj(r.q(o+32))=='GameUserSettings':functions[name]=o
    if len(settings)!=1 or len(functions)!=2:raise ValueError('Native graphics settings not uniquely available')
    obj=settings[0];process=r.q(r.q(obj)+0x260)
    if process!=r.base+0x15a4640:raise ValueError('Unexpected graphics ProcessEvent')
    fields=f.fields(functions['RunHardwareBenchmark'])
    if [(x['name'],x['offset'],x['size'],x['type']) for x in fields]!=[
        ('WorkScale',0,4,'IntProperty'),('CPUMultiplier',4,4,'FloatProperty'),('GPUMultiplier',8,4,'FloatProperty')]:
        raise ValueError('Native benchmark signature changed')
    if f.fields(functions['ApplyHardwareBenchmarkResults']):raise ValueError('Native graphics apply signature changed')
    params=p.add(struct.pack('<iff',5,1.,1.))
    return obj,[operation(process,obj,functions['RunHardwareBenchmark'],params)],functions['ApplyHardwareBenchmarkResults'],process


def run_if_needed(r,pid,debugger,run):
    if os.environ.get('HUNGER_AUTO_GRAPHICS')!='1':return
    root=Path(__file__).resolve()
    root=next((p for p in root.parents if (p/'hunger-portable.json').is_file()),None)
    if root is None:return
    record=root/'LocalProgress/UEUser/hardware-graphics.json';key=hardware_key()
    try:
        if record.exists() and json.loads(record.read_text('utf8')).get('hardware')==key:return
    except (OSError,ValueError):pass
    from local_profile import roots
    from profile_payload import Payload,Names
    from profile_reflection import Reflection
    from live_native_queue import LiveQueue
    from native_queue import operation
    try:
        Names(r)
        preview=Payload(0x100000e1000,r);obj,_,_,_=plan(r,preview)
        handler=roots(r)['handler']
        if r.q(0x10000070008)!=4:raise ValueError('Native settings not active yet')
    except (OSError,ValueError,KeyError) as error:
        (Path(run)/'hardware-graphics.json').write_text(json.dumps(dict(state='DEFERRED',reason=str(error))),encoding='utf8')
        return
    class BenchmarkQueue(LiveQueue):
        def wait(self,phase):
            end=time.monotonic()+120
            while time.monotonic()<end:
                try:
                    value=self.r.q(self.control+8)
                    if value==phase:return
                    if value==255:raise ValueError('Null benchmark argument')
                except OSError:pass
                if not self.r.alive():raise RuntimeError('Game closed during graphics benchmark')
                time.sleep(.01)
            raise RuntimeError('Graphics benchmark did not finish')
    # The preflight payload already holds validated pointers. No reflection
    # scan is repeated while the game is paused.
    p=Payload(0x100000e1000,r);obj,ops,apply,process=plan(r,p)
    q=BenchmarkQueue(r,pid,debugger,handler,run)
    q.execute(p,ops,'hardware-benchmark')
    try:values=Reflection(r).selected(obj,['LastCPUBenchmarkResult','LastGPUBenchmarkResult'])
    except (OSError,ValueError,KeyError):
        q.resume()
        return  # Optional presentation work must not strand a completed queue.
    valid=len(values)==2 and all(isinstance(v,(int,float)) and math.isfinite(v) and v>0 for v in values.values())
    if valid:
        p=Payload(q.data,r);q.execute(p,[operation(process,obj,apply,0)],'hardware-apply')
    q.resume()
    report=dict(hardware=key,state='APPLIED' if valid else 'FALLBACK_LOW',scores=values)
    # Settings metadata is separate from all hero/quest/inventory profiles.
    try:
        record.parent.mkdir(parents=True,exist_ok=True)
        pending=record.with_suffix('.pending');pending.write_text(json.dumps(report,indent=2),encoding='utf8');os.replace(pending,record)
        (Path(run)/'hardware-graphics.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    except OSError:pass  # Native apply already saved settings; retry marker next launch.
