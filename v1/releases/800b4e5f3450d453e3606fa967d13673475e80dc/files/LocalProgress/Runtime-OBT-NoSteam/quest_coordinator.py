"""One durable transaction for native quest items, money, XP and reputation.

Call poll before autosave on the worker's single thread. BP140 pauses the game
on a real reward dismissal. Any failure deliberately leaves the game paused;
the worker must fail rather than save or resume a partial transaction. Recovery
is allowed only after a new native restore has matched the committed profile.
"""
import hashlib
import json
from pathlib import Path
import time
from character_store import identity, validate_identity
from local_profile import capture, canonical, read_profile, roots, preserve_unavailable
from live_native_queue import LiveQueue
from profile_payload import Payload
import local_quest_rewards as rewards
import local_quest_reputation as reputation
import local_balance
from local_experience import counter_snapshot


def digest(payload):
    return hashlib.sha256(canonical(payload)).hexdigest()


def verify_claim_xp(before,after):
    # A normal native flush moves pending -> captured. Compare the conserved
    # amount and run total, not the individual storage locations. A second
    # award from an indirect native claim delegate must never be paid twice.
    for row in (before,after):
        if row['unappliedTotal']<0:raise ValueError('Invalid pending XP acknowledgement')
    for key in ('nativeRunTotal','unappliedTotal'):
        if before[key]!=after[key]:
            raise ValueError('Native quest claim produced additional XP; do not save or replay')


def creator_claim_before_grant(r,rt,q,native,semantic):
    """Close creator-forced objectives before inventory callbacks can re-evaluate them.

    This is inside the existing durable grant_started transaction. No award is
    issued here; a failed check leaves the saved pre-transaction profile intact.
    """
    before_xp=counter_snapshot(r,rt)
    p=Payload(q.data,r)
    q.execute(p,rewards.claim_operations(r,native),'creator-quest-close-before-award')
    verify_claim_xp(before_xp,counter_snapshot(r,rt))
    rows=[row for row in r.quest_rows(rt['manager']) if row['quest']==semantic['quest']]
    if len(rows)!=1 or rows[0]['status']!=3:
        raise ValueError('Creator quest did not close before award: '+repr(rows))
    if rewards.inventory_receipt(r,rt)!=semantic['before']:
        raise ValueError('Creator quest closure changed inventory before award')


