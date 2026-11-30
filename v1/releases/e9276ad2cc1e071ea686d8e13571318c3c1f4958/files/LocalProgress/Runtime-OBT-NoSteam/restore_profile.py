"""Build fresh-process restoration with engine-owned arrays and native inventory/quest APIs."""
import struct,os
from pathlib import Path
from local_profile import roots, PROFILE_FIELDS
from profile_reflection import Reflection
from profile_payload import Payload, script_structs
from inventory_file import build as build_inventory, STATE_SIZES
from native_queue import CONTROL, DATA, operation, commands
from local_party import restore_operations as party_operations
from local_rotation import rotation_operations
from local_interactions import class_slots
from local_characters import experience_refresh_operations

def quest_line_operation(r,p,handler,rows):
    cls=script_structs(r,p.names,['QuestProgressionV2'])['QuestProgressionV2']
    field=next(x for x in p.ref.fields(cls) if x['name']=='QuestLinesStatus')
    values=[{'key':{'TagName':x['line']},'value':{'TagName':x['quest']}} for x in rows]
    source=p.property(field['pointer'],values)
    return operation(r.q(r.q(field['pointer'])+0xf0),field['pointer'],
                     handler+0x240,source,1,deref=2,offsets=(0,0x38+field['offset'],0,0))

