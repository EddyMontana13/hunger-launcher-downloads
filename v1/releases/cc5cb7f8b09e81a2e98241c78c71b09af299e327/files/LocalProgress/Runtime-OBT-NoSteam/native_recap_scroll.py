"""Build one native scroll area around the existing recap text, preserving slots."""
import struct
from local_abilities import _function
from profile_reflection import Reflection
from runtime_objects import find_loaded
from native_queue import operation


def field(r,obj,name):
    return next(x for x in Reflection(r).fields(r.q(obj+16),True) if x['name']==name)


def pointer(r,obj,name):
    return r.q(obj+field(r,obj,name)['offset'])


def call(r,p,obj,name,value=None,*,cls=None,indirect=False,process=None):
    cls=cls or r.q(obj+16)
    fn=_function(r,cls,name);fields=Reflection(r).fields(fn)
    size=max((x['offset']+x['size'] for x in fields),default=1)
    params=p.add(bytes(max(16,size)))
    inputs=[x for x in fields if x['name']!='ReturnValue']
    if inputs:
        if len(inputs)!=1:raise ValueError('Expected one widget setter parameter: '+name)
        x=inputs[0]
        if x['type'] in ('ObjectProperty','ClassProperty'):
            p.pack('Q',params-p.base+x['offset'],value or 0)
        else:
            encoded=p.property(x['pointer'],value)
            p.data[params-p.base+x['offset']:params-p.base+x['offset']+x['size']]=p.data[encoded-p.base:encoded-p.base+x['size']]
    op=operation(process or r.q(r.q(obj)+0x260),obj,fn,params,deref=1 if indirect else 0,required_deref=1 if indirect else 0)
    returns=[x for x in fields if x['name']=='ReturnValue']
    return op,params+(returns[0]['offset'] if returns else 0)


def prepare(r,p,text,height=220.0):
    f=Reflection(r);slot=pointer(r,text,'Slot');parent=pointer(r,slot,'Parent')
    slots_field=field(r,parent,'Slots')
    slots=[struct.unpack('<Q',x)[0] for x in r.array(parent+slots_field['offset'],8,128)]
    children=[pointer(r,x,'Content') for x in slots]
    if text not in children:raise ValueError('Recap text is not a child of its native panel')
    # Capture the complete layout before removing anything. Every retained slot
    # property must have a reflected native setter; unsupported panels fail early.
    layouts=[]
    for old in slots:
        setters=[]
        for x in f.fields(r.q(old+16),True):
            if x['name'] in ('Parent','Content'):continue
            method={'LayoutData':'SetLayout','bAutoSize':'SetAutoSize'}.get(x['name'],'Set'+x['name'])
            try:fn=_function(r,r.q(old+16),method)
            except ValueError:raise ValueError('Unsupported recap slot property: '+x['name'])
            setters.append((method,f.value(x['pointer'],old+x['offset'])))
        layouts.append((old,setters))
    classes=find_loaded(r,{'ScrollBox':'Class','SizeBox':'Class'})
    outer=r.q(text+0x20)
    spawn=r.base+0x3cd0400
    if r.read(spawn,5)!=bytes.fromhex('48895c2418'):raise ValueError('Native widget constructor changed')
    size=p.add(bytes(8));scroll=p.add(bytes(8));ops=[]
    for name,result in [('SizeBox',size),('ScrollBox',scroll)]:
        cls=p.add(struct.pack('<Q',classes[name]));ops.append(operation(spawn,cls,outer,result=result))
    # Spawned widgets are used only inside this one game-thread queue; by its
    # end the original panel owns the size box, scroll box and text through UPROPERTYs.
    def dynamic_call(target,cls,name,source=None,scalar=None):
        default=find_loaded(r,{'Default__'+r.obj(cls):r.obj(cls)})['Default__'+r.obj(cls)]
        op,result=call(r,p,target,name,scalar,cls=cls,indirect=True,process=r.q(r.q(default)+0x260))
        if source is not None:
            # Params are operation argument 3 at byte24. Copy the newly created
            # UObject pointer there before invoking ProcessEvent.
            params=struct.unpack_from('<Q',op,24)[0]
            ops.append(operation(r.base+0x7cc647a,params,source,8))
        ops.append(op);return result
    dynamic_call(size,classes['SizeBox'],'SetHeightOverride',scalar=height)
    dynamic_call(size,classes['SizeBox'],'SetWidthOverride',scalar=560.0)
    ops.append(call(r,p,text,'SetAutoWrapText',True)[0])
    dynamic_call(size,classes['SizeBox'],'SetContent',source=scroll,scalar=None)
    for child in children:ops.append(call(r,p,parent,'RemoveChild',child)[0])
    for i,child in enumerate(children):
        op,new_slot=call(r,p,parent,'AddChild',None if child==text else child)
        if child==text:
            params=struct.unpack_from('<Q',op,24)[0]
            ops.append(operation(r.base+0x7cc647a,params,size,8))
        ops.append(op)
        old,setters=layouts[i]
        for method,value in setters:
            ops.append(call(r,p,new_slot,method,value,cls=r.q(old+16),indirect=True,process=r.q(r.q(old)+0x260))[0])
    dynamic_call(scroll,classes['ScrollBox'],'AddChild',scalar=text)
    return ops,{'sizeResult':size,'scrollResult':scroll,'parent':parent,'text':text,'children':children}


def verify(r,expected):
    size=r.q(expected['sizeResult']);scroll=r.q(expected['scrollResult']);text=expected['text']
    if not size or not scroll:raise ValueError('Native scroll widget construction failed')
    for child,parent in ((text,scroll),(scroll,size),(size,expected['parent'])):
        if pointer(r,pointer(r,child,'Slot'),'Parent')!=parent:raise ValueError('Recap scroll hierarchy differs')
    return {'size':size,'scroll':scroll}
