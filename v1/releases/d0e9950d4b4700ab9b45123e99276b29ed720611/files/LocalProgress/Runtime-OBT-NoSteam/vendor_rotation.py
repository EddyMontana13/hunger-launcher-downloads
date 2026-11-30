"""Persistent thirty-minute merchant generations, shared by solo and authority."""
from copy import deepcopy
import time
import uuid

PERIOD=1800
TICKS=10000000
UNIX_EPOCH=621355968000000000


def transaction_waiting(r):
    # These mailboxes represent native stops owned by the serialized worker.
    for page,magic,offset in ((0x10000160000,0x4c4f43414c56454e,0x10),
        (0x10000280000,0x4e455456454e4431,0x10),
        (0x10000130000,0x5155455354525744,8),
        (0x100001d0000,0x4c4f43414c435231,8)):
        try:
            if r.q(page)==magic:
                phase=r.q(page+offset)
                if phase and (page!=0x100001d0000 or phase==2):return True
        except OSError:pass
    return r.q(0x10000070008)!=4


def transaction_in_flight(r):
    for page,magic in ((0x10000160000,0x4c4f43414c56454e),(0x10000280000,0x4e455456454e4431)):
        try:
            if r.q(page)==magic and r.q(page+0x30):return True
        except OSError:pass
    try:return r.q(0x100001d0000)==0x4c4f43414c435231 and r.q(0x100001d0008)==1
    except OSError:return False


def confirm_pause(r,q):
    # Reserved tail of the local vendor observer page; CDB confirms that the
    # asynchronous DebugBreakProcess has actually stopped the target.
    at=0x10000160f00;nonce=int.from_bytes(uuid.uuid4().bytes[:8],'little')
    q.script('vendor-refresh-pause',f'eq 0x{at:x} 0x{nonce:x}\n')
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        if r.q(at)==nonce:return
        time.sleep(.01)
    raise RuntimeError('Merchant refresh pause was not confirmed')


def validate_clock(state):
    if 'rotation' not in state:return
    clock=state['rotation']
    if (set(clock)!={'period','startedAt','nextAt','cycle'} or clock['period']!=PERIOD
        or any(type(clock[k]) is not int for k in clock)
        or clock['startedAt']<0 or clock['cycle']<0
        or clock['nextAt']-clock['startedAt']!=PERIOD):
        raise ValueError('Invalid persistent merchant rotation')


def ticks(state):
    validate_clock(state)
    return UNIX_EPOCH+state['rotation']['nextAt']*TICKS


def prepare(native,previous,selected,key,config,items,level,now=None):
    now=int(time.time()) if now is None else now
    if type(now) is not int or now<0:raise ValueError('Invalid merchant clock')
    if previous is None:
        state=native.initial_state(selected,key,config,items,level)
    else:
        native.validate_state(previous);validate_clock(previous)
        if previous['configPath']!=config:raise ValueError('Merchant catalog identity changed')
        state=deepcopy(previous)
    clock=state.get('rotation')
    if clock is None:
        # Migrate without replenishing consumed stock or clearing purchases.
        state['rotation']=dict(period=PERIOD,startedAt=now,nextAt=now+PERIOD,cycle=0)
        clock=state['rotation']
    elif now>=clock['nextAt']:
        steps=1+(now-clock['nextAt'])//PERIOD
        start=clock['nextAt']+(steps-1)*PERIOD
        cycle=clock['cycle']+steps
        fresh=native.initial_state(selected,key,config,items,level,seed_epoch=str(start))
        # Avoid an unchanged assortment when the weighted catalog has alternatives.
        old=set(state.get('selection',[]))
        if set(fresh['selection'])==old and fresh['stock']:
            alternatives=sorted((x for x in items if x['assetId'] not in old),key=lambda x:x['assetId'])
            if alternatives:
                row=alternatives[cycle%len(alternatives)]
                fresh['stock'][-1]=dict(assetId=row['assetId'],count=row['maxStack'],state=None)
                fresh['selection'][-1]=row['assetId']
        fresh['rotation']=dict(period=PERIOD,startedAt=start,nextAt=start+PERIOD,cycle=cycle)
        state=fresh
    state=native.expand_state(state,selected,key,items,level)
    validate_clock(state)
    return state


class OpenShops:
    """Only retain observed live shops; never scan or borrow another owner's shop."""
    def __init__(self):
        self.shops={};self.next_poll=0

    def remember(self,r,vendor,ctx,state,binding=None):
        self.shops[vendor]=dict(ctx=deepcopy(ctx),deadline=ticks(state),
            identity=object_identity(r,vendor),binding=binding)

    def due(self,r,native,bindings=None,now=None):
        mono=time.monotonic()
        if mono<self.next_poll:return None
        self.next_poll=mono+1
        if transaction_waiting(r) or transaction_in_flight(r) or r.q(0x10000070060)!=0:return None
        now=int(time.time()) if now is None else now
        for vendor,entry in list(self.shops.items()):
            b=entry['binding']
            if b is not None and (bindings is None or b not in bindings):
                self.shops.pop(vendor,None);continue
            try:
                if object_identity(r,vendor)!=entry['identity']:
                    self.shops.pop(vendor,None);continue
                ctx=native.context(r,vendor,b['rt']) if b is not None else native.context(r,vendor)
                if ctx!=entry['ctx'] or r.q(vendor+0x368)!=entry['deadline']:
                    self.shops.pop(vendor,None);continue
            except (OSError,ValueError,KeyError):
                self.shops.pop(vendor,None);continue
            if UNIX_EPOCH+now*TICKS>=entry['deadline']:
                return dict(event=native.LOAD,vendor=vendor,refresh=True,binding=b,watched=entry)
        return None

    def matches(self,r,native,event):
        entry=event['watched'];vendor=event['vendor'];b=entry['binding']
        try:
            ctx=native.context(r,vendor,b['rt']) if b is not None else native.context(r,vendor)
            return (object_identity(r,vendor)==entry['identity']
                and ctx==entry['ctx'] and r.q(vendor+0x368)==entry['deadline'])
        except (OSError,ValueError,KeyError):return False


def object_identity(r,obj):
    index=r.d(obj+0xc)
    if index>=r.d(r.base+0xa4ee744):raise ValueError('Retired merchant object index')
    chunk=r.q(r.q(r.base+0xa4ee730)+8*(index//65536))
    item=chunk+24*(index%65536)
    if r.q(item)!=obj or r.d(item+8)&0x10200000:raise ValueError('Retired merchant object')
    return (index,r.d(item+16),r.q(obj+16),r.q(obj+24),r.q(obj+32))
