"""Supply the standalone wardrobe with the native active UserCharacter.

Only the landing widget borrows this array. It copies the forty-byte record
into its own tile before dispatching its continuation. The account's roster,
cosmetic entitlements and inventory are never written by these breakpoints.
"""
from local_characters import CONTROL as HERO_PAGE, MAGIC as HERO_MAGIC, verify_identity
from native_queue import CONTROL, MOD
from profile_reflection import Reflection

# The character page is 4 KiB. The selection uses its start and the XP hook +0x800.
VIEW = HERO_PAGE + 0x400
ARMED = VIEW + 0x10
WIDGET = VIEW + 0x18
FRAME = VIEW + 0x20
THREAD = VIEW + 0x28
ENABLED = VIEW + 0x30
DISABLE = f'eq 0x{ENABLED:x} 0\neq 0x{ARMED:x} 0\n'


def bindings(pc, ps, world, handler, account, hero_id, tag, driver_offset, thread, *, driver_value=0, network_context=None):
    context = ' & '.join([
        f'(poi(0x{ENABLED:x}) == 1)',
        f'(poi(0x{CONTROL+8:x}) == 4)', f'(poi(0x{CONTROL+0x28:x}) == 0x{handler:x})',
        f'(poi(0x{CONTROL+0x88:x}) == 0x{pc:x})', f'(@$tid == 0x{thread:x})',
        f'(@rbx == 0x{pc:x})', f'(poi(@rbx+0x2b8) == 0x{ps:x})',
        f'(poi(0x{handler+0xb0:x}) == 0x{world:x})', f'(poi(0x{world+driver_offset:x}) == 0x{driver_value:x})',
        f'(poi(0x{ps+0x4b8:x}) == 0x{tag:x})',
        f'(poi(0x{account+0x40:x}) == 0x{hero_id:x})',
        f'(poi(0x{account+0x48:x}) == 0x{tag:x})', f'(dwo(0x{account+0x78:x}) == 0)',
    ])
    if network_context is not None:
        context=network_context
    # At the TEST instruction, AL reports whether the native account roster is
    # available. Only arm the alternative for a genuinely empty local roster.
    arm = (f'eq 0x{ARMED:x} 0; .catch {{ .if ((@al == 0) & {context}) {{ '
           f'eq 0x{WIDGET:x} @rdi; eq 0x{FRAME:x} @rsp; eq 0x{THREAD:x} @$tid; '
           f'eq 0x{ARMED:x} 1; r al=1; }} }}; g')
    # The getter must return exactly the same account. Preserve a real roster
    # and leave the native continuation (R8) and ownership bookkeeping alone.
    supply = (f'.catch {{ .if ((poi(0x{ARMED:x}) == 1) & (poi(0x{WIDGET:x}) == @rdi) & '
              f'(poi(0x{FRAME:x}) == @rsp) & (poi(0x{THREAD:x}) == @$tid) & '
              f'(@rax == 0x{account:x}) & (@rdx == 0x{account+0x70:x}) & '
              f'(@rcx == @rdi) & {context}) {{ r rdx=0x{VIEW:x}; '
              '.echo LOCAL_WARDROBE_ACTIVE_HERO; } }; '
              f'eq 0x{ARMED:x} 0; g')
    return (DISABLE+f'eq 0x{VIEW:x} 0x{account+0x40:x} 0x100000001\n'+
            f'bu180 {MOD}+0x586baf9 "{arm}"\n'
            f'bu181 {MOD}+0x586bb40 "{supply}"\neq 0x{ENABLED:x} 1\n')


def after_restore_commands(r, rt):
    """Build optional UI commands for this local world and this selected slot."""
    try:
        if r.q(HERO_PAGE) != HERO_MAGIC:
            return ''
    except (OSError, ValueError):
        return ''
    try:
        handler, ps, account = rt['handler'], rt['player'], rt['account']
        world = r.q(handler+0xb0)
        if r.obj(world) != 'Chateau_p_WP':
            return DISABLE
        fields = {f['name']:f for f in Reflection(r).fields(r.q(world+16), True)}
        driver = fields['NetDriver']['offset']
        mode = r.q(world+fields['AuthorityGameMode']['offset'])
        pc = r.q(CONTROL+0x88)
        thread = r.q(CONTROL+0x20)
        net=r.q(world+driver)
        if net:
            fields_net={x['name']:x for x in Reflection(r).fields(r.q(net+16),True)}
            if r.q(net+fields_net['ServerConnection']['offset']):return DISABLE
        if (not mode or r.obj(r.q(mode+16)) != 'BP_LocalChateauGameMode_C' or
                not pc or not thread or r.q(pc+0x2b8) != ps or r.q(handler+0xa8) != ps or
                r.d(account+0x78) != 0):
            return DISABLE
        hero = verify_identity(r, rt)
        tag = r.q(ps+0x4b8)
        return bindings(pc, ps, world, handler, account, hero['id'], tag, driver, thread, driver_value=net)
    except (OSError, ValueError, KeyError, StopIteration):
        return DISABLE+'.echo LOCAL_WARDROBE_CONTEXT_UNAVAILABLE\n'


def network_commands(a,context):
    """Bind only the local client's UI to its own account after ClientTravel."""
    r=a.r;world,pc,_=context;ps=a.ptr(pc,'PlayerState')
    backends={r.obj(r.q(p)):r.q(p+8) for p in a.f.sparse(a.gi+0x108,24)}
    account=r.q(backends['TutorialBackendSubsystem']+0x438)
    tag=r.q(ps+0x4b8);hero_id=r.q(account+0x40)
    if not tag or tag!=r.q(account+0x48) or r.d(account+0x78)!=0:return DISABLE
    driver=a.ptr(world,'NetDriver');connection=a.ptr(driver,'ServerConnection')
    if a.phase!=8 or not connection or a.ptr(connection,'PlayerController')!=pc:return DISABLE
    scope=' & '.join([
        f'(poi(0x{ENABLED:x}) == 1)',f'(poi(0x{CONTROL+8:x}) == 8)',
        f'(@$tid == 0x{a.thread:x})',f'(@rbx == 0x{pc:x})',
        f'(poi(@rbx+0x2b8) == 0x{ps:x})',
        f'(poi(0x{world+a.field(world,"NetDriver")["offset"]:x}) == 0x{driver:x})',
        f'(poi(0x{driver+a.field(driver,"ServerConnection")["offset"]:x}) == 0x{connection:x})',
        f'(poi(0x{connection+a.field(connection,"PlayerController")["offset"]:x}) == 0x{pc:x})',
        f'(poi(0x{ps+0x4b8:x}) == 0x{tag:x})',
        f'(poi(0x{account+0x48:x}) == 0x{tag:x})',
        f'(poi(0x{account+0x40:x}) == 0x{hero_id:x})',f'(dwo(0x{account+0x78:x}) == 0)',
    ])
    return bindings(pc,ps,world,0,account,hero_id,tag,0,a.thread,network_context=scope)
