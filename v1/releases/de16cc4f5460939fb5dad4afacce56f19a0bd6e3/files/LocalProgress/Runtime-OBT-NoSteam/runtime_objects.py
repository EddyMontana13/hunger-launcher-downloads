"""Read-only lookup of loaded native objects for local bootstrap inputs."""
import struct

def find_loaded(r,wanted):
 remaining=dict(wanted);found={};chunks=r.q(r.base+0xa4ee730);count=r.d(r.base+0xa4ee744)
 for first in range(0,count,65536):
  data=r.read(r.q(chunks+8*(first//65536)),min(65536,count-first)*24)
  for off in range(0,len(data),24):
   obj,flags=struct.unpack_from('<QI',data,off)
   if not obj or flags&0x10200000:continue
   try:
    name=r.obj(obj)
    if name in remaining and r.obj(r.q(obj+16))==remaining[name]:
     found[name]=obj;del remaining[name]
     if not remaining:return found
   except (ValueError,OSError):continue
 raise ValueError('Required local assets are not loaded: '+str(remaining))
