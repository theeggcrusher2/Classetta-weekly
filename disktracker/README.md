# disktracker

A standalone library for the Disk Tracker catalog format (`.dtc`/`.dt1`):
read catalogs, write them, and build new ones by indexing disk images.
Pure standard library, except `filer_adapter` (which needs `machfs` to
hand a catalog to Classetta's Filer as a read-only volume).  Nothing
here imports `macrt`, so it works as its own package elsewhere.

## Install

It ships inside this project (`pip install -e .`); on its own, put the
`disktracker/` directory on the path.  No third-party dependencies for
the core reader, writer, and indexer.

## Build a catalog from disk images

```python
from disktracker import build_dtc

# One .dtc indexing every image's contents: HFS volumes (raw,
# Apple-partitioned, or hybrid), HFS Plus volumes, and ISO 9660 images
# are read; MFS is recognized and refused.
data = build_dtc(['MyDisk.dsk', 'Install CD.iso', 'Tools.hdv'])
open('catalog.dtc', 'wb').write(data)
```

`index_image(path)` returns the same records without writing them: a
disk record first, then every file and folder beneath it in pre-order,
each with its `depth`, size, type/creator, and created/modified dates
set.  `index_images(paths)` concatenates several images into one
multi-disk list.

## Read a catalog

```python
from disktracker import parse_dtc

items = parse_dtc(open('catalog.dtc', 'rb').read())
for item in items:
    print(item.kind, item.name, item.depth, item.size)
```

`parse_dtc` auto-detects Disk Tracker 2 (magic `disktrak`) and 1.x
files.  Each `Item` carries `kind` (`disk`/`folder`/`file`), `name`,
`type`, `creator`, `size`, `parent`, `created`, `modified`, `depth`,
`items` (a folder's direct children), and `descendants`.

## Write a catalog from items

```python
from disktracker import Item, write_dtc

items = [
    Item(kind='disk', name='My Disk', created=0, modified=0),
    Item(kind='folder', name='Documents', depth=1, items=1, descendants=1),
    Item(kind='file', name='notes.txt', depth=2, size=1200,
         type=b'TEXT', creator=b'ttxt'),
]
open('out.dtc', 'wb').write(write_dtc(items))
```

Each disk record owns the non-disk items that follow it, so a list
with several disk records becomes a multi-disk `.dtc`.

Pass the original file as the second argument to preserve every byte
the parser did not model (trailers, padding, print tickets):

```python
raw = open('catalog.dtc', 'rb').read()
open('catalog.dtc', 'wb').write(write_dtc(parse_dtc(raw), raw))
```

That round-trip is byte-exact for every sample catalog, including the
1.x file. To edit one item, change its fields and clear its `raw`
bytes; only that record is rebuilt.

## Open a catalog as a read-only Filer volume

```python
from disktracker.filer_adapter import DiskTrackerVolume

volume = DiskTrackerVolume('catalog.dtc')   # a machfs.Volume-shaped tree
```

The volume root lists only the indexed disks, one folder per disk
record, in catalog order; a disk's recorded items are inside its
folder, so a multi-disk catalog stays per-disk.  Disks listed under the
same name appear as separate folders: the first keeps the plain name,
later copies get ' (2)', ' (3)', … suffixes.  Files report their
catalog sizes without any fork data existing; the window gets a distinct
catalog icon in its title bar.

## Extended data

Notes, comments, versions, volume aliases and user volume names are not
stored in the item records: DiskTracker keeps them in an extended-data
block in the catalog file's resource fork. `disktracker.extdata` encodes
and decodes that block, and `has_resource_fork(path)` reports whether a
sidecar or xattr makes that metadata reachable. The layout is verified
from the DiskTracker 2.4.7 binary, but the sample catalogs in `dt2/`
have no resource fork, so no metadata payload is available to test
against a real file. Callers should report these fields as unavailable
rather than empty.

```python
from disktracker import extdata

block = extdata.encode({extdata.ID_VERSION: b'\x35\x00\x00\x00'})
values = extdata.decode(block)          # {0: b'3\x00\x00\x00'}
extdata.version_string(values[0])       # '3.5'
```

## Command line

```
python -m disktracker index disk1.iso disk2.dsk -o catalog.dtc
python -m disktracker parse catalog.dtc
```

## Tests

```
python3 -m pytest disktracker/tests/
```
