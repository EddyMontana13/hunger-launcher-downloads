"""Native quest item/coin grants with a durable, fail-closed receipt journal.

The caller pauses autosave and input, persists start before executing each native
batch, verifies readback, and commits the full profile before marking complete.
An interrupted grant is never retried automatically. XP is not inferred from the
quest's StartingExperience field; XP/reputation policy is a separate service.
"""
import hashlib,json,os,struct,time
from collections import Counter
from pathlib import Path
from native_queue import operation,CONTROL as QUEUE_CONTROL
from profile_reflection import Reflection
from local_profile import canonical,read_inventory

CONTROL=0x10000130000
MAGIC=0x5155455354525744

def startup_text():
    # Only capture real reward-screen closure for the active local player.
    # The worker validates pending status and owns all mutation/receipt stages.
    q=lambda off:f'poi(0x{CONTROL+off:x})'
    gate=(f'.if ((@$t8 == 6) & (poi(0x{QUEUE_CONTROL+8:x}) == 4)) {{ '
      'r @$t17=poi(0x10000010020); '
      '.if (@$t17 != 0) { .if (@r15 == poi(@$t17+0x220)) { '
      f'.if ({q(8)} == 0) {{ eq 0x{CONTROL+0x10:x} @rdi; '
      f'eq 0x{CONTROL+0x18:x} @$t17; eq 0x{CONTROL+0x20:x} @r15; '
      f'eq 0x{CONTROL+8:x} 1; .echo LOCAL_QUEST_REWARD_REQUESTED; }} .else {{ g; }}; '
      '} .else { g; }; } .else { g; }; } .else { g; }')
    # Avoid persistent debugger temporaries: root/other hooks own t17.
    gate=gate.replace('r @$t17=poi(0x10000010020); ','').replace('@$t17','poi(0x10000010020)')
    return (f'.dvalloc /b 0x{CONTROL:x} 0x1000\neq 0x{CONTROL:x} 0x{MAGIC:x} 0\n'
            f'bu140 Hunger_Win64_Shipping+0x5723050 "{gate}"\n')

def inventory_receipt(r,rt):
    inv=read_inventory(r,rt['inventory'],rt['stash']);totals=Counter()
    for rows in inv['inventories'].values():
        for item in rows:totals[item['assetId']]+=item['count']
    return dict(items=dict(sorted(totals.items())),wealth=inv['wealth'],stashWealth=inv['stashWealth'])

def snapshot(r,rt,quest):
    """Return semantic receipt inputs and separate process-bound native pointers."""
    f=Reflection(r);rows=[x for x in r.quest_rows(rt['manager']) if x['quest']==quest]
    if len(rows)!=1 or rows[0]['status']!=2:raise ValueError('Quest is not pending rewards')
    if not rows[0]['objectives'] or any(x['status']!=3 for x in rows[0]['objectives']):
        raise ValueError('Quest objectives are not complete')
    matches=[]
    for at in f.sparse(rt['manager']+0x98,24):
        active=r.q(at+8)
        if active and r.name(r.q(active+0x28))==quest:matches.append(active)
    if len(matches)!=1:raise ValueError('Active quest definition is ambiguous')
    active=matches[0];cls=r.q(active+0x30);cdo=r.q(cls+0x110)
    if not cdo or r.q(cdo+0x120)!=r.q(active+0x28):raise ValueError('Quest class/tag mismatch')
    rewards=cdo+0x178;items=Counter()
    for at in f.sparse(rewards,24):
        definition=r.q(at);qty=r.d(at+8)
        if not definition or not 0<qty<=100000:raise ValueError('Invalid native quest reward')
        items[r.obj(r.q(definition+16))+':'+r.obj(definition)]+=qty
    gold,silver,copper=struct.unpack('<iii',r.read(rewards+80,12))
    wealth=gold*10000+silver*100+copper
    if min(gold,silver,copper)<0 or wealth>0x7fffffff:raise ValueError('Invalid reward currency')
    before=inventory_receipt(r,rt);expected=dict(before);counts=Counter(before['items']);counts.update(items)
    expected['items']=dict(sorted(counts.items()));expected['stashWealth']+=wealth
    if expected['stashWealth']>0x7fffffff:raise ValueError('Reward wealth would overflow')
    # OBT ActiveQuest has no reflected QuestLine field. The retired +0x90
    # read was unused receipt metadata; ClientClaimRewards resolves its own line.
    semantic=dict(character=r.name(r.q(rt['player']+0x4b8)),quest=quest,
      startingExperience=rows[0]['characterExperience'],
      definition=f.object_path(cdo),difficulty=r.read(cdo+0x160,1)[0],
      npc=r.name(r.q(cdo+0x128)),items=dict(items),coins=wealth,before=before,expected=expected)
    native=dict(handler=rt['handler'],player=rt['player'],stash=rt['stash'],
      rewardHandler=r.q(rt['handler']+0x228),rewardMap=rewards,
      questTag=r.q(active+0x28))
    if not native['rewardHandler']:raise ValueError('Native reward handler missing')
    return semantic,native

