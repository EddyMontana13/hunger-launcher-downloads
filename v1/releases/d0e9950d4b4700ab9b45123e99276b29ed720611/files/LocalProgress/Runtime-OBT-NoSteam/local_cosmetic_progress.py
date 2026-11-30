"""Plan earned cosmetic recipe discovery; never write saves or game memory.

Ownership, equipment and inventory stay unchanged. Recipes come only from
the hero's native level/prestige reward tables. Discovered Ingredients are
deposited materials, NOT the recipe's price; new recipes start empty.
"""
from copy import deepcopy


def plan(payload, catalog):
    selected = payload['selectedCharacter']
    hero = selected['archetype']
    if hero != payload['characterTag'] or hero != catalog['hero']:
        raise ValueError('Cosmetic reward hero mismatch')
    state = payload['components']['experience']['ExperienceState']
    level, prestige = state['CurrentLevel'], state['PrestigeLevel']
    if (type(level) is not int or type(prestige) is not int or
            not 1 <= level <= 1000 or not 0 <= prestige <= 1000 or
            (level, prestige) != (selected['level'], selected['prestige'])):
        raise ValueError('Cosmetic reward progression mismatch')
    result = deepcopy(payload)
    discovered = result['cosmetics']['DiscoveredCosmetics']
    def identity(asset):
        key = (asset['PrimaryAssetType']['Name'], asset['PrimaryAssetName'])
        if any(not isinstance(x, str) or not x or x == 'None' for x in key):
            raise ValueError('Invalid recipe asset ID')
        return key
    seen = {identity(row['CosmeticId']) for row in discovered}
    if len(seen) != len(discovered):
        raise ValueError('Duplicate discovered recipes')
    added = []
    for reward in catalog['rewards']:
        kind, threshold = reward['kind'], reward['threshold']
        if kind not in ('level', 'prestige') or type(threshold) is not int or threshold < 1:
            raise ValueError('Invalid native reward threshold')
        key = identity(reward['CosmeticId'])
        if threshold > (level if kind == 'level' else prestige) or key in seen:
            continue
        ingredients = reward['RequiredIngredients']
        ingredient_ids = set()
        for ingredient in ingredients:
            item = identity(ingredient['IngredientId'])
            amount = ingredient['Amount']
            if type(amount) is not int or not 1 <= amount <= 2147483647 or item in ingredient_ids:
                raise ValueError('Invalid or duplicate native recipe ingredient')
            ingredient_ids.add(item)
        discovered.append(deepcopy({'CosmeticId': reward['CosmeticId'], 'Ingredients': []}))
        seen.add(key)
        added.append({'kind': kind, 'threshold': threshold, 'cosmetic': key[1]})
    return result, added