class QuestCoordinator:
    def __init__(self,slot_path,selected,commit,run):
        self.path=Path(slot_path)
        self.selected=identity(selected)
        self.commit=commit
        self.run=Path(run)
        self.journal=rewards.Journal(self.path.parent/'quest-receipts')
        from quest_activation import Activation
        self.activation=Activation(self.run)

    def record(self,state,**extra):
        try:
            (self.run/'quest-reward-status.json').write_text(json.dumps(
                dict(state=state,character=self.selected,**extra),ensure_ascii=False,indent=2),encoding='utf-8')
        except OSError:pass  # Diagnostic only; durable reward receipts stay strict.

    def restored(self,payload,baseline=None,fetch_objectives=None):
        """Call only after fresh-process/world native restore equality checks."""
        validate_identity(payload,self.selected)
        committed=read_profile(self.path)
        if committed['payloadSha256']!=digest(payload):
            raise ValueError('Quest recovery requires the verified durable profile')
        # Native restoration can legitimately normalize the source and
        # reevaluate Fetch goals. Receipt hashes refer to the source BEFORE
        # those verified transformations, not the new readback's hash.
        baseline=payload if baseline is None else baseline
        validate_identity(baseline,self.selected)
        source_hash=digest(baseline)
        pending=[row for _,row in self.journal.rows() if row['stage']!='complete']
        if not pending:return []
        if len(pending)!=1:
            raise ValueError('Multiple unresolved quest transactions; do not replay')
        row=pending[0]
        if identity(row['semantic']['selectedCharacter'])!=self.selected:
            raise ValueError('Quest recovery receipt belongs to another character')
        if source_hash not in (row.get('profileBefore'),row.get('profileAfter')):
            # Older workers saved verified quest reevaluation BEFORE resolving
            # the receipt. Recover only from the checksummed original history
            # and the existing narrow, native-backed Fetch validator. Never
            # accept changed inventory, XP, claimed quests or arbitrary fields.
            from restore_quest_readback import reconcile
            before=row['profileBefore']
            self.journal._path(before)  # validate hash before constructing path
            historical=read_profile(self.path.parent/'history'/(before+'.json'))
            validate_identity(historical['payload'],self.selected)
            if historical['payloadSha256']!=before:
                raise ValueError('Quest recovery history hash mismatch')
            evidence=fetch_objectives() if fetch_objectives is not None else ()
            if not reconcile(historical['payload'],baseline,fetch_objectives=evidence):
                raise ValueError('Unresolved quest transaction differs from restored baseline; do not replay')
            source_hash=before
        return self.journal.recovered_after_restore(source_hash)

    def _commit(self,payload):
        validate_identity(payload,self.selected)
        self.commit(payload)
        committed=read_profile(self.path)
        if committed['payloadSha256']!=digest(payload):
            raise ValueError('Quest transaction full profile commit did not verify')
        return committed['payloadSha256']

    def _snapshot(self,r):
        # Some local services (vendor stock/limits) have no native reflected
        # snapshot. A quest must not erase their accepted per-character state.
        previous=read_profile(self.path)['payload']
        return preserve_unavailable(capture(r),previous)

    @staticmethod
    def _acknowledge(r,q):
        q.script('quest-reward-acknowledge.txt',f'eq 0x{rewards.CONTROL+8:x} 0\n')
        deadline=time.monotonic()+5.0
        while time.monotonic()<deadline:
            if r.q(rewards.CONTROL+8)==0:return
            time.sleep(.01)
        raise RuntimeError('Quest reward acknowledgement was not accepted')

    def poll(self,r,pid,debugger):
        try:
            if r.q(rewards.CONTROL)!=rewards.MAGIC:return None
        except OSError:
            return None  # Already-running legacy sessions have no observer.
        if r.q(rewards.CONTROL+8)==0:
            self.activation.poll(r,pid,debugger)
            return None
        if r.q(rewards.CONTROL+8)!=1:
            raise ValueError('Unknown quest reward request phase')
        rt=roots(r)
        if r.q(rewards.CONTROL+0x18)!=rt['handler'] or r.q(rewards.CONTROL+0x20)!=r.q(rt['handler']+0x220):
            raise ValueError('Quest reward request belongs to a different local player')
        if not r.obj(r.q(rt['handler']+0xb0)).lower().startswith('chateau'):
            raise ValueError('Quest reward transaction requires castle services')
        quest=r.name(r.q(rewards.CONTROL+0x10))
        q=LiveQueue(r,pid,debugger,rt['handler'],self.run,already_paused=True)
        return self._award(r,rt,quest,q)

    def complete_creator(self,r,pid,debugger,quest):
        rt=roots(r)
        if not r.obj(r.q(rt['handler']+0xb0)).lower().startswith('chateau'):
            raise ValueError('Quest completion requires Chateau')
        q=LiveQueue(r,pid,debugger,rt['handler'],self.run)
        if roots(r)!=rt:raise ValueError('Quest owner changed before completion')
        return self._award(r,rt,quest,q,acknowledge=False)

    def _award(self,r,rt,quest,q,acknowledge=True):
        before=self._snapshot(r)
        validate_identity(before,self.selected)
        rows=[x for x in before['quests'] if x['quest']==quest]
        if len(rows)==1 and rows[0]['status']==3:
            if acknowledge:self._acknowledge(r,q)
            q.resume()
            self.record('ALREADY_CLAIMED',quest=quest)
            return 'already_claimed'
        semantic,native=rewards.snapshot(r,rt,quest)
        semantic['selectedCharacter']=self.selected
        # A timed quest needs a distinct native rotation/instance identity.
        # Never turn a repeated tag into repeated story rewards accidentally.
        if rows[0]['questType']!=1:
            expiry=rows[0].get('expiresAt')
            if type(expiry) is not int or expiry<=0:
                raise ValueError('Timed quest reward requires a persisted rotation identity')
            semantic['rotationIdentity']={'questType':rows[0]['questType'],'expiresAt':expiry}
        p=Payload(q.data,r)
        ops,addresses=rewards.award_query_operations(r,p,native,semantic)
        q.execute(p,ops,'quest-award-query')
        xp=r.d(addresses['experience']);rep=r.d(addresses['reputation'])
        if rep>0x7fffffff:
            raise ValueError('Native reputation query returned an invalid amount')
        # Query execution allows native reward UI closure to finish. Require all
        # semantic state to remain unchanged before creating a grant receipt.
        if self._snapshot(r)!=before:
            raise ValueError('Player state changed before quest award; no reward granted')
        p=Payload(q.data,r)
        ops=rewards.grant_operations(r,p,native,semantic)
        xp_ops,xp_report=local_balance.gain_operations(r,p,rt,xp)
        rep_ops,rep_report=reputation.gain_operations(r,p,rt,semantic['npc'],rep)
        ops.extend(xp_ops);ops.extend(rep_ops)
        semantic.update(experience=xp_report,reputation=rep_report)
        before_hash=self._commit(before)
        key=self.journal.prepare(semantic,before_hash)
        self.journal.transition(key,'prepared','grant_started')
        self.record('GRANT_STARTED',quest=quest,receipt=key)
        if not acknowledge:
            creator_claim_before_grant(r,rt,q,native,semantic)
        q.execute(p,ops,'quest-award-grant')
        if acknowledge:rewards.verify_grant(r,rt,semantic)
        else:rewards.verify_claim(r,rt,semantic)
        granted=self._snapshot(r)
        if granted['components']['experience']['ExperienceState']!=xp_report['after']:
            raise ValueError('Native quest XP readback differs from receipt')
        if granted['npcReputation']!=rep_report['after']:
            raise ValueError('Native quest reputation readback differs from receipt')
        if xp_report.get('abilities'):
            from local_abilities import verify
            verify(r,rt,xp_report['abilities'])
        self.journal.transition(key,'grant_started','granted_verified')
        self.journal.transition(key,'granted_verified','claim_started')
        xp_counters_before=counter_snapshot(r,rt)
        p=Payload(q.data,r)
        if acknowledge:q.execute(p,rewards.claim_operations(r,native),'quest-award-claim')
        xp_counters_after=counter_snapshot(r,rt)
        verify_claim_xp(xp_counters_before,xp_counters_after)
        rewards.verify_claim(r,rt,semantic)
        after=self._snapshot(r)
        if after['components']['experience']['ExperienceState']!=xp_report['after'] or after['npcReputation']!=rep_report['after']:
            raise ValueError('Quest claim unexpectedly changed awarded XP or reputation')
        # Persist intended hash before the atomic profile write. A crash on
        # either side is resolved against the profile restored on the next run.
        self.journal.transition(key,'claim_started','claimed_verified',profileAfter=digest(after),
            nativeXpBefore=xp_counters_before,nativeXpAfter=xp_counters_after)
        after_hash=self._commit(after)
        self.journal.transition(key,'claimed_verified','complete',profileAfter=after_hash)
        if acknowledge:self._acknowledge(r,q)
        self.record('COMMITTED',quest=quest,receipt=key,profileAfter=after_hash,
                    experience=xp_report,reputation=rep_report)
        q.resume()
        return 'committed'
