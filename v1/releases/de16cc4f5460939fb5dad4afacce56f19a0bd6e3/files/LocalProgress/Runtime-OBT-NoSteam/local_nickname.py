"""Use only the player's explicit launcher name; never a platform/machine identifier."""
import json,os,re
from pathlib import Path
from native_queue import operation

def validate(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9]{1,32}',value):
        raise ValueError('Enter a name (1-32 English letters/digits) in launcher Settings before playing.')
    return value

def nickname():
    value=os.environ.get('HUNGER_OFFLINE_NICKNAME')
    if value is None:
        # Compatibility for the preceding launcher release, whose settings already store an explicit name.
        root=os.environ.get('HUNGER_LAUNCHER_PREVIEW_STATE')
        root=Path(root) if root else Path(os.environ['LOCALAPPDATA'])/'HungerLauncherPreview'
        try:value=json.loads((root/'preferences.json').read_text(encoding='utf-8-sig')).get('nickname')
        except (OSError,ValueError):value=None
    return validate(value)

def restore_operations(r,p,rt):
    name=nickname()
    fields=[f for f in p.ref.fields(r.q(rt['player']+16),True) if f['name']=='PlayerNamePrivate']
    if len(fields)!=1 or fields[0]['type']!='StrProperty' or fields[0]['size']!=16:
        raise ValueError('Player name field layout changed; refusing to write it')
    field=fields[0]
    if not 0<=field['offset']<0x1000:raise ValueError('Player name offset out of range')
    destination=rt['player']+field['offset']
    if p.ref.value(field['pointer'],destination)==name:return []
    source=p.property(field['pointer'],name)
    return [operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],destination,source,1)]

if __name__=='__main__':print(nickname())