def native_catalog(reader, runtime=None, *, hero=None, objects=None):
    """Read current native catalog; no grants and no native function calls."""
    from local_appearance import _objects, _asset_id
    from local_characters import verify_identity
    from profile_reflection import Reflection
    from profile_payload import Names
    r, f = reader, Reflection(reader)
    if hero is None:
        hero = verify_identity(r, runtime)['archetype']
    if not isinstance(hero, str) or not hero.startswith('Character.'):
        raise ValueError('Invalid native hero tag')
    objects = list(_objects(r)) if objects is None else objects
    names = Names(r)
    def named(wanted):
        tags = {names.get(x) for x in wanted}
        for obj in objects:
            try:
                if r.q(obj+0x18) in tags:
                    yield obj
            except (OSError, ValueError):
                continue  # Unrelated transient UI objects may retire mid-scan.
    masters = [o for o in named([hero.rsplit('.', 1)[-1]])
               if r.obj(r.q(o+16)) == 'MasterCharacterData']
    if len(masters) != 1:
        raise ValueError('Ambiguous native hero catalog')
    def object_field(obj, name):
        field = next(x for x in f.fields(r.q(obj+16), True) if x['name'] == name)
        if field['type'] != 'ObjectProperty':
            raise ValueError('Unexpected reward object layout')
        ptr = r.q(obj+field['offset'])
        if not ptr:
            raise ValueError('Native reward object missing')
        return ptr
    master = masters[0]
    general = object_field(master, 'General')
    if f.selected(general, ['ArchetypeId'])['ArchetypeId']['TagName'] != hero:
        raise ValueError('Native hero catalog mismatch')
    rewards = object_field(master, 'Rewards')
    tables = f.selected(rewards, ['LevelRewards', 'PrestigeRewards'])
    wanted = {path for rows in tables.values() for row in rows for path in row['value']['Assets']}
    assets = {f.object_path(o): o for o in named({x.rsplit('.',1)[-1] for x in wanted})
              if r.obj(r.q(o+16)) == 'CharacterCosmeticsVariation'}
    recipes = {}
    ingredient_paths = set()
    for path in wanted & assets.keys():
        obj = assets[path]
        variation_fields = {x['name']: x for x in f.fields(r.q(obj+16), True)}
        if 'UnlockCondition' in variation_fields:
            condition = f.selected(obj, ['UnlockCondition'])['UnlockCondition']
            if condition['QueryTokenStream'] or condition['TagDictionary']:
                raise ValueError('Additional cosmetic unlock conditions need review')
        else:
            # OBT 51318 removed this property. Accept only its independently
            # inspected layout; absence in an unknown build is not permission.
            expected = {'BaseData': (0x40, 104, 'StructProperty'),
                'Mesh3P': (0xa8, 40, 'SoftObjectProperty'),
                'MaterialOverrides3P': (0xd0, 80, 'MapProperty'),
                'ExtractionMaterialOverrides3P': (0x120, 80, 'MapProperty'),
                'Mesh1P': (0x170, 40, 'SoftObjectProperty'),
                'MaterialOverrides1P': (0x198, 80, 'MapProperty'),
                'ExtractionMaterialOverrides1P': (0x1e8, 80, 'MapProperty'),
                'AttachmentRig': (0x238, 40, 'SoftObjectProperty'),
                'Attachments': (0x260, 16, 'ArrayProperty'),
                'NativeClass': (0x28, 8, 'ClassProperty')}
            actual = {name: (field['offset'], field['size'], field['type'])
                      for name, field in variation_fields.items()}
            if r.obj(r.q(obj+16)) != 'CharacterCosmeticsVariation' or actual != expected:
                raise ValueError('Unreviewed cosmetic unlock schema')
        outer = next(x for x in f.fields(r.q(obj+16)) if x['name'] == 'BaseData')
        fields = {x['name']: x for x in f.fields(r.q(outer['pointer']+0x70))}
        def value(name):
            field = fields[name]
            return f.value(field['pointer'], obj+outer['offset']+field['offset'])
        if not value('bEnabled') or value('bHidden') or value('bSecret'):
            continue
        ingredients = value('CraftIngredients')
        ingredient_paths.update(x['Item'] for x in ingredients)
        recipes[path] = (_asset_id(r, obj), ingredients)
    ids = {}
    ingredient_names = {path.rsplit('.', 1)[-1] for path in ingredient_paths}
    for obj in named(ingredient_names):
        path = f.object_path(obj)
        if path in ingredient_paths:
            ids[path] = _asset_id(r, obj)
    result = []
    for field, kind in [('LevelRewards', 'level'), ('PrestigeRewards', 'prestige')]:
        for row in tables[field]:
            for path in row['value']['Assets']:
                if path not in recipes:
                    continue
                asset, ingredients = recipes[path]
                result.append({'kind': kind, 'threshold': row['key'], 'CosmeticId': asset,
                               'RequiredIngredients': [{'IngredientId': ids[x['Item']], 'Amount': x['Amount']}
                                               for x in ingredients]})
    if runtime is not None and verify_identity(r, runtime)['archetype'] != hero:
        raise ValueError('Hero changed during catalog read')
    return {'hero': hero, 'rewards': result}
