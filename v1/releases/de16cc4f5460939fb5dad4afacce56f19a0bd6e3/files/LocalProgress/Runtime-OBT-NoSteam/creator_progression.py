"""Creator-only level floor, applied before the existing verified restore.

No live writes, reward claims, quest changes or save writes occur here. Each
hero receives its own native initial profile; we never clone another hero.
"""
import os
from pathlib import Path

TARGET_LEVEL = 100


def enabled(store):
    if os.environ.get('HUNGER_CREATOR_MODE') != '1':
        return False
    if Path(store.legacy_path).resolve().parent.name != 'Saves-Creator':
        raise ValueError('Creator progression requires its own save directory')
    return True


def promote(store, payload, settings):
    if not enabled(store):
        return {'enabled': False}
    from local_balance import state_for_xp, apply_gain_payload
    from local_characters import HERO_IDS
    selected = payload['selectedCharacter']
    if (selected['archetype'] != payload['characterTag'] or
            HERO_IDS.get(selected['archetype']) != selected['id']):
        raise ValueError('Creator progression character identity mismatch')
    before = payload['components']['experience']['ExperienceState']
    maximum = state_for_xp(settings, 0xffffffff, before['PrestigeLevel'])
    if maximum['CurrentLevel'] != TARGET_LEVEL:
        raise ValueError('Creator progression requires the reviewed level-100 curve')
    if (before != state_for_xp(settings, before['CurrentExperience'], before['PrestigeLevel']) or
            (selected['level'], selected['prestige']) !=
            (before['CurrentLevel'], before['PrestigeLevel'])):
        raise ValueError('Creator progression requires consistent experience state')
    delta = maximum['CurrentExperience'] - before['CurrentExperience']
    report = apply_gain_payload(payload, settings, delta)
    return dict(report, enabled=True)


def unlock_level_rewards(payload, ability_report, progression):
    """Equip only newly earned automatic slots; retain chosen abilities/masteries."""
    if not progression.get('enabled') or not progression['levelsGained']:
        return
    from local_abilities import SLOTS
    hero = payload['characterTag']
    slots = payload['abilities']
    occupied = {row['AbilitySlotType']['TagName'] for row in slots}
    for reward in ability_report['plan']:
        if (reward['owner'] == hero and reward['eligible'] and reward['automatic'] and
                progression['before']['CurrentLevel'] < reward['requiredLevel'] <= TARGET_LEVEL and
                reward['slot'] not in occupied):
            slots.append({'AbilitySlotType': {'TagName': reward['slot']},
                          'AbilityOwner': {'TagName': hero}})
            occupied.add(reward['slot'])
    slots.sort(key=lambda row: SLOTS.index(row['AbilitySlotType']['TagName']))
    ability_report['expectedSlots'] = slots
