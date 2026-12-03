"""Deterministic raid recap from snapshots, without gameplay mutations.

Losses are measured immediately across settlement, never against departure:
ammunition spent or items discarded earlier in the raid are not death losses.
Net gains against departure are labelled as such, not a complete loot history.
"""
from collections import Counter
import json
import os
from pathlib import Path
import uuid

from character_store import identity, validate_identity
from inventory_file import FIELDS, validate
from raid_loss_policy import PRESERVED
from runtime_language import current_language

REASONS = {
    'extracted': ('Эвакуация завершена', 'Вы успешно покинули рейд.'),
    'dead': ('Рейд завершён: гибель', 'Персонаж погиб до эвакуации.'),
    'timed_out': ('Время рейда истекло', 'Вы не успели эвакуироваться.'),
}
EN_REASONS = {
    'extracted': ('Extraction complete', 'You successfully left the expedition.'),
    'dead': ('Expedition ended: death', 'Your character died before extraction.'),
    'timed_out': ('Expedition time expired', 'You did not extract in time.'),
}


def reason_text(reason, language=None):
    return (REASONS if (language or current_language()) == 'ru' else EN_REASONS)[reason]


def page_labels(language=None):
    return (('Итоги рейда', 'Вернуться в замок')
            if (language or current_language()) == 'ru'
            else ('Expedition results', 'Return to Chateau'))
STASH = frozenset(('StashItems', 'StashWeapons', 'StashExpansions'))
LOCKBOX = PRESERVED - STASH
CARRIED = frozenset(FIELDS) - PRESERVED


def _counts(inventory, groups):
    result = Counter()
    for group in groups:
        for row in inventory['inventories'][group]:
            result[row['assetId']] += row['count']
    return result


def _rows(counts):
    return [{'assetId': key, 'count': value}
            for key, value in sorted(counts.items()) if value > 0]


def build_report(journal_body, before_payload, settled_payload, reason):
    """Build a recap; caller supplies the independently verified outcome reason.

    `before_payload` must be the actual snapshot before failure filtering, or
    the last valid journal working snapshot if the pawn is already destroyed.
    This function does not infer timeout from death or from elapsed wall time.
    """
    if reason not in REASONS:
        raise ValueError('Explicit verified raid result reason required')
    raid_id = str(uuid.UUID(journal_body['id']))
    selected = identity(journal_body['selectedCharacter'])
    baseline = journal_body['baseline']
    for payload in (baseline, before_payload, settled_payload):
        validate_identity(payload, selected)
        validate(payload['inventory'])
    before = before_payload['inventory']
    after = settled_payload['inventory']
    # Never reassure the player that protected items survived if snapshots
    # contradict that claim. This also catches a wrongly selected save slot.
    for group in PRESERVED:
        if before['inventories'][group] != after['inventories'][group]:
            raise ValueError('Protected inventory changed during raid settlement: '+group)
    if before['stashWealth'] != after['stashWealth']:
        raise ValueError('Stash currency changed during raid settlement')
    carried_before = _counts(before, CARRIED)
    carried_after = _counts(after, CARRIED)
    secured_after = _counts(after, LOCKBOX)
    baseline_portable = _counts(baseline['inventory'], CARRIED | LOCKBOX)
    final_portable = carried_after + secured_after
    return {
        'kind': 'hunger-local-raid-result', 'schemaVersion': 1,
        'raidId': raid_id, 'mapId': journal_body['mapId'],
        'character': selected, 'reason': reason,
        'lostItems': _rows(carried_before-carried_after),
        'lostWealth': max(0, before['wealth']-after['wealth']),
        'retainedCarriedItems': _rows(carried_after),
        'retainedWealth': after['wealth'],
        'securedItems': _rows(secured_after),
        'stashItems': _rows(_counts(after, STASH)),
        'stashWealth': after['stashWealth'],
        'protectedInventoryUnchanged': True,
        'netGainedItems': _rows(final_portable-baseline_portable),
        'netGainedWealth': max(0, after['wealth']-baseline['inventory']['wealth']),
    }


def render_text(report, item_names=None, language=None):
    """Complete recap in the session language, without truncating losses."""
    language = language or current_language()
    ru = language == 'ru'
    title, reason = reason_text(report['reason'], language)
    names = item_names or {}

    def label(row):
        name = str(names.get(row['assetId']) or row['assetId'])
        name = ' '.join(name.split())
        return f"{name} × {row['count']}"

    xp = 'Опыт за рейд' if ru else 'Expedition experience'
    lines = [title, reason, '', f"{xp}: +{report.get('experienceGained', 0)} XP", '']
    if report['lostItems'] or report['lostWealth']:
        lines.append('Потеряно при завершении рейда:' if ru else 'Lost at the end of the expedition:')
        lines.extend(label(row) for row in report['lostItems'])
        if report['lostWealth']:
            lines.append(f"{'Монеты' if ru else 'Coins'}: {report['lostWealth']}")
    else:
        lines.append('При завершении рейда вещи и монеты не потеряны.' if ru else 'No items or coins were lost at the end of the expedition.')
    lines.extend(['', 'Сохранено при себе:' if ru else 'Kept on your character:'])
    lines.extend(label(row) for row in report['retainedCarriedItems'])
    if not report['retainedCarriedItems']:
        lines.append('Нет предметов.' if ru else 'No items.')
    lines.append(f"{'Монеты при себе' if ru else 'Carried coins'}: {report['retainedWealth']}")
    lines.extend(['', 'Сохранено в защищённом контейнере:' if ru else 'Kept in the lockbox:'])
    lines.extend(label(row) for row in report['securedItems'])
    if not report['securedItems']:
        lines.append('Нет предметов.' if ru else 'No items.')
    lines.extend(['', 'Тайник и монеты в тайнике сохранены.' if ru else 'Stash items and stash coins are preserved.'])
    return '\n'.join(lines)


def write_report(directory, report):
    """Atomically write one immutable report per raid. Return its absolute path."""
    if report.get('kind') != 'hunger-local-raid-result' or report.get('schemaVersion') != 1:
        raise ValueError('Unsupported raid report')
    raid_id = str(uuid.UUID(report['raidId']))
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory/(raid_id+'.json')
    raw = (json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(',', ':'))+'\n').encode('utf-8')
    if destination.exists():
        if destination.read_bytes() != raw:
            raise ValueError('Conflicting recap for the same raid')
        return destination
    pending = directory/(raid_id+'.'+uuid.uuid4().hex+'.pending')
    try:
        with pending.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, destination)
    finally:
        if pending.exists():
            pending.unlink()
    return destination
