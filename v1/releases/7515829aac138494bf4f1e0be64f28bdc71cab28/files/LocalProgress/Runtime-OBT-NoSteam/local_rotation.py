"""Local map availability using native RaidRotationComponent and packaged map variants."""
import struct,time
from local_profile import components
from runtime_objects import find_loaded
from native_queue import operation

def rotation_operations(r,p,rt):
 world=r.q(rt['handler']+0xb0);gs=r.q(world+0x1b0)
 if any(r.obj(r.q(obj+16))=='RaidRotationComponent' for obj in components(r,p.ref,gs).values()):
  raise ValueError('World already has a raid rotation component')
 loaded=find_loaded(r,{'RaidRotationComponent':'Class','Map_01':'RaidLocationData','Map_02':'RaidLocationData','Map_03':'RaidLocationData'})
 cls=loaded['RaidRotationComponent'];field=next(x for x in p.ref.fields(cls) if x['name']=='RaidLocationStates')
 weather=p.names.get('Raid.Location.Weather.Clear');tod=p.names.get('Raid.Location.TimeOfDay.Noon')
 expires=int((time.time()+86400)*10000000)+621355968000000000
 rows=[];maps=[]
 for key in ('Map_01','Map_02','Map_03'):
  asset=loaded[key]
  if p.ref.selected(asset,['bDisabled','bDevelopmentOnly'])!={'bDisabled':False,'bDevelopmentOnly':False}:continue
  variants=r.array(asset+0x50,64)
  variant=next((v for v in variants if struct.unpack_from('<QQ',v,40)==(weather,tod)),None)
  if variant is None:raise ValueError('No packaged clear/noon map variant for '+key)
  rows.append(struct.pack('<QQQqQ',asset,weather,tod,expires,0))
  maps.append({'id':r.name(r.q(asset+0x30)),'path':r.name(struct.unpack_from('<Q',variant,8)[0]),'weather':r.name(weather),'timeOfDay':r.name(tod)})
 if not rows:raise ValueError('No supported local maps')
 array=p.add(b''.join(rows));source=p.add(struct.pack('<Qii',array,len(rows),len(rows)))
 params=p.add(b'\0'*128);outer=p.add(struct.pack('<QQQ',gs,p.names.get('RaidRotationComponent'),0));result=p.add(b'\0'*8)
 ops=[operation(r.base+0x15bd450,params,cls),operation(r.base+0x7cc647a,params+8,outer,24),
      operation(r.base+0x15cf320,params,result=result),
      operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],result,source,1,deref=2,required_deref=2,offsets=(0,field['offset'],0,0)),
      operation(r.base+0x3aa64f0,result,deref=1,required_deref=1)]
 return ops,result,maps
