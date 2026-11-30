"""Complete an already-validated equipment change in the local tutorial backend.

The native authority path has already checked owned/default cosmetics before
the call site below. Its TutorialBackend slot is an empty RET. Complete only
this local cosmetic operation through the native equipped-array callback;
retain the original RPC, ownership checks, FastArray dirtying and listeners.
No craft, ownership grant, authentication or executable-byte patch is made.
"""
from native_queue import CONTROL, MOD
from profile_payload import Names
from profile_reflection import Reflection

PAGE=0x100001c0000
MAGIC=0x4c4f43414c455131
CONTEXT=PAGE+0x100
RESULT=PAGE+0x200


def commands(r,rt):
    world=r.q(rt['handler']+0xb0)
    if r.obj(world)!='Chateau_p_WP':return 'bd 182 183\n'
    checks={0x55eb86d:'41ffd7',0x55eb870:'488b5d9f',
            0x55c6860:'40534883ec20488b4108488bd9',0x11b10c0:'c20000'}
    for offset,raw in checks.items():
        if r.read(r.base+offset,len(bytes.fromhex(raw))).hex()!=raw:
            raise ValueError('Native local equip call site changed')
    thread=r.q(CONTROL+0x20)
    if not thread:raise ValueError('Local equip has no verified game thread')
    f=Reflection(r);names=Names(r)
    ps_offset=next(x['offset'] for x in f.fields(r.q(rt['pawn']+16),True) if x['name']=='PlayerState')
    hero_tests=[]
    for i in range(12):
        tag=r.q(r.base+0xa703820+i*8);hero=r.name(tag)
        hero_tests.append(f'((poi(poi(@r8)+0x64)==0x{tag:x}) & (poi(poi(@r8)+0x4c)==0x{names.get(hero.rsplit(".",1)[-1]):x}))')
    skin='poi(poi(@r8)+0x20)';pawn=f'poi({skin}+0xa8)';ps=f'poi({pawn}+0x{ps_offset:x})'
    scope=' & '.join([
        f'(poi(0x{PAGE:x})==0x{MAGIC:x})',f'(poi(0x{PAGE+8:x})==0)',
        f'(poi(0x{CONTROL+8:x})==4)',f'(@$tid==0x{thread:x})','((@rsp & 0xf)==0)',
        f'(@r15=={MOD}+0x11b10c0)',f'(poi(@rcx)=={MOD}+0x900a1e0)',
        f'(poi(poi(@r8))=={MOD}+0x9047a00)',f'(poi({skin})=={MOD}+0x8e3c4a8)',
        f'(by({pawn}+0x170)==3)',f'(poi(poi({pawn}+0x20)+0x20)==0x{world:x})',
        f'(poi({ps}+0x4b8)==poi(poi(@r8)+0x64))',
        f'(poi(poi(@r8)+0x44)==0x{names.get("MasterCharacterData"):x})',
        '('+' | '.join(hero_tests)+')',
    ])
    copy=''.join(f'eq 0x{CONTEXT+i:x} poi(poi(@r8)+0x{0x20+i:x}); ' for i in range(0,0x50,8))
    body=(f'.catch {{ .if ({scope}) {{ '+copy+
          f'eq 0x{CONTEXT+8:x} 0x{RESULT:x}; eq 0x{PAGE+8:x} 1; '
          f'eq 0x{PAGE+0x10:x} @rsp; eq 0x{PAGE+0x18:x} @$tid; '
          f'r rcx=0x{CONTEXT:x}; r r15={MOD}+0x55c6860; '
          '.echo LOCAL_OWNED_COSMETIC_EQUIP; } }; g')
    returned=(f'.if ((poi(0x{PAGE+8:x})==1) & (@rsp==poi(0x{PAGE+0x10:x})) & '
              f'(@$tid==poi(0x{PAGE+0x18:x}))) {{ eq 0x{PAGE+8:x} 0; '
              '.echo LOCAL_OWNED_COSMETIC_EQUIP_RETURNED; }; g')
    try:
        allocated=r.q(PAGE)==MAGIC
    except OSError:allocated=False
    prefix='' if allocated else f'.dvalloc /b 0x{PAGE:x} 0x1000\n'
    return (prefix+f'eq 0x{PAGE:x} 0x{MAGIC:x} 0 0 0\neq 0x{RESULT:x} 0 0 0 0\n'+
            f'bu182 {MOD}+0x55eb86d "{body}"\n'+f'bu183 {MOD}+0x55eb870 "{returned}"\n')
