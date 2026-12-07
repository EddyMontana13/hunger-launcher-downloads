"""Read-only planning of the reviewed Cauldron story; never finish prerequisites.

Order decoded from BP_Eloise_QuestLine_Story01/02 CDO arrays (not Q numbers).
BP_MrSweet_Q101 requires Eloise Q08; Story02 requires MrSweet Q101.
DA_Gate_A01_A02 references Eloise Q10. Q11 sends the player to Castiel.
"""

CHAIN = tuple('Quest.Eloise.Q'+n for n in ('01','04','05','02','06','07','09','08')) + (
    'Quest.MrSweet.Q101', 'Quest.Eloise.Q10', 'Quest.Eloise.Q11')


def index(rows):
    result = {}
    for row in rows:
        tag = row['quest']
        if tag not in CHAIN:
            continue
        if tag in result:
            raise ValueError('Duplicate story quest; progress preserved')
        if type(row.get('status')) is not int or row['status'] not in (1, 2, 3):
            raise ValueError('Unknown story quest status; progress preserved')
        result[tag] = row
    return result


def next_quest(rows):
    """Return the earliest missing/unfinished quest without modifying any row."""
    known = index(rows)
    for tag in CHAIN:
        row = known.get(tag)
        if row is None:
            return dict(quest=tag, action='start')
        if row['status'] != 3:
            return dict(quest=tag, action='hand_in' if row['status'] == 2 else 'continue')
    return dict(quest=CHAIN[-1], action='complete')


def require_previous(rows, tag, catalog):
    # Creator requests only. Native conversations and normal saves are untouched.
    if tag not in CHAIN or tag == CHAIN[0]:
        return
    previous = CHAIN[CHAIN.index(tag)-1]
    row = index(rows).get(previous)
    if row is None or row['status'] != 3:
        name = catalog[previous]['name']
        raise ValueError('First complete and claim rewards for "'+name+
                         '". Use "Cauldron questline" to find your next story quest.')


def message(plan, catalog):
    row = catalog[plan['quest']]; name = row['name']; npc = row['npc']
    if plan['action'] == 'complete':
        return ('Cauldron questline is complete. Go to the bridge passage.',
                'Цепочка Cauldron завершена. Подойди к проходу у моста.')
    if plan['action'] == 'hand_in':
        return (name+': return to '+npc+' and claim the reward.',
                name+': вернись к '+npc+' и забери награду.')
    if plan['quest'] == CHAIN[-1]:
        return (name+': speak to Prelate Castiel at the bridge, then return to Eloise.',
                name+': поговори с Кастиэлем у моста, затем вернись к Элоизе.')
    return (name+': follow the journal objectives, then return to '+npc+'.',
            name+': выполни цели в журнале, затем вернись к '+npc+'.')
