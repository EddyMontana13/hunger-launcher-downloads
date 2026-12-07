"""Local creator requests. No native writes, networking or personal data in catalog."""
import json, os, re, time
from collections import Counter
from pathlib import Path

CAPACITY = 400
MAX_WEALTH = 99999999

def atomic(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as out:
        json.dump(value, out, ensure_ascii=False); out.flush(); os.fsync(out.fileno())
    os.replace(tmp, path)

def validate(request, session, character, items, quests):
    if not isinstance(request, dict) or set(request) - {'id','session','character','kind','asset','quantity','quest','stage'}:
        raise ValueError('Invalid request format')
    if not re.fullmatch('[a-f0-9]{32}', request.get('id','')):
        raise ValueError('Invalid request identity')
    if request.get('session') != session or request.get('character') != character:
        raise ValueError('Session or character changed. Select again.')
    kind=request.get('kind')
    if kind in ('item','gold'):
        n=request.get('quantity')
        if type(n) is not int or not 1 <= n <= (100000 if kind=='item' else 9999):
            raise ValueError('Amount is outside the permitted range')
        if kind=='item' and request.get('asset') not in items:
            raise ValueError('Unknown item')
    elif kind=='quest_chain':
        if request.get('quest')!='Quest.Eloise.Q11':raise ValueError('Unknown story chain')
    elif kind=='quest_finish':
        if request.get('quest') not in quests:raise ValueError('Unknown quest')
    elif kind=='quest':
        row=quests.get(request.get('quest'))
        stage=request.get('stage')
        if not row or type(stage) is not int or not 0 <= stage < len(row['stages']):
            raise ValueError('Unknown quest or stage')
    else: raise ValueError('Unknown action')
    return request

def stash_counts(inv):
    result=Counter()
    for group in ('StashItems','StashWeapons','StashExpansions'):
        for item in inv['inventories'][group]:result[item['assetId']]+=item['count']
    return result

def verify_delivery(before, after, asset=None, quantity=0, coins=0):
    expected=stash_counts(before)
    if asset:expected[asset]+=quantity
    if stash_counts(after)!=expected:raise ValueError('Stash delivery does not match request')
    if after['stashWealth']!=before['stashWealth']+coins or after['wealth']!=before['wealth']:
        raise ValueError('Currency receipt does not match request')
    for group,rows in before['inventories'].items():
        if not group.startswith('Stash') and after['inventories'][group]!=rows:
            raise ValueError('Creator delivery changed carried equipment')

def preflight(inv, request, item=None, limits=None):
    if request['kind']=='gold':
        if inv['stashWealth']+request['quantity']*10000>MAX_WEALTH:
            raise ValueError('Stash gold limit would be exceeded')
    if request['kind']=='item':
        stack=item['maxStack']
        if not 1<=stack<=100000:raise ValueError('Invalid item stack size')
        # Conservative free-slot check: never rely on automatic stacking.
        group='StashWeapons' if item['category']=='Weapons' else 'StashItems'
        extra=(request['quantity']+stack-1)//stack
        limit=min(limits[group] if limits else CAPACITY,512)  # Maximum serializable rows per group.
        if len(inv['inventories'][group])+extra>limit:
            raise ValueError('Not enough free stash slots')
        if sum(map(len,inv['inventories'].values()))+extra>1024:
            raise ValueError('Profile item limit would be exceeded')

def receipt(directory, request_id):
    if not re.fullmatch('[a-f0-9]{32}', request_id):raise ValueError('Invalid request identity')
    return Path(directory)/(request_id+'.json')
