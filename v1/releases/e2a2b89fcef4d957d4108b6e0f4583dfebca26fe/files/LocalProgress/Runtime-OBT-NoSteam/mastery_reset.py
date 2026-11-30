"""Solo mastery reset: native-confirmed requests, no import-time game access."""
from copy import deepcopy
import hashlib
import struct

TREES=('PhysiologyTree','CunningTree','MartialTree','SurvivalTree','MeleeTree')
PAGE=0x100003c0000
MAGIC=0x4d52535400000001
HOOK=0x5547d70
COMPLETE=0x54a3b00
SUCCESS=0x551c1d0
SETTINGS=0x549fca0
PRICE=0x5530990
BP=286


def integer(n,maximum=0x7fffffff):
    if type(n) is not int or not 0<=n<=maximum:
        raise ValueError('Invalid mastery reset integer')
    return n


def plan(before,price,reset_count,*,world):
    if world.casefold()!='chateau_p_wp':
        return None,'outside_chateau'
    integer(price);integer(reset_count)
    mastery=before['components']['mastery']
    current=integer(mastery['ResetCount'])
    if current!=reset_count:return None,'stale_request'
    if current==0x7fffffff:return None,'reset_count_limit'
    spent=0;seen=set()
    for tree in TREES:
        for row in mastery[tree]['AllocatedPerks']:
            asset=row['PerkId'];name=asset['PrimaryAssetName']
            if asset['PrimaryAssetType']['Name']!='MasteryTreeNode' or not isinstance(name,str) or not name or name in seen:
                raise ValueError('Invalid or duplicate mastery node')
            seen.add(name);spent+=integer(row['AllocatedPoints'])
    if not spent:return None,'nothing_allocated'
    wealth=integer(before['inventory']['stashWealth'])
    if wealth<price:return None,'insufficient_stash_currency'
    after=deepcopy(before)
    for tree in TREES:after['components']['mastery'][tree]['AllocatedPerks']=[]
    after['components']['mastery']['ResetCount']=current+1
    after['inventory']['stashWealth']=wealth-price
    return after,'reset'


def verify_readback(before,expected,actual):
    """Accept only exact reset or the observed native leg-armor unequip.

    Removing LegArmor mastery revokes the equipment slot. Native ability
    removal transfers that same item into ItemInventory. Preserve its full
    state and count; require every other field and item to match the plan.
    This does not move items or change the candidate snapshot itself.
    """
    if actual==expected:return None
    perks=before['components']['mastery']['SurvivalTree']['AllocatedPerks']
    if not any(row['PerkId']['PrimaryAssetName']=='DA_Surv_Mast01_LegArmor'
               and row['AllocatedPoints']>0 for row in perks):
        raise ValueError('Unexpected reset change without leg-armor mastery')
    original=expected['inventory']['inventories']
    observed=actual['inventory']['inventories']
    legs=original.get('LegArmorSlot',[])
    if len(legs)!=1 or observed.get('LegArmorSlot')!=[]:
        raise ValueError('Unexpected leg-armor slot change')
    bag=observed.get('ItemInventory',[])
    old_bag=original.get('ItemInventory',[])
    if len(bag)!=len(old_bag)+1:
        raise ValueError('Unequipped leg armor was not preserved in inventory')
    if not any(item==legs[0] and bag[:i]+bag[i+1:]==old_bag
               for i,item in enumerate(bag)):
        raise ValueError('Unequipped item or remaining inventory differs')
    normalized=deepcopy(actual)
    normalized['inventory']['inventories']['LegArmorSlot']=deepcopy(legs)
    normalized['inventory']['inventories']['ItemInventory']=deepcopy(old_bag)
    if normalized!=expected:
        raise ValueError('Reset changed fields beyond the verified equipment transfer')
    return 'LegArmorSlot->ItemInventory'


def success_operation(r,p,mastery,price):
    """Borrow only the fields read by the reviewed native success closure.

    Closure +0 = mastery, +8 = result (Error at +18), +18 = copper price.
    No shared-pointer destructors are called on these borrowed inputs.
    The original native body removes abilities, clears all five trees,
    increments ResetCount, debits stash, notifies inventory/UI and sends RPC.
    """
    from native_queue import operation
    integer(price)
    result=p.add(bytes(0x20))
    closure=p.add(struct.pack('<QQQI4x',mastery,result,0,price))
    return operation(r.base+SUCCESS,closure)


def check_native(r,installed=False):
    from mastery_reset_abi import RANGES
    for address,size,digest in RANGES:
        actual=r.read(r.base+address,size)
        if installed and address==HOOK and actual[:1]==b'\xcc':
            actual=b'\x40'+actual[1:]
        if hashlib.sha256(actual).hexdigest()!=digest:
            raise ValueError('Mastery reset native implementation differs at '+hex(address))


def read_request(r):
    if r.q(PAGE)!=MAGIC:raise ValueError('Mastery reset mailbox header differs')
    seq,ack=struct.unpack('<QQ',r.read(PAGE+8,16))
    if seq==ack:return None
    if seq!=ack+1:raise ValueError('Mastery reset request sequence differs')
    event=struct.unpack('<5Q',r.read(PAGE+24,40))
    if event[0]!=seq:raise ValueError('Incomplete mastery reset request')
    return event