def award_query_operations(r,p,native,semantic):
    """Native UI's real XP/reputation calculators; execute before journaling grant.

    Returns (operations, {'experience': result-address, 'reputation': address}).
    Zero from an empty server ExperienceSettings.Events table is not a complete
    local progression policy; caller must distinguish that missing configuration.
    """
    addresses={name:p.base+p.reserve(8) for name in ('experience','reputation')}
    return [operation(r.base+0x571c440,native['handler'],native['questTag'],result=addresses['experience']),
            operation(r.base+0x588cd70,semantic['difficulty'],result=addresses['reputation'])],addresses

def grant_operations(r,p,native,semantic):
    """Caller MUST journal grant_started before executing. Map input owns memory."""
    owned=p.base+p.reserve(80)
    ops=[operation(r.base+0x57009d0,owned,native['rewardMap']),
         operation(r.base+0x5720e50,native['rewardHandler'],native['player'],owned)]
    if semantic['coins']:ops.append(operation(r.base+0x5699c80,native['stash'],semantic['coins']))
    return ops

def verify_grant(r,rt,semantic):
    actual=inventory_receipt(r,rt)
    if actual!=semantic['expected']:raise ValueError('Native reward readback differs from exact receipt; do not claim or retry')
    rows=[x for x in r.quest_rows(rt['manager']) if x['quest']==semantic['quest']]
    if len(rows)!=1 or rows[0]['status']!=2:raise ValueError('Quest changed during reward transaction')
    return actual

def claim_operations(r,native):
    return [operation(r.base+0x570d340,native['handler'],native['questTag'])]

def verify_claim(r,rt,semantic):
    rows=[x for x in r.quest_rows(rt['manager']) if x['quest']==semantic['quest']]
    if len(rows)!=1 or rows[0]['status']!=3:raise ValueError('Native quest claim did not complete')
    if inventory_receipt(r,rt)!=semantic['expected']:raise ValueError('Inventory changed while claiming reward')
    return True

class Journal:
    """No automatic replay of ambiguous mutations, even after a process restart."""
    def __init__(self,directory):self.directory=Path(directory)
    def _path(self,key):
        if len(key)!=64 or any(c not in '0123456789abcdef' for c in key):raise ValueError('Invalid receipt key')
        return self.directory/(key+'.json')
    def _write(self,key,row):
        self.directory.mkdir(parents=True,exist_ok=True);path=self._path(key);tmp=path.with_suffix('.tmp')
        with tmp.open('wb') as out:out.write(canonical(row)+b'\n');out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    def prepare(self,semantic,profile_digest):
        # Story quests have one receipt per character. Timed repetitions require
        # an explicit rotation identity; not silently granted twice by this API.
        if 'selectedCharacter' not in semantic:
            raise ValueError('Reward receipt needs the complete character slot identity')
        from character_store import identity
        key=hashlib.sha256(canonical([identity(semantic['selectedCharacter']),semantic['quest'],
                                     semantic.get('rotationIdentity')])).hexdigest()
        path=self._path(key)
        if path.exists():
            old=json.loads(path.read_text(encoding='utf-8'))
            raise ValueError('Reward receipt already exists; no automatic replay: '+old['stage'])
        self._write(key,dict(schemaVersion=1,stage='prepared',createdAt=time.time(),
            profileBefore=profile_digest,semantic=semantic))
        return key

    def rows(self):
        for path in sorted(self.directory.glob('*.json')):
            yield path.stem,json.loads(path.read_text(encoding='utf-8'))

    def recovered_after_restore(self,profile_digest):
        """Only call after a fresh native restore was verified against this hash.

        A failed runtime never commits its partial award. Restoring its durable
        baseline makes retry safe. Keep the abandoned receipt as evidence.
        """
        recovered=[]
        for key,row in list(self.rows()):
            if row['stage']=='complete':continue
            if row.get('profileAfter')==profile_digest:
                row.update(stage='complete',recoveredAt=time.time())
                self._write(key,row)
            elif row.get('profileBefore')==profile_digest:
                archive=self.directory/'aborted';archive.mkdir(exist_ok=True)
                destination=archive/(key+'-'+str(time.time_ns())+'.json')
                os.replace(self._path(key),destination)
            else:
                raise ValueError('Unresolved quest transaction differs from restored profile; do not replay')
            recovered.append(key)
        return recovered
    def transition(self,key,expected,next_stage,**evidence):
        allowed={'prepared':'grant_started','grant_started':'granted_verified',
                 'granted_verified':'claim_started','claim_started':'claimed_verified',
                 'claimed_verified':'complete'}
        row=json.loads(self._path(key).read_text(encoding='utf-8'))
        if row['stage']!=expected or allowed.get(expected)!=next_stage:raise ValueError('Invalid reward receipt transition')
        if next_stage=='complete' and not evidence.get('profileAfter'):raise ValueError('Full profile must be committed before receipt completion')
        row.update(stage=next_stage,updatedAt=time.time(),**evidence);self._write(key,row)
        return row
