"""Creator-only native operations, executed by the existing single save worker."""
import struct
from collections import Counter
from local_appearance import _objects
from local_abilities import _function
from profile_reflection import Reflection
from native_queue import operation
from creator_protocol import CAPACITY
from inventory_file import STATELESS_CONTENT

def event(r, obj, name, params, layout):
    fn=_function(r,r.q(obj+16),name)
    fields=Reflection(r).fields(fn)
    if {x['name']:(x['offset'],x['size']) for x in fields}!=layout:
        raise ValueError('Native parameter layout changed: '+name)
    process=r.q(r.q(obj)+0x260)
    if process!=r.base+0x15a4640:raise ValueError('Unreviewed ProcessEvent')
    return operation(process,obj,fn,params)

def loaded(r, catalog):
    wanted={x['id']:x for x in catalog['items']};found={};quests={}
    quest_classes={x['className']:x['id'] for x in catalog['quests']}
    f=Reflection(r);cache={}
    for obj in _objects(r):
        cls=r.q(obj+16);kind=r.obj(cls);name=r.obj(obj);ident=kind+':'+name
        if ident in wanted:
            if ident in found:raise ValueError('Ambiguous item definition: '+ident)
            if cls not in cache:cache[cls]={x['name']:x for x in f.fields(cls,True)}
            fields=cache[cls]
            content=r.q(obj+fields['InventoryItemInstanceClass']['offset'])
            content_name=r.obj(content) if content else None
            supported=content_name in STATELESS_CONTENT or content_name in (None,'InventoryInst_DurableArmor',
                                      'InventoryInst_WeapFirearms','InventoryItemInstance_Key')
            found[ident]=dict(wanted[ident],definition=obj,maxStack=r.d(obj+fields['MaxStackSize']['offset']),supported=supported)
        if kind=='BlueprintGeneratedClass' and name in quest_classes:
            quests[quest_classes[name]]=obj
    return found,quests

def capacity_operations(r,p,rt):
    f=Reflection(r);ops=[];expected={};limits={}
    for obj,names,group in ((rt['stash'],('InitialGeneralStorageCapacity','InitialWeaponStorageCapacity'),None),
                            (r.q(rt['stash']+0x120),('MaxSlots',),'StashItems'),
                            (r.q(rt['stash']+0x128),('MaxSlots',),'StashWeapons')):
        if not obj:raise ValueError('Stash container missing')
        fields={x['name']:x for x in f.fields(r.q(obj+16),True)}
        changed=False
        for name in names:
            field=fields[name]
            if field['type']!='IntProperty' or field['size']!=4:raise ValueError('Stash capacity layout changed')
            at=obj+field['offset'];old=r.d(at)
            if old > 0x7fffffff:raise ValueError('Invalid signed stash capacity')
            target=max(old,CAPACITY)
            expected[at]=target
            if group:limits[group]=target
            if old<target:
                ops.append(operation(r.base+0x7cc647a,at,p.add(struct.pack('<i',CAPACITY)),4));changed=True
        if changed and names==('MaxSlots',):ops.append(event(r,obj,'OnRep_MaxSlots',0,{}))
    return ops,(expected,limits)

def delivery_operations(r,p,rt,request,item=None):
    if request['kind']=='gold':return [operation(r.base+0x5699c80,rt['stash'],request['quantity']*10000)]
    # Borrowed one-entry TMap copied by the native reward routine into UE-owned storage.
    # Neither the item instance nor its durability/ammo/key state is synthesized.
    header=p.reserve(80);row=p.reserve(24)
    p.pack('Qii',header,p.base+row,1,1);p.pack('I',header+0x10,1)
    p.pack('IIii',header+0x28,1,128,-1,0)
    p.pack('Qi',row,item['definition'],request['quantity'])
    p.pack('ii',row+12,-1,-1)
    owned=p.base+p.reserve(80);handler=r.q(rt['handler']+0x228)
    if not handler:raise ValueError('Native reward handler missing')
    return [operation(r.base+0x57009d0,owned,p.base+header),
            operation(r.base+0x5720e50,handler,rt['player'],owned)]

def quest_start(r,p,rt,tag,quest_class,experience):
    # ServerTryToAssignQuest requires the absent server-side backend (+1c0).
    # The native client acceptance routine constructs all stages/objectives,
    # binds their owner, updates the quest line and notifies the existing HUD.
    fn=_function(r,r.q(rt['handler']+16),'ClientAddActiveQuest')
    field=Reflection(r).fields(fn)[0]
    layout={x['name']:(x['offset'],x['size']) for x in Reflection(r).fields(r.q(field['pointer']+0x70))}
    if layout!={'QuestClass':(0,8),'StartingExperience':(8,4),'CreatedObjectives':(16,16),
                 'QuestType':(32,1),'bHasValidUntil':(33,1),'ValidUntil':(40,8)}:
        raise ValueError('ClientQuestData layout changed')
    if type(experience) is not int or not 0<=experience<=0x7fffffff:raise ValueError('Invalid starting experience')
    qtype={'DQ':2,'WQ':3,'MQ':4}.get(tag.rsplit('.',1)[1][:2],1)
    params=p.add(struct.pack('<Qi4xQiiBB6xq',quest_class,experience,0,0,0,qtype,0,0))
    return [event(r,rt['handler'],'ClientAddActiveQuest',params,{'ClientQuestData':(0,48)})]

def quest_advance(r,p,rt,quest,target_stage,*,finish=False):
    rows=[x for x in r.quest_rows(rt['manager']) if x['quest']==quest]
    if len(rows)!=1:raise ValueError('Quest was not accepted by the native handler')
    row=rows[0];ops=[]
    eligible=[obj for obj in row['objectives'] if obj['stageIndex']<target_stage and obj['status'] in (1,2)]
    for obj in eligible:
        if obj['stageIndex']<target_stage and obj['status'] in (1,2):
            ready=finish and obj is eligible[-1] and obj['stageIndex']==target_stage-1
            data=p.add(struct.pack('<QQBB',p.names.get(quest),p.names.get(obj['objective']),1,int(ready)))
            ops.append(event(r,rt['handler'],'ClientCompleteObjective',data,
                {'QuestId':(0,8),'ObjectiveId':(8,8),'bSuccessful':(16,1),'bIsReadyToHandIn':(17,1)}))
    return ops
