"""Validate native quest reevaluation; never edit a goal or replay an event.

Eloise Q10 pairs each Interact goal with a Fetch goal. Its serialized visible
goal can change when the native Fetch evaluates inventory in another world.
Only a currently owned, explicitly linked native Fetch can explain that change.
"""
from copy import deepcopy

BOOK_QUEST = 'Quest.Eloise.Q10'
BOOK_GOALS = frozenset(f'{BOOK_QUEST}.Interact{i:02}' for i in range(1, 8))


class FetchEvidence(set):
    def __init__(self, direct=(), linked=None, counters=None):
        super().__init__(direct)
        self.linked = {} if linked is None else linked
        self.counters = {} if counters is None else counters


def is_a(r, instance, name):
    cls = r.q(instance + 16)
    seen = set()
    while cls and cls not in seen and len(seen) < 64:
        seen.add(cls)
        if r.obj(cls) == name:
            return True
        cls = r.q(cls + 0x40)
    return False


def owner(r, rt):
    if (r.q(rt['handler']+0xa8) != rt['player'] or
            r.q(rt['player']+0x4e8) != rt['handler'] or
            r.q(rt['handler']+0x240) != rt['manager']):
        raise ValueError('Quest reevaluation owner changed')
    asc = r.q(rt['player']+0x418)
    if not asc or r.q(asc+0xa8) != rt['player']:
        raise ValueError('Quest reevaluation ability owner changed')
    return asc


def linked_evidence(entries, quest, tag, rt, asc):
    """Pure graph validation. No name-based substitution for a native link."""
    if quest != BOOK_QUEST:
        return {}
    ids = [x['id'] for x in entries]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate linked quest objective')
    def owned(x):
        return (x['asc'], x['handler'], x['quest']) == (asc, rt['handler'], tag)
    result = {}
    for primary in entries:
        if primary['id'] not in BOOK_GOALS or not primary['interact'] or not owned(primary):
            continue
        if primary['status'] not in (1, 3):
            continue
        linked = [x for x in entries if x['id'] != primary['id'] and
                  (x['link'] == primary['id'] or primary['link'] == x['id'])]
        if len(linked) != 1:
            continue
        fetch = linked[0]
        if not fetch['fetch'] or not owned(fetch) or fetch['status'] not in (1, 3):
            continue
        result[(quest, primary['id'])] = dict(
            status=fetch['status'], fetch=fetch['id'], primaryStatus=primary['status'])
    return result


def native_linked_evidence(r, rt, asc):
    from profile_reflection import Reflection
    from quest_activation import field, map_entries
    f = Reflection(r)
    active = {q['quest']: q for q in r.quest_rows(rt['manager']) if q['status'] in (1, 2)}
    if BOOK_QUEST not in active:
        return {}
    mf = field(f, r.q(rt['manager']+16), 'ActiveQuests')
    _, quests = map_entries(r, f, mf['pointer'], rt['manager']+mf['offset'])
    result = {}
    matched = 0
    for ptr in quests:
        obj = r.q(ptr)
        if not obj:
            continue
        cls = r.q(obj+16)
        qf = field(f, cls, 'QuestId')
        tag = r.q(obj+qf['offset'])
        if r.name(tag) != BOOK_QUEST:
            continue
        matched += 1
        sf = field(f, cls, 'StageRuntimeEntries')
        sv, stages = map_entries(r, f, sf['pointer'], obj+sf['offset'])
        of = field(f, r.q(sv+0x70), 'RuntimeObjectives')
        for stage in stages:
            ov, objects = map_entries(r, f, of['pointer'], stage+of['offset'])
            oc = r.q(ov+0x70)
            fields = {name: field(f, oc, name) for name in
                      ('ObjectiveId', 'Instance', 'ObjectiveStatus', 'LinkedObjectiveId')}
            entries = []
            for entry in objects:
                instance = r.q(entry+fields['Instance']['offset'])
                if not instance:
                    continue
                pc = r.q(instance+16)
                own = {name: r.q(instance+field(f, pc, name)['offset'])
                       for name in ('ASC', 'QuestHandlerV2', 'QuestId')}
                status = fields['ObjectiveStatus']
                entries.append(dict(
                    id=r.name(r.q(entry+fields['ObjectiveId']['offset'])),
                    link=r.name(r.q(entry+fields['LinkedObjectiveId']['offset'])),
                    status=f.value(status['pointer'], entry+status['offset']),
                    asc=own['ASC'], handler=own['QuestHandlerV2'], quest=own['QuestId'],
                    fetch=is_a(r, instance, 'QuestObjectiveFetchBase'),
                    interact=is_a(r, instance, 'QuestObjectiveInteract')))
            evidence = linked_evidence(entries, BOOK_QUEST, tag, rt, asc)
            if result.keys() & evidence.keys():
                raise ValueError('Ambiguous linked objective stages')
            result.update(evidence)
    if matched != 1:
        raise ValueError('Ambiguous linked quest runtime')
    owner(r, rt)
    return result


