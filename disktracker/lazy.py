"""Lazy loading infrastructure for DiskTracker catalogs.

This module provides lazy evaluation of catalog items, particularly useful for
large catalogs or catalogs containing embedded archives (HFS, ISO 9660, DTC).

Key components:
- LazyItem: Base class for items that can be lazily loaded
- LazyDtcCatalog: Catalog that defers loading of archive items
- ArchiveLoader: Interface for loading different archive formats
- parse_dtc_lazy: Entry point for lazy catalog parsing
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, List, Dict, Iterator, Union, Any
from dataclasses import dataclass, field
import struct

from .disktracker import (Item, Disk, HEADER_SIZE, ITEM_FRONT,
                          _decode_mac_roman, _parse_item_at, scan_records)
from .disktracker import parse_dtc as _parse_dtc_eager
from .index import build_dtc
from .writer import write_dtc

# Size threshold for deciding between eager and lazy loading
# Catalogs smaller than this are loaded eagerly for speed
LAZY_THRESHOLD = 50_000  # Adjust based on memory constraints
@dataclass
class LazyItem(Item):
    """Item that may be lazily loaded from an archive."""
    # Additional fields for lazy loading
    is_lazy: bool = False
    archive_path: Optional[Path] = None
    archive_offset: Optional[int] = None
    archive_format: Optional[str] = None
    loaded_contents: Optional[List[Item]] = None
    
    # Track where we are in the loading process
    load_attempts: int = 0
    
    def __post_init__(self):
        # Ensure fields are properly typed
        if self.is_lazy and (self.archive_path or self.archive_offset):
            self.loaded_contents = []

# Archive loading interfaces
class ArchiveLoader:
    """Abstract base for archive loaders."""
    
    @staticmethod
    def load(path: Path, offset: int = 0, fmt: Optional[str] = None) -> List[Item]:
        """Load items from an archive.
        
        Args:
            path: Path to the archive file
            offset: Offset within the archive (for multi-disk archives)
            fmt: Archive format; if None, it's auto-detected
            
        Returns:
            List of items from the archive
        """
        if fmt is None:
            fmt = _detect_format(path)
        return {
            'hfs': HFSArchiveLoader.load,
            'iso9660': ISO9660ArchiveLoader.load,
            'dtc': DTCArchiveLoader.load,
            'machfs': MachFSArchiveLoader.load,
            'mfs': MFSArchiveLoader.load,
        }[fmt](path, offset)

class HFSArchiveLoader:
    """Loader for HFS (Mac) archives."""
    
    @staticmethod
    def load(path: Path, offset: int) -> List[Item]:
        from .index import index_image
        return index_image(path)

# Alias for HFS/ISO 9660 compatibility
class ISO9660ArchiveLoader:
    """Loader for ISO 9660 archives."""
    
    @staticmethod
    def load(path: Path, offset: int) -> List[Item]:
        from .index import index_image
        return index_image(path)

# MachFS alias for HFS
class MachFSArchiveLoader:
    """Alias for machfs/HFS volumes."""
    
    @staticmethod
    def load(path: Path, offset: int) -> List[Item]:
        from .index import index_image
        return index_image(path)

# MFS (Macintosh File System) loader
class MFSArchiveLoader:
    """Loader for MFS (Mac System 1-4) floppy disk images."""
    
    @staticmethod
    def load(path: Path, offset: int) -> List[Item]:
        from .index import index_image
        # MFS has special handling - refuse it for now as per existing tests
        raise ValueError("MFS volumes are not supported for lazy loading")

class DTCArchiveLoader:
    """Loader for DiskTracker catalog archives."""
    
    @staticmethod
    def load(path: Path, offset: int) -> List[Item]:
        from .disktracker import parse_dtc
        data = path.read_bytes()
        if offset:
            data = data[offset:]
        return parse_dtc(data)

# Archive format detection
_archive_signatures = {
    'hfs': b'BD',  # HFS signature in MDB
    'iso9660': b'CD001',  # ISO 9660 PVD signature
    'dtc': b'disktrak',  # DiskTracker catalog magic
    'machfs': b'\xd2\xd7',  # MachFS signature (currently unsupported)
}


def _detect_format(path: Path) -> str:
    """Detect archive format from file content.
    
    Args:
        path: Path to the file to analyze
        
    Returns:
        Format string ('hfs', 'iso9660', 'dtc', 'machfs')
        
    Raises:
        ValueError: If the format cannot be detected or is unsupported
    """
    data = path.read_bytes()
    
    # Check for HFS (Mac OS standard)
    if len(data) >= 1026 and data[1024:1026] == b'BD':
        return 'hfs'
    
    # Check for ISO 9660
    if len(data) >= 8 and data[0:6] == b'CD001':
        return 'iso9660'
    
    # Check for DiskTracker catalog
    if data.startswith(b'disktrak'):
        return 'dtc'
    
    # Check for MachFS (currently unsupported)
    if len(data) >= 1026 and data[1024:1026] == b'\xd2\xd7':
        return 'machfs'
    
    # Default to HFS for compatibility (will fail gracefully if not HFS)
    return 'hfs'

# Global registry for additional archive formats
_archive_loaders_registry: Dict[str, Any] = {}

def register_archive_format(fmt: str, loader: Any):
    """Register a new archive format and its loader.
    
    Args:
        fmt: Format name (e.g., 'sit', 'hda', 'img')
        loader: Callable with signature loader(path: Path, offset: int) -> List[Item]
    """
    _archive_loaders_registry[fmt] = loader

def _get_archive_loader(fmt: str):
    """Get the loader for a given format.
    
    Args:
        fmt: Format name
        
    Returns:
        Loader callable
        
    Raises:
        KeyError: If the format is not registered
    """
    if fmt in _archive_loaders_registry:
        return _archive_loaders_registry[fmt]
    # Callers invoke the result as loader(path, offset). Return the
    # static method, not the class itself.
    return {
        'hfs': HFSArchiveLoader.load,
        'iso9660': ISO9660ArchiveLoader.load,
        'dtc': DTCArchiveLoader.load,
        'machfs': MachFSArchiveLoader.load,
        'mfs': MFSArchiveLoader.load,
    }[fmt]

class LazyDtcCatalog:
    """Catalog that loads items lazily, especially archives."""
    
    def __init__(self, data: bytes):
        self._header_data = data
        self._item_offsets: List[int] = []
        self._cache: Dict[int, Item] = {}
        self._size = 0
        self._lazy_items = []
        
        # Build offset index for items
        self._build_offset_index(data)
        
        # Estimate if we should use lazy loading, and keep the count used
        # by __len__/load_all (it used to stay at zero forever).
        self._size = self._estimate_size()
        self._should_use_lazy = self._size > LAZY_THRESHOLD
    
    def _build_offset_index(self, data: bytes):
        """Build the offset index: one entry per record, disks and
        items alike, in file order.  This used to hold only disk
        offsets, so ``len``/``load_all``/``load_item`` never saw a
        file or folder record at all.

        The v2 walk is ``scan_records`` (the same cheap, Item-free
        index Platterdex opens catalogs with): it already handles the
        variable disk-record suffix, long names, and empty disks.
        Formats it does not cover (v1, legacy 2.0) fall back to the
        eager parser's offsets — those catalogs are parsed whole
        once, then served from that list, still one record at a time
        to callers."""
        self._records = scan_records(data)
        self._kinds: List[str] = []
        self._names: List[str] = []
        self._ends: List[int] = []
        self._eager_items = None
        if self._records:
            self._item_offsets = [r.offset for r in self._records]
            self._kinds = [r.kind for r in self._records]
            self._names = [r.name for r in self._records]
            self._ends = [r.end for r in self._records]
        else:
            try:
                eager = _parse_dtc_eager(data)
            except Exception:
                eager = []
            if eager:
                self._eager_items = dict(enumerate(eager))
                self._item_offsets = [i.offset for i in eager]
                self._kinds = [i.kind for i in eager]
                self._names = [i.name for i in eager]
                self._ends = [i.end for i in eager]
        self._lazy_indices = [
            i for i, (kind, name) in enumerate(zip(self._kinds, self._names))
            if kind == 'file' and self._is_archive_item(name)]
    
    def _is_archive_item(self, name: str, typ: bytes = b'') -> bool:
        """True if this item's name looks like a disk image/archive a
        caller might want to expand on demand.  The name suffix is the
        only signal: Mac type codes do not identify archives (TEXT,
        ???? and FNDR are ordinary files), so the old type check
        matched nearly every record in a catalog."""
        lower_name = name.lower()
        return any(lower_name.endswith(ext) for ext in
                   ('.iso', '.img', '.dmg', '.hfs', '.hdd', '.sparseimage'))
    
    def _estimate_size(self) -> int:
        """Estimate total catalog size in items."""
        # Rough estimate based on header and offsets
        return len(self._item_offsets)
    
    def load_item(self, index: int) -> Item:
        """Parse and return the record at ``index`` (disks and items
        alike, in file order), caching it.  Negative indices count
        from the end, as usual."""
        size = len(self._item_offsets)
        wanted = index + size if index < 0 else index
        if not 0 <= wanted < size:
            raise IndexError(
                f"Item index {index} out of range (size: {size})")
        if wanted in self._cache:
            return self._cache[wanted]

        if self._eager_items is not None:
            item = self._eager_items[wanted]
            self._cache[wanted] = item
            return item

        data = self._header_data
        off = self._item_offsets[wanted]
        if self._kinds[wanted] == 'disk':
            # The indexed end is where the disk record stops: the
            # first item, the next disk record (an empty disk), or
            # the end of the data (a damaged catalog whose items no
            # longer parse) — the same suffix the eager parser keeps.
            count = struct.unpack('>I', data[off + 0x14:off + 0x18])[0]
            nlen = data[off + 0x52]
            name = _decode_mac_roman(data[off + 0x53:off + 0x53 + nlen])
            after = off + 0x53 + nlen
            end = self._ends[wanted]
            item = Item(kind='disk', name=name, offset=off, items=count,
                        created=struct.unpack('>I', data[off + 6:off + 10])[0],
                        modified=struct.unpack('>I', data[off + 10:off + 14])[0],
                        suffix=data[after:end], front=data[off:after],
                        raw=data[off:end], end=end)
        else:
            parsed = _parse_item_at(data, off)
            if parsed is None:
                raise ValueError(f"record at offset {off} no longer parses")
            item, _ = parsed
        self._cache[wanted] = item
        return item

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self.load_item(i)
                    for i in range(*index.indices(len(self)))]
        return self.load_item(index)
    
    def __iter__(self) -> Iterator[Item]:
        for i in range(self._size):
            yield self.load_item(i)
    
    def __len__(self) -> int:
        return self._size
    
    def get_lazy_items(self) -> List[Item]:
        """Return the catalog's archive-named file records (the ones
        a caller might expand on demand), parsed.  Catalog records
        themselves carry no host archive path to load contents from;
        ``load_archive_contents`` is for ``LazyItem`` values built
        with one."""
        return [self.load_item(i) for i in self._lazy_indices]
    
    def load_all(self) -> List[Item]:
        """Load all items eagerly (backwards compatibility)."""
        items = []
        for i in range(self._size):
            items.append(self.load_item(i))
        return items
    
    def load_archive_contents(self, item: Item) -> List[Item]:
        """Load the contents of an archive item.
        
        Args:
            item: An item that is marked as lazy (is_lazy=True)
            
        Returns:
            List of items from the archive
            
        Raises:
            ValueError: If the item is not an archive or archive loading fails
        """
        if not getattr(item, 'is_lazy', False):
            # If item is not lazy, return its loaded contents if available
            return getattr(item, 'loaded_contents', [])
        
        if not (hasattr(item, 'archive_path') and item.archive_path):
            raise ValueError(f"Item {item.name} is not an archive (missing archive_path)")
        
        fmt = getattr(item, 'archive_format', None)
        offset = getattr(item, 'archive_offset', 0)
        
        # Use the appropriate archive loader
        return ArchiveLoader.load(item.archive_path, offset, fmt)
    
    def refresh_archive(self, item: Item) -> Item:
        """Refresh an archive item - reload its contents.
        
        Args:
            item: An archive item
            
        Returns:
            The refreshed item with updated contents
        """
        # Clear and reload, when the item knows a host archive to
        # read (a LazyItem); catalog records have no such path and
        # are returned unchanged.  The field is ``loaded_contents``
        # (this used to write a ``_loaded_contents`` attribute no
        # reader ever looked at).
        if getattr(item, 'archive_path', None) and hasattr(item, 'loaded_contents'):
            item.loaded_contents = ArchiveLoader.load(
                item.archive_path,
                getattr(item, 'archive_offset', 0),
                getattr(item, 'archive_format', None)
            )
        return item

# Entry point for lazy catalog parsing
def parse_dtc_lazy(data: bytes) -> LazyDtcCatalog:
    """Parse a DTC catalog with lazy loading support.
    
    Args:
        data: Raw catalog data
        
    Returns:
        LazyDtcCatalog object that supports lazy loading of archive items
    """
    return LazyDtcCatalog(data)

# Backwards compatibility layer
def parse_dtc(data: bytes) -> List[Item]:
    """Parse a DTC catalog (eager loading for backwards compatibility):
    the real eager parser, item records included.  LazyDtcCatalog's
    load_all only ever held disk records, so it cannot stand in here."""
    return _parse_dtc_eager(data)

# Export public API
__all__ = [
    'LazyItem',
    'LazyDtcCatalog',
    'ArchiveLoader',
    'HFSArchiveLoader',
    'ISO9660ArchiveLoader',
    'MachFSArchiveLoader',
    'MFSArchiveLoader',
    'DTCArchiveLoader',
    'register_archive_format',
    'parse_dtc',
    'parse_dtc_lazy',
    'LAZY_THRESHOLD',
]