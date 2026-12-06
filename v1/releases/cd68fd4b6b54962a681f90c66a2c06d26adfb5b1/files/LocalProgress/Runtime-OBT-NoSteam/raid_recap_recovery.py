"""Recover the native solo extraction UI after the raid has been committed.

565b4e0 is the UI-only RLHGameInstance entry used by native callers 56417a5
and 5710440. It chooses the configured normal/tutorial extraction screen and
loads it through the existing CommonUI stack. Never replay extraction, death,
experience, quest or reward callbacks to open a result screen.
"""
import hashlib
import struct
import uuid
from pathlib import Path
from native_queue import CONTROL, operation
from profile_reflection import Reflection

SHOW = 0x564fcd0
SHOW_SIZE = 369
SHOW_SHA256 = '4b0eb36a53f7b4720d3495e503ba6b63f8709c084112205c8dd3d6b9b2bdedd5'


class CallBuffer:
    """The queue needs only one call; do not scan the global FName pool."""
    def __init__(self):
        self.base = 0x100000e1000
        self.data = bytearray()

    def add(self, raw):
        self.data.extend(b'\0' * (-len(self.data) % 16))
        address = self.base + len(self.data)
        self.data.extend(raw)
        return address


def is_a(r, obj, name):
    cls = r.q(obj + 16) if obj else 0
    seen = set()
    while cls:
        if cls in seen or len(seen) >= 64:
            raise ValueError('Invalid recap owner class hierarchy')
        seen.add(cls)
        if r.obj(cls) == name:
            return True
        cls = r.q(cls + 0x40)
    return False


def context(r, player, handler):
    if not player or not handler or r.q(CONTROL + 8) != 4 or r.q(CONTROL + 0x60):
        raise ValueError('Recap recovery requires a stable local raid')
    if (r.q(0x10000010020) != handler or r.q(handler + 0xa8) != player
            or r.q(player + 0x4e8) != handler):
        raise ValueError('Recap character ownership changed')
    controller = r.q(CONTROL + 0x88)
    if not controller or r.q(controller + 0x2b8) != player:
        raise ValueError('Recap controller ownership changed')
    world = r.q(handler + 0xb0)
    if r.obj(world).lower() not in ('map01_p_wp', 'map02_p_wp', 'map03_p_wp'):
        raise ValueError('Recap recovery is only available in a supported raid')
    instance = r.q(world + 0x228)
    if not is_a(r, instance, 'RLHGameInstance'):
        raise ValueError('Unexpected recap game instance')
    # Same UI chain dereferenced by the reviewed native method.
    root = r.q(instance + 0x368)
    if not is_a(r, root, 'UserWidget'):
        raise ValueError('Recap root UI is not ready')
    layout = r.q(root + 0x4b0)
    if not is_a(r, layout, 'UserWidget'):
        raise ValueError('Recap layout is not ready')
    stack = r.q(layout + 0x4b8)
    if not is_a(r, stack, 'CommonActivatableWidgetContainerBase'):
        raise ValueError('Recap stack is not ready')
    return instance, stack


def stack_widgets(r, player, handler):
    """Read the current UI stack, not retired widgets from previous maps."""
    _, stack = context(r, player, handler)
    fields = {f['name']: f for f in Reflection(r).fields(r.q(stack + 16), True)}
    field = fields.get('WidgetList')
    if not field or field['type'] != 'ArrayProperty':
        raise ValueError('Unreviewed recap stack widget list')
    # Validate the reflected element type and stride before reading pointers.
    inner = r.q(field['pointer'] + 0x78)
    if r.name(r.q(r.q(inner + 8))) != 'ObjectProperty' or r.d(inner + 0x34) != 8:
        raise ValueError('Unreviewed recap stack element type')
    widgets = [struct.unpack('<Q', row)[0]
               for row in r.array(stack + field['offset'], 8, 64)]
    displayed = fields.get('DisplayedWidget')
    if displayed and displayed['type'] == 'ObjectProperty':
        widgets.insert(0, r.q(stack + displayed['offset']))
    return list(dict.fromkeys(w for w in widgets if w))


def request(r, pid, debugger, player, handler, run):
    """One UI-only request on the existing safe game-thread queue."""
    from live_native_queue import LiveQueue
    from local_raid_results import active_recap
    context(r, player, handler)
    if hashlib.sha256(r.read(r.base + SHOW, SHOW_SIZE)).hexdigest() != SHOW_SHA256:
        raise ValueError('Native recap opener build differs')
    q = LiveQueue(r, pid, debugger, handler,
                  Path(run) / ('recap-recovery-' + uuid.uuid4().hex))
    try:
        instance, _ = context(r, player, handler)
        # Natural loading may have finished between the poll and this pause.
        if active_recap(r, player=player, handler=handler):
            return 'already_visible'
        p = CallBuffer()
        q.execute(p, [operation(r.base + SHOW, instance)], 'open-native-recap')
        return 'requested'
    finally:
        q.resume()
