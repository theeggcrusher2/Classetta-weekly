# Implementation Plan: Dynamic Lazy-Loading & Volume Eviction

Status: implemented as far as `macrt/macfile.py` goes — the 512 MB
`MEMORY_GUARD` with LRU accounting (`_cache_volume`/`_evict_volume`,
reloading a volume replaces its entry rather than double-counting)
and mmap-backed loading for images over `MAPPED` (16 MB) in
`_image`.  Eviction drops the guard's accounting entry; the volumes
themselves are owned by their callers (the File Manager's mounts),
so there is no separate conversion of a live volume to a stream.
The guard accounting is covered in `test_file_system.py` and the
mmap path in `test_filemgr.py` (with `MAPPED` forced to 0); a
footprint benchmark remains a manual survey exercise, not a test.
Kept for history.

## Objective
Implement a memory guard and LRU volume cache with dynamic fallback from in-memory loading to lazy streaming/mmap loading when memory limits are reached.

## Proposed Changes
1. **Volume Manager / Cache (`macrt/macfile.py`)**:
   - Track total memory used by loaded volume buffers.
   - Set a high-water mark memory guard (e.g., 512 MB).
   - Implement an LRU eviction policy for volumes when the limit is hit, converting them to lazy stream/mmap-backed access instead of dropping them entirely or keeping them fully buffered in RAM.
2. **Comparison & Testing (`tests/`)**:
   - Add a benchmark or survey script test comparing memory footprint and read speeds with and without the memory guard.
3. **Review**:
   - Inspect memory consumption during recursive Filer browsing of large archives/images.