def native_fetch_objectives(r):
    from quest_activation import snapshot
    rt, rows = snapshot(r, objective_statuses=(1,3), quest_statuses=(1,2))
    asc = owner(r, rt)
    result = FetchEvidence()
    serialized = r.quest_rows(rt['manager'])
    active = {q['quest']: q for q in serialized}
    for row in rows:
        if not row['completeSet']:
            continue
        for binding in row['bindings']:
            if (binding['asc'], binding['handler'], binding['quest']) != (asc, rt['handler'], row['tag']):
                continue
            if binding['status'] in (1,3) and is_a(r, binding['instance'], 'QuestObjectiveFetchBase'):
                key = (row['name'], binding['id'])
                matches = [o for o in active[row['name']]['objectives'] if o['objective'] == binding['id']]
                if len(matches) != 1 or matches[0]['status'] != binding['status']:
                    raise ValueError('Ambiguous native fetch readback')
                if key in result.counters:
                    raise ValueError('Duplicate native fetch evidence')
                result.counters[key] = deepcopy(matches[0])
                if binding['status'] == 1:
                    result.add(key)
    result.linked = native_linked_evidence(r, rt, asc)
    owner(r, rt)
    if r.quest_rows(rt['manager']) != serialized:
        raise ValueError('Native fetch readback changed during observation')
    return result


def lost_fetch_count(old, new, key, evidence):
    """Accept only a lower inventory-derived count, proven by the owned Fetch.

    This never writes a goal, replays a reward or edits the saved input. Kills,
    interactions, stages, targets and claimed quests retain strict comparison.
    """
    if getattr(evidence, 'counters', {}).get(key) != new:
        return False
    if {k:v for k,v in old.items() if k not in ('status','currentProgression')} != {
            k:v for k,v in new.items() if k not in ('status','currentProgression')}:
        return False
    a, b, target = old.get('currentProgression'), new.get('currentProgression'), new.get('target')
    if not all(type(v) is int for v in (a,b,target)) or not 0 <= b < a <= 0xffffffff:
        return False
    if not 0 < target < 0xffffffff or old['status'] not in (1,3) or new['status'] not in (1,3):
        return False
    return new['status'] == (3 if b >= target else 1)


def satisfied_fetch_status(old, new, key, evidence):
    """Accept a native-owned Fetch satisfaction, including zero-counter groups.

    Group Fetch objectives serialize zero counters while their native instance
    evaluates member requirements. Require exact native readback and ownership;
    never infer completion from a tag, a zero target or a set membership alone.
    """
    if (old.get('status'), new.get('status')) != (1, 3):
        return False
    if getattr(evidence, 'counters', {}).get(key) != new:
        return False
    if {k:v for k,v in old.items() if k != 'status'} != {
            k:v for k,v in new.items() if k != 'status'}:
        return False
    count, target = new.get('currentProgression'), new.get('target')
    return (type(count) is int and type(target) is int and
            0 <= target <= count <= 0xffffffff)


def reconcile(saved, actual, *, fetch_objectives=()):
    expected = deepcopy(saved)
    left, right = saved['quests'], actual['quests']
    if len(left) != len(right) or len({q['quest'] for q in left}) != len(left):
        return None
    changes = []
    linked = getattr(fetch_objectives, 'linked', {})
    for old, new in zip(left, right):
        if old == new:
            continue
        ready = old['status'] == 1 and new['status'] == 2
        pending = old['status'] == new['status'] == 1
        reopened = old['status'] == 2 and new['status'] == 1
        if not (ready or pending or reopened):
            return None
        if {k:v for k,v in old.items() if k not in ('status','objectives')} != {k:v for k,v in new.items() if k not in ('status','objectives')}:
            return None
        arows, brows = old['objectives'], new['objectives']
        if not arows or len(arows) != len(brows) or len({o['objective'] for o in arows}) != len(arows):
            return None
        if reopened:
            # A ready fetch quest can become pending after world/inventory
            # reevaluation. Never reopen a claimed quest or accept a status-only
            # downgrade; each reverted goal still needs owned native evidence.
            if not all(o['status'] == 3 for o in arows) or not any(o['status'] == 1 for o in brows):
                return None
        for a, b in zip(arows, brows):
            key = (old['quest'], a['objective'])
            if pending and satisfied_fetch_status(a, b, key, fetch_objectives):
                continue
            if not ready and lost_fetch_count(a, b, key, fetch_objectives):
                continue
            if {k:v for k,v in a.items() if k != 'status'} != {k:v for k,v in b.items() if k != 'status'}:
                return None
            if ready:
                if a['status'] not in (1,3) or b['status'] != 3:
                    return None
            if a == b:
                continue
            key = (old['quest'], a['objective'])
            if key in linked:
                if (a['status'], b['status']) not in ((1,3), (3,1)) or linked[key]['status'] != b['status']:
                    return None
            elif old['quest'] == BOOK_QUEST and a['objective'] in BOOK_GOALS:
                # This book's visible status represents its linked Fetch too.
                # Require ownership/link/status evidence even for ReadyToClaim.
                return None
            elif not ready and ((a['status'], b['status']) != (3,1) or key not in fetch_objectives):
                return None
        changes.append(old['quest'])
    expected['quests'] = deepcopy(right)
    return changes if changes and expected == actual else None


def mismatch_details(saved, actual, limit=12):
    """Bounded quest-only evidence for the existing crash-report transport."""
    left = {q['quest']: q for q in saved['quests']}
    right = {q['quest']: q for q in actual['quests']}
    changes = []
    for key in sorted(left.keys() | right.keys()):
        if left.get(key) == right.get(key):
            continue
        a, b = left.get(key), right.get(key)
        if a is None or b is None:
            changes.append(dict(quest=key, change='added' if a is None else 'missing'))
        else:
            ao = {o['objective']: o for o in a['objectives']}
            bo = {o['objective']: o for o in b['objectives']}
            changes.append(dict(quest=key, beforeStatus=a['status'], afterStatus=b['status'],
                objectives=[dict(id=k, before=ao.get(k), after=bo.get(k))
                            for k in sorted(ao.keys() | bo.keys()) if ao.get(k) != bo.get(k)][:limit]))
        if len(changes) >= limit:
            break
    return changes
