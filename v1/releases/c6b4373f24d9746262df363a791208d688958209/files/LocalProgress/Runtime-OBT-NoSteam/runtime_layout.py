"""Reject startup allocations overlapping the native call queue before launch."""
import re


def validate(text):
    regions = {(0x100000e0000, 0x40000)}  # LiveQueue allocation, created on demand.
    for address, size in re.findall(r'\.dvalloc\s+/b\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)', text):
        regions.add((int(address,16),int(size,16)))
    ordered = sorted(regions)
    for (start,size),(next_start,next_size) in zip(ordered,ordered[1:]):
        if start+size > next_start:
            raise ValueError(f'Overlapping runtime buffers: {start:#x}+{size:#x} and {next_start:#x}+{next_size:#x}')
    return ordered


if __name__ == '__main__':
    import sys
    from pathlib import Path
    rows=validate(Path(sys.argv[1]).read_text(encoding='utf-8-sig'))
    print('RUNTIME_MEMORY_LAYOUT_VALID',len(rows))
