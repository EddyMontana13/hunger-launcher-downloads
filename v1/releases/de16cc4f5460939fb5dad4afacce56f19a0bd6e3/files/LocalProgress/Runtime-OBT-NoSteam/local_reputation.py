"""Semantic NPC reputation persistence without copying runtime network identities."""
from profile_reflection import Reflection
from native_queue import operation

def _resolve(r,rt):
    f=Reflection(r);world=r.q(rt['handler']+0xb0);gs=r.q(world+0x1b0)
    if not gs:return None
    comps=[]
    for at in f.sparse(gs+0x238,16):
        obj=r.q(at)
        if obj and r.obj(r.q(obj+16))=='NPCRelationshipComponent':comps.append(obj)
    if not comps:return None
    if len(comps)!=1:raise ValueError('Ambiguous NPC relationship component')
    obj=comps[0];field=next(x for x in f.fields(r.q(obj+16),True) if x['name']=='PlayerNPCRelationships')
    inner=r.q(field['pointer']+0x78);struct=r.q(inner+0x70)
    if r.d(inner+0x34)!=64:raise ValueError('NPC player relationship row layout changed')
    rows=r.array(obj+field['offset'],64,64)
    if not rows:return None
    if len(rows)!=1:raise ValueError('NPC reputation persistence is local-single-player only')
    row=r.q(obj+field['offset'])
    nested=next(x for x in f.fields(struct) if x['name']=='NPCRelationships')
    if nested['offset']!=48:raise ValueError('NPC relationship array layout changed')
    return f,obj,row+nested['offset'],nested

def capture(r,rt):
    resolved=_resolve(r,rt)
    if resolved is None:return None
    f,obj,address,field=resolved
    return f.value(field['pointer'],address)

def restore_operations(r,p,rt,saved):
    if saved is None:return []
    resolved=_resolve(r,rt)
    if resolved is None:
        # Do not invent runtime player identity. Bootstrap native relationship
        # service first, then retry using its current local player row.
        if saved:raise ValueError('NPC reputation service is not initialized for the local player')
        return []
    f,obj,address,field=resolved
    if f.value(field['pointer'],address)==saved:return []
    source=p.property(field['pointer'],saved)
    return [operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],address,source,1),
            operation(r.base+0x56e0cd0,obj)]