def prepare(r,document,run):
    saved=document['payload'];rt=roots(r,require_ready=False);p=Payload(DATA,r);f=Reflection(r)
    if rt['manager']:raise ValueError('Refusing to initialize quests twice')
    if r.name(r.q(rt['player']+0x4b8))!=saved['characterTag']:
        raise ValueError('Selected character differs from this save; character selection must match')
    if r.name(r.q(rt['account']+0x48))!=saved['selectedCharacter']['archetype']:
        raise ValueError('Selected roster character has no separate save yet; refusing to copy another character profile')
    types=script_structs(r,p.names,STATE_SIZES)
    for name,ptr in types.items():
        if r.d(ptr+0x58)!=STATE_SIZES[name]:raise ValueError('Item state layout changed')
    # This subimage must be first, as its native pointers are computed against DATA.
    p.data.extend(build_inventory(saved['inventory'],DATA,types))
    from local_balance import restore_operations as balance_operations
    balance_ops,balance_report=balance_operations(r,p,rt)
    if os.environ.get('HUNGER_CREATOR_MODE')=='1':
        from creator_native import capacity_operations
        capacity_ops,_=capacity_operations(r,p,rt)
        balance_ops+=capacity_ops
    questarray=p.quests(saved['quests']);empty=p.add(b'\0'*16)
    # Import items before quest listeners exist: importing into an initialized
    # quest manager emits acquisition events for already-owned saved loot.
    ops=balance_ops+[operation(r.base+0x56aad80,rt['inventory'],DATA,0),
                     operation(r.base+0x56ab470,rt['stash'],DATA,0),
                     operation(r.base+0x570d8f0,rt['handler'],questarray,empty)]
    ops.append(quest_line_operation(r,p,rt['handler'],saved['questLines']))
    for row in saved['quests']:
        if row['status']==1:
            ops.append(operation(r.base+0x5734930,rt['handler']+0x240,p.names.get(row['quest']),
                                 rt['player']+0x418,0x10000010020,deref=1))

    def copy_leaf(field,destination,value):
        if f.value(field,destination)==value:return
        typ=r.name(r.q(r.q(field+8)))
        if typ=='StructProperty':
            fields={x['name']:x for x in f.fields(r.q(field+0x70),True)}
            for key,item in value.items():
                sub=fields[key];copy_leaf(sub['pointer'],destination+sub['offset'],item)
        else:
            source=p.property(field,value)
            ops.append(operation(r.q(r.q(field)+0xf0),field,destination,source,1))

    for key,(off,_) in PROFILE_FIELDS.items():
        obj=r.q(rt['player']+off);fields={x['name']:x for x in f.fields(r.q(obj+16),True)}
        for name,value in saved['components'][key].items():
            field=fields[name];copy_leaf(field['pointer'],obj+field['offset'],value)
    # Replication is absent in standalone play. Notify the existing local UI
    # subscribers after all experience fields are restored coherently.
    ops.extend(experience_refresh_operations(r,rt,p))
    from local_professions import refresh_operations as profession_refresh
    ops.extend(profession_refresh(r,rt))
    from local_abilities import restore_operations as ability_operations
    from local_prestige import roster
    ability_ops,ability_report=ability_operations(r,rt,p,saved['characterTag'],saved['selectedCharacter']['level'],saved.get('abilities'),roster=roster(saved))
    ops.extend(ability_ops)
    from local_mastery import restore_operations as mastery_operations
    # Read-only migration evidence before any restore call can execute.
    from local_mastery import TREE_OFFSETS
    import json
    mastery = r.q(rt['player']+0x400)
    bindings = {}
    for tree_name, tree_offset in TREE_OFFSETS.items():
        tree = mastery+tree_offset
        interface = r.q(tree+0x140)
        bindings[tree_name] = {'tree':hex(tree), 'interface':hex(interface),
            'owner':hex(r.q(tree+0x130)), 'tag':r.name(r.q(tree+0x128)),
            'interfaceOffset':interface-rt['player'] if interface else None}
        if interface:
            vt=r.q(interface)
            bindings[tree_name]['vtableRva']=hex(vt-r.base)
            bindings[tree_name]['getterRva']=hex(r.q(vt+0x10)-r.base)
    (run/'mastery-bindings.json').write_text(json.dumps({'player':hex(rt['player']),
        'mastery':hex(mastery),'trees':bindings},indent=2),encoding='utf-8')
    mastery_ops, ability_report["masteries"] = mastery_operations(r, rt, p, saved["components"]["mastery"])
    ops.extend(mastery_ops)
    for field in f.fields(r.q(rt['skin']+16))[:3]:
        sub=f.fields(r.q(field['pointer']+0x70))[0]
        copy_leaf(sub['pointer'],rt['skin']+field['offset']+sub['offset'],saved['cosmetics'][field['name']])
    from local_appearance import restore_operations as appearance_operations
    import json
    (run/'abilities-expected.json').write_text(json.dumps(ability_report,ensure_ascii=False,indent=2),encoding='utf-8')
    (run/'balance-expected.json').write_text(json.dumps(balance_report,ensure_ascii=False,indent=2),encoding='utf-8')
    appearance_ops,appearance_report=appearance_operations(r,rt,p,saved['cosmetics'])
    ops.extend(appearance_ops)
    (run/'appearance-expected.json').write_text(json.dumps(appearance_report,ensure_ascii=False,indent=2),encoding='utf-8')
    selected=saved['selectedCharacter'];char=rt['account']+0x40
    encoded=struct.pack('<QQII',selected['id'],p.names.get(selected['archetype']),selected['level'],selected['prestige'])
    if r.read(char,24)!=encoded:ops.append(operation(r.base+0x7cc647a,char,p.add(encoded),24))
    if 'prestigeAccount' in saved:
        from local_prestige import seed_account
        balance=seed_account(saved)
        if r.d(rt['account']+0x68)!=balance:
            ops.append(operation(r.base+0x7cc647a,rt['account']+0x68,p.add(struct.pack('<I',balance)),4))
    from local_nickname import restore_operations as nickname_operations
    ops.extend(nickname_operations(r,p,rt))
    ops.extend(party_operations(r,p,rt,saved['selectedCharacter']))
    if r.obj(r.q(rt['handler']+0xb0)).lower().startswith('chateau'):
        from local_reputation import restore_operations as reputation_operations
        ops.extend(reputation_operations(r,p,rt,saved.get('npcReputation')))
        rotation_ops,_,_=rotation_operations(r,p,rt)
        ops.extend(rotation_ops)
    from local_experience import bootstrap_operations as experience_bootstrap
    ops.extend(experience_bootstrap(r,p,rt))
    queue=p.add(b''.join(ops));blob=bytes(p.data)
    script=commands(run/'profile-input.bin',blob,queue,len(ops),rt['handler'],allocate=False,pause_at_end=True)
    script+=class_slots(r)
    from local_cosmetic_menu import after_restore_commands as cosmetic_menu_commands
    script+=cosmetic_menu_commands(r,rt)
    from local_cosmetic_craft import commands as craft_commands
    from local_cosmetic_equip import commands as equip_commands
    script+=craft_commands(r,rt)+equip_commands(r,rt)
    # Existing local dialogue conditions refer to the initial quest tag at this slot.
    script+=f'eq 0x10000010140 0x{p.names.get("Quest.Eloise.Q01"):x}\n'
    (run/'restore-input.txt').write_text(script,encoding='ascii')
    return blob,rt,len(ops)
