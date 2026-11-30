"""Validate native quest reevaluation; never edit a goal or replay an event.

Eloise Q10 pairs each Interact goal with a Fetch goal. Its serialized visible
goal can change when the native Fetch evaluates inventory in another world.
Only a currently owned, explicitly linked native Fetch can explain that change.
"""
from copy import deepcopy

BOOK_QUEST = 'Quest.Eloise.Q10'
BOOK_GOALS = frozenset(f'{BOOK_QUEST}.Interact{i:02}' for i in range(1, 8))


class FetchEvidence(set):
    def __init__(self, direct=(), linked=None):
        super().__init__(direct)
        self.linked = {} if linked is None else linked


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
    rt, rows = snapshot(r)
    asc = owner(r, rt)
    result = FetchEvidence()
    for row in rows:
        if not row['completeSet']:
            continue
        for binding in row['bindings']:
            if (binding['asc'], binding['handler'], binding['quest']) != (asc, rt['handler'], row['tag']):
                continue
            if binding['status'] == 1 and is_a(r, binding['instance'], 'QuestObjectiveFetchBase'):
                result.add((row['name'], binding['id']))
    result.linked = native_linked_evidence(r, rt, asc)
    return result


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
