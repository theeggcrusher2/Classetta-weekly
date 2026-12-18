"""Locate ext-data bytes in a DiskTracker catalog.

Two modes:

  python tools/ext_data_hunt.py find FILE MARKER [MARKER ...]
      Search raw bytes for marker strings (including UTF-16 variants).

  python tools/ext_data_hunt.py diff BEFORE AFTER
      Report contiguous byte differences with offsets and context.

The intended experiment: save a catalog, add unique note/comment strings,
save again, then diff. A marker hit identifies which fork holds ext data.
"""

import struct
import sys
from pathlib import Path


def find(path, markers):
    data = Path(path).read_bytes()
    for marker in markers:
        forms = {
            "ascii": marker.encode("ascii"),
            "utf16le": marker.encode("utf-16-le"),
            "utf16be": marker.encode("utf-16-be"),
            "mac_roman": marker.encode("mac_roman"),
        }
        print(f"=== {marker} ===")
        for name, needle in forms.items():
            at = data.find(needle)
            if at < 0:
                print(f"  {name}: not found")
                continue
            print(f"  {name}: offset {at} (0x{at:x})")
            start = max(0, at - 32)
            print(f"    {data[start:at + len(needle) + 32].hex()}")


def diff(before_path, after_path):
    a = Path(before_path).read_bytes()
    b = Path(after_path).read_bytes()
    print(f"before {len(a)} bytes, after {len(b)} bytes")
    n = min(len(a), len(b))
    runs = []
    start = None
    for i in range(n):
        if a[i] != b[i] and start is None:
            start = i
        elif a[i] == b[i] and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, n))
    if len(a) != len(b):
        runs.append((n, max(len(a), len(b))))
    print(f"difference runs: {len(runs)}")
    for start, end in runs[:40]:
        print(f"  0x{start:x}..0x{end:x} ({end - start} bytes)")
        print(f"    before: {a[max(0,start-16):min(len(a),end+16)].hex()}")
        print(f"    after:  {b[max(0,start-16):min(len(b),end+16)].hex()}")


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return
    mode = sys.argv[1]
    if mode == "find":
        find(sys.argv[2], sys.argv[3:])
    elif mode == "diff":
        diff(sys.argv[2], sys.argv[3])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
