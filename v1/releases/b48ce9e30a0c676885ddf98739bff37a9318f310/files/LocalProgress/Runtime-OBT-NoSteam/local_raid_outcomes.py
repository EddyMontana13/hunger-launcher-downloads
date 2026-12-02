"""Opt-in native extraction/death observation for the reviewed local build.

Not loaded by the launcher automatically. The worker must consume a paused
extraction event before arming this hook. It must capture settled XP/inventory,
resume the native ability without skipping its stack/cleanup, then schedule
local return at the existing safe player tick. The tutorial backend's outcome
submission virtual function is a no-op in this build.
"""
from native_queue import CONTROL
from profile_reflection import Reflection

PAGE = 0x10000120000
MAGIC = 0x524149444f555443
EXTRACTED = 1
DEATH_OR_EXTRACTION = 2
SUCCESS_RVA = 0x551a860
EXPECTED = bytes.fromhex('498d4c2410e866050cfc')
RESULT_RVA = 0x56cb0f0  # HeroPlayerController::ClientOnDeathOrExtraction
RESULT_EXPECTED = bytes.fromhex('40574883ec20488bf9e872edffff80bf0408000000')

def startup_commands():
    # PAGE+8 armed, +10 expected PS, +18 event, +20 observed PS, +28 thread.
    body = (f'.if (poi(0x{PAGE+8:x}) != 1) {{ g; }} '
            f'.elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
            f'.elsif (@r14 != poi(0x{PAGE+0x10:x})) {{ g; }} '
            f'.elsif (poi(0x10000010020) == 0) {{ g; }} '
            f'.elsif (@r14 != poi(poi(0x10000010020)+0xa8)) {{ g; }} '
            f'.else {{ eq 0x{PAGE+8:x} 0; eq 0x{PAGE+0x18:x} 1; '
            f'eq 0x{PAGE+0x20:x} @r14; eq 0x{PAGE+0x28:x} @$tid; '
            'bd 130 131; .echo LOCAL_NATIVE_EXTRACTION_CAPTURE_READY; }')
    death = (f'.if (poi(0x{PAGE+8:x}) != 1) {{ g; }} '
             f'.elsif (poi(0x{CONTROL+8:x}) != 4) {{ g; }} '
             f'.elsif (@rcx != poi(0x{CONTROL+0x88:x})) {{ g; }} '
             f'.elsif (poi(@rcx+0x2b8) != poi(0x{PAGE+0x10:x})) {{ g; }} '
             '.elsif (poi(0x10000010020) == 0) { g; } '
             f'.elsif (poi(poi(0x10000010020)+0xa8) != poi(0x{PAGE+0x10:x})) {{ g; }} '
             f'.else {{ eq 0x{PAGE+8:x} 0; eq 0x{PAGE+0x18:x} 2; '
             f'eq 0x{PAGE+0x20:x} poi(@rcx+0x2b8); eq 0x{PAGE+0x28:x} @$tid; '
             'bd 130 131; .echo LOCAL_NATIVE_RAID_DEATH_REQUIRES_TAG_VALIDATION; }')
    return (f'.dvalloc /b 0x{PAGE:x} 0x1000\n'
            f'eq 0x{PAGE:x} 0x{MAGIC:x}\n'
            f'bu130 Hunger_Win64_Shipping+0x{SUCCESS_RVA:x} "{body}"\n'
            f'bu131 Hunger_Win64_Shipping+0x{RESULT_RVA:x} "{death}"\n'
            'bd 130 131\n')

def arm_commands(r, player_state):
    if r.q(PAGE) != MAGIC:
        raise ValueError('Native raid outcome observer is not installed')
    if r.read(r.base+SUCCESS_RVA, len(EXPECTED)) != EXPECTED:
        raise ValueError('Native extraction site does not match reviewed build')
    if r.read(r.base+RESULT_RVA, len(RESULT_EXPECTED)) != RESULT_EXPECTED:
        raise ValueError('Native raid result site does not match reviewed build')
    if not player_state or r.q(r.q(0x10000010020)+0xa8) != player_state:
        raise ValueError('Extraction observer player differs from current local character')
    return (f'eq 0x{PAGE+0x10:x} 0x{player_state:x}\n'
            f'eq 0x{PAGE+0x18:x} 0\neq 0x{PAGE+0x20:x} 0\n'
            f'eq 0x{PAGE+8:x} 1\nbe 130 131\n')


def has_native_dead_tag(r, player_state):
    """Read the same tag-count map as native HasMatchingGameplayTag 4d9fa80.

    The tag interface is ASC+138. Its count map starts at interface+e58;
    entries have FName+0, int32 count+8, stride20. Downed/Dying is a different
    tag and cannot satisfy this predicate. No health-value heuristics.
    """
    ability = r.q(player_state+0x418)
    if not ability or r.q(r.q(ability+0x138)+0x18) != r.base+0x4d93e30:
        raise ValueError('Unreviewed native gameplay tag interface')
    dead = r.q(r.base+0xa703dd8)
    if not dead or r.name(dead) != 'Health.State.Dead':
        raise ValueError('Native dead tag does not match reviewed build')
    return any(r.q(row) == dead and 0 < r.d(row+8) < 0x80000000
               for row in Reflection(r).sparse(ability+0xf90, 20))

def pending(r):
    if r.q(PAGE) != MAGIC:
        raise ValueError('Native raid outcome observer is not installed')
    event = r.q(PAGE+0x18)
    if event == 0:
        return None
    if event not in (EXTRACTED, DEATH_OR_EXTRACTION) or r.q(PAGE+0x20) != r.q(PAGE+0x10):
        raise ValueError('Invalid native raid outcome event')
    player = r.q(PAGE+0x20)
    if event == EXTRACTED:
        outcome = 'extracted'
    else:
        # A result UI event alone never proves death. Unconfirmed must be
        # acknowledged/resumed WITHOUT settlement, then the observer rearmed.
        # 0x478 is the LivingRosterItem UObject pointer in this build, not a
        # life-state flag. It stays populated after death in local sessions.
        # The authoritative Dead gameplay tag distinguishes death from the
        # shared extraction/result callback without guessing from pointer bytes.
        outcome = 'dead' if has_native_dead_tag(r, player) else 'unconfirmed'
    return {'outcome': outcome, 'playerState': player,
            'threadId': r.q(PAGE+0x28), 'nativeEvent': event,
            'pausedAtNativeOutcome': True}

def clear_commands():
    # Caller must have persisted the outcome before resuming. No stack or RIP
    # edits: native ability and its temporary FString/delegate cleanup finish.
    return f'eq 0x{PAGE+0x18:x} 0\neq 0x{PAGE+8:x} 0\nbd 130 131\n'

def acknowledge_commands():
    return clear_commands()+'g\n'
