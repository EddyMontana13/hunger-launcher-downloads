"""Cache immutable object names only inside paused restore preparation.

No gameplay values, native call results, or pointers survive this context.
The scope must end before any native queue is resumed.
"""
from contextlib import contextmanager

@contextmanager
def paused_object_names(reader):
    if reader.q(0x10000070008)!=1:
        raise ValueError('Object-name snapshot requires paused restore preparation')
    if getattr(reader,'_restore_names_active',False):
        raise ValueError('Nested restore name snapshots are not supported')
    original=reader.obj;cache={};had_override='obj' in reader.__dict__
    reader._restore_names_active=True
    def lookup(pointer):
        if pointer not in cache:cache[pointer]=original(pointer)
        return cache[pointer]
    reader.obj=lookup
    try:
        yield
        if reader.q(0x10000070008)!=1:
            raise ValueError('Native execution occurred during restore name snapshot')
    finally:
        if had_override:reader.obj=original
        else:del reader.obj
        reader._restore_names_active=False
        cache.clear()
