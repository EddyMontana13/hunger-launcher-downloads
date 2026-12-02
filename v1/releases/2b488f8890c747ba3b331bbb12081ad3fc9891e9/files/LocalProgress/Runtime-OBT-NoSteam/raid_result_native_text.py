"""Native result-page text using the copying FText constructor.

127cfb0 is the MOVE overload and must never receive a borrowed queue buffer.
127d0e0 copies UTF-16 into Unreal-owned storage. SetText consumes that fresh
FText value exactly once, matching native caller 57c31d9..57c3212.
"""
import struct
import uuid
from pathlib import Path
from profile_payload import Payload
from native_queue import operation
from live_native_queue import LiveQueue
from local_raid_results import WIDGET, CLICK, hook_commands
from raid_result_report import page_labels


def text_operations(r,p,widget,text):
    if not widget:raise ValueError('Missing native result text widget')
    setter=r.q(r.q(widget)+0x358)
    if setter!=r.base+0x3641880:
        raise ValueError('Result text widget has an unreviewed setter')
    raw=(text+'\0').encode('utf-16-le')
    data=p.add(raw);string=p.add(struct.pack('<Qii',data,len(raw)//2,len(raw)//2))
    output=p.base+p.reserve(16)
    return [operation(r.base+0x127f150,output,string),operation(setter,widget,output)]


def show_page(r,pid,debugger,handler,widget,title,text,page,total,run,*,language=None):
    if not r.read(widget+0x3e0,1)==b'\x01':raise ValueError('Result widget is no longer active')
    # Fresh directory prevents CDB resuming an overwritten command file.
    directory=Path(run)/('result-page-'+uuid.uuid4().hex)
    p=Payload(0x100000e1000,r)
    ops=text_operations(r,p,r.q(widget+0x4d8),title)
    ops+=text_operations(r,p,r.q(widget+0x4e0),text)
    results_label,return_label=page_labels(language)
    ops+=text_operations(r,p,r.q(widget+0x4c0),results_label)
    from native_recap_scroll import prepare,verify
    scroll_ops,scroll_expected=prepare(r,p,r.q(widget+0x4e0))
    ops+=scroll_ops
    label=button_label(r,r.q(widget+0x4b0))
    if label:ops+=text_operations(r,p,label,return_label)
    q=LiveQueue(r,pid,debugger,handler,directory)
    try:
        q.execute(p,ops,'result-text')
        verify(r,scroll_expected)
        q.script('result-ready.txt',hook_commands(r)+'be 162\n'+f'eq 0x{WIDGET:x} 0x{widget:x}\neq 0x{CLICK:x} 0\nbd 100 101\ng\n')
    except Exception:
        # An adapter failure must not leave a visible game hung in a debugger.
        q.resume()
        raise


def button_label(r,button):
    from profile_reflection import Reflection
    f=Reflection(r);pending=[button];seen=set()
    while pending and len(seen)<100:
        obj=pending.pop()
        if not obj or obj in seen:continue
        seen.add(obj)
        if r.q(r.q(obj)+0x358)==r.base+0x3641880:return obj
        fields={x['name']:x for x in f.fields(r.q(obj+16),True)}
        if 'WidgetTree' in fields:
            tree=r.q(obj+fields['WidgetTree']['offset'])
            if tree:
                root=next(x for x in f.fields(r.q(tree+16),True) if x['name']=='RootWidget')
                pending.append(r.q(tree+root['offset']))
        if 'Slots' in fields:
            for raw in r.array(obj+fields['Slots']['offset'],8,100):
                slot=struct.unpack('<Q',raw)[0]
                content=next(x for x in f.fields(r.q(slot+16),True) if x['name']=='Content')
                pending.append(r.q(slot+content['offset']))
    return None
